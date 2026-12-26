"""Downloads, either directly or through the node, and checks through a node."""
import collections
import contextlib
import hashlib
import http.client
import ipaddress
import os
import selectors
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit

from . import VERSION, Failure, config

# Services answer clients they know with a list of links.
AGENT = 'v2rayN/7.16.0 QforPi/' + VERSION


class Connection(http.client.HTTPSConnection):
    """HTTPS, optionally through an HTTP proxy that listens on a Unix socket."""

    def __init__(self, host, port, proxy, deadline):
        super().__init__(host, port, timeout=max(0.1, deadline - time.monotonic()), context=ssl.create_default_context())
        self.proxy, self.deadline = proxy, deadline

    def connect(self):
        if not self.proxy:
            # A name often has addresses that do not work from here, IPv6 above all.
            self.timeout = min(self.timeout, 8)
            super().connect()
            return
        raw = socket.socket(socket.AF_UNIX)
        try:
            raw.settimeout(self.timeout)
            raw.connect(self.proxy)
            target = '%s:%d' % ('[%s]' % self.host if ':' in self.host else self.host, self.port)
            raw.sendall(('CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n' % (target, target)).encode())
            head = b''
            while b'\r\n\r\n' not in head:
                part = raw.recv(1)
                if not part or len(head) > 8192:
                    raise OSError('proxy')
                head += part
            if head.split(b' ', 2)[1:2] != [b'200']:
                raise OSError('proxy')
            # Xray accepts at once. Only the handshake shows whether the node answers.
            raw.settimeout(min(self.timeout, 8))
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def once(url, limit, proxy, deadline, save=None):
    """Fetch url. Return the data and the addresses that it was redirected to."""
    hops = []
    for _ in range(6):
        u = urlsplit(url)
        if u.scheme != 'https' or not u.hostname or u.username:
            raise Failure('url')
        if time.monotonic() > deadline:
            raise Failure('fetch')
        c = None
        try:
            c = Connection(u.hostname, u.port or 443, proxy, deadline)
            path = (u.path or '/') + ('?' + u.query if u.query else '')
            c.request('GET', path, headers={'User-Agent': AGENT, 'Accept': '*/*'})
            sock = c.sock
            r = c.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader('Location'):
                url = urljoin(url, r.getheader('Location')).partition('#')[0]
                hops.append(url)
                continue
            if r.status != 200:
                raise Failure('fetch')
            data, size = [], 0
            # Python closes the socket as soon as the last byte has been read.
            while not r.isclosed():
                sock.settimeout(max(0.1, min(20, deadline - time.monotonic())))
                part = r.read1(1 << 16)
                if not part:
                    break
                size += len(part)
                if size > limit:
                    raise Failure('size')
                if time.monotonic() > deadline:
                    raise Failure('fetch')
                if save:
                    save.write(part)
                else:
                    data.append(part)
            if r.length:
                raise Failure('fetch')
            return b''.join(data), hops
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            raise Failure('fetch') from None
        finally:
            if c:
                c.close()
    raise Failure('fetch')


class Route:
    """How downloads leave the Pi. The proxy is a socket that leads to the node, or
    empty while the service is off."""

    def __init__(self, mode, proxy, limit):
        self.mode, self.proxy, self.limit = mode, proxy, limit

    def get(self, url, limit, save=None):
        """In auto mode the node goes first, because it reaches more. But a server that
        moved is the very reason to update a subscription, so a direct try comes next."""
        end = time.monotonic() + self.limit
        if self.mode == 'proxy' and not self.proxy:
            raise Failure('needProxy')
        if self.mode != 'direct' and self.proxy:
            try:
                share = self.limit if self.mode == 'proxy' else self.limit * 0.6
                return once(url, limit, self.proxy, time.monotonic() + share, save)
            except Failure as e:
                if self.mode == 'proxy' or e.key != 'fetch':
                    raise
                if save:
                    save.seek(0)
                    save.truncate()
        return once(url, limit, '', end, save)


def check(path, limit, host='www.google.com'):
    """Open a page of Google through a listener that leads there by way of a node.
    Return the milliseconds, the HTTP status and the TLS version."""
    start = time.monotonic()
    left = lambda: max(0.01, limit - (time.monotonic() - start))
    try:
        with socket.socket(socket.AF_UNIX) as raw:
            raw.settimeout(left())
            raw.connect(path)
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as s:
                s.settimeout(left())
                s.sendall(('GET /generate_204 HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n' % host).encode())
                head = b''
                while b'\r\n' not in head:
                    if len(head) > 8192 or time.monotonic() - start >= limit:
                        raise Failure('check')
                    s.settimeout(left())
                    part = s.recv(1024)
                    if not part:
                        break
                    head += part
                status = head.split(b' ', 2)[1:2]
                if status != [b'204']:
                    raise Failure('check')
                return max(1, int((time.monotonic() - start) * 1000)), 204, s.version()
    except (OSError, ValueError):
        raise Failure('check') from None


QUERY = b'\x51\x50\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x03www\x06google\x03com\x00\x00\x01\x00\x01'


def is_reply(data, number=QUERY[:2]):
    return len(data) >= 12 and data[:2] == number and data[2] & 0x80


def udp_dns(address, tries=2, wait=2.0):
    """Whether any DNS reply comes back in time. Return the last one."""
    family = socket.AF_INET6 if ':' in address[0] else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.settimeout(wait)
        for _ in range(tries):
            try:
                s.sendto(QUERY, address)
                data = s.recv(1500)
                if is_reply(data):
                    return data
            except OSError:
                continue
    return b''


