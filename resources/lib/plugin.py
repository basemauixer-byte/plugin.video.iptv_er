import concurrent.futures
import json
import os
import sys
import time
from datetime import datetime
from urllib.parse import parse_qsl, urlencode

import xbmc
import xbmcgui
import xbmcplugin

from . import runtime as rt
from .catalog import export_m3u, playback_url, probe, probe_detail
from .pvr import pvr_diag

BASE = 'plugin://plugin.video.iptv_er/'
MEDIA = os.path.join(rt.ROOT, 'resources', 'media')
ICON = os.path.join(rt.ROOT, 'icon.png')
FANART = os.path.join(rt.ROOT, 'fanart.jpg')

CATEGORY = {
    'animation': 'ANIMOVANÉ',
    'auto': 'AUTO · MOTO',
    'business': 'EKONOMIKA',
    'classic': 'KLASIKA',
    'comedy': 'KOMEDIE',
    'cooking': 'VAŘENÍ',
    'culture': 'KULTURA',
    'documentary': 'DOKUMENTY',
    'education': 'VZDĚLÁVÁNÍ',
    'entertainment': 'ZÁBAVA',
    'family': 'RODINA',
    'general': 'VŠEOBECNÉ',
    'kids': 'DĚTI',
    'legislative': 'POLITIKA',
    'lifestyle': 'ŽIVOTNÍ STYL',
    'movies': 'FILMY',
    'music': 'HUDBA',
    'news': 'ZPRAVODAJSTVÍ',
    'outdoor': 'OUTDOOR',
    'public': 'VEŘEJNOPRÁVNÍ',
    'religious': 'NÁBOŽENSTVÍ',
    'science': 'VĚDA',
    'series': 'SERIÁLY',
    'shop': 'NAKUPOVÁNÍ',
    'sports': 'SPORT',
    'travel': 'CESTOVÁNÍ',
    'weather': 'POČASÍ',
    'undefined': 'OSTATNÍ',
    'relax': 'RELAX',
}

COUNTRY = {
    'CZ': 'ČESKÁ REPUBLIKA',
    'SK': 'SLOVENSKO',
    'GB': 'VELKÁ BRITÁNIE',
    'US': 'USA',
    'DE': 'NĚMECKO',
    'PL': 'POLSKO',
    'RU': 'RUSKO',
    'FR': 'FRANCIE',
    'UA': 'UKRAJINA',
    'AT': 'RAKOUSKO',
    'XX': 'NEZNÁMÁ ZEMĚ',
}

LANG = {
    'ces': 'ČEŠTINA',
    'slk': 'SLOVENŠTINA',
    'eng': 'ANGLIČTINA',
    'deu': 'NĚMČINA',
    'rus': 'RUŠTINA',
    'pol': 'POLŠTINA',
    'fra': 'FRANCOUZŠTINA',
    'und': 'NEZNÁMÝ JAZYK',
}

WIDGET_PRESETS = (
    ('PRÁVĚ V TV · EPG', 'epg', 'Živé stanice s aktuálně běžícím programem', {'mode': 'now'}),
    ('ČESKO · LIVE TV', 'cz', 'České televizní stanice', {'country': 'CZ'}),
    ('SLOVENSKO · LIVE TV', 'sk', 'Slovenské televizní stanice', {'country': 'SK'}),
    ('OBLÍBENÉ STANICE', 'fav', 'Vaše uložené stanice', {'mode': 'fav'}),
    ('NAPOSLEDY PŘEHRÁVANÉ', 'recent', 'Historie sledování', {'mode': 'recent'}),
    ('FULL HD & 4K STANICE', 'quality', 'Stanice v rozlišení 1080p a 4K', {'min_height': '1080'}),
    ('SPORT · LIVE TV', 'sports', 'Sportovní kanály', {'category': 'sports'}),
    ('FILMY · LIVE TV', 'movies', 'Filmové kanály', {'category': 'movies'}),
    ('ZPRAVODAJSTVÍ · LIVE TV', 'news', 'Zpravodajské kanály', {'category': 'news'}),
    ('HUDBA · LIVE TV', 'music', 'Hudební kanály', {'category': 'music'}),
    ('DĚTI · LIVE TV', 'kids', 'Dětské stanice', {'category': 'kids'}),
    ('DOKUMENTY · LIVE TV', 'documentary', 'Dokumentární kanály', {'category': 'documentary'}),
)


def url(action, **params):
    return BASE + '?' + urlencode({'action': action, **{k: v for k, v in params.items() if v not in ('', None)}})


def menu_art(key):
    path = os.path.join(MEDIA, key + '.png')
    return path if os.path.isfile(path) else ICON


