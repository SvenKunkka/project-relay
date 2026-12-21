"""Local admin server. It binds to loopback and does not call Feishu."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .errors import PmError

WEB = Path(__file__).resolve().parents[1] / 'web'
FILES = {
    'index.html': 'text/html; charset=utf-8',
    'app.js': 'text/javascript; charset=utf-8',
    'app.css': 'text/css; charset=utf-8',
}
PERSONAS = [
    {'id': 'lin', 'name': '示例甲', 'note': '负责 Cedar 87、Cedar 104 和 Cafe。可看权限内的示例甲厂与示例活动组。'},
    {'id': 'zhou', 'name': '示例乙', 'note': '负责 Grove HE 和 Fern 456。不能切换到权限内项目。'},
    {'id': 'chen', 'name': '示例丙', 'note': '没有工厂、版本或负责项目。'},
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        self.route('GET')

    def do_POST(self):
        self.route('POST')

    def route(self, method):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/') or '/'
        try:
            self._guard_origin()
            if method == 'GET' and path in ('/', '/index.html'):
                return self.file('index.html')
            if method == 'GET' and path[1:] in FILES:
                return self.file(path[1:])
            if method == 'GET' and path == '/api/health':
                return self.respond(200, {
                    'ok': True, 'live_feishu': False, 'outbound': 'off', 'group_history': False,
                })
            if method == 'GET' and path == '/api/gaps':
                return self.respond(200, self.server.service.gaps())
            if method == 'GET' and path == '/api/personas':
                return self.respond(200, {'personas': PERSONAS})
            if method == 'POST' and path == '/api/feishu/event':
                return self.respond(200, self.server.service.accept_event(self.headers, self.raw().decode()))
            if method == 'POST' and path == '/api/session':
                return self.respond(200, self.server.service.login(self.json().get('persona')))
            token = self.bearer()
            service = self.server.service
            query = parse_qs(parsed.query)
            if method == 'GET' and path == '/api/me':
                return self.respond(200, service.me(token))
            if method == 'POST' and path == '/api/scope':
                return self.respond(200, service.set_scope(token, self.json().get('scope')))
            if method == 'POST' and path == '/api/send-grant':
                return self.respond(200, service.set_send_grant(token, bool(self.json().get('enabled'))))
            if method == 'GET' and path == '/api/summary':
                return self.respond(200, service.summary(token))
            if method == 'GET' and path == '/api/projects':
                return self.respond(200, service.projects(token))
            if method == 'GET' and path.startswith('/api/projects/'):
                return self.respond(200, service.project(token, path.split('/')[-1]))
            if method == 'GET' and path.startswith('/api/evidence/'):
                return self.respond(200, service.evidence(token, path.split('/')[-1]))
            if method == 'GET' and path == '/api/board':
                return self.respond(200, service.board(token))
            if method == 'GET' and path == '/api/calendar':
                return self.respond(200, service.calendar(token, query.get('month', ['2026-12'])[0]))
            if method == 'GET' and path == '/api/sources':
                return self.respond(200, service.sources(token))
            if method == 'POST' and path.startswith('/api/sources/') and path.endswith('/map'):
                source_id = path.split('/')[3]
                return self.respond(200, service.update_map(token, source_id, self.json().get('field_map')))
            if method == 'POST' and path == '/api/templates':
                body = self.json()
                return self.respond(200, service.save_template(token, body.get('id'), body.get('label'), body.get('body')))
            if method == 'POST' and path == '/api/sync/sheet':
                body = self.json()
                return self.respond(200, service.sync_sheet(token, body.get('source_id'), body.get('rows'), body.get('revision')))
            if method == 'POST' and path == '/api/sync/snapshot':
                body = self.json()
                return self.respond(200, service.import_snapshot(token, body.get('document'), body.get('fixture')))
            if method == 'POST' and path == '/api/sync/chat':
                body = self.json()
                return self.respond(200, service.sync_chat(token, body.get('chat_id'), body.get('messages')))
            if method == 'POST' and path == '/api/demo/chat-increment':
                return self.respond(200, service.demo_chat_increment(token))
            if method == 'GET' and path == '/api/replies':
                return self.respond(200, service.replies(token))
            if method == 'POST' and path == '/api/ask':
                return self.respond(200, service.ask(token, self.json().get('text', '')))
            if method == 'POST' and path == '/api/ai':
                body = self.json()
                return self.respond(200, service.configure_ai(token, body.get('mode'), body.get('endpoint', '')))
            if method == 'POST' and path == '/api/converse':
                return self.respond(200, service.converse(token, self.json().get('text', '')))
            if method == 'GET' and path == '/api/plans':
                return self.respond(200, service.plans(token))
            if method == 'POST' and path == '/api/follow/preview':
                body = self.json()
                return self.respond(200, service.preview(token, body.get('project_id'), body.get('manual')))
            if method == 'POST' and path == '/api/follow/confirm':
                body = self.json()
                return self.respond(200, service.confirm(token, body.get('preview_id'), body.get('mode', 'copy')))
            if method == 'POST' and path == '/api/follow/tick':
                return self.respond(200, service.tick(token))
            if method == 'POST' and path == '/api/writeback':
                body = self.json()
                return self.respond(200, service.writeback(
                    token, body.get('project_id'), body.get('expected_revision'), body.get('patch') or {}))
            if method == 'POST' and path == '/api/audit/restore':
                body = self.json()
                return self.respond(200, service.restore(token, body.get('audit_id'), body.get('expected_revision')))
            if method == 'GET' and path == '/api/audits':
                return self.respond(200, service.audits(token, query.get('project', [None])[0]))
            if method == 'GET' and path == '/api/logs':
                return self.respond(200, service.logs(token))
            return self.respond(404, {'error': '没有这个页面'})
        except PmError as exc:
            self.respond(exc.status, {'error': exc.message})
        except Exception:
            self.respond(500, {'error': '请求没有完成'})

    def _guard_origin(self):
        origin = self.headers.get('Origin')
        if not origin:
            return
        if origin.startswith('http://127.0.0.1') or origin.startswith('http://localhost'):
            return
        raise PmError(403, '来源不被接受')

    def bearer(self):
        header = self.headers.get('Authorization') or ''
        if not header.startswith('Bearer ') or len(header) < 8:
            raise PmError(401, '请先选择本地预览身份')
        return header[7:].strip()

    def raw(self):
        length = int(self.headers.get('Content-Length') or '0')
        if length < 0 or length > 200000 or self.headers.get('Transfer-Encoding'):
            raise PmError(413, '请求太大')
        return self.rfile.read(length) if length else b''

    def json(self):
        raw = self.raw() or b'{}'
        try:
            data = json.loads(raw.decode())
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise PmError(400, '请求格式不正确') from None
        if not isinstance(data, dict):
            raise PmError(400, '请求格式不正确')
        return data

    def file(self, name):
        target = (WEB / name).resolve()
        if target.parent != WEB.resolve() or name not in FILES:
            return self.respond(404, {'error': '没有这个页面'})
        body = target.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', FILES[name])
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def respond(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)


def serve(path, port=8765, now=None):
    from .clock import wall_now
    from .service import Service
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.service = Service(path, now=now or wall_now)
    return server
