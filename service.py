import json
import time
import xbmc
from resources.lib import runtime as rt
from resources.lib.artwork import start_artwork_server


class _Monitor(xbmc.Monitor):
    def onSettingsChanged(self):
        rt.DB.clear_widget_cache()


class _PlayerWatcher(xbmc.Player):
    def __init__(self):
        super().__init__()
        self.reset()

    def reset(self):
        self.last_pts = -1.0
        self.stalled_since = 0.0
        self.cache_since = 0.0
        self.started_mono = 0.0

    def onPlayBackStarted(self):
        self.reset()
        self.started_mono = time.monotonic()

    def onPlayBackStopped(self):
        self.reset()
        rt.DB.set_meta('active_play', '')

    def onPlayBackEnded(self):
        self.reset()
        rt.DB.set_meta('active_play', '')

    def onPlayBackError(self):
        raw = rt.DB.meta('active_play', '')
        self.reset()
        if not raw:
            return
        try:
            info = json.loads(raw)
        except Exception:
            rt.DB.set_meta('active_play', '')
            return
        rt.DB.set_meta('active_play', '')

        cid = info.get('cid', '')
        retry = int(info.get('retry', 0))
        if not info.get('pvr') and retry < 1 and cid:
            if info.get('adaptive_used'):
                rt.notify('InputStream Adaptive selhal — zkouším přímý přehrávač…')
                xbmc.sleep(300)
                xbmc.executebuiltin(f'PlayMedia(plugin://plugin.video.iptv_er/?action=play&id={cid}&no_adaptive=1&retry={retry + 1})')
                return
            rt.DB.mark_health({'url': info['url'], 'headers': info['headers']}, False)
            streams = rt.DB.streams(cid)
            if any(s['ok'] != 0 for s in streams):
                rt.notify('Stream selhal — zkouším záložní zdroj…')
                xbmc.sleep(300)
                xbmc.executebuiltin(f'PlayMedia(plugin://plugin.video.iptv_er/?action=play&id={cid}&retry={retry + 1})')
                return
        else:
            rt.DB.mark_health({'url': info['url'], 'headers': info['headers']}, False)

    def check_stall(self):
        if not rt.enabled('stall_watchdog', True):
            return
        raw = rt.DB.meta('active_play', '')
        if not raw:
            return
        try:
            info = json.loads(raw)
        except Exception:
            rt.DB.set_meta('active_play', '')
            return

        now_wall = time.time()
        if not self.isPlayingVideo():
            if now_wall - int(info.get('started', 0)) > 25:
                rt.DB.set_meta('active_play', '')
                self.reset()
            return

        if xbmc.getCondVisibility('Player.Paused'):
            self.stalled_since = 0.0
            self.cache_since = 0.0
            return

        now_m = time.monotonic()
        if self.started_mono <= 0:
            self.started_mono = now_m

        try:
            pts = float(self.getTime())
        except Exception:
            pts = self.last_pts

        if abs(pts - self.last_pts) >= 0.2:
            self.last_pts = pts
            self.stalled_since = 0.0
        elif now_m - self.started_mono > 4.0 and self.stalled_since == 0.0:
            self.stalled_since = now_m

        if xbmc.getCondVisibility('Player.Caching'):
            if self.cache_since == 0.0:
                self.cache_since = now_m
        else:
            self.cache_since = 0.0

        stalled = self.stalled_since and (now_m - self.stalled_since >= 12.0)
        caching_stuck = self.cache_since and (now_m - self.cache_since >= 14.0)
        if not (stalled or caching_stuck):
            return

        cid = info.get('cid', '')
        rt.log(f'Playback stalled for {cid}, stopping stream {info.get("url")}', xbmc.LOGWARNING)
        rt.DB.mark_health({'url': info['url'], 'headers': info['headers']}, False)
        rt.DB.set_meta('active_play', '')
        self.reset()
        self.stop()

        retry = int(info.get('retry', 0))
        if not info.get('pvr') and retry < 1 and cid:
            streams = rt.DB.streams(cid)
            if any(s['ok'] != 0 for s in streams):
                rt.notify('Stream neodpovídá — zkouším záložní zdroj…')
                xbmc.sleep(600)
                xbmc.executebuiltin(f'PlayMedia(plugin://plugin.video.iptv_er/?action=play&id={cid}&retry={retry + 1})')
                return
        rt.notify('Stream kanálu zamrzl nebo neodpovídá.')