def safe(text):
    return str(text or '').replace('[', '［').replace(']', '］')


def name(kind, value, fallback=''):
    return {'country': COUNTRY, 'language': LANG, 'category': CATEGORY}.get(kind, {}).get(value, fallback.upper() or value.upper())


def display_time(t):
    return datetime.fromtimestamp(t).strftime('%H:%M')


def _to_art_uri(local_path, http_base):
    if http_base and local_path and os.path.dirname(os.path.realpath(local_path)) == str(rt.ART.root):
        return http_base + os.path.basename(local_path)
    return local_path


def _apply_video_tag(
    item,
    title,
    plot='',
    tagline='',
    orig_title='',
    tvshow_title='',
    media_type='video',
    genres=None,
    studio='',
    country='',
    duration=0,
    height_px=0,
    use_fanart=True,
):
    tag = item.getVideoInfoTag()
    tag.setMediaType(str(media_type))
    tag.setTitle(str(title))
    if tvshow_title:
        tag.setTvShowTitle(str(tvshow_title))
    if orig_title:
        tag.setOriginalTitle(str(orig_title))
    if tagline:
        tag.setTagLine(str(tagline))
        tag.setPlotOutline(str(tagline))
    if plot:
        tag.setPlot(str(plot))
    if genres:
        tag.setGenres([str(g) for g in genres if g])
    if studio:
        tag.setStudios([str(studio)])
    if country:
        tag.setCountries([str(country)])
    if duration and int(duration) > 0:
        tag.setDuration(int(duration))
    if height_px and int(height_px) > 0:
        h = int(height_px)
        w = 3840 if h >= 2160 else (1920 if h >= 1080 else (1280 if h >= 720 else 720))
        aspect = 1.778 if h >= 720 else 1.333
        tag.addVideoStream(xbmc.VideoStreamDetail(int(w), int(h), float(aspect)))
    if use_fanart and rt.enabled('fanart', True) and os.path.isfile(FANART):
        if hasattr(tag, 'setAvailableFanart'):
            tag.setAvailableFanart([{'image': str(FANART)}])


def art(item, logo, thumb=None, fanart=True):
    logo_str = str(logo or ICON)
    thumb_str = str(thumb or logo_str)
    a = {
        'thumb': thumb_str,
        'icon': logo_str,
        'poster': thumb_str,
        'clearlogo': logo_str,
        'landscape': thumb_str,
    }
    if fanart and rt.enabled('fanart', True) and os.path.isfile(FANART):
        a['fanart'] = str(FANART)
    item.setArt(a)


def folder(handle, label, action, key='browse', desc='', label2='', **params):
    item = xbmcgui.ListItem(label=str(label), label2=str(label2), offscreen=True)
    art(item, menu_art(key))
    _apply_video_tag(item, label, plot=desc, studio='IPTV.ER')
    xbmcplugin.addDirectoryItem(handle, url(action, **params), item, True)


def finish(handle, title=rt.NAME, success=True, content='videos', cache=False, update=False):
    if handle < 0:
        return
    xbmcplugin.setPluginCategory(handle, str(title))
    xbmcplugin.setContent(handle, str(content))
    xbmcplugin.endOfDirectory(handle, succeeded=bool(success), cacheToDisc=bool(cache), updateListing=bool(update))


def fail_play(handle, msg):
    rt.notify(msg)
    if handle >= 0:
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem(offscreen=True))


def filters(p):
    return {k: p[k] for k in ('country', 'language', 'category', 'q', 'mode', 'min_height') if p.get(k)}


def ensure(p):
    if int(rt.DB.meta('updated')):
        return True
    if p.get('widget') == '1':
        return False
    try:
        result = rt.sync()
        if result is None:
            rt.notify('Synchronizace již probíhá. Zkus to za chvíli.')
        return bool(int(rt.DB.meta('updated')))
    except Exception as exc:
        rt.log('Initial sync failed: ' + str(exc), xbmc.LOGERROR)
        rt.notify('Katalog se nepodařilo načíst. Zkus aktualizaci znovu.')
        return False


