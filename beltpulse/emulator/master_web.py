"""HTTP front end for the ConveyorGuard × BeltPulse master dashboard (loopback only)."""
import json
import re
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .auth import Auth
from .master import EVIDENCE_KINDS

STATIC = Path(__file__).with_name('static')
PAGES = {'/': 'live.html', '/model': 'model.html', '/plc': 'plc.html'}
ASSETS = {'/assets/common.css': ('common.css', 'text/css; charset=utf-8'),
          '/assets/common.js': ('common.js', 'text/javascript; charset=utf-8'),
          '/assets/advait-mark.webp': ('advait-mark.webp', 'image/webp'),
          '/assets/advait-mark-light.png': ('advait-mark-light.png', 'image/png')}
EVIDENCE = re.compile(r'^/api/evidence/(\d+-\d+)/(' + '|'.join(EVIDENCE_KINDS) + r')\.jpg$')
FIGURE = re.compile(r'^/api/figure/([\w.-]+\.png)$')


# Detail that only a signed-in Advait user may read: the PLC register map, Modbus trace and gateway journal.
PRIVATE_STATE = ('registers', 'journal')
PRIVATE_SITE = ('plc', 'routes')


def create_server(master, port=8081, figures=None, *, bind='127.0.0.1', return_url=None, auth=None,
                  public_origins=()):
    auth = auth or Auth()
    origins = set()
    for origin in public_origins:
        url = urlsplit(origin)
        if url.scheme not in ('http', 'https') or not url.hostname or url.username is not None \
                or url.path not in ('', '/') or url.query or url.fragment:
            raise ValueError('Public origin must be an absolute HTTP(S) origin such as https://example.com')
        origins.add((url.netloc, f'{url.scheme}://{url.netloc}'))
    figures_allowed = set(master.model_info.get('figures', []))
    return_meta = ''
    if return_url:
        url = urlsplit(return_url)
        if url.scheme not in ('http', 'https') or not url.hostname or url.username is not None:
            raise ValueError('BeltPulse return URL must be an absolute HTTP(S) URL without credentials')
        return_meta = f'<meta name="beltpulse-return-url" content="{escape(return_url, quote=True)}">'

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, mime='application/json', filename=None):
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if filename:
                self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def obj(self, status, body, filename=None):
            self.reply(status, json.dumps(body, indent=1, default=str).encode(), filename=filename)

        def local(self):
            p = self.server.server_port
            hosts = {f'127.0.0.1:{p}', f'localhost:{p}', *(h for h, _ in origins)}
            allowed = {f'http://127.0.0.1:{p}', f'http://localhost:{p}', *(o for _, o in origins)}
            return self.headers.get('Host') in hosts and self.headers.get('Origin') in (None, *allowed)

        def user(self):
            header = self.headers.get('Authorization') or ''
            return auth.verify(header[7:].strip()) if header.startswith('Bearer ') else None

        def guard(self):
            """True when the caller is a signed-in Advait user; otherwise replies 401/503 and returns False."""
            if not auth.enabled:
                self.obj(503, {'error': 'Sign-in is not configured for this deployment', 'configured': False})
                return False
            if self.user() is None:
                self.obj(401, {'error': 'Sign in with your MineIntelligence account to open this page',
                               'configured': True})
                return False
            return True

        def do_GET(self):
            if not self.local():
                return self.obj(403, {'error': 'Local access only'})
            path = urlsplit(self.path).path
            try:
                if path in PAGES:
                    page = (STATIC / PAGES[path]).read_bytes()
                    if return_meta:
                        page = page.replace(b'<head>', b'<head>\n' + return_meta.encode(), 1)
                    return self.reply(200, page, 'text/html; charset=utf-8')
                if path in ASSETS:
                    name, mime = ASSETS[path]
                    return self.reply(200, (STATIC / name).read_bytes(), mime)
                if path == '/api/auth/session':
                    if not self.guard():
                        return
                    return self.obj(200, {'user': self.user()})
                if path == '/api/state':
                    state = master.snapshot()
                    if not (auth.enabled and self.user() is not None):
                        state = {k: v for k, v in state.items() if k not in PRIVATE_STATE}
                        if state.get('latest'):
                            state['latest'] = {k: v for k, v in state['latest'].items() if k != 'trace'}
                    return self.obj(200, state)
                if path == '/api/site':
                    site = master.site.describe()
                    if not (auth.enabled and self.user() is not None):
                        site = {k: v for k, v in site.items() if k not in PRIVATE_SITE}
                    return self.obj(200, site)
                if path == '/api/model':
                    if not self.guard():
                        return
                    return self.obj(200, master.model_info)
                if path == '/api/report':
                    return self.obj(200, master.report(), 'conveyorguard-beltpulse-evidence.json')
                if path == '/api/recording.mp4':
                    return self.recording()
                if path == '/api/video.mjpg':
                    return self.stream()
                if path == '/api/frame.jpg':
                    jpeg = master.last_jpeg()
                    return self.reply(200, jpeg, 'image/jpeg') if jpeg else self.obj(404, {'error': 'No scored frame'})
                match = EVIDENCE.match(path)
                if match:
                    data = master.evidence_image(match[1], match[2])
                    return self.reply(200, data, 'image/jpeg') if data else self.obj(404, {'error': 'No evidence'})
                match = FIGURE.match(path)
                if match and figures and match[1] in figures_allowed:
                    if not self.guard():
                        return
                    return self.reply(200, (Path(figures) / match[1]).read_bytes(), 'image/png')
                self.obj(404, {'error': 'Not found'})
            except (ValueError, KeyError, OSError, RuntimeError) as exc:
                self.obj(400, {'error': str(exc)})

        def recording(self):
            runner = master.runner
            if not runner or not getattr(runner, 'replay', False):
                return self.obj(404, {'error': 'No recording configured'})
            path = Path(getattr(runner, 'playback_source', runner.source))
            size = path.stat().st_size
            start, end = 0, size - 1
            header = self.headers.get('Range')
            if header:
                match = re.fullmatch(r'bytes=(\d*)-(\d*)', header.strip())
                if not match or not any(match.groups()):
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                first, last = match.groups()
                if first:
                    start, end = int(first), min(int(last), end) if last else end
                else:
                    start = max(0, size - int(last))
                if start > end:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
            self.send_response(206 if header else 200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(end - start + 1))
            if header:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            with path.open('rb') as video:
                video.seek(start)
                remaining = end - start + 1
                try:
                    while remaining:
                        chunk = video.read(min(remaining, 256 * 1024))
                        if not chunk:
                            raise OSError('Recording changed during transfer')
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def stream(self):
            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            seq = -1
            try:
                while not master.closing.is_set():
                    jpeg, new = master.next_jpeg(seq)
                    if jpeg is None:
                        continue
                    seq = new
                    self.wfile.write(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: '
                                     + str(len(jpeg)).encode() + b'\r\n\r\n' + jpeg + b'\r\n')
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_POST(self):
            if not self.local():
                return self.obj(403, {'error': 'Local access only'})
            try:
                n = int(self.headers.get('Content-Length', '0'))
                if self.headers.get('Content-Type') != 'application/json' or not 1 <= n <= 4096:
                    raise ValueError('Invalid request')
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict):
                    raise ValueError('Invalid request')
                if self.path in ('/api/auth/login', '/api/auth/refresh'):
                    if not auth.enabled:
                        return self.obj(503, {'error': 'Sign-in is not configured for this deployment'})
                    if self.path.endswith('login'):
                        fields = ('email', 'password')
                        call = auth.login
                    else:
                        fields, call = ('refreshToken',), auth.refresh
                    if not all(isinstance(body.get(f), str) and 0 < len(body[f]) <= 512 for f in fields):
                        raise ValueError('Invalid request')
                    status, payload = call({f: body[f] for f in fields})
                    return self.obj(status, payload)
                if self.path == '/api/start':
                    master.start(body.get('speed'))
                    return self.obj(202, {'status': 'STARTING'})
                if self.path == '/api/clear':
                    return self.obj(200, master.clear())
                if self.path == '/api/stop':
                    master.stop_event.set()
                    return self.obj(202, {'status': 'STOP REQUESTED'})
                if self.path == '/api/ack':
                    return self.obj(200, master.acknowledge_incident(body['event_key']))
                if self.path == '/api/remove':
                    return self.obj(200, master.confirm_removal(body['event_key']))
                if self.path == '/api/reconcile':
                    if not self.guard():
                        return
                    return self.obj(200, master.reconcile(master.belt))
                self.obj(404, {'error': 'Not found'})
            except (KeyError, ValueError, RuntimeError, OSError, TypeError) as exc:
                self.obj(400, {'error': str(exc)})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((bind, port), Handler)
    server.daemon_threads = True
    return server
