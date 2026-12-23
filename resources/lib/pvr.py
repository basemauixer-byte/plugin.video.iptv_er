"""Kodi PVR (pvr.iptvsimple) playlist, EPG, loopback artwork URLs & instance setup."""
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import xbmc
import xbmcvfs

from .catalog import playback_url, web_url

PVR_ADDON_ID = 'pvr.iptvsimple'
PVR_M3U_VFS = 'special://userdata/DATA--IPTV/pvr.m3u8'
PVR_EPG_VFS = 'special://userdata/DATA--IPTV/pvr-epg.xml'

_EXPORT_LOCK = threading.Lock()
_XML_CTRL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')

CATEGORY_CS = {
    'animation': 'Animované',
    'auto': 'Auto-Moto',
    'business': 'Ekonomika',
    'classic': 'Klasika',
    'comedy': 'Komedie',
    'cooking': 'Vaření',
    'culture': 'Kultura',
    'documentary': 'Dokumenty',
    'education': 'Vzdělávání',
    'entertainment': 'Zábava',
    'family': 'Rodina',
    'general': 'Všeobecné',
    'kids': 'Děti',
    'legislative': 'Politika',
    'lifestyle': 'Životní styl',
    'movies': 'Filmy',
    'music': 'Hudba',
    'news': 'Zpravodajství',
    'outdoor': 'Outdoor',
    'public': 'Veřejnoprávní',
    'religious': 'Náboženství',
    'science': 'Věda',
    'series': 'Seriály',
    'shop': 'Nakupování',
    'sports': 'Sport',
    'travel': 'Cestování',
    'weather': 'Počasí',
    'undefined': 'Ostatní',
    'relax': 'Relax',
}

COUNTRY_CS = {
    'CZ': 'Česko',
    'SK': 'Slovensko',
    'GB': 'Velká Británie',
    'US': 'USA',
    'DE': 'Německo',
    'PL': 'Polsko',
    'AT': 'Rakousko',
}


def _xml(s):
    return escape(_XML_CTRL_RE.sub('', str(s or '')))


def _attr(s):
    return _XML_CTRL_RE.sub('', str(s or '')).replace('"', "'").replace('\n', ' ').replace('\r', ' ')


def _safe_prog_icon(url, fallback_url):
    if web_url(url) and 'sms.cz/' not in url.lower():
        return url
    return fallback_url


def _scope_where(scope):
    if scope == 1:
        return "c.nsfw=0 AND (c.country='CZ' OR EXISTS(SELECT 1 FROM favourites f WHERE f.channel=c.id))"
    if scope == 2:
        return 'c.nsfw=0 AND EXISTS(SELECT 1 FROM favourites f WHERE f.channel=c.id)'
    if scope == 3:
        return "c.nsfw=0 AND (c.country IN ('CZ','SK','GB','US') OR EXISTS(SELECT 1 FROM favourites f WHERE f.channel=c.id))"
    if scope == 4:
        return 'c.nsfw=0'
    return "c.nsfw=0 AND (c.country IN ('CZ','SK') OR EXISTS(SELECT 1 FROM favourites f WHERE f.channel=c.id))"


def _group_label(country, cat_ids, fav):
    parts = []
    if fav:
        parts.append('Oblíbené')
    parts.append(COUNTRY_CS.get(country, country or 'Ostatní'))
    for cid in cat_ids[:1]:
        if cid in CATEGORY_CS:
            parts.append(CATEGORY_CS[cid])
    return ';'.join(dict.fromkeys(parts))