def home(handle):
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]OBLÍBENÉ', 'list', 'fav', 'Oblíbené televizní stanice', mode='fav')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]PRÁVĚ V TV · EPG', 'list', 'epg', 'Stanice s právě vysílaným EPG programem', mode='now')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]ČESKO · LIVE TV', 'list', 'cz', 'České televizní stanice', country='CZ')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]SLOVENSKO · LIVE TV', 'list', 'sk', 'Slovenské televizní stanice', country='SK')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]NAPOSLEDY PŘEHRÁVANÉ', 'list', 'recent', 'Historie přehrávaných stanic', mode='recent')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]VYHLEDÁVAT', 'search', 'search', 'Hledat podle názvu stanice nebo sítě')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]KATEGORIE', 'groups', 'category', 'Procházet podle žánru', kind='category')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]ZEMĚ', 'groups', 'country', 'Procházet podle země vysílání', kind='country')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]JAZYKY', 'groups', 'language', 'Procházet podle jazyka', kind='language')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]HD · FULL HD · 4K', 'quality', 'quality', 'Filtrovat podle rozlišení')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]POKROČILÉ FILTRY', 'filter', 'filter', 'Kombinovaný filtr parametrů')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]VŠECHNY STANICE', 'list', 'all', 'Kompletní seznam dostupných stanic')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]WIDGETY · ARCTIC FUSE 3', 'widgets', 'category', 'Předpřipravené zdroje widgetů pro Arctic Fuse 3')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]PVR · LIVE TV KODI', 'pvr_menu', 'epg', 'Integrace klasického Kodi PVR a TV programu')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]SPRÁVA KATALOGU', 'manage', 'settings', 'Aktualizace, export, cache a nastavení')
    finish(handle, content='files')


def widgets_menu(handle):
    limit = rt.number('widget_limit', 25, 10, 100)
    for label, icon_key, desc, params in WIDGET_PRESETS:
        folder(handle, f'[B][COLOR orange]► [/COLOR][/B]{label}', 'list', icon_key, desc, widget='1', limit=str(limit), **params)
    finish(handle, 'WIDGETY · ARCTIC FUSE 3', content='files')


def pvr_menu(handle):
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]OTEVŘÍT KODI LIVE TV (STANICE)', 'open_tv_channels', 'all', 'Přepnout do nativní PVR sekce Stanice')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]OTEVŘÍT KODI TV PROGRAM (EPG)', 'open_tv_guide', 'epg', 'Přepnout do nativního PVR TV programu')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]NASTAVIT IPTV SIMPLE CLIENT', 'setup_pvr', 'settings', 'Automaticky nainstaluje a nastaví PVR IPTV Simple Client včetně lokálních log')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]OBNOVIT PVR PLAYLIST A EPG', 'refresh_pvr', 'sync', 'Vygeneruje pvr.m3u8 a pvr-epg.xml do DATA--IPTV')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]AKTUALIZOVAT TV PROGRAM (EPG)', 'sync_epg', 'epg', 'Stáhne nejnovější český i externí TV program')
    finish(handle, 'PVR · LIVE TV', content='files')


def groups(handle, p):
    kind = p.get('kind', 'category')
    if kind not in ('country', 'language', 'category'):
        raise ValueError('Unknown group')
    f = filters(p)
    f.pop(kind, None)
    for row in rt.DB.groups(kind, f):
        value = row['value']
        if kind == 'category' and value == 'xxx':
            continue
        label = name(kind, value, row['name'])
        art_key = value if kind == 'category' and os.path.isfile(os.path.join(MEDIA, value + '.png')) else kind
        folder(handle, label, 'list', art_key, label2=str(row['n']), **{**f, kind: value})
    finish(handle, {'country': 'ZEMĚ', 'language': 'JAZYKY', 'category': 'KATEGORIE'}[kind], content='files')


def quality(handle):
    for label, h in [('HD · 720p', 720), ('FULL HD · 1080p', 1080), ('4K · 2160p', 2160)]:
        folder(handle, label, 'list', 'quality', min_height=h)
    finish(handle, 'KVALITA', content='files')


def filter_menu(handle, p):
    f = filters(p)
    for k, title in [('country', 'ZEMĚ'), ('language', 'JAZYK'), ('category', 'KATEGORIE'), ('min_height', 'KVALITA')]:
        folder(handle, title + ' · ' + (name(k, f[k], f[k]) if k in f else 'VŠE'), 'choose_filter', 'filter', kind=k, **f)
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]ZOBRAZIT STANICE', 'list', 'all', **f)
    folder(handle, 'VYMAZAT FILTRY', 'filter', 'filter')
    finish(handle, 'POKROČILÉ FILTRY', content='files')


def choose_filter(handle, p):
    f = filters(p)
    kind = p.get('kind')
    if kind not in ('country', 'language', 'category', 'min_height'):
        raise ValueError('Unknown filter')
    f.pop(kind, None)
    if kind == 'min_height':
        choices = [('', 'VŠE'), ('720', 'HD'), ('1080', 'FULL HD'), ('2160', '4K')]
    else:
        choices = [('', 'VŠE')] + [(r['value'], name(kind, r['value'], r['name']) + ' · ' + str(r['n'])) for r in rt.DB.groups(kind, f)]
    idx = xbmcgui.Dialog().select('VYBRAT FILTR', [title for _, title in choices])
    if idx >= 0 and choices[idx][0]:
        f[kind] = choices[idx][0]
    xbmc.executebuiltin('Container.Update(' + url('filter', **f) + ',replace)')
    finish(handle, success=False)


