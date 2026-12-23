import os
import shutil
import socket
import threading
import time
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from .artwork import Artwork
from .catalog import Catalogue, download
from .czech_epg import export_czech, refresh_czech
from .pvr import configure_iptv_simple, export_pvr, is_pvr_configured, reload_pvr

ADDON = xbmcaddon.Addon()
NAME = '| IPTV.ER |'
ROOT = xbmcvfs.translatePath(str(ADDON.getAddonInfo('path')))
ADDON_DATA = xbmcvfs.translatePath(str(ADDON.getAddonInfo('profile')))
DATA_DIR = xbmcvfs.translatePath('special://userdata/DATA--IPTV/')
os.makedirs(DATA_DIR, exist_ok=True)

_ART_LOCK = threading.Lock()
_ART_LAST = 0.0
_HTTP_BASE_CACHE = ('', 0.0)


def _migrate_legacy_data():
    """Keep addon_data clean (only settings.xml); move legacy working files into userdata/DATA--IPTV."""
    if not ADDON_DATA or not os.path.isdir(ADDON_DATA):
        return
    if os.path.normpath(ADDON_DATA) == os.path.normpath(DATA_DIR):
        return
    legacy_items = (
        'catalogue.sqlite3',
        'catalogue.sqlite3-wal',
        'catalogue.sqlite3-shm',
        'artwork',
        'cz-guide.xml',
        'favourites.m3u',
        'catalogue.m3u',
        'sync.lock',
    )
    for name in legacy_items:
        src = os.path.join(ADDON_DATA, name)
        dst = os.path.join(DATA_DIR, name)
        if os.path.exists(src) and not os.path.exists(dst):
            try:
                shutil.move(src, dst)
            except OSError:
                pass


_migrate_legacy_data()

DB = Catalogue(os.path.join(DATA_DIR, 'catalogue.sqlite3'))
ART = Artwork(DB, DATA_DIR, os.path.join(ROOT, 'icon.png'))


def trigger_artwork_bg(limit=40):
    global _ART_LAST
    now = time.time()
    with _ART_LOCK:
        if now - _ART_LAST < 15:
            return
        _ART_LAST = now

    def _run():
        try:
            ART.process(limit)
        except Exception as exc:
            log('Artwork BG: ' + str(exc), xbmc.LOGWARNING)

    threading.Thread(target=_run, daemon=True).start()


def _settings():
    try:
        return ADDON.getSettings()
    except Exception:
        return None


def _ensure_v2_playback_defaults():
    if DB.meta('v2_playback_migrated') == '1':
        return
    try:
        s = _settings()
        if s is not None:
            s.setBool('preflight', True)
            s.setBool('stall_watchdog', True)
        else:
            ADDON.setSetting('preflight', 'true')
            ADDON.setSetting('stall_watchdog', 'true')
    except Exception:
        pass
    DB.set_meta('v2_playback_migrated', '1')


_ensure_v2_playback_defaults()


def setting(key, default=''):
    s = _settings()
    if s is not None:
        try:
            val = s.getString(key)
            return val if val != '' else default
        except Exception:
            pass
    return ADDON.getSetting(key) or default


def enabled(key, default=False):
    s = _settings()
    if s is not None:
        try:
            return bool(s.getBool(key))
        except Exception:
            pass
    return (ADDON.getSetting(key) or ('true' if default else 'false')).lower() == 'true'


def number(key, default, low, high):
    s = _settings()
    if s is not None:
        try:
            return max(low, min(high, int(s.getInt(key))))
        except Exception:
            pass
    try:
        return max(low, min(high, int(ADDON.getSetting(key) or default)))
    except ValueError:
        return default


def log(msg, level=xbmc.LOGINFO):
    xbmc.log('[IPTV.ER] ' + str(msg), level)


def notify(msg):
    xbmcgui.Dialog().notification(NAME, str(msg), os.path.join(ROOT, 'icon.png'), 3500)


def pvr_is_configured():
    return is_pvr_configured()


def art_server_port():
    try:
        return int(DB.meta('art_port', '48123')) or 48123
    except ValueError:
        return 48123


def art_http_base():
    """Return http://127.0.0.1:<port>/art/ when service artwork server is listening, else ''."""
    global _HTTP_BASE_CACHE
    now = time.monotonic()
    cached_url, exp = _HTTP_BASE_CACHE
    if now < exp:
        return cached_url
    port = art_server_port()
    base = ''
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.15):
            base = f'http://127.0.0.1:{port}/art/'
    except OSError:
        pass
    _HTTP_BASE_CACHE = (base, now + (30.0 if base else 3.0))
    return base


def refresh_pvr_files(silent=False, reload_client=True):
    if not int(DB.meta('updated')):
        return 0, 0
    m3u_path = os.path.join(DATA_DIR, 'pvr.m3u8')
    epg_path = os.path.join(DATA_DIR, 'pvr-epg.xml')
    ch_count, prog_count = export_pvr(
        DB,
        ART,
        m3u_path,
        epg_path,
        scope=number('pvr_scope', 0, 0, 4),
        use_resolver=enabled('pvr_resolver', True),
        start_num=number('pvr_start_num', 1, 1, 1000),
        adaptive=enabled('adaptive', False),
        art_port=art_server_port(),
    )
    if reload_client and is_pvr_configured():
        reload_pvr(log)
    if not silent:
        notify(f'PVR aktualizováno: {ch_count} stanic, {prog_count} pořadů')
    return ch_count, prog_count


def setup_pvr():
    return configure_iptv_simple(
        pre_export_fn=lambda: refresh_pvr_files(silent=True, reload_client=False),
        log=log,
    )


def sync():
    path = os.path.join(DATA_DIR, 'sync.lock')
    try:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) > 900:
            os.unlink(path)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except FileExistsError:
        return None
    try:
        result = DB.sync()
        log('Catalogue updated: %s channels, %s stream records' % result)
        if enabled('pvr_auto_refresh', True) and is_pvr_configured():
            refresh_pvr_files(silent=True, reload_client=True)
        return result
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def refresh_cz(refresh_pvr=True):
    result = refresh_czech(DB, log)
    DB.clear_widget_cache()
    export_czech(DB, os.path.join(DATA_DIR, 'cz-guide.xml'))
    if refresh_pvr and enabled('pvr_auto_refresh', True) and is_pvr_configured():
        refresh_pvr_files(silent=True, reload_client=False)
    return result


def refresh_epg():
    total = 0
    errors = []
    if enabled('auto_cz_epg', True):
        try:
            _, programmes = refresh_cz(refresh_pvr=False)
            total += programmes
        except Exception as exc:
            errors.append(str(exc))
            log('CZ EPG: ' + str(exc), xbmc.LOGWARNING)
    source = setting('epg_url').strip()
    if source:
        try:
            total += DB.import_epg(download(source, limit=96 * 1024 * 1024, timeout=35))
        except Exception as exc:
            errors.append(str(exc))
            log('External EPG: ' + str(exc), xbmc.LOGWARNING)
    if not total:
        raise ValueError('; '.join(errors) or 'Zapni český EPG nebo nastav URL XMLTV.')
    if enabled('pvr_auto_refresh', True) and is_pvr_configured():
        refresh_pvr_files(silent=True, reload_client=True)
    return total