V6_WAIT = 2.0


def has_ipv6(path, wait=V6_WAIT):
    """One answer from any of the public resolvers proves the node can reach IPv6."""
    return tcp_dns(*config.ipv6_names(path), wait=wait)


def tcp_dns(*paths, wait=V6_WAIT):
    """Race the given TCP DNS tunnels under one deadline. Xray accepts locally even
    when the node has no IPv6, so wait for a complete reply to our question."""
    end = time.monotonic() + wait
    query = os.urandom(2) + QUERY[2:]
    with contextlib.ExitStack() as sockets, selectors.DefaultSelector() as ready:
        for target in paths:
            with contextlib.suppress(OSError):
                s = sockets.enter_context(socket.socket(socket.AF_UNIX))
                s.setblocking(False)
                s.connect(target)
                s.sendall(len(query).to_bytes(2, 'big') + query)
                ready.register(s, selectors.EVENT_READ, bytearray())
        while ready.get_map() and time.monotonic() < end:
            for key, _ in ready.select(end - time.monotonic()):
                s, data = key.fileobj, key.data
                try:
                    part = s.recv(4096)
                except OSError:
                    part = b''
                if not part:
                    ready.unregister(s)
                    continue
                data.extend(part)
                size = 2 + int.from_bytes(data[:2], 'big')
                if len(data) < size:
                    continue
                ready.unregister(s)
                reply = data[2:size]
                if is_reply(reply, query[:2]) and reply[4:6] == query[4:6] and reply[12:len(query)] == query[12:]:
                    return True
    return False


def lookups(names, server, most=32, wait=1.5, tries=2, port=53):
    """Ask one DNS server for the addresses of names, with no more than so many questions
    open at a time. Yield each name with its addresses, IPv4 first, and the seconds that
    they are good for. The addresses are None if the server did not answer. One that is
    silent from the start is not asked any further, and nothing is said about the names
    that did not get their turn."""
    waiting, results, heard, start = collections.deque(), {}, False, time.monotonic()
    for name in names:
        try:
            labels = b''.join(bytes([len(p)]) + p for p in name.encode('ascii').split(b'.')) + b'\0'
        except (UnicodeError, ValueError):
            yield name, [], 0
            continue
        results[name] = {}
        waiting.extend((name, kind, labels, tries) for kind in (1, 28))
    asked = {}      # number of the question: what it was, and until when to wait
    family = socket.AF_INET6 if ':' in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.connect((server, port))
        while waiting or asked:
            now, finished = time.monotonic(), []
            while waiting and len(asked) < most:
                question = waiting.popleft()
                number = os.urandom(2)
                while number in asked:
                    number = os.urandom(2)
                asked[number] = question, now + wait
                with contextlib.suppress(OSError):      # which counts as no answer
                    s.send(number + b'\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00' + question[2] + bytes([0, question[1], 0, 1]))
            s.settimeout(max(0.01, min(until for _, until in asked.values()) - now))
            try:
                reply = s.recv(4096)
                # The server repeats the question.
                question = asked.get(reply[:2], ((None,) * 4, 0))[0]
                if question[2] and is_reply(reply, reply[:2]) and reply[12:12 + len(question[2])].lower() == question[2].lower():
                    del asked[reply[:2]]
                    heard = True
                    finished.append((question, records(reply, question[1])))
            except OSError:
                pass
            now = time.monotonic()
            for number in [k for k, (_, until) in asked.items() if until <= now]:
                question = asked.pop(number)[0]
                if question[3] > 1:
                    waiting.append((*question[:3], question[3] - 1))
                else:
                    finished.append((question, None))
            if not heard and now - start >= tries * wait:
                left = {name for name, _, _, left in waiting if left == tries}
                for name in results:
                    if name not in left:
                        yield name, None, 0
                return
            for (name, kind, _, _), found in finished:
                parts = results[name]
                parts[kind] = found
                if len(parts) == 2:
                    every = [pair for k in (1, 28) for pair in parts[k] or ()]
                    silent = parts[1] is None and not every
                    yield name, None if silent else [ip for ip, _ in every], min((seconds for _, seconds in every), default=0)


def records(reply, wanted=1):
    """The addresses in a DNS reply with their seconds: IPv4 for the type 1, IPv6 for 28."""
    found, pos = [], 12
    try:
        questions, answers = int.from_bytes(reply[4:6], 'big'), int.from_bytes(reply[6:8], 'big')

        def skip(pos):
            while reply[pos]:
                if reply[pos] & 0xC0:
                    return pos + 2
                pos += reply[pos] + 1
            return pos + 1

        for _ in range(questions):
            pos = skip(pos) + 4
        for _ in range(answers):
            pos = skip(pos)
            kind, size = int.from_bytes(reply[pos:pos + 2], 'big'), int.from_bytes(reply[pos + 8:pos + 10], 'big')
            if kind == wanted and size == {1: 4, 28: 16}[wanted] and pos + 10 + size <= len(reply):
                found.append((str(ipaddress.ip_address(reply[pos + 10:pos + 10 + size])), int.from_bytes(reply[pos + 4:pos + 8], 'big')))
            pos += 10 + size
    except IndexError:
        pass
    return found


def addresses(reply, wanted=1):
    return [ip for ip, _ in records(reply, wanted)]


def certificate(host, port, name):
    """The SHA-256 of the certificate that a server shows, without checking it."""
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), 6) as raw:
            with context.wrap_socket(raw, server_hostname=name or None) as s:
                return hashlib.sha256(s.getpeercert(True)).hexdigest()
    except (OSError, ValueError):
        raise Failure('noCert') from None