def _czech_genres(cat_ids, fallback_names):
    if cat_ids:
        return [CATEGORY[c].title() if c in CATEGORY else c.title() for c in cat_ids if c != 'xxx']
    return list(fallback_names or ('Televize',))


def _channel_item(row, p, queue_batch, http_base):
    cid = row['id']
    title = safe(row['name'])
    quality_label = f"{row['height']}p" if row['height'] else ''
    current = row.get('current')
    next_prog = row.get('next_prog')

    subtitle_parts = [row['country'], quality_label, safe(current['title']) if current else '']
    subtitle = ' · '.join(x for x in subtitle_parts if x)

    item = xbmcgui.ListItem(label=title, label2=subtitle, offscreen=True)
    logo_path = rt.ART.get_fast(cid, row['name'], row['logo'], row.get('cz_logo', ''), queue_batch)
    prog_thumb = rt.ART.get_prog_thumb(current.get('icon') if current else '', logo_path)
    art(item, _to_art_uri(logo_path, http_base), thumb=_to_art_uri(prog_thumb, http_base))

    country_label = name('country', row['country'], row['country'])
    duration = 0
    if current:
        tagline = f"{display_time(current['start'])} – {display_time(current['stop'])} · {safe(current['title'])}"
        duration = max(0, int(current['stop']) - int(current['start']))
    else:
        tagline = ' · '.join(x for x in (country_label, quality_label, f"{row['variants']}× stream") if x)

    plot_lines = [' · '.join(x for x in (country_label, quality_label, f"{row['variants']}× STREAM") if x)]
    if row.get('languages'):
        plot_lines.append('Jazyk: ' + ', '.join(row['languages']))
    if current:
        plot_lines.append('')
        plot_lines.append(f"PRÁVĚ BĚŽÍ ({display_time(current['start'])} – {display_time(current['stop'])}): {safe(current['title'])}")
        if current.get('description'):
            plot_lines.append(safe(current['description']))
    if next_prog:
        plot_lines.append('')
        plot_lines.append(f"NÁSLEDUJE ({display_time(next_prog['start'])} – {display_time(next_prog['stop'])}): {safe(next_prog['title'])}")

    genres = _czech_genres(row.get('category_ids'), row.get('categories'))
    _apply_video_tag(
        item,
        title=title,
        tvshow_title=title if current else '',
        orig_title=safe(current['title']) if current else title,
        tagline=tagline,
        plot='\n'.join(plot_lines),
        media_type='episode' if current else 'movie',
        genres=genres,
        studio=row.get('network') or country_label,
        country=country_label,
        duration=duration,
        height_px=row['height'] or 0,
    )

    item.setProperty('IsPlayable', 'true')
    item.setProperty('ChannelName', title)
    item.setProperty('EpgEventTitle', safe(current['title']) if current else '')
    item.setProperty('iptver.channel', str(cid))
    item.setProperty('iptver.quality', str(quality_label))
    item.setProperty('iptver.country', str(row['country'] or ''))
    item.setProperty('iptver.now', safe(current['title']) if current else '')
    item.setProperty('iptver.next', safe(next_prog['title']) if next_prog else '')
    item.setProperty('iptver.favourite', str(row['favourite']))

    item.addContextMenuItems([
        ('ODEBRAT Z OBLÍBENÝCH' if row['favourite'] else 'PŘIDAT DO OBLÍBENÝCH', 'RunPlugin(' + url('toggle', id=cid) + ')'),
        ('VYBRAT STREAM', 'RunPlugin(' + url('select', id=cid) + ')'),
        ('OVĚŘIT STREAMY', 'RunPlugin(' + url('check', id=cid) + ')'),
        ('TV PROGRAM (EPG)', 'RunPlugin(' + url('epg', id=cid) + ')'),
        ('DETAIL STANICE', 'RunPlugin(' + url('detail', id=cid) + ')'),
    ])
    return url('play', id=cid, min_height=p.get('min_height', '')), item, False


