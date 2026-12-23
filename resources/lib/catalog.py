"""SQLite catalogue with bulk widget queries, caching & HLS-aware stream probing."""
import concurrent.futures
import gzip
import json
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit
from xml.etree import ElementTree as ET

API = 'https://iptv-org.github.io/api/'
DATASETS = ('channels', 'streams', 'feeds', 'logos', 'countries', 'languages', 'categories')
UA = 'IPTV.ER/2.0 Kodi'
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY,name TEXT NOT NULL,search TEXT NOT NULL,
 country TEXT,network TEXT,logo TEXT,website TEXT,nsfw INTEGER);
CREATE TABLE IF NOT EXISTS facets(channel TEXT,kind TEXT,value TEXT,PRIMARY KEY(channel,kind,value));
CREATE INDEX IF NOT EXISTS facet_lookup ON facets(kind,value,channel);
CREATE TABLE IF NOT EXISTS labels(kind TEXT,value TEXT,name TEXT,PRIMARY KEY(kind,value));
CREATE TABLE IF NOT EXISTS streams(channel TEXT,url TEXT,feed TEXT,title TEXT,quality TEXT,
 height INTEGER,headers TEXT,labels TEXT,PRIMARY KEY(channel,url,feed));
CREATE INDEX IF NOT EXISTS stream_channel ON streams(channel,height);
CREATE TABLE IF NOT EXISTS favourites(channel TEXT PRIMARY KEY,added INTEGER);
CREATE TABLE IF NOT EXISTS history(channel TEXT PRIMARY KEY,played INTEGER, count INTEGER);
CREATE TABLE IF NOT EXISTS health(url TEXT,headers TEXT,checked INTEGER,ok INTEGER,PRIMARY KEY(url,headers));
CREATE TABLE IF NOT EXISTS programmes(tvg TEXT,start INTEGER,stop INTEGER,title TEXT,description TEXT,
 icon TEXT DEFAULT '',PRIMARY KEY(tvg,start,stop,title));
CREATE INDEX IF NOT EXISTS epg_time ON programmes(tvg,start,stop);
CREATE TABLE IF NOT EXISTS epg_names(tvg TEXT PRIMARY KEY,name TEXT);
CREATE TABLE IF NOT EXISTS cz_programmes(tvg TEXT,start INTEGER,stop INTEGER,title TEXT,description TEXT,
 icon TEXT DEFAULT '',PRIMARY KEY(tvg,start,stop,title));
