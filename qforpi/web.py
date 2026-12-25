"""The control page: a small web server for the home network, behind a password."""
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import secrets
import socket
import threading
import time

from . import HOME, LIB, Failure
from .files import write_file

WEEKS = 30 * 86400
AUTH = HOME + '/auth.json'
TYPES = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.svg': 'image/svg+xml'}


class Auth:
    """The password as a slow hash. Sessions are signed, so they outlast a restart, and
    a new password ends all of them."""

    def __init__(self):
        self.lock = threading.Lock()
        self.wrong = {}     # address: (how often, when)
        self.load()

    def load(self):
        try:
            with open(AUTH, encoding='utf8') as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    @staticmethod
    def slow(password, salt):
        return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()

    def set(self, password):
        if not 8 <= len(password) <= 128:
            raise Failure('shortPassword')
        salt = secrets.token_hex(16)
        self.data = {'salt': salt, 'hash': self.slow(password, salt), 'key': secrets.token_hex(32)}
        write_file(AUTH, json.dumps(self.data))

    def verify(self, password, address):
        now = time.monotonic()
        # One at a time, because each try takes 16 MB.
        with self.lock:
            count, when = self.wrong.get(address, (0, 0))
            if count >= 5 and now - when < 60:
                raise Failure('tooMany')
            if not self.data:
                raise Failure('noPassword')
            if len(password) <= 128 and hmac.compare_digest(self.slow(password, self.data['salt']), self.data['hash']):
                self.wrong.pop(address, None)
                return
            if len(self.wrong) > 1000:
                self.wrong.clear()
            self.wrong[address] = (count % 5 + 1, now)
        raise Failure('wrongPassword')

    def sign(self, text):
        return hmac.new(bytes.fromhex(self.data['key']), text.encode(), hashlib.sha256).hexdigest()

    def session(self):
        until = str(int(time.time()) + WEEKS)
        return until + '.' + self.sign(until)

    def valid(self, token):
        until, _, mark = token.partition('.')
        return bool(self.data) and until.isdigit() and hmac.compare_digest(mark.encode(), self.sign(until).encode()) and time.time() < int(until)


def make_pages():
    """Put the page together from its parts."""
    def read(name):
        with open(LIB + '/web/' + name, encoding='utf8') as f:
            return f.read()

    rows = [line.split('\t') for line in read('labels.tsv').splitlines() if line]
    if any(len(r) != 4 for r in rows):
        raise ValueError('missing translation')
    labels = {r[0]: r[1:] for r in rows}
    if len(labels) != len(rows):
        raise ValueError('duplicate label')
    pages = {'/': read('index.html'), '/style.css': read('style.css'), '/icon.svg': read('icon.svg'),
             '/app.js': read('app.js').replace('__LABELS__', json.dumps(labels, ensure_ascii=False))}
    out = {}
    for path, text in pages.items():
        data = text.encode('utf8')
        kind = TYPES[os.path.splitext(path)[1] or '.html']
        out[path] = data, kind, '"%s"' % hashlib.sha256(data).hexdigest()[:16]
    return out


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version, sys_version = 'QforPi', ''
    timeout = 60

    def log_message(self, *args):
        pass

    def allowed(self):
        """Only the home network, whatever the router lets through."""
        a = ipaddress.ip_address(self.client_address[0].partition('%')[0])
        a = getattr(a, 'ipv4_mapped', None) or a
        shared = a.version == 4 and a in ipaddress.ip_network('100.64.0.0/10')
        return a.is_private or a.is_loopback or a.is_link_local or shared

    def reply(self, status, data=b'', kind='application/json', headers=()):
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode('utf8')
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        for pair in headers or [('Cache-Control', 'no-store')]:
            self.send_header(*pair)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_GET(self):
        if not self.allowed():
            self.close_connection = True
            return self.reply(403)
        page = self.server.pages.get(self.path.partition('?')[0])
        if not page:
            return self.reply(404)
        data, kind, mark = page
        headers = [('Cache-Control', 'no-cache'), ('ETag', mark)]
        if self.headers.get('If-None-Match') == mark:
            return self.reply(304, b'', kind, headers)
        self.reply(200, data, kind, headers)

    do_HEAD = do_GET

    def token(self):
        for part in (self.headers.get('Cookie') or '').split(';'):
            name, _, value = part.strip().partition('=')
            if name == 'qforpi':
                return value
        return ''

    def do_POST(self):
        try:
            size = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            size = -1
        # Only those who are signed in may send much, such as a long list of links. The header
        # keeps other sites from sending requests with the cookie of the user.
        known = self.server.auth.valid(self.token())
        most = 4 << 20 if known else 4096
        if self.allowed() and self.headers.get('X-QforPi') == '1' and not known and self.path != '/api/login':
            self.close_connection = True
            return self.reply(401, {'error': 'login'})
        if not self.allowed() or not 0 <= size <= most or self.headers.get('X-QforPi') != '1':
            self.close_connection = True
            return self.reply(403)
        try:
            request = json.loads(self.rfile.read(size) or b'{}')
            if not isinstance(request, dict):
                raise ValueError
        except ValueError:
            return self.reply(400)
        auth = self.server.auth
        cookie = lambda value, age: [('Cache-Control', 'no-store'), ('Set-Cookie', 'qforpi=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Strict' % (value, age))]
        try:
            if self.path == '/api/login':
                auth.verify(str(request.get('password') or ''), self.client_address[0])
                return self.reply(200, {'ok': True}, headers=cookie(auth.session(), WEEKS))
            if self.path == '/api/logout':
                return self.reply(200, {'ok': True}, headers=cookie('', 0))
            if self.path == '/api/password':
                auth.verify(str(request.get('old') or ''), self.client_address[0])
                auth.set(str(request.get('new') or ''))
                return self.reply(200, {'ok': True}, headers=cookie(auth.session(), WEEKS))
            if self.path != '/api/action':
                return self.reply(404)
            self.reply(200, self.server.api.call(request))
        except Failure as e:
            self.reply(200, {'error': e.key, 'value': e.value})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as e:      # a mistake must not leave the page without an answer
            self.server.api.svc.journal.error('page', e)
            self.reply(200, {'error': 'service', 'value': type(e).__name__})
            if os.environ.get('QFORPI_DEBUG'):
                raise


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    address_family = socket.AF_INET

    def __init__(self, port, api, auth):
        self.api, self.auth, self.pages = api, auth, make_pages()
        super().__init__(('0.0.0.0', port), Handler)

    def process_request(self, request, client_address):
        # Each connection takes a thread. A few open pages need a dozen.
        if threading.active_count() > 80:
            self.shutdown_request(request)
        else:
            super().process_request(request, client_address)

    def handle_error(self, request, client_address):
        if os.environ.get('QFORPI_DEBUG'):
            super().handle_error(request, client_address)


def new_password():
    """Easy to type: no characters that look alike."""
    return ''.join(secrets.choice('abcdefghjkmnpqrstuvwxyz23456789') for _ in range(10))