def list_channels(handle, p, f=None):
    f = filters(p) if f is None else f
    is_widget = p.get('widget') == '1'
    if is_widget:
        default_w = rt.number('widget_limit', 25, 10, 100)
        limit = min(100, max(1, int(p.get('limit', str(default_w)))))
    else:
        limit = rt.number('page_size', 60, 20, 150)

    offset = max(0, int(p.get('offset', '0')))
    ttl = rt.number('widget_cache_ttl', 120, 0, 600)
    prefer_epg = is_widget and rt.enabled('widget_prefer_epg', False)

    result = rt.DB.list_enriched(f, offset=offset, limit=limit, cache_ttl=ttl, prefer_epg=prefer_epg)
    items = result['items']
    http_base = rt.art_http_base()
    queue_batch = []
    dir_items = [_channel_item(r, p, queue_batch, http_base) for r in items]
    if queue_batch:
        rt.ART.flush_queue(queue_batch)
        rt.trigger_artwork_bg(len(queue_batch))

    xbmcplugin.addDirectoryItems(handle, dir_items)
    if result['has_more'] and not is_widget:
        folder(handle, 'DALŠÍ STRÁNKA  ›', 'list', 'next', offset=offset + limit, **f)

    if f.get('mode') == 'now':
        title = 'PRÁVĚ V TV · EPG'
    elif f.get('mode') == 'fav':
        title = 'OBLÍBENÉ'
    elif f.get('mode') == 'recent':
        title = 'NAPOSLEDY PŘEHRÁVANÉ'
    else:
        title = ' · '.join(name(k, v, v) for k, v in f.items() if k in ('category', 'country', 'language')) or rt.NAME
    finish(handle, title)


def search(handle, p):
    q = (p.get('q') or '').strip()
    if not q:
        q = (xbmcgui.Dialog().input('VYHLEDAT STANICI', '', type=xbmcgui.INPUT_ALPHANUM) or '').strip()
    if q:
        list_channels(handle, p, {'q': q})
    else:
        finish(handle, success=False)


def resolve(handle, p, cid, index=None):
    row = rt.DB.channel(cid)
    if not row:
        return fail_play(handle, 'Stanice není dostupná.')
    streams = rt.DB.streams(cid)
    if not streams:
        return fail_play(handle, 'Není dostupný žádný stream.')
    threshold = int(p.get('min_height', '0') or 0)
    if threshold and index is None:
        filtered = [s for s in streams if s['height'] >= threshold]
        if not filtered:
            return fail_play(handle, 'Není dostupná vybraná kvalita.')
        streams = filtered

    is_hls = False
    is_dash = False
    if index is not None:
        if not 0 <= index < len(streams):
            return fail_play(handle, 'Stream již není dostupný.')
        chosen = streams[index]
    else:
        chosen = streams[0]
        if rt.enabled('preflight', True):
            candidates = streams[:5]
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(candidates)) as pool:
                details = list(pool.map(lambda s: probe_detail(s, timeout=2.5), candidates))
            rt.DB.mark_health_batch([(s, d[0]) for s, d in zip(candidates, details)])
            winner = next(((s, d) for s, d in zip(candidates, details) if d[0]), None)
            if winner is None:
                return fail_play(handle, 'Kanál je momentálně nedostupný (zdroje neodpovídají).')
            chosen, (_, is_hls, is_dash) = winner

    path = playback_url(chosen)
    item = xbmcgui.ListItem(label=safe(row['name']), path=str(path), offscreen=True)
    item.setProperty('IsPlayable', 'true')

    http_base = rt.art_http_base()
    logo_path = rt.ART.get(row)
    facets = rt.DB.channel_facets(cid)
    progs = rt.DB.programmes(cid, 2)
    now_ts = time.time()
    current = progs[0] if progs and progs[0]['start'] <= now_ts else None
    next_prog = progs[1] if current and len(progs) > 1 else (progs[0] if not current and progs else None)

    country_label = name('country', row['country'], row['country'])
    quality_label = f"{chosen['height']}p" if chosen['height'] else ''
    genres = _czech_genres(facets.get('category_ids'), facets.get('category'))

    tagline = (
        f"{safe(row['name'])} · {display_time(current['start'])} – {display_time(current['stop'])}"
        if current
        else ' · '.join(x for x in (country_label, quality_label, safe(chosen['title'])) if x)
    )
    plot_parts = []
    if current:
        plot_parts.append(f"{display_time(current['start'])} – {display_time(current['stop'])} · {safe(current['title'])}")
        if current['description']:
            plot_parts.append(safe(current['description']))
    if next_prog:
        plot_parts.append(f"\nNásleduje ({display_time(next_prog['start'])}): {safe(next_prog['title'])}")
    if not plot_parts:
        plot_parts.append(f"Živé vysílání stanice {safe(row['name'])} ({country_label}).")

    prog_icon = rt.ART.get_prog_thumb(current['icon'] if current and 'icon' in current.keys() else '', logo_path)
    art(item, _to_art_uri(logo_path, http_base), thumb=_to_art_uri(prog_icon, http_base))

    if p.get('pvr') == '1':
        _apply_video_tag(
            item,
            title=safe(current['title']) if current else safe(row['name']),
            orig_title=safe(row['name']),
            tagline=tagline,
            plot='\n'.join(plot_parts),
            media_type='video',
            genres=genres,
            studio=row['network'] or safe(row['name']),
            country=country_label,
            duration=(int(current['stop']) - int(current['start'])) if current else 0,
            height_px=chosen['height'] or 0,
        )
    else:
        _apply_video_tag(
            item,
            title=safe(current['title']) if current else safe(row['name']),
            tvshow_title=safe(row['name']) if current else '',
            orig_title=safe(row['name']),
            tagline=tagline,
            plot='\n'.join(plot_parts),
            media_type='episode' if current else 'movie',
            genres=genres,
            studio=row['network'] or safe(row['name']),
            country=country_label,
            duration=(int(current['stop']) - int(current['start'])) if current else 0,
            height_px=chosen['height'] or 0,
        )

    used_adaptive = False
    if p.get('no_adaptive') != '1' and rt.enabled('adaptive', False) and xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)'):
        clean = chosen['url'].split('?', 1)[0].lower()
        use_isa = (is_hls or is_dash) if (rt.enabled('preflight', True) and index is None) else clean.endswith(('.m3u8', '.mpd'))
        if use_isa:
            used_adaptive = True
            item.setProperty('inputstream', 'inputstream.adaptive')
            item.setMimeType('application/dash+xml' if (is_dash or clean.endswith('.mpd')) else 'application/vnd.apple.mpegurl')
            item.setContentLookup(False)
            item.setPath(chosen['url'])
            headers = json.loads(chosen['headers'])
            if headers:
                item.setProperty('inputstream.adaptive.stream_headers', urlencode(headers))
                item.setProperty('inputstream.adaptive.manifest_headers', urlencode(headers))

    rt.DB.record(cid)
    rt.DB.set_meta('active_play', json.dumps({
        'cid': cid,
        'url': chosen['url'],
        'headers': chosen['headers'],
        'started': int(time.time()),
        'pvr': p.get('pvr') == '1',
        'retry': int(p.get('retry', '0') or 0),
        'adaptive_used': used_adaptive,
    }))
    if handle >= 0:
        xbmcplugin.setResolvedUrl(handle, True, item)