CREATE INDEX IF NOT EXISTS cz_epg_time ON cz_programmes(tvg,start,stop);
CREATE TABLE IF NOT EXISTS channel_aliases(channel TEXT,name TEXT,PRIMARY KEY(channel,name));
CREATE TABLE IF NOT EXISTS artwork_queue(channel TEXT PRIMARY KEY,url TEXT,requested INTEGER,checked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cz_logos(channel TEXT PRIMARY KEY,url TEXT);
CREATE TABLE IF NOT EXISTS widget_cache(key TEXT PRIMARY KEY,expires INTEGER NOT NULL,data TEXT NOT NULL);
"""

_MEM_LOCK = threading.Lock()
_MEM_CACHE = OrderedDict()
_MEM_MAX = 96


def norm(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', str(value or '').casefold()) if not unicodedata.combining(c))


def web_url(value):
    if not isinstance(value, str) or any(c in value for c in '\r\n|'):
        return False
    try:
        parts = urlsplit(value)
        return parts.scheme in ('http', 'https') and bool(parts.hostname)
    except ValueError:
        return False


def download(url, limit=64 * 1024 * 1024, timeout=25):
    if not web_url(url):
        raise ValueError('Invalid HTTP(S) URL')
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError('Download too large')
        if response.headers.get('Content-Encoding') == 'gzip' or data[:2] == b'\x1f\x8b':
            import io
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
                data = gz.read(limit + 1)
        if len(data) > limit:
            raise ValueError('Expanded download too large')
        return data


def fetch_dataset(name):
    result = json.loads(download(API + name + '.json'))
    if not isinstance(result, list) or not result:
        raise ValueError('Invalid or empty ' + name)
    return result


def fetch_all():
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip(DATASETS, pool.map(fetch_dataset, DATASETS)))


def height(quality):
    m = re.search(r'(\d{3,4})[pi]?', str(quality or ''))
    return int(m.group(1)) if m else {'4k': 2160, 'uhd': 2160, 'fhd': 1080, 'hd': 720, 'sd': 480}.get(str(quality).lower(), 0)


def stream_headers(s):
    return {
        k: v
        for k, v in [('User-Agent', s.get('user_agent')), ('Referer', s.get('referrer') or s.get('http_referrer'))]
        if isinstance(v, str) and v and '\r' not in v and '\n' not in v
    }


def playback_url(row, timeout_sec=6):
    headers = json.loads(row['headers']) if isinstance(row['headers'], str) else dict(row['headers'] or {})
    params = dict(headers)
    params.setdefault('connection-timeout', str(int(timeout_sec)))
    params.setdefault('seekable', '0')
    return row['url'] + '|' + urlencode(params)


def _fetch_head(url, headers, timeout, read_limit=65536, allow_range=True):
    req_headers = dict(headers)
    if allow_range:
        req_headers['Range'] = f'bytes=0-{read_limit - 1}'
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=req_headers), timeout=timeout) as resp:
            status = getattr(resp, 'status', 200) or 200
            ctype = (resp.headers.get('Content-Type') or '').lower()
            final_url = resp.geturl() or url
            body = resp.read(read_limit)
            return status, ctype, final_url, body
    except urllib.error.HTTPError as err:
        if allow_range and err.code in (405, 416):
            return _fetch_head(url, headers, timeout, read_limit=read_limit, allow_range=False)
        raise


def _looks_invalid(ctype, body):
    if not body:
        return True
    if 'text/html' in ctype or 'application/json' in ctype:
        return True
    head = body[:512].lstrip().lower()
    if head.startswith((b'<html', b'<!doctype html', b'{"error', b'{"message')):
        return True
    return False


def _first_hls_uri(text):
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith('#EXT-X-MAP:'):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                return m.group(1)
        if not line.startswith('#'):
            return line
    return ''


def probe_detail(row, timeout=2.5):
    """Fast HLS/DASH-aware reachability check. Returns (ok, is_hls, is_dash)."""
    deadline = time.monotonic() + max(1.5, float(timeout) + 1.0)
    try:
        headers = json.loads(row['headers']) if isinstance(row['headers'], str) else dict(row['headers'] or {})
        headers.setdefault('User-Agent', UA)

        rem = max(0.8, deadline - time.monotonic())
        status, ctype, final_url, body = _fetch_head(row['url'], headers, min(timeout, rem), read_limit=65536)
        if status >= 400 or _looks_invalid(ctype, body):
            return False, False, False

        head_txt = body[:512].lstrip()
        if head_txt.startswith(b'#EXTM3U'):
            text = body.decode('utf-8', errors='ignore')
            if '#EXT-X-STREAM-INF' in text:
                variant = _first_hls_uri(text)
                if not variant:
                    return False, True, False
                rem = deadline - time.monotonic()
                if rem <= 0.4:
                    return False, True, False
                v_url = urljoin(final_url, variant)
                status, ctype, final_url, body = _fetch_head(v_url, headers, min(timeout, rem), read_limit=65536)
                if status >= 400 or _looks_invalid(ctype, body):
                    return False, True, False
                text = body.decode('utf-8', errors='ignore')

            if '#EXTM3U' not in text:
                return False, True, False
            seg = _first_hls_uri(text)
            if not seg:
                return False, True, False
            rem = deadline - time.monotonic()
            if rem <= 0.4:
                return False, True, False
            seg_url = urljoin(final_url, seg)
            s_status, s_ctype, _, s_body = _fetch_head(seg_url, headers, min(timeout, rem), read_limit=1024)
            return (s_status < 400 and not _looks_invalid(s_ctype, s_body)), True, False

        if b'<MPD' in head_txt or 'dash+xml' in ctype:
            return True, False, True

        return True, False, False
    except (OSError, ValueError):
        return False, False, False


def probe(row, timeout=2.5):
    return probe_detail(row, timeout=timeout)[0]


class Catalogue:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            for table in ('programmes', 'cz_programmes'):
                cols = {r[1] for r in db.execute(f'PRAGMA table_info({table})')}
                if 'icon' not in cols:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN icon TEXT DEFAULT ''")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA busy_timeout=30000')
            with db:
                yield db
        finally:
            db.close()

    def meta(self, key, default='0'):
        with self.connect() as db:
            r = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
            return r[0] if r else default

    def set_meta(self, key, value):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (str(key), str(value)))

    def clear_widget_cache(self):
        with _MEM_LOCK:
            _MEM_CACHE.clear()
        try:
            with self.connect() as db:
                db.execute('DELETE FROM widget_cache')
        except sqlite3.Error:
            pass

    def replace(self, data):
        channels = {c['id']: c for c in data['channels'] if c.get('id') and c.get('name')}
        feeds = {(f.get('channel'), f.get('id')): f for f in data['feeds']}
        logos = defaultdict(list)
        for logo in data['logos']:
            if web_url(logo.get('url')):
                logos[logo.get('channel')].append(logo)
        grouped = defaultdict(list)
        for s in data['streams']:
            if s.get('channel') in channels and web_url(s.get('url')):
                grouped[s['channel']].append(s)

        channel_rows = []
        stream_rows = []
        facet_rows = set()
        label_rows = []
        alias_rows = []

        for kind, name, key in [('country', 'countries', 'code'), ('language', 'languages', 'code'), ('category', 'categories', 'id')]:
            for x in data.get(name, []):
                if x.get(key) and x.get('name') and not (kind == 'category' and x[key] == 'xxx'):
                    label_rows.append((kind, x[key], x['name']))

        for cid, ss in grouped.items():
            c = channels[cid]
            raw_cats = c.get('categories') or ['undefined']
            if c.get('is_nsfw') or 'xxx' in raw_cats:
                continue
            categories = [cat for cat in raw_cats if cat != 'xxx'] or ['undefined']
            logo_list = logos[cid]
            logo_list.sort(
                key=lambda l: (
                    str(l.get('format')).upper() in ('PNG', 'JPEG', 'WEBP'),
                    bool(l.get('in_use')),
                    not bool(l.get('feed')),
                ),
                reverse=True,
            )
            logo = logo_list[0]['url'] if logo_list else (c.get('logo') if web_url(c.get('logo')) else '')
            country = c.get('country') or 'XX'
            langs = set(c.get('languages') or [])
            for s in ss:
                feed = feeds.get((cid, s.get('feed')), {})
                langs.update(feed.get('languages') or [])
                q = s.get('quality') or feed.get('format') or ''
                flags = s.get('labels') or s.get('label') or []
                if isinstance(flags, str):
                    flags = [flags]
                stream_rows.append((
                    cid,
                    s['url'],
                    s.get('feed') or '',
                    s.get('title') or feed.get('name') or '',
                    q,
                    height(q),
                    json.dumps(stream_headers(s), sort_keys=True),
                    ', '.join(map(str, flags)),
                ))
            name = c['name']
            alias_rows.extend((cid, a) for a in c.get('alt_names') or [] if a)
            channel_rows.append((
                cid,
                name,
                norm(' '.join([name, cid, c.get('network') or ''] + (c.get('alt_names') or []))),
                country,
                c.get('network') or '',
                logo,
                c.get('website') or '',
                0,
            ))
            for kind, values in [('country', [country]), ('category', categories), ('language', langs or ['und'])]:
                facet_rows.update((cid, kind, v) for v in values if v)

        if not channel_rows or not stream_rows:
            raise ValueError('Refusing to overwrite catalogue with empty data')

        with self.connect() as db:
            for table in ('channels', 'streams', 'facets', 'labels', 'channel_aliases', 'widget_cache'):
                db.execute('DELETE FROM ' + table)
            db.executemany('INSERT INTO channels VALUES (?,?,?,?,?,?,?,?)', channel_rows)
            db.executemany('INSERT OR IGNORE INTO streams VALUES (?,?,?,?,?,?,?,?)', stream_rows)
            db.executemany('INSERT INTO facets VALUES (?,?,?)', facet_rows)
            db.executemany('INSERT OR REPLACE INTO labels VALUES (?,?,?)', label_rows)
            db.executemany('INSERT OR IGNORE INTO channel_aliases VALUES (?,?)', alias_rows)
            db.execute('DELETE FROM health WHERE checked < ?', (int(time.time()) - 7 * 86400,))
            db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('updated', str(int(time.time()))))
        with _MEM_LOCK:
            _MEM_CACHE.clear()
        return len(channel_rows), len(stream_rows)

    def sync(self):
        return self.replace(fetch_all())

    @staticmethod
    def where(filters, now=None):
        clauses = ['c.nsfw=0']
        args = []
        now = int(time.time()) if now is None else int(now)
        for kind in ('country', 'language', 'category'):
            if filters.get(kind) and not (kind == 'category' and filters[kind] == 'xxx'):
                clauses.append('EXISTS (SELECT 1 FROM facets f WHERE f.channel=c.id AND f.kind=? AND f.value=?)')
                args.extend((kind, filters[kind]))
        if filters.get('q'):
            clauses.append('instr(c.search,?)>0')
            args.append(norm(filters['q']))
        if filters.get('min_height'):
            clauses.append('EXISTS (SELECT 1 FROM streams s WHERE s.channel=c.id AND s.height>=?)')
            args.append(int(filters['min_height']))
        mode = filters.get('mode')
        if mode == 'fav':
            clauses.append('EXISTS (SELECT 1 FROM favourites f WHERE f.channel=c.id)')
        elif mode == 'recent':
            clauses.append('EXISTS (SELECT 1 FROM history h WHERE h.channel=c.id)')
        elif mode == 'now':
            clauses.append(
                '(EXISTS (SELECT 1 FROM programmes p WHERE p.tvg=c.id AND p.start<=? AND p.stop>?) '
                'OR EXISTS (SELECT 1 FROM cz_programmes cp WHERE cp.tvg=c.id AND cp.start<=? AND cp.stop>?))'
            )
            args.extend((now, now, now, now))
        return ' AND '.join(clauses), args

    def list(self, filters=None, offset=0, limit=60, nsfw=False):
        filters = filters or {}
        now = int(time.time())
        where, args = self.where(filters, now)
        order = 'c.search,c.id'
        if filters.get('mode') == 'recent':
            order = '(SELECT played FROM history h WHERE h.channel=c.id) DESC,c.search,c.id'
        elif filters.get('mode') == 'now':
            order = (
                "EXISTS(SELECT 1 FROM favourites WHERE channel=c.id) DESC,"
                "CASE c.country WHEN 'CZ' THEN 0 WHEN 'SK' THEN 1 ELSE 2 END,c.search,c.id"
            )
        with self.connect() as db:
            return db.execute(
                'SELECT c.*,(SELECT MAX(height) FROM streams WHERE channel=c.id) AS height,'
                '(SELECT COUNT(*) FROM streams WHERE channel=c.id) AS variants,'
                'EXISTS(SELECT 1 FROM favourites WHERE channel=c.id) AS favourite '
                'FROM channels c WHERE ' + where + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?',
                args + [int(limit), int(offset)],
            ).fetchall()

    def list_enriched(self, filters=None, offset=0, limit=60, cache_ttl=120, prefer_epg=False, now=None):
        """Fast single-connection bulk query with RAM + SQLite TTL caching for AF3 widgets & menus."""
        filters = dict(filters or {})
        now_ts = int(time.time()) if now is None else int(now)
        minute_bucket = now_ts // 60
        cache_key = json.dumps(
            [sorted(filters.items()), int(offset), int(limit), bool(prefer_epg), minute_bucket],
            separators=(',', ':'),
        )

        if cache_ttl > 0:
            with _MEM_LOCK:
                hit = _MEM_CACHE.get(cache_key)
                if hit and hit[0] > now_ts:
                    _MEM_CACHE.move_to_end(cache_key)
                    return hit[1]

        with self.connect() as db:
            if cache_ttl > 0:
                row = db.execute(
                    'SELECT data FROM widget_cache WHERE key=? AND expires>?',
                    (cache_key, now_ts),
                ).fetchone()
                if row:
                    payload = json.loads(row['data'])
                    with _MEM_LOCK:
                        _MEM_CACHE[cache_key] = (now_ts + cache_ttl, payload)
                        _MEM_CACHE.move_to_end(cache_key)
                        while len(_MEM_CACHE) > _MEM_MAX:
                            _MEM_CACHE.popitem(last=False)
                    return payload

            where, args = self.where(filters, now_ts)
            epg_expr = (
                '(EXISTS (SELECT 1 FROM programmes p WHERE p.tvg=c.id AND p.start<=? AND p.stop>?) '
                'OR EXISTS (SELECT 1 FROM cz_programmes cp WHERE cp.tvg=c.id AND cp.start<=? AND cp.stop>?))'
            )
            order_args = []
            if filters.get('mode') == 'recent':
                order = '(SELECT played FROM history h WHERE h.channel=c.id) DESC,c.search,c.id'
            elif filters.get('mode') == 'now':
                order = (
                    'EXISTS(SELECT 1 FROM favourites WHERE channel=c.id) DESC,'
                    "CASE c.country WHEN 'CZ' THEN 0 WHEN 'SK' THEN 1 ELSE 2 END,c.search,c.id"
                )
            elif prefer_epg:
                order = epg_expr + ' DESC, EXISTS(SELECT 1 FROM favourites WHERE channel=c.id) DESC, c.search, c.id'
                order_args = [now_ts, now_ts, now_ts, now_ts]
            else:
                order = 'c.search,c.id'

            raw_rows = db.execute(
                'SELECT c.*,(SELECT MAX(height) FROM streams WHERE channel=c.id) AS height,'
                '(SELECT COUNT(*) FROM streams WHERE channel=c.id) AS variants,'
                'EXISTS(SELECT 1 FROM favourites WHERE channel=c.id) AS favourite '
                'FROM channels c WHERE ' + where + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?',
                args + order_args + [int(limit) + 1, int(offset)],
            ).fetchall()

            has_more = len(raw_rows) > int(limit)
            rows = [dict(r) for r in raw_rows[:int(limit)]]
            if not rows:
                return {'items': [], 'has_more': False}

            cids = [r['id'] for r in rows]
            placeholders = ','.join('?' * len(cids))

            facets_map = defaultdict(lambda: {'category': [], 'category_ids': [], 'language': [], 'country': []})
            for fr in db.execute(
                f'SELECT f.channel,f.kind,f.value,COALESCE(l.name,f.value) AS name '
                f'FROM facets f LEFT JOIN labels l ON l.kind=f.kind AND l.value=f.value '
                f'WHERE f.channel IN ({placeholders})',
                cids,
            ):
                if fr['kind'] == 'category' and fr['value'] == 'xxx':
                    continue
                facets_map[fr['channel']][fr['kind']].append(fr['name'])
                if fr['kind'] == 'category':
                    facets_map[fr['channel']]['category_ids'].append(fr['value'])

            cz_logos = {
                lr['channel']: lr['url']
                for lr in db.execute(f'SELECT channel,url FROM cz_logos WHERE channel IN ({placeholders})', cids)
            }

            ext_progs = defaultdict(list)
            for pr in db.execute(
                f'SELECT tvg,start,stop,title,description,icon FROM programmes '
                f'WHERE tvg IN ({placeholders}) AND stop>? ORDER BY tvg,start',
                cids + [now_ts],
            ):
                if len(ext_progs[pr['tvg']]) < 2:
                    ext_progs[pr['tvg']].append({
                        'start': pr['start'],
                        'stop': pr['stop'],
                        'title': pr['title'] or '',
                        'description': pr['description'] or '',
                        'icon': pr['icon'] or '',
                    })

            cz_progs = defaultdict(list)
            missing_cids = [cid for cid in cids if not ext_progs.get(cid)]
            if missing_cids:
                m_ph = ','.join('?' * len(missing_cids))
                for pr in db.execute(
                    f'SELECT tvg,start,stop,title,description,icon FROM cz_programmes '
                    f'WHERE tvg IN ({m_ph}) AND stop>? ORDER BY tvg,start',
                    missing_cids + [now_ts],
                ):
                    if len(cz_progs[pr['tvg']]) < 2:
                        cz_progs[pr['tvg']].append({
                            'start': pr['start'],
                            'stop': pr['stop'],
                            'title': pr['title'] or '',
                            'description': pr['description'] or '',
                            'icon': pr['icon'] or '',
                        })

            items = []
            for r in rows:
                cid = r['id']
                progs = ext_progs.get(cid) or cz_progs.get(cid) or []
                current = progs[0] if progs and progs[0]['start'] <= now_ts else None
                next_prog = progs[1] if current and len(progs) > 1 else (progs[0] if not current and progs else None)
                f = facets_map[cid]
                r['cz_logo'] = cz_logos.get(cid, '')
                r['categories'] = f['category']
                r['category_ids'] = f['category_ids']
                r['languages'] = f['language']
                r['current'] = current
                r['next_prog'] = next_prog
                items.append(r)

            payload = {'items': items, 'has_more': has_more}
            if cache_ttl > 0:
                serialized = json.dumps(payload, separators=(',', ':'))
                db.execute('DELETE FROM widget_cache WHERE expires<=?', (now_ts,))
                db.execute(
                    'INSERT OR REPLACE INTO widget_cache VALUES (?,?,?)',
                    (cache_key, now_ts + int(cache_ttl), serialized),
                )
                with _MEM_LOCK:
                    _MEM_CACHE[cache_key] = (now_ts + int(cache_ttl), payload)
                    _MEM_CACHE.move_to_end(cache_key)
                    while len(_MEM_CACHE) > _MEM_MAX:
                        _MEM_CACHE.popitem(last=False)
            return payload

    def groups(self, kind, filters=None, nsfw=False):
        where, args = self.where(filters or {})
        extra = " AND f.value<>'xxx'" if kind == 'category' else ''
        with self.connect() as db:
            return db.execute(
                'SELECT f.value,COALESCE(l.name,f.value) name,COUNT(*) n '
                'FROM facets f JOIN channels c ON c.id=f.channel '
                'LEFT JOIN labels l ON l.kind=f.kind AND l.value=f.value '
                'WHERE f.kind=? AND ' + where + extra + ' GROUP BY f.value ORDER BY name COLLATE NOCASE',
                [kind] + args,
            ).fetchall()

    def channel(self, cid, nsfw=False):
        with self.connect() as db:
            return db.execute('SELECT * FROM channels WHERE id=? AND nsfw=0', (cid,)).fetchone()

    def channel_facets(self, cid):
        with self.connect() as db:
            rows = db.execute(
                'SELECT f.kind,f.value,COALESCE(l.name,f.value) name '
                'FROM facets f LEFT JOIN labels l ON l.kind=f.kind AND l.value=f.value WHERE channel=?',
                (cid,),
            ).fetchall()
        result = defaultdict(list)
        for r in rows:
            if r['kind'] == 'category' and r['value'] == 'xxx':
                continue
            result[r['kind']].append(r['name'])
            if r['kind'] == 'category':
                result['category_ids'].append(r['value'])
        return result

    def streams(self, cid):
        with self.connect() as db:
            return db.execute(
                """SELECT s.*, h.ok, h.checked FROM streams s
                   LEFT JOIN health h ON h.url=s.url AND h.headers=s.headers AND h.checked>?
                   WHERE channel=? ORDER BY CASE h.ok WHEN 1 THEN 0 WHEN 0 THEN 2 ELSE 1 END,height DESC,feed,url""",
                (int(time.time()) - 86400, cid),
            ).fetchall()

    def mark_health(self, row, ok):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO health VALUES (?,?,?,?)', (row['url'], row['headers'], int(time.time()), int(ok)))

    def mark_health_batch(self, results):
        if not results:
            return
        now_ts = int(time.time())
        with self.connect() as db:
            db.executemany(
                'INSERT OR REPLACE INTO health VALUES (?,?,?,?)',
                [(row['url'], row['headers'], now_ts, int(ok)) for row, ok in results],
            )

    def toggle(self, cid):
        with self.connect() as db:
            if db.execute('DELETE FROM favourites WHERE channel=?', (cid,)).rowcount:
                res = False
            else:
                db.execute('INSERT INTO favourites VALUES (?,?)', (cid, int(time.time())))
                res = True
        self.clear_widget_cache()
        return res

    def record(self, cid):
        with self.connect() as db:
            db.execute(
                'INSERT INTO history VALUES (?,?,1) ON CONFLICT(channel) DO UPDATE SET played=excluded.played,count=count+1',
                (cid, int(time.time())),
            )
        self.clear_widget_cache()

    def clear_history(self):
        with self.connect() as db:
            db.execute('DELETE FROM history')
        self.clear_widget_cache()

    def check_batch(self, limit=10, nsfw=False):
        with self.connect() as db:
            rows = db.execute(
                """SELECT s.* FROM streams s JOIN channels c ON c.id=s.channel
                   LEFT JOIN health h ON h.url=s.url AND h.headers=s.headers
                   WHERE (h.checked IS NULL OR h.checked<?) AND c.nsfw=0
                   ORDER BY COALESCE(h.checked,0) LIMIT ?""",
                (int(time.time()) - 86400, limit),
            ).fetchall()
        for row in rows:
            self.mark_health(row, probe(row))
        return len(rows)

    def stats(self):
        with self.connect() as db:
            return {
                t: db.execute('SELECT COUNT(*) FROM ' + t).fetchone()[0]
                for t in ('channels', 'streams', 'favourites', 'history', 'programmes', 'cz_programmes', 'health')
            }

    def import_epg(self, raw):
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('DTD not supported')
        root = ET.fromstring(raw)
        if root.tag != 'tv':
            raise ValueError('Expected XMLTV')
        names = []
        progs = []
        for ch in root.findall('channel'):
            if ch.get('id'):
                names.append((ch.get('id'), ch.findtext('display-name') or ''))
        now = int(time.time())
        for p in root.findall('programme'):
            try:
                start = xmltime(p.attrib['start'])
                stop = xmltime(p.attrib['stop'])
            except (KeyError, ValueError):
                continue
            if p.get('channel') and stop > now - 86400 and start < now + 8 * 86400 and stop > start:
                p_icon = next((x.get('src') for x in p.findall('icon') if web_url(x.get('src'))), '')
                progs.append((p.get('channel'), start, stop, p.findtext('title') or '', p.findtext('desc') or '', p_icon))
        if not progs:
            raise ValueError('No current/future programmes in XMLTV')
        with self.connect() as db:
            db.execute('DELETE FROM programmes')
            db.execute('DELETE FROM epg_names')
            db.executemany('INSERT OR IGNORE INTO programmes(tvg,start,stop,title,description,icon) VALUES (?,?,?,?,?,?)', progs)
            db.executemany('INSERT OR IGNORE INTO epg_names VALUES (?,?)', names)
            db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('epg_updated', str(now)))
        self.clear_widget_cache()
        return len(progs)

    def programmes(self, cid, limit=12, now=None):
        now = int(time.time()) if now is None else now
        with self.connect() as db:
            ids = [cid] + [cid + '@' + r[0] for r in db.execute('SELECT DISTINCT feed FROM streams WHERE channel=? AND feed<>?', (cid, ''))]
            for tvg in ids:
                rows = db.execute('SELECT * FROM programmes WHERE tvg=? AND stop>? ORDER BY start LIMIT ?', (tvg, now, limit)).fetchall()
                if rows:
                    return rows
            return db.execute('SELECT * FROM cz_programmes WHERE tvg=? AND stop>? ORDER BY start LIMIT ?', (cid, now, limit)).fetchall()


def xmltime(value):
    value = value.strip()
    if len(value) == 14:
        return int(datetime.strptime(value, '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc).timestamp())
    return int(datetime.strptime(value, '%Y%m%d%H%M%S %z').timestamp())


def export_m3u(cat, path, filters, nsfw=False, epg_url=''):
    def attr(s):
        return str(s or '').replace('"', "'").replace('\n', ' ').replace('\r', ' ')

    header = '#EXTM3U' + (' x-tvg-url="' + attr(epg_url) + '"' if web_url(epg_url) else '')
    lines = [header]
    offset = 0
    while True:
        rows = cat.list(filters, offset, 200)
        if not rows:
            break
        for r in rows:
            streams = cat.streams(r['id'])
            if not streams:
                continue
            s = streams[0]
            facets = cat.channel_facets(r['id'])
            tvg = r['id'] + ('@' + s['feed'] if s['feed'] else '')
            if r['country'] == 'CZ':
                with cat.connect() as db:
                    if db.execute('SELECT 1 FROM cz_programmes WHERE tvg=? LIMIT 1', (r['id'],)).fetchone():
                        tvg = r['id']
            lines += [
                '#EXTINF:-1 tvg-id="' + attr(tvg) + '" tvg-logo="' + attr(r['logo']) + '" group-title="' + attr(', '.join(facets['category'])) + '",' + attr(r['name']),
                playback_url(s),
            ]
        offset += len(rows)
    target = Path(path)
    tmp = target.with_suffix('.tmp')
    tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    tmp.replace(target)
    return len(lines) // 2
