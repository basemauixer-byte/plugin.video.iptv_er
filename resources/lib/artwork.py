"""Local Yatse/Kodi/PVR artwork: fast disk lookup, dark-logo normalization & loopback HTTP server."""
import hashlib
import json
import os
import ssl
import struct
import textwrap
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from .catalog import download, norm, web_url

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None
    ImageDraw = None

_SSL_LOCK = threading.Lock()
_BAD_SSL_HOSTS = set()

FONT = {
    'A': '01110/10001/10001/11111/10001/10001/10001',
    'B': '11110/10001/10001/11110/10001/10001/11110',
    'C': '01111/10000/10000/10000/10000/10000/01111',
    'D': '11110/10001/10001/10001/10001/10001/11110',
    'E': '11111/10000/10000/11110/10000/10000/11111',
    'F': '11111/10000/10000/11110/10000/10000/10000',
    'G': '01111/10000/10000/10111/10001/10001/01111',
    'H': '10001/10001/10001/11111/10001/10001/10001',
    'I': '11111/00100/00100/00100/00100/00100/11111',
    'J': '00111/00010/00010/00010/10010/10010/01100',
    'K': '10001/10010/10100/11000/10100/10010/10001',
    'L': '10000/10000/10000/10000/10000/10000/11111',
    'M': '10001/11011/10101/10101/10001/10001/10001',
    'N': '10001/11001/10101/10011/10001/10001/10001',
    'O': '01110/10001/10001/10001/10001/10001/01110',
    'P': '11110/10001/10001/11110/10000/10000/10000',
    'Q': '01110/10001/10001/10001/10101/10010/01101',
    'R': '11110/10001/10001/11110/10100/10010/10001',
    'S': '01111/10000/10000/01110/00001/00001/11110',
    'T': '11111/00100/00100/00100/00100/00100/00100',
    'U': '10001/10001/10001/10001/10001/10001/01110',
    'V': '10001/10001/10001/10001/10001/01010/00100',
    'W': '10001/10001/10001/10101/10101/11011/10001',
    'X': '10001/10001/01010/00100/01010/10001/10001',
    'Y': '10001/10001/01010/00100/00100/00100/00100',
    'Z': '11111/00001/00010/00100/01000/10000/11111',
    '0': '01110/10001/10011/10101/11001/10001/01110',
    '1': '00100/01100/00100/00100/00100/00100/01110',
    '2': '01110/10001/00001/00010/00100/01000/11111',
    '3': '11110/00001/00001/01110/00001/00001/11110',
    '4': '00010/00110/01010/10010/11111/00010/00010',
    '5': '11111/10000/10000/11110/00001/00001/11110',
    '6': '01110/10000/10000/11110/10001/10001/01110',
    '7': '11111/00001/00010/00100/01000/01000/01000',
    '8': '01110/10001/10001/01110/10001/10001/01110',
    '9': '01110/10001/10001/01111/00001/00001/01110',
    '+': '00000/00100/00100/11111/00100/00100/00000',
    '-': '00000/00000/00000/11111/00000/00000/00000',
    '.': '00000/00000/00000/00000/00000/00110/00110',
    '&': '01100/10010/10100/01000/10101/10010/01101',
    ' ': '00000/00000/00000/00000/00000/00000/00000',
}


def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)


def _encode_rgb_png(w, h, pixels):
    scan = b''.join(b'\x00' + pixels[i * w * 3:(i + 1) * w * 3] for i in range(h))
    return (
        b'\x89PNG\r\n\x1a\n'
        + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
        + chunk(b'IDAT', zlib.compress(scan, 6))
        + chunk(b'IEND', b'')
    )