def select_stream(cid):
    if not rt.DB.channel(cid):
        return
    streams = rt.DB.streams(cid)
    labels = []
    for s in streams:
        mark = {1: 'HTTP OK', 0: 'HTTP CHYBA', None: 'NEOVĚŘENO'}[s['ok']]
        labels.append(' · '.join(x for x in (s['quality'] or '?', safe(s['title'] or s['feed']), mark, safe(s['labels'])) if x))
    idx = xbmcgui.Dialog().select('VYBRAT STREAM', labels)
    if idx >= 0:
        s = streams[idx]
        xbmc.executebuiltin('PlayMedia(' + url('play_exact', id=cid, stream=s['url'], feed=s['feed']) + ')')


def check(cid):
    if not rt.DB.channel(cid):
        return
    rows = rt.DB.streams(cid)[:10]
    ok = 0
    progress = xbmcgui.DialogProgress()
    progress.create(rt.NAME, 'Ověřuji HTTP dostupnost…')
    try:
        for i, s in enumerate(rows):
            if progress.iscanceled():
                break
            progress.update(int(i * 100 / max(1, len(rows))), safe(s['title'] or s['quality']))
            result = probe(s)
            rt.DB.mark_health(s, result)
            ok += int(result)
        else:
            progress.update(100)
    finally:
        progress.close()
    rt.notify('Dostupných HTTP zdrojů: ' + str(ok) + ' (max. ' + str(len(rows)) + ')')


def epg(cid):
    row = rt.DB.channel(cid)
    if not row:
        return
    progs = rt.DB.programmes(cid, 40)
    text = '\n\n'.join(
        datetime.fromtimestamp(p['start']).strftime('%d.%m. %H:%M')
        + ' – '
        + display_time(p['stop'])
        + '  '
        + safe(p['title'])
        + ('\n' + safe(p['description']) if p['description'] else '')
        for p in progs
    )
    xbmcgui.Dialog().textviewer(
        safe(row['name']) + ' · TV PROGRAM',
        text or 'Pro tuto stanici není dostupný XMLTV program. Spusť aktualizaci TV programu v Správě katalogu.',
    )


