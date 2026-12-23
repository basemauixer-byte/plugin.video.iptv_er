"""Automatic Czech XMLTV mapping, independent from optional external guide."""
from collections import defaultdict
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import html
import os
import re
import time
import xml.etree.ElementTree as ET
from .catalog import download, norm, web_url, xmltime

SOURCES = (
    'https://epgshare01.online/epgshare01/epg_ripper_CZ1.xml.gz',
    'https://free-epg.de/api/epg/cz.xml.gz',
)
# Explicit verified naming variants, no fuzzy matching across channels/regions.
ALIASES = {
    'CTDecko.cz': ('ČT :D', 'ČT Déčko'),
    'BarrandovKrimi.cz': ('Barrandov Krimi',),
    'History.cz': ('History Channel', 'The History Channel'),
    'InvestigationDiscovery.cz': ('ID', 'Investigation Discovery'),
    'KinoBarrandov.cz': ('Barrandov Kino',),
    'NationalGeographic.cz': ('National Geographic HD', 'National Geographic'),
    'MinimaxCEE.cz': ('Minimax',),
    'PolarTV.cz': ('Polar',),
    'PrimaSportCzechia.cz': ('Prima Sport',),
    'RetroMusicTV.cz': ('Retro Music', 'Retro Music TV'),
    'SlagerMuzika.cz': ('Šlágr Muzika',),
    'SlagerOriginal.cz': ('Šlágr Originál',),
    'TelevizeSeznam.cz': ('Seznam.cz TV', 'Seznam TV'),
    'TVBarrandov.cz': ('Barrandov', 'TV Barrandov'),
    'TVNoe.cz': ('Noe', 'TV Noe'),
    'TVNoePlus.cz': ('Noe+', 'TV Noe+'),
    'TVPaprika.cz': ('Paprika', 'TV Paprika'),
}


def key(value):
    value = html.unescape(str(value or '')).strip()
    value = re.sub(r'^CZ\s*-\s*', '', value, flags=re.I)
    value = re.sub(r'\.cz$', '', value, flags=re.I)
    return ''.join(c for c in norm(value) if c.isalnum() or c == '+')


def parse_czech(raw, channels, now=None, logos=None):
    """Match exact normalized IDs/names and keep only programmes for catalogued CZ channels."""
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('DTD not supported')
    now = int(time.time()) if now is None else now
    ids = defaultdict(set)
    names = defaultdict(set)
    channel_lookup = {}
    for c in channels:
        cid = c['id']
        ids[key(cid)].add(cid)
        for n in [c['name']] + list(ALIASES.get(cid, ())) + list(c.get('aliases', [])):
            names[key(n)].add(cid)
        channel_lookup[cid] = c

    guide = {}
    icons = {}
    programs = defaultdict(list)
    wanted = set()
    root = None
    for event, e in ET.iterparse(BytesIO(raw), events=('start', 'end')):
        if root is None:
            root = e
            if root.tag != 'tv':
                raise ValueError('Expected XMLTV')
        if event != 'end':
            continue
        if e.tag == 'channel':
            tvg = e.get('id')
            guide[tvg] = [x.text or '' for x in e.findall('display-name')]
            icons[tvg] = next((x.get('src') for x in e.findall('icon') if web_url(x.get('src'))), '')
            if ids.get(key(tvg)) or any(names.get(key(v)) for v in [tvg] + guide[tvg]):
                wanted.add(tvg)
            root.clear()
        elif e.tag == 'programme':
            tvg = e.get('channel')
            if tvg in wanted:
                try:
                    start = xmltime(e.attrib['start'])
                    stop = xmltime(e.attrib['stop'])
                except (KeyError, ValueError):
                    root.clear()
                    continue
                if stop > now - 86400 and start < now + 8 * 86400 and stop > start:
                    p_icon = next((x.get('src') for x in e.findall('icon') if web_url(x.get('src'))), '')
                    programs[tvg].append((start, stop, e.findtext('title') or '', e.findtext('desc') or '', p_icon))
            root.clear()

    candidates = defaultdict(list)
    for tvg, display in guide.items():
        if not programs[tvg]:
            continue
        k = key(tvg)
        exact = ids[k]
        if len(exact) == 1:
            candidates[next(iter(exact))].append((3, tvg))
            continue
        explicit = {cid for cid, variants in ALIASES.items() if cid in channel_lookup and k in {key(v) for v in variants}}
        if len(explicit) == 1:
            candidates[next(iter(explicit))].append((2, tvg))
            continue
        matched = set().union(*(names[key(v)] for v in [tvg] + display))
        if len(matched) == 1:
            candidates[next(iter(matched))].append((1, tvg))

    result = {}
    for cid, opts in candidates.items():
        opts.sort(key=lambda t: (t[0], t[1].casefold() == cid.casefold()), reverse=True)
        priority, tvg = opts[0]
        if len(opts) > 1 and opts[1][0] == priority and tvg.casefold() != cid.casefold():
            continue
        result[cid] = [(cid, *p) for p in programs[tvg]]
        if logos is not None and icons.get(tvg):
            logos[cid] = icons[tvg]
    return result