def main():
    monitor = _Monitor()
    player = _PlayerWatcher()

    # Start loopback artwork HTTP server immediately before startup delay so PVR/Chorus2/Yatse can always fetch logos.
    art_srv = None
    try:
        art_srv, port = start_artwork_server(rt.ART.root, preferred_port=48123)
        if str(port) != rt.DB.meta('art_port', ''):
            rt.DB.set_meta('art_port', str(port))
            if rt.pvr_is_configured() and int(rt.DB.meta('updated')):
                rt.refresh_pvr_files(silent=True, reload_client=True)
        rt.log(f'Artwork HTTP server listening on 127.0.0.1:{port}')
    except Exception as exc:
        rt.log(f'Artwork HTTP server failed: {exc}', xbmc.LOGWARNING)

    last_sync = 0.0
    last_epg = 0.0
    last_check = 0.0
    last_cz = 0.0
    last_pvr = 0.0
    last_bg = 0.0

    try:
        if monitor.waitForAbort(20):
            return

        while not monitor.abortRequested():
            now = time.time()
            try:
                player.check_stall()

                if now - last_bg >= 60:
                    last_bg = now
                    updated = int(rt.DB.meta('updated'))
                    if rt.enabled('auto_sync', True) and updated and now - last_sync > 900:
                        last_sync = now
                        if now - updated > rt.number('sync_hours', 24, 6, 168) * 3600:
                            rt.sync()

                    if rt.enabled('auto_cz_epg', True) and updated and now - last_cz > 900:
                        last_cz = now
                        if now - int(rt.DB.meta('cz_epg_updated')) > 6 * 3600:
                            try:
                                channels, programmes = rt.refresh_cz()
                                rt.log(f'CZ EPG: {channels} stations, {programmes} programmes')
                            except Exception as exc:
                                rt.log(f'CZ EPG: {exc}', xbmc.LOGWARNING)

                    epg_url = rt.setting('epg_url').strip()
                    if epg_url and rt.enabled('auto_epg', True) and now - last_epg > 900:
                        last_epg = now
                        if now - int(rt.DB.meta('epg_updated')) > 6 * 3600:
                            from resources.lib.catalog import download
                            rt.DB.import_epg(download(epg_url, limit=96 * 1024 * 1024, timeout=35))
                            if rt.enabled('pvr_auto_refresh', True):
                                rt.refresh_pvr_files(silent=True)

                    if rt.enabled('pvr_auto_refresh', True) and updated and now - last_pvr > 3600:
                        last_pvr = now
                        if rt.pvr_is_configured() and int(rt.DB.meta('pvr_updated')) < max(updated, int(rt.DB.meta('cz_epg_updated')), int(rt.DB.meta('epg_updated'))):
                            rt.refresh_pvr_files(silent=True)

                    rt.ART.process(20)

                    if rt.enabled('health_background', False) and now - last_check > 1800 and not player.isPlaying():
                        last_check = now
                        rt.DB.check_batch(5)
            except Exception as exc:
                rt.log(f'Service: {exc}', xbmc.LOGWARNING)

            wait_sec = 2 if (player.isPlayingVideo() or rt.DB.meta('active_play', '')) else 10
            if monitor.waitForAbort(wait_sec):
                break
    finally:
        if art_srv is not None:
            try:
                art_srv.shutdown()
                art_srv.server_close()
            except Exception:
                pass


if __name__ == '__main__':
    main()