def detail(cid):
    r = rt.DB.channel(cid)
    if not r:
        return
    facets = rt.DB.channel_facets(cid)
    text = (
        f"ID: {cid}\n"
        f"Země: {r['country']}\n"
        f"Síť: {r['network']}\n"
        f"Kategorie: {', '.join(_czech_genres(facets.get('category_ids'), facets.get('category')))}\n"
        f"Jazyk: {', '.join(facets['language'])}\n"
        f"Web: {r['website']}\n\nSTREAMY:\n"
        + '\n'.join((s['quality'] or '?') + ' · ' + safe(s['title'] or s['feed']) + ' · ' + safe(s['labels']) for s in rt.DB.streams(cid))
    )
    xbmcgui.Dialog().textviewer(safe(r['name']), text)


def manage(handle):
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]AKTUALIZOVAT KATALOG', 'sync', 'sync', 'Stáhnout nejnovější seznam stanic a streamů')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]AKTUALIZOVAT TV PROGRAM (EPG)', 'sync_epg', 'epg', 'Aktualizovat český a externí XMLTV program')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]OBNOVIT PVR PLAYLIST A EPG', 'refresh_pvr', 'epg', 'Vygenerovat pvr.m3u8 a pvr-epg.xml do DATA--IPTV')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]NASTAVIT KODI PVR (IPTV SIMPLE)', 'setup_pvr', 'settings', 'Automatická konfigurace PVR IPTV Simple Client')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]OBNOVIT LOGA · ZOBRAZENÉ STANICE', 'refresh_art', 'sync', 'Stáhnout chybějící loga stanic do DATA--IPTV/artwork')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]VYMAZAT CACHE WIDGETŮ', 'clear_cache', 'sync', 'Vyčistit RAM a SQLite mezipaměť widgetů')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]EXPORT OBLÍBENÝCH · M3U', 'export', 'export', 'Uložit favourites.m3u do DATA--IPTV')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]EXPORT FILTROVANÉHO KATALOGU', 'export_filters', 'export', 'Uložit vybraný katalog do catalogue.m3u v DATA--IPTV')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]STATISTIKY', 'stats', 'all', 'Přehled databáze, EPG, PVR a složky DATA--IPTV')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]VYMAZAT HISTORII', 'clear_history', 'recent', 'Smazat historii naposledy přehrávaných stanic')
    folder(handle, '[B][COLOR orange]► [/COLOR][/B]NASTAVENÍ', 'settings', 'settings', 'Otevřít nastavení doplňku IPTV.ER')
    finish(handle, 'SPRÁVA KATALOGU', content='files')


def export_filters():
    options = [
        ('country', 'CZ', 'ČESKO'),
        ('country', 'SK', 'SLOVENSKO'),
        ('category', 'music', 'HUDBA'),
        ('category', 'movies', 'FILMY'),
        ('category', 'documentary', 'DOKUMENTY'),
        ('', '', 'VŠECHNY STANICE'),
    ]
    idx = xbmcgui.Dialog().select('EXPORT M3U', [x[2] for x in options])
    if idx >= 0:
        kind, value, _ = options[idx]
        export({kind: value} if kind else {}, 'catalogue.m3u')


def export(f, filename):
    path = os.path.join(rt.DATA_DIR, filename)
    n = export_m3u(rt.DB, path, f, False, rt.setting('epg_url'))
    xbmcgui.Dialog().ok(rt.NAME, f'Exportováno {n} stanic:\n{path}')


def stats():
    values = rt.DB.stats()
    updated = int(rt.DB.meta('updated'))
    cz_updated = int(rt.DB.meta('cz_epg_updated'))
    pvr_updated = int(rt.DB.meta('pvr_updated'))
    diag = pvr_diag()
    lines = [
        f"Datový adresář: {rt.DATA_DIR}",
        f"Artwork: {rt.ART.root}",
        f"Artwork HTTP server: {rt.art_http_base() or 'neaktivní (nutný restart Kodi)'}",
        f"Katalog: {datetime.fromtimestamp(updated).isoformat(sep=' ', timespec='minutes') if updated else 'nikdy'}",
        f"CZ EPG: {datetime.fromtimestamp(cz_updated).isoformat(sep=' ', timespec='minutes') if cz_updated else 'nikdy'}",
        f"PVR export: {datetime.fromtimestamp(pvr_updated).isoformat(sep=' ', timespec='minutes') if pvr_updated else 'nikdy'}",
        '',
    ] + [f'{k}: {v}' for k, v in values.items()]
    if diag:
        lines += ['', 'PVR JSON-RPC thumbnail (Chorus2):'] + [f'  {ch_name}: {thumb or "<prázdné>"}' for ch_name, thumb in diag]
    xbmcgui.Dialog().textviewer(rt.NAME, '\n'.join(lines))