def placeholder(title):
    w, h = 480, 270
    bg = bytes((15, 26, 34))
    accent = bytes((69, 222, 209))
    white = bytes((227, 237, 240))
    pixels = bytearray(bg * w * h)

    def rect(x, y, ww, hh, c):
        if x < 0 or y < 0 or x + ww > w or y + hh > h:
            return
        row = c * ww
        for yy in range(y, y + hh):
            pos = (yy * w + x) * 3
            pixels[pos:pos + len(row)] = row

    def text(line, y, scale, color):
        x = (w - len(line) * 6 * scale + scale) // 2
        for char in line:
            for yy, pat in enumerate(FONT.get(char, FONT[' ']).split('/')):
                for xx, on in enumerate(pat):
                    if on == '1':
                        rect(x + xx * scale, y + yy * scale, scale, scale, color)
            x += 6 * scale

    rect(24, 22, 432, 3, accent)
    rect(24, 245, 432, 3, accent)
    rect(207, 45, 66, 4, accent)
    rect(207, 45, 4, 44, accent)
    rect(269, 45, 4, 44, accent)
    rect(207, 85, 66, 4, accent)
    rect(228, 94, 24, 3, accent)
    line = ''.join(c if c in FONT else ' ' for c in norm(title).upper()).strip() or 'TV'
    lines = textwrap.wrap(line, width=19, break_long_words=True)[:3]
    scale = min(5, max(2, 420 // (6 * max(map(len, lines)))))
    y = 128 - (len(lines) - 1) * 13
    for ln in lines:
        text(ln, y, scale, white)
        y += 8 * scale
    text('IPTV.ER', 220, 2, accent)
    return _encode_rgb_png(w, h, pixels)


def _paeth(a, b, c):
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _pure_python_fix_dark_png(raw):
    if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return None
    pos = 8
    w = h = color_type = 0
    idat = bytearray()
    while pos + 8 <= len(raw):
        length = struct.unpack('>I', raw[pos:pos + 4])[0]
        kind = raw[pos + 4:pos + 8]
        data = raw[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b'IHDR' and length >= 13:
            w, h, bit_depth, color_type, comp, flt, interlace = struct.unpack('>IIBBBBB', data[:13])
            if bit_depth != 8 or comp != 0 or flt != 0 or interlace != 0 or color_type not in (4, 6):
                return None
            if w <= 0 or h <= 0 or w > 2048 or h > 2048:
                return None
        elif kind == b'IDAT':
            idat.extend(data)
        elif kind == b'IEND':
            break
    if not w or not h or not idat:
        return None
    try:
        dec = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    bpp = 4 if color_type == 6 else 2
    stride = w * bpp
    if len(dec) < h * (stride + 1):
        return None

    rgba = bytearray(w * h * 4)
    prev = bytearray(stride)
    idx = 0
    for y in range(h):
        ftype = dec[idx]
        row = bytearray(dec[idx + 1:idx + 1 + stride])
        idx += 1 + stride
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        prev = row
        out_base = y * w * 4
        if bpp == 4:
            rgba[out_base:out_base + w * 4] = row
        else:
            for x in range(w):
                g_val = row[x * 2]
                a_val = row[x * 2 + 1]
                o = out_base + x * 4
                rgba[o] = g_val
                rgba[o + 1] = g_val
                rgba[o + 2] = g_val
                rgba[o + 3] = a_val

    step_x = max(1, w // 96)
    step_y = max(1, h // 96)
    vis = 0
    dark = 0
    lum_sum = 0.0
    for yy in range(0, h, step_y):
        row_off = yy * w * 4
        for xx in range(0, w, step_x):
            o = row_off + xx * 4
            a_val = rgba[o + 3]
            if a_val >= 48:
                lum = 0.299 * rgba[o] + 0.587 * rgba[o + 1] + 0.114 * rgba[o + 2]
                vis += 1
                lum_sum += lum
                if lum < 75:
                    dark += 1
    if vis == 0:
        return None
    if (lum_sum / vis) >= 95 and (dark / vis) < 0.55:
        return None

    cw, ch = 480, 270
    pixels = bytearray(bytes((15, 26, 34)) * cw * ch)
    scale = min(340.0 / w, 180.0 / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    bw = min(cw - 48, max(260, nw + 56))
    bh = min(ch - 44, max(140, nh + 36))
    bx = (cw - bw) // 2
    by = (ch - bh) // 2
    badge_col = bytes((234, 238, 242))
    row_badge = badge_col * bw
    for yy in range(by, by + bh):
        p = (yy * cw + bx) * 3
        pixels[p:p + len(row_badge)] = row_badge

    lx = (cw - nw) // 2
    ly = (ch - nh) // 2
    for dy in range(nh):
        sy = min(h - 1, int(dy * h / nh))
        cy = ly + dy
        for dx in range(nw):
            sx = min(w - 1, int(dx * w / nw))
            so = (sy * w + sx) * 4
            a_val = rgba[so + 3]
            if a_val == 0:
                continue
            do = (cy * cw + (lx + dx)) * 3
            if a_val == 255:
                pixels[do] = rgba[so]
                pixels[do + 1] = rgba[so + 1]
                pixels[do + 2] = rgba[so + 2]
            else:
                inv = 255 - a_val
                pixels[do] = (rgba[so] * a_val + pixels[do] * inv) // 255
                pixels[do + 1] = (rgba[so + 1] * a_val + pixels[do + 1] * inv) // 255
                pixels[do + 2] = (rgba[so + 2] * a_val + pixels[do + 2] * inv) // 255
    return _encode_rgb_png(cw, ch, pixels)


def _normalize_logo_for_dark_ui(raw, ext):
    if Image is not None:
        try:
            img = Image.open(BytesIO(raw))
            has_alpha = img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info)
            if not has_alpha:
                return raw, ext
            rgba = img.convert('RGBA')
            sample = rgba.copy()
            sample.thumbnail((128, 128))
            vis_lums = []
            dark_cnt = 0
            for r, g, b, a in sample.getdata():
                if a >= 48:
                    lum = 0.299 * r + 0.587 * g + 0.114 * b
                    vis_lums.append(lum)
                    if lum < 75:
                        dark_cnt += 1
            if not vis_lums:
                return raw, ext
            avg_lum = sum(vis_lums) / len(vis_lums)
            if avg_lum >= 95 and (dark_cnt / len(vis_lums)) < 0.55:
                return raw, ext

            cw, ch = 480, 270
            canvas = Image.new('RGBA', (cw, ch), (15, 26, 34, 255))
            lw, lh = rgba.size
            if lw <= 0 or lh <= 0:
                return raw, ext
            scale = min(340.0 / lw, 180.0 / lh)
            nw = max(1, int(round(lw * scale)))
            nh = max(1, int(round(lh * scale)))
            resample = Image.Resampling.LANCZOS if hasattr(Image, 'Resampling') else Image.LANCZOS
            logo_resized = rgba.resize((nw, nh), resample)

            bw = min(cw - 48, max(260, nw + 56))
            bh = min(ch - 44, max(140, nh + 36))
            bx0 = (cw - bw) // 2
            by0 = (ch - bh) // 2
            draw = ImageDraw.Draw(canvas)
            draw.rounded_rectangle([bx0, by0, bx0 + bw, by0 + bh], radius=22, fill=(234, 238, 242, 255))
            canvas.alpha_composite(logo_resized, ((cw - nw) // 2, (ch - nh) // 2))

            out = BytesIO()
            canvas.convert('RGB').save(out, format='PNG', optimize=True)
            return out.getvalue(), 'png'
        except Exception:
            pass

    if ext == 'png':
        fixed = _pure_python_fix_dark_png(raw)
        if fixed:
            return fixed, 'png'
    return raw, ext


def atomic(path, data):
    path = Path(path)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def image_type(raw):
    if len(raw) < 32:
        return None
    if raw.startswith(b'\x89PNG\r\n\x1a\n') and raw[12:16] == b'IHDR' and raw.endswith(b'IEND\xaeB\x60\x82'):
        w, h = struct.unpack('>II', raw[16:24])
        if 0 < w <= 4096 and 0 < h <= 4096:
            return 'png'
    if raw.startswith(b'\xff\xd8\xff') and raw.rstrip().endswith(b'\xff\xd9'):
        return 'jpg'
    if raw[:4] == b'RIFF' and raw[8:12] == b'WEBP' and int.from_bytes(raw[4:8], 'little') + 8 == len(raw):
        return 'webp'
    return None


def _is_raster_url(url):
    return web_url(url) and not url.split('?', 1)[0].lower().endswith('.svg')


def _host_blocked(url):
    host = (urlsplit(url).hostname or '').lower()
    with _SSL_LOCK:
        return host in _BAD_SSL_HOSTS


def _try_download_image(url, timeout=4):
    if not _is_raster_url(url) or _host_blocked(url):
        return None, None
    try:
        raw = download(url, limit=3 * 1024 * 1024, timeout=timeout)
        ext = image_type(raw)
        if ext:
            return _normalize_logo_for_dark_ui(raw, ext)
    except OSError as exc:
        if isinstance(exc, ssl.SSLError) or (hasattr(exc, 'reason') and isinstance(exc.reason, ssl.SSLError)):
            host = (urlsplit(url).hostname or '').lower()
            if host:
                with _SSL_LOCK:
                    _BAD_SSL_HOSTS.add(host)
    except ValueError:
        pass
    return None, None


class _ArtHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_artwork_server(art_root, preferred_port=48123):
    """Serve local cached artwork files over http://127.0.0.1:<port>/art/<file> for PVR/Chorus2/Yatse."""
    root_path = Path(os.path.realpath(str(art_root)))
    root_path.mkdir(parents=True, exist_ok=True)
    mimes = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _serve(self, send_body):
            path_only = unquote(self.path.split('?', 1)[0])
            if not path_only.startswith('/art/'):
                self.send_error(404)
                return
            name = os.path.basename(path_only[5:])
            if not name or name.startswith('.'):
                self.send_error(404)
                return
            target = (root_path / name).resolve()
            if target.parent != root_path or not target.is_file():
                self.send_error(404)
                return
            ext = target.suffix.lower()
            if ext not in mimes:
                self.send_error(404)
                return
            try:
                data = target.read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', mimes[ext])
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'public, max-age=86400')
            self.end_headers()
            if send_body:
                self.wfile.write(data)

        def do_GET(self):
            self._serve(True)

        def do_HEAD(self):
            self._serve(False)

    try:
        srv = _ArtHTTPServer(('127.0.0.1', int(preferred_port)), Handler)
    except OSError:
        srv = _ArtHTTPServer(('127.0.0.1', 0), Handler)

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


class Artwork:
    def __init__(self, db, data_dir, fallback):
        self.db = db
        self.root = Path(os.path.realpath(str(Path(data_dir) / 'artwork')))
        self.root.mkdir(parents=True, exist_ok=True)
        self.fallback = fallback

    def hash(self, cid, value):
        return hashlib.sha256(('v3\n' + cid + '\n' + value).encode()).hexdigest()[:32]

    def local(self, cid, urls):
        for url in urls:
            stem = self.hash(cid, url)
            for ext in ('png', 'jpg', 'webp'):
                path = self.root / (stem + '.' + ext)
                if path.is_file() and path.stat().st_size > 32:
                    return str(path)
        return ''

    def get_fast(self, cid, title, primary_logo, cz_logo='', queue_batch=None):
        urls = list(dict.fromkeys(u for u in (primary_logo, cz_logo) if _is_raster_url(u)))
        cached = self.local(cid, urls)
        if cached:
            return cached
        if urls and queue_batch is not None:
            queue_batch.append((cid, json.dumps(urls), int(time.time())))
        try:
            path = self.root / ('fallback-' + self.hash(cid, title) + '.png')
            if not path.is_file():
                atomic(path, placeholder(title))
            return str(path)
        except OSError:
            return self.fallback

    def get_prog_thumb(self, url, fallback_path):
        if not _is_raster_url(url) or 'sms.cz/' in url.lower():
            return fallback_path
        stem = self.hash('__prog__', url)
        for ext in ('png', 'jpg', 'webp'):
            path = self.root / ('prog-' + stem + '.' + ext)
            if path.is_file() and path.stat().st_size > 32:
                return str(path)
        return fallback_path

    def ensure_pvr_logos(self, entries):
        results = {}
        to_download = []
        for cid, title, primary_logo, cz_logo in entries:
            urls = list(dict.fromkeys(u for u in (primary_logo, cz_logo) if _is_raster_url(u)))
            cached = self.local(cid, urls)
            if cached:
                results[cid] = os.path.basename(cached)
            elif urls:
                to_download.append((cid, title, urls))
            else:
                fb = self.root / ('fallback-' + self.hash(cid, title) + '.png')
                if not fb.is_file():
                    atomic(fb, placeholder(title))
                results[cid] = fb.name

        if to_download:
            def fetch_one(item):
                cid, title, urls = item
                for u in urls:
                    raw, ext = _try_download_image(u, timeout=4)
                    if raw and ext:
                        target = self.root / (self.hash(cid, u) + '.' + ext)
                        atomic(target, raw)
                        return cid, target.name
                fb = self.root / ('fallback-' + self.hash(cid, title) + '.png')
                if not fb.is_file():
                    atomic(fb, placeholder(title))
                return cid, fb.name

            with ThreadPoolExecutor(max_workers=8) as pool:
                for cid, fname in pool.map(fetch_one, to_download):
                    results[cid] = fname
        return results

    def flush_queue(self, queue_batch):
        if not queue_batch:
            return
        with self.db.connect() as db:
            db.executemany(
                """INSERT INTO artwork_queue(channel,url,requested,checked) VALUES (?,?,?,0)
                   ON CONFLICT(channel) DO UPDATE SET
                   requested=excluded.requested,
                   checked=CASE WHEN url<>excluded.url THEN 0 ELSE checked END,
                   url=excluded.url""",
                queue_batch,
            )

    def get(self, row):
        cid = row['id']
        title = row['name']
        with self.db.connect() as db:
            x = db.execute('SELECT url FROM cz_logos WHERE channel=?', (cid,)).fetchone()
        cz_logo = x[0] if x else ''
        queue = []
        result = self.get_fast(cid, title, row['logo'], cz_logo, queue)
        if queue:
            self.flush_queue(queue)
        return result

    def process(self, limit=20):
        with self.db.connect() as db:
            rows = db.execute(
                'SELECT * FROM artwork_queue WHERE checked<? ORDER BY requested DESC LIMIT ?',
                (int(time.time()) - 86400, limit),
            ).fetchall()

        def work(row):
            cid = row['channel']
            urls = json.loads(row['url'])
            for url in urls:
                if self.local(cid, [url]):
                    break
                raw, ext = _try_download_image(url, timeout=5)
                if raw and ext:
                    atomic(self.root / (self.hash(cid, url) + '.' + ext), raw)
                    break
            with self.db.connect() as db:
                db.execute('UPDATE artwork_queue SET checked=? WHERE channel=? AND url=?', (int(time.time()), cid, row['url']))

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(work, rows))
        return len(rows)