def export_pvr(cat, art_mgr, m3u_path, epg_path, scope=0, use_resolver=True, start_num=1, adaptive=False, art_port=48123):
    """Export pvr.m3u8 & pvr-epg.xml using http://127.0.0.1:<port>/art/<file> so Chorus2, Yatse & AF3 always show PVR logos."""
    with _EXPORT_LOCK:
        where = _scope_where(int(scope))
        with cat.connect() as db:
            channels = db.execute(
                f"""SELECT c.*,
                    EXISTS(SELECT 1 FROM favourites f WHERE f.channel=c.id) AS favourite
                    FROM channels c WHERE {where}
                    ORDER BY favourite DESC,
                    CASE c.country WHEN 'CZ' THEN 0 WHEN 'SK' THEN 1 ELSE 2 END,
                    c.search, c.id"""
            ).fetchall()

            cz_logos = {r['channel']: r['url'] for r in db.execute('SELECT channel,url FROM cz_logos')}
            cat_map = {}
            for r in db.execute("SELECT channel,value FROM facets WHERE kind='category'"):
                if r['value'] != 'xxx':
                    cat_map.setdefault(r['channel'], []).append(r['value'])

            best_streams = {}
            for sr in db.execute(
                """SELECT s.*, h.ok FROM streams s
                   LEFT JOIN health h ON h.url=s.url AND h.headers=s.headers AND h.checked>?
                   ORDER BY CASE h.ok WHEN 1 THEN 0 WHEN 0 THEN 2 ELSE 1 END, s.height DESC, s.feed, s.url""",
                (int(time.time()) - 86400,),
            ):
                best_streams.setdefault(sr['channel'], sr)

        active_channels = [ch for ch in channels if ch['id'] in best_streams]
        logo_entries = [(ch['id'], ch['name'], ch['logo'], cz_logos.get(ch['id'], '')) for ch in active_channels]
        local_logos = art_mgr.ensure_pvr_logos(logo_entries)
        base_art_url = f'http://127.0.0.1:{int(art_port)}/art/'

        m3u_lines = ['#EXTM3U']
        exported_channels = []
        chno = max(1, int(start_num))

        for ch in active_channels:
            cid = ch['id']
            s = best_streams[cid]
            logo_file = local_logos.get(cid, '')
            logo_url = (base_art_url + logo_file) if logo_file else ''
            cats = cat_map.get(cid, [])
            group = _group_label(ch['country'], cats, bool(ch['favourite']))

            m3u_lines.append(
                f'#EXTINF:-1 tvg-id="{_attr(cid)}" tvg-name="{_attr(ch["name"])}" '
                f'tvg-chno="{chno}" tvg-logo="{_attr(logo_url)}" group-title="{_attr(group)}",{_attr(ch["name"])}'
            )
            if use_resolver:
                m3u_lines.append(f'plugin://plugin.video.iptv_er/?action=play&id={cid}&pvr=1')
            else:
                clean = s['url'].split('?', 1)[0].lower()
                if adaptive and clean.endswith(('.m3u8', '.mpd')):
                    m3u_lines.append('#KODIPROP:inputstream=inputstream.adaptive')
                    mime = 'application/dash+xml' if clean.endswith('.mpd') else 'application/vnd.apple.mpegurl'
                    m3u_lines.append(f'#KODIPROP:inputstream.adaptive.manifest_type={"mpd" if clean.endswith(".mpd") else "hls"}')
                    m3u_lines.append(f'#KODIPROP:mimetype={mime}')
                headers = json.loads(s['headers'])
                if headers.get('User-Agent'):
                    m3u_lines.append('#EXTVLCOPT:http-user-agent=' + headers['User-Agent'])
                if headers.get('Referer'):
                    m3u_lines.append('#EXTVLCOPT:http-referrer=' + headers['Referer'])
                m3u_lines.append(playback_url(s))

            exported_channels.append((
                cid,
                ch['name'],
                ch['country'] or '',
                logo_url,
                [CATEGORY_CS[x] for x in cats if x in CATEGORY_CS],
            ))
            chno += 1

        suffix = f'.{os.getpid()}.{threading.get_ident()}.tmp'
        m3u_target = Path(m3u_path)
        m3u_tmp = m3u_target.with_name(m3u_target.name + suffix)
        m3u_tmp.write_text('\n'.join(m3u_lines) + '\n', encoding='utf-8')
        os.replace(m3u_tmp, m3u_target)

        epg_target = Path(epg_path)
        epg_tmp = epg_target.with_name(epg_target.name + suffix)
        now = int(time.time())
        min_stop = now - 6 * 3600
        exported_ids = {c[0] for c in exported_channels}
        logo_by_cid = {c[0]: c[3] for c in exported_channels}
        genres_by_cid = {c[0]: c[4] for c in exported_channels}

        def fmt(ts):
            return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y%m%d%H%M%S +0000')

        prog_count = 0
        has_live_epg = set()

        with cat.connect() as db:
            with open(epg_tmp, 'w', encoding='utf-8') as fh:
                fh.write('<?xml version="1.0" encoding="UTF-8"?>\n')
                fh.write('<tv generator-info-name="IPTV.ER">\n')
                for cid, cname, _, logo_url, _ in exported_channels:
                    fh.write(f'  <channel id="{_xml(cid)}">\n')
                    fh.write(f'    <display-name>{_xml(cname)}</display-name>\n')
                    if logo_url:
                        fh.write(f'    <icon src="{_xml(logo_url)}"/>\n')
                    fh.write('  </channel>\n')

                covered_ext = set()
                for r in db.execute(
                    'SELECT tvg,start,stop,title,description,icon FROM programmes WHERE stop>? ORDER BY tvg,start',
                    (min_stop,),
                ):
                    tvg = r['tvg'].split('@', 1)[0]
                    if tvg not in exported_ids:
                        continue
                    covered_ext.add(tvg)
                    if r['start'] <= now < r['stop']:
                        has_live_epg.add(tvg)
                    icon_src = _safe_prog_icon(r['icon'], logo_by_cid.get(tvg, ''))
                    fh.write(f'  <programme start="{fmt(r["start"])}" stop="{fmt(r["stop"])}" channel="{_xml(tvg)}">\n')
                    fh.write(f'    <title>{_xml(r["title"])}</title>\n')
                    if r['description']:
                        fh.write(f'    <desc>{_xml(r["description"])}</desc>\n')
                    if icon_src:
                        fh.write(f'    <icon src="{_xml(icon_src)}"/>\n')
                    for g in genres_by_cid.get(tvg, [])[:2]:
                        fh.write(f'    <category>{_xml(g)}</category>\n')
                    fh.write('  </programme>\n')
                    prog_count += 1

                for r in db.execute(
                    'SELECT tvg,start,stop,title,description,icon FROM cz_programmes WHERE stop>? ORDER BY tvg,start',
                    (min_stop,),
                ):
                    tvg = r['tvg']
                    if tvg not in exported_ids or tvg in covered_ext:
                        continue
                    if r['start'] <= now < r['stop']:
                        has_live_epg.add(tvg)
                    icon_src = _safe_prog_icon(r['icon'], logo_by_cid.get(tvg, ''))
                    fh.write(f'  <programme start="{fmt(r["start"])}" stop="{fmt(r["stop"])}" channel="{_xml(tvg)}">\n')
                    fh.write(f'    <title lang="cs">{_xml(r["title"])}</title>\n')
                    if r['description']:
                        fh.write(f'    <desc lang="cs">{_xml(r["description"])}</desc>\n')
                    if icon_src:
                        fh.write(f'    <icon src="{_xml(icon_src)}"/>\n')
                    for g in genres_by_cid.get(tvg, [])[:2]:
                        fh.write(f'    <category lang="cs">{_xml(g)}</category>\n')
                    fh.write('  </programme>\n')
                    prog_count += 1

                slot_base = (now // 3600) * 3600 - 3600
                for cid, cname, country_code, logo_url, genres in exported_channels:
                    if cid in has_live_epg:
                        continue
                    c_label = COUNTRY_CS.get(country_code, country_code)
                    desc = f'Živé televizní vysílání stanice {cname} ({c_label}).'
                    for idx in range(4):
                        s_ts = slot_base + idx * 6 * 3600
                        e_ts = s_ts + 6 * 3600
                        fh.write(f'  <programme start="{fmt(s_ts)}" stop="{fmt(e_ts)}" channel="{_xml(cid)}">\n')
                        fh.write(f'    <title lang="cs">{_xml(cname)} · Živé vysílání</title>\n')
                        fh.write(f'    <desc lang="cs">{_xml(desc)}</desc>\n')
                        if logo_url:
                            fh.write(f'    <icon src="{_xml(logo_url)}"/>\n')
                        for g in genres[:2]:
                            fh.write(f'    <category lang="cs">{_xml(g)}</category>\n')
                        fh.write('  </programme>\n')
                        prog_count += 1

                fh.write('</tv>\n')
            os.replace(epg_tmp, epg_target)
            db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('pvr_updated', str(now)))

        return len(exported_channels), prog_count