def run(argv=None):
    argv = argv or sys.argv
    handle = int(argv[1]) if len(argv) > 1 else -1
    p = dict(parse_qsl(argv[2].lstrip('?'))) if len(argv) > 2 else {}
    action = p.get('action', 'home')
    cid = p.get('id', '')
    play_actions = ('play', 'play_exact')
    no_sync_actions = (
        'home', 'manage', 'pvr_menu', 'widgets', 'settings', 'sync', 'sync_epg',
        'setup_pvr', 'refresh_pvr', 'open_tv_channels', 'open_tv_guide',
        'stats', 'clear_history', 'clear_cache', 'refresh_art',
    )

    try:
        if action in no_sync_actions:
            if action == 'home' and not int(rt.DB.meta('updated')):
                ensure(p)
        elif not ensure(p):
            if action in play_actions:
                fail_play(handle, 'Katalog zatím není k dispozici.')
            else:
                finish(handle, success=False)
            return

        if action == 'home':
            home(handle)
        elif action == 'list':
            list_channels(handle, p)
        elif action == 'widgets':
            widgets_menu(handle)
        elif action == 'pvr_menu':
            pvr_menu(handle)
        elif action == 'groups':
            groups(handle, p)
        elif action == 'quality':
            quality(handle)
        elif action == 'filter':
            filter_menu(handle, p)
        elif action == 'choose_filter':
            choose_filter(handle, p)
        elif action == 'search':
            search(handle, p)
        elif action == 'play':
            resolve(handle, p, cid)
        elif action == 'play_exact':
            streams = rt.DB.streams(cid)
            idx = next((i for i, s in enumerate(streams) if s['url'] == p.get('stream') and s['feed'] == p.get('feed', '')), None)
            if idx is None:
                fail_play(handle, 'Vybraný stream již není dostupný.')
            else:
                resolve(handle, p, cid, idx)
        elif action == 'toggle':
            if rt.DB.channel(cid):
                added = rt.DB.toggle(cid)
                rt.notify('PŘIDÁNO DO OBLÍBENÝCH' if added else 'ODEBRÁNO Z OBLÍBENÝCH')
                if rt.enabled('pvr_auto_refresh', True) and rt.pvr_is_configured():
                    rt.refresh_pvr_files(silent=True, reload_client=True)
            xbmc.executebuiltin('Container.Refresh')
        elif action == 'select':
            select_stream(cid)
        elif action == 'check':
            check(cid)
        elif action == 'epg':
            epg(cid)
        elif action == 'detail':
            detail(cid)
        elif action == 'manage':
            manage(handle)
        elif action == 'settings':
            rt.ADDON.openSettings()
            finish(handle, success=False)
        elif action == 'sync':
            result = rt.sync()
            rt.notify('Aktualizováno: ' + str(result[0]) + ' stanic' if result else 'Aktualizace již probíhá')
            finish(handle, success=False)
        elif action == 'refresh_art':
            rt.ART.process(60)
            rt.notify('Kontrola log dokončena. Otevři seznam znovu.')
            finish(handle, success=False)
        elif action == 'sync_epg':
            rt.notify('Importováno ' + str(rt.refresh_epg()) + ' pořadů')
            finish(handle, success=False)
        elif action == 'setup_pvr':
            _, msg = rt.setup_pvr()
            xbmcgui.Dialog().ok(rt.NAME, msg)
            finish(handle, success=False)
        elif action == 'refresh_pvr':
            if not int(rt.DB.meta('updated')):
                rt.notify('Nejprve aktualizuj katalog.')
            else:
                rt.refresh_pvr_files(silent=False, reload_client=True)
            finish(handle, success=False)
        elif action == 'open_tv_channels':
            xbmc.executebuiltin('ActivateWindow(TVChannels)')
            finish(handle, success=False)
        elif action == 'open_tv_guide':
            xbmc.executebuiltin('ActivateWindow(TVGuide)')
            finish(handle, success=False)
        elif action == 'clear_cache':
            rt.DB.clear_widget_cache()
            rt.notify('Cache widgetů vymazána.')
            finish(handle, success=False)
        elif action == 'export':
            export({'mode': 'fav'}, 'favourites.m3u')
            finish(handle, success=False)
        elif action == 'export_filters':
            export_filters()
            finish(handle, success=False)
        elif action == 'stats':
            stats()
            finish(handle, success=False)
        elif action == 'clear_history':
            if xbmcgui.Dialog().yesno(rt.NAME, 'Vymazat historii?'):
                rt.DB.clear_history()
            finish(handle, success=False)
        else:
            finish(handle, success=False)
    except Exception as exc:
        import traceback
        rt.log(traceback.format_exc(), xbmc.LOGERROR)
        if action in play_actions:
            fail_play(handle, 'Přehrávání selhalo.')
        else:
            rt.notify('Chyba: ' + str(exc)[:150])
            finish(handle, success=False)