def catalogue_channels(cat):
    with cat.connect() as db:
        aliases = defaultdict(list)
        for r in db.execute('SELECT * FROM channel_aliases'):
            aliases[r['channel']].append(r['name'])
        return [dict(r, aliases=aliases[r['id']]) for r in db.execute("SELECT id,name FROM channels WHERE country='CZ' AND nsfw=0")]


def save_czech(cat, merged, logos=None):
    rows = [row for values in merged.values() for row in values]
    if not rows:
        raise ValueError('No matching Czech EPG programmes')
    with cat.connect() as db:
        db.execute('DELETE FROM cz_programmes WHERE stop<?', (int(time.time()) - 86400,))
        db.executemany('DELETE FROM cz_programmes WHERE tvg=?', [(cid,) for cid in merged])
        db.executemany('INSERT OR IGNORE INTO cz_programmes(tvg,start,stop,title,description,icon) VALUES (?,?,?,?,?,?)', rows)
        db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('cz_epg_updated', str(int(time.time()))))
        if logos:
            db.executemany('INSERT OR REPLACE INTO cz_logos VALUES (?,?)', list(logos.items()))
    return len(merged), len(rows)


def refresh_czech(cat, log=lambda msg: None):
    channels = catalogue_channels(cat)
    if not channels:
        raise ValueError('No CZ channels in catalogue')
    merged = {}
    logos = {}
    for source in SOURCES:
        try:
            raw = download(source, limit=128 * 1024 * 1024, timeout=40)
            source_logos = {}
            schedule = parse_czech(raw, channels, logos=source_logos)
            for cid, icon in source_logos.items():
                logos.setdefault(cid, icon)
            for cid, rows in schedule.items():
                merged.setdefault(cid, rows)
            log('CZ EPG: ' + str(len(schedule)) + ' stations from ' + source)
        except Exception as exc:
            log('CZ EPG source failed: ' + str(exc))
    return save_czech(cat, merged, logos)


def export_czech(cat, path):
    root = ET.Element('tv', {'generator-info-name': 'IPTV.ER'})
    with cat.connect() as db:
        for r in db.execute('SELECT DISTINCT c.id,c.name FROM channels c JOIN cz_programmes p ON p.tvg=c.id ORDER BY c.name'):
            ch = ET.SubElement(root, 'channel', id=r['id'])
            ET.SubElement(ch, 'display-name', lang='cs').text = r['name']
        for r in db.execute('SELECT * FROM cz_programmes ORDER BY tvg,start'):
            fmt = lambda v: datetime.fromtimestamp(v, timezone.utc).strftime('%Y%m%d%H%M%S +0000')
            p = ET.SubElement(root, 'programme', channel=r['tvg'], start=fmt(r['start']), stop=fmt(r['stop']))
            ET.SubElement(p, 'title').text = r['title']
            if r['description']:
                ET.SubElement(p, 'desc').text = r['description']
            if r['icon']:
                ET.SubElement(p, 'icon', src=r['icon'])
    tmp = Path(str(path) + '.' + str(os.getpid()) + '.tmp')
    ET.ElementTree(root).write(tmp, encoding='utf-8', xml_declaration=True)
    os.replace(tmp, path)