def _jsonrpc(method, params):
    payload = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})
    try:
        return json.loads(xbmc.executeJSONRPC(payload))
    except Exception:
        return {}


def pvr_diag():
    res = _jsonrpc(
        'PVR.GetChannels',
        {'channelgroupid': 'alltv', 'properties': ['channel', 'thumbnail'], 'limits': {'start': 0, 'end': 3}},
    )
    channels = res.get('result', {}).get('channels') or []
    return [(c.get('channel', ''), c.get('thumbnail', '')) for c in channels]


def _has_pvr_addon():
    res = _jsonrpc('Addons.GetAddonDetails', {'addonid': PVR_ADDON_ID, 'properties': ['enabled']})
    return 'addon' in res.get('result', {})


def _set_pvr_enabled(enabled):
    _jsonrpc('Addons.SetAddonEnabled', {'addonid': PVR_ADDON_ID, 'enabled': bool(enabled)})


def _pvr_profile_dir():
    return Path(xbmcvfs.translatePath(f'special://userdata/addon_data/{PVR_ADDON_ID}/'))


def _purge_pvr_cache(profile_dir):
    for f in profile_dir.glob('*.cache*'):
        try:
            f.unlink()
        except OSError:
            pass
    sub_dir = profile_dir / 'cache'
    if sub_dir.is_dir():
        for f in sub_dir.glob('*'):
            if f.is_file():
                try:
                    f.unlink()
                except OSError:
                    pass


def _find_target_instance(profile_dir):
    legacy91 = profile_dir / 'instance-settings-91.xml'
    if legacy91.is_file():
        try:
            if 'DATA--IPTV' in legacy91.read_text(encoding='utf-8', errors='ignore'):
                legacy91.unlink()
        except OSError:
            pass

    existing = {}
    for f in profile_dir.glob('instance-settings-*.xml'):
        m = re.match(r'^instance-settings-(\d+)\.xml$', f.name)
        if not m:
            continue
        idx = int(m.group(1))
        existing[idx] = f
        try:
            txt = f.read_text(encoding='utf-8', errors='ignore')
            if 'DATA--IPTV' in txt or '>IPTV.ER<' in txt:
                return f
        except OSError:
            pass

    inst1 = existing.get(1)
    if inst1 is None:
        return profile_dir / 'instance-settings-1.xml'
    try:
        txt1 = inst1.read_text(encoding='utf-8', errors='ignore')
        m3u_match = re.search(r'<setting id="m3uPath"[^>]*>([^<]*)</setting>', txt1)
        url_match = re.search(r'<setting id="m3uUrl"[^>]*>([^<]*)</setting>', txt1)
        if not (m3u_match and m3u_match.group(1).strip()) and not (url_match and url_match.group(1).strip()):
            return inst1
    except OSError:
        pass

    n = 1
    while n in existing:
        n += 1
    return profile_dir / f'instance-settings-{n}.xml'


def is_pvr_configured():
    profile_dir = _pvr_profile_dir()
    if not profile_dir.is_dir():
        return False
    for f in profile_dir.glob('instance-settings-*.xml'):
        try:
            if 'DATA--IPTV' in f.read_text(encoding='utf-8', errors='ignore'):
                return True
        except OSError:
            pass
    return False


def reload_pvr(log=lambda msg: None):
    if not _has_pvr_addon():
        return False
    if xbmc.Player().isPlaying():
        log('PVR reload deferred while playback is active')
        return False
    _set_pvr_enabled(False)
    xbmc.sleep(900)
    _set_pvr_enabled(True)
    log('PVR IPTV Simple Client reloaded')
    return True


def configure_iptv_simple(pre_export_fn=None, log=lambda msg: None):
    """Install/disable pvr.iptvsimple, export M3U/EPG with http://127.0.0.1 logo URLs, write instance config, enable."""
    if not _has_pvr_addon():
        xbmc.executebuiltin(f'InstallAddon({PVR_ADDON_ID})')
        deadline = time.time() + 15
        while time.time() < deadline:
            if _has_pvr_addon():
                break
            xbmc.sleep(500)
    if not _has_pvr_addon():
        return False, 'Doplněk PVR IPTV Simple Client není nainstalován. Potvrď instalaci v Kodi a akci opakuj.'

    _set_pvr_enabled(False)
    xbmc.sleep(500)

    extra_msg = ''
    if pre_export_fn is not None:
        ch_count, prog_count = pre_export_fn()
        if ch_count:
            extra_msg = f'\nExportováno {ch_count} stanic a {prog_count} pořadů do DATA--IPTV.'

    profile_dir = _pvr_profile_dir()
    profile_dir.mkdir(parents=True, exist_ok=True)
    _purge_pvr_cache(profile_dir)
    target = _find_target_instance(profile_dir)

    xml_content = f"""<settings version="2">
    <setting id="kodi_addon_instance_name">IPTV.ER</setting>
    <setting id="kodi_addon_instance_enabled">true</setting>
    <setting id="m3uPathType">0</setting>
    <setting id="m3uPath">{PVR_M3U_VFS}</setting>
    <setting id="m3uCache">false</setting>
    <setting id="m3uRefreshMode">1</setting>
    <setting id="m3uRefreshIntervalMins">60</setting>
    <setting id="epgPathType">0</setting>
    <setting id="epgPath">{PVR_EPG_VFS}</setting>
    <setting id="epgCache">false</setting>
    <setting id="logoPathType">1</setting>
    <setting id="logoPath" />
    <setting id="logoBaseUrl" />
    <setting id="useLogosLocalPathOnly">false</setting>
    <setting id="logoFromEpg">1</setting>
    <setting id="useEpgGenreText">true</setting>
</settings>
"""
    tmp = target.with_name(f'{target.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(xml_content, encoding='utf-8')
    os.replace(tmp, target)

    main_settings = profile_dir / 'settings.xml'
    if not main_settings.is_file():
        main_settings.write_text('<settings version="2"/>\n', encoding='utf-8')

    _set_pvr_enabled(True)
    log(f'Configured {PVR_ADDON_ID} at {target.name}')
    return True, f'PVR IPTV Simple Client nastaven ({target.name}).{extra_msg}'
