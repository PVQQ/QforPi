"""Hands out addresses, with this Pi as the gateway and the DNS server.

For homes where the router cannot be told to name another gateway. The DHCP server of
the router has to be off, because devices take whatever answer comes first."""
import contextlib
import ipaddress
import json
import secrets
import socket
import struct
import threading
import time

from . import HOME, Failure, system
from .files import write_file

COOKIE = b'\x63\x82\x53\x63'
DISCOVER, OFFER, REQUEST, DECLINE, ACK, NAK, RELEASE, INFORM = range(1, 9)
# Short, so that devices notice soon when the router takes over again.
LEASE = 7200
MOST = 1024
EVERYONE = b'\xff' * 6


def options(data):
    """The options of a message. One that comes twice is a long one in parts."""
    out, at = {}, 0
    while at < len(data) and data[at] != 255:
        if data[at] == 0:
            at += 1
            continue
        if at + 1 >= len(data) or at + 2 + data[at + 1] > len(data):
            break
        out[data[at]] = out.get(data[at], b'') + data[at + 2:at + 2 + data[at + 1]]
        at += 2 + data[at + 1]
    return out


def parse(data):
    """Read a message from a client or a server, or return nothing."""
    if len(data) < 240 or data[1:3] != b'\x01\x06' or data[236:240] != COOKIE:
        return None
    opts = options(data[240:])
    if len(opts.get(53, b'')) != 1:
        return None
    address = lambda raw: str(ipaddress.IPv4Address(raw)) if len(raw) == 4 and any(raw) else ''
    host = opts.get(12, b'').decode('utf8', 'replace').strip('\0 ')[:32]
    return {'reply': data[0] == 2, 'xid': data[4:8], 'flags': data[10:12], 'client': address(data[12:16]), 'yours': address(data[16:20]),
            'relay': address(data[24:28]), 'mac': data[28:34].hex(':'), 'kind': opts[53][0], 'wanted': address(opts.get(50, b'')),
            'server': address(opts.get(54, b'')), 'host': host if host.isprintable() else ''}


def message(op, xid, flags, mac, opts, client='', yours='', server=''):
    packed = lambda ip: ipaddress.IPv4Address(ip or '0.0.0.0').packed
    data = struct.pack('!BBBB4sH2s', op, 1, 6, 0, xid, 0, flags) + packed(client) + packed(yours) + packed(server) + bytes(4)
    data += bytes.fromhex(mac.replace(':', '')) + bytes(10 + 64 + 128) + COOKIE
    data += b''.join(bytes([k, len(v)]) + v for k, v in opts) + b'\xff'
    return data.ljust(300, b'\0')


def pool(net, first='', last=''):
    """The range to choose from. By default .100 to .199, or what a small network has."""
    lan = ipaddress.ip_network(net.lan)
    if first or last:
        try:
            a, b = ipaddress.IPv4Address(first), ipaddress.IPv4Address(last)
        except ValueError:
            raise Failure('dhcpRange') from None
        if a not in lan or b not in lan or not 0 <= int(b) - int(a) < MOST or a == lan.network_address or b == lan.broadcast_address:
            raise Failure('dhcpRange')
        return a, b
    if lan.prefixlen <= 24:
        base = int(ipaddress.IPv4Address(net.addr)) & 0xFFFFFF00
        return ipaddress.IPv4Address(base + 100), ipaddress.IPv4Address(base + 199)
    if lan.prefixlen > 29:
        raise Failure('dhcpRange')
    return lan.network_address + 2, lan.broadcast_address - 1


# --------------------------------------------------------- looking at the network

def only_replies(s):
    """Let the kernel drop all but UDP to port 68, as this device carries all traffic."""
    code = [(0x28, 0, 0, 12), (0x15, 0, 8, 0x0800), (0x30, 0, 0, 23), (0x15, 0, 6, 17), (0x28, 0, 0, 20), (0x45, 4, 0, 0x1FFF),
            (0xB1, 0, 0, 14), (0x48, 0, 0, 16), (0x15, 0, 1, 68), (0x06, 0, 0, 0x40000), (0x06, 0, 0, 0)]
    program = b''.join(struct.pack('HBBI', *line) for line in code)
    import ctypes
    buffer = ctypes.create_string_buffer(program)
    s.setsockopt(socket.SOL_SOCKET, 26, struct.pack('HL', len(code), ctypes.addressof(buffer)))


def others(net, wait=6):
    """Ask who else hands out addresses here. Return the address of another server. Many
    routers look for three seconds whether an address is free before they offer it."""
    mac, xid = net.mac, secrets.token_bytes(4)
    body = message(1, xid, b'\x80\x00', mac, [(53, bytes([DISCOVER])), (55, bytes([1, 3, 6]))])
    udp = struct.pack('!HHHH', 68, 67, 8 + len(body), 0) + body
    head = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, bytes(4), b'\xff' * 4)
    head = head[:10] + struct.pack('!H', checksum(head)) + head[12:]
    frame = EVERYONE + bytes.fromhex(mac.replace(':', '')) + b'\x08\x00' + head + udp
    try:
        with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0800)) as s:
            only_replies(s)
            s.bind((net.dev, 0x0800))
            end, again = time.monotonic() + wait, 0
            while time.monotonic() < end:
                if time.monotonic() >= again:
                    again = time.monotonic() + wait / 3
                    s.send(frame)
                s.settimeout(max(0.01, min(end, again) - time.monotonic()))
                try:
                    data = s.recv(2048)[14:]
                except socket.timeout:
                    continue
                size = (data[0] & 15) * 4
                m = parse(data[size + 8:])
                source = str(ipaddress.IPv4Address(data[12:16]))
                if m and m['reply'] and m['xid'] == xid and m['kind'] == OFFER and source != net.addr and m['server'] != net.addr:
                    return m['server'] or source
    except (OSError, IndexError, ValueError):
        pass
    return ''


def checksum(data):
    total = sum(struct.unpack('!%dH' % (len(data) // 2), data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def holders(net, wanted, wait=1.0):
    """Ask who uses these addresses. Return {address: MAC} of those who answer. With only
    one address in question, the first answer is enough."""
    own = bytes.fromhex(net.mac.replace(':', ''))
    ask = lambda ip: EVERYONE + own + b'\x08\x06' + struct.pack('!HHBBH', 1, 0x0800, 6, 4, 1) + own + ipaddress.IPv4Address(net.addr).packed + bytes(6) + ip
    waiting, found = {ipaddress.IPv4Address(ip).packed for ip in wanted}, {}
    try:
        with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806)) as s:
            s.bind((net.dev, 0x0806))
            end, again = time.monotonic() + wait, 0
            while waiting and time.monotonic() < end:
                if time.monotonic() >= again:
                    # A phone that sleeps may miss the first one.
                    again = time.monotonic() + wait / 2
                    for ip in waiting:
                        s.send(ask(ip))
                s.settimeout(max(0.01, min(end, again) - time.monotonic()))
                try:
                    data = s.recv(100)[14:]
                except socket.timeout:
                    continue
                if data[6:8] == b'\x00\x02' and data[14:18] in waiting and data[8:14] != own:
                    waiting.discard(data[14:18])
                    found[str(ipaddress.IPv4Address(data[14:18]))] = data[8:14].hex(':')
    except (OSError, ValueError):
        pass
    return found


# ------------------------------------------------------------------- the server

class Server:
    def __init__(self, failed=lambda e: None):
        self.failed = failed
        self.path = HOME + '/leases.json'
        self.lock = threading.Lock()
        self.net = self.range = self.socket = self.thread = None
        self.want = None
        self.error = self.other = ''
        self.busy = {}          # address that a device uses without a lease: (MAC, until when)
        self.offered = {}       # address: (MAC, until when it waits for an answer)
        self.leases = clean(system.read(self.path))
        self.until = {mac: time.monotonic() + LEASE for mac in self.leases}

    def follow(self, net, settings):
        """Run as the settings say, on the network as it is now."""
        want = (net.dev, net.addr, net.prefix, net.router, net.mac, settings['from'], settings['to']) if settings['on'] else None
        if want == self.want and (not want or self.thread and self.thread.is_alive()):
            return False
        before = self.running
        self.stop()
        self.want = want
        if want:
            try:
                self.range = pool(net, settings['from'], settings['to'])
                self.net, self.socket = net, listen(net.dev)
                self.error = ''
            except Failure as e:
                self.error, self.want = e.key, None
                return before
            self.thread = threading.Thread(target=self.serve, args=(self.socket,), daemon=True)
            self.thread.start()
        return True

    def stop(self):
        s, self.socket = self.socket, None
        if s:
            with contextlib.suppress(OSError):
                s.close()
        if self.thread:
            self.thread.join(3)
        self.thread, self.other, self.error = None, '', ''

    @property
    def running(self):
        return bool(self.socket)

    def serve(self, s):
        # Devices that already have an address may not ask for a long time.
        first, last = map(int, self.range)
        until = time.monotonic() + LEASE
        found = holders(self.net, [str(ipaddress.IPv4Address(i)) for i in range(first, last + 1)], 2)
        leased, speakers = {v['ip'] for v in self.leases.values()}, list(found.values())
        for ip, mac in found.items():
            # One that answers for several addresses speaks for others, as repeaters do.
            if ip not in leased or speakers.count(mac) == 1:
                self.busy[ip] = mac, until
        while self.socket is s:
            try:
                data = s.recv(2048)
            except socket.timeout:
                continue
            except OSError as e:
                if self.socket is s:
                    self.failed(e)
                    time.sleep(1)
                    continue
                return
            try:
                m = parse(data)
                if m and not m['reply'] and not m['relay']:
                    reply = self.answer(m)
                    if reply:
                        s.sendto(reply, (m['client'] if m['client'] and m['kind'] != DISCOVER and reply[242] != NAK else '255.255.255.255', 68))
            except (OSError, ValueError, IndexError, Failure) as e:
                self.failed(e)

    def answer(self, m):
        mac, kind, own = m['mac'], m['kind'], self.net.addr
        if kind == DISCOVER:
            ip = self.choose(mac, m['wanted'])
            if ip:
                self.offered[ip] = mac, time.monotonic() + 30
            return self.reply(OFFER, m, ip) if ip else None
        if kind == REQUEST:
            if m['server'] and m['server'] != own:
                return None     # it has taken the offer of another server
            ip = m['wanted'] or m['client']
            using = ip and ip == m['client'] and ip == self.leases.get(mac, {}).get('ip') and self.usable(ip)
            if using or ip and self.choose(mac, ip, True) == ip:
                self.grant(mac, ip, m['host'])
                self.offered.pop(ip, None)
                return self.reply(ACK, m, ip)
            return self.reply(NAK, m, '')
        if kind == DECLINE and m['wanted'] and self.leases.get(mac, {}).get('ip') == m['wanted']:
            # Another device uses the address without having asked for it.
            with self.lock:
                self.busy[m['wanted']] = '', time.monotonic() + 3600
                del self.leases[mac]
                self.save()
        if kind == RELEASE and mac in self.until:
            self.until[mac] = 0
        if kind == INFORM and m['client']:
            return self.reply(ACK, m, '')
        return None

    def usable(self, ip):
        a, lan = ipaddress.IPv4Address(ip), ipaddress.ip_network(self.net.lan)
        return a in lan and ip not in (self.net.addr, self.net.router, str(lan.network_address), str(lan.broadcast_address))

    def choose(self, mac, wanted, only=False):
        """Find an address for a device: the one that it had, the one that it asks for, a
        new one, or the one that has been free for the longest time."""
        now = time.monotonic()
        with self.lock:
            had = self.leases.get(mac, {}).get('ip', '')
            owner = {v['ip']: m for m, v in self.leases.items()}
            busy = {ip for ip, (who, until) in self.busy.items() if until > now and who != mac}
        if had and self.usable(had) and had not in busy and owner.get(had) == mac:
            return had
        self.offered = {ip: v for ip, v in self.offered.items() if v[1] > now}
        free = lambda ip: (self.usable(ip) and ip not in busy and self.offered.get(ip, (mac,))[0] == mac and
                           (ip not in owner or self.until.get(owner[ip], 0) < now))
        first, last = map(int, self.range)
        every = [str(ipaddress.IPv4Address(i)) for i in range(first, last + 1)]
        order = [wanted] if wanted else []
        if not only:
            order += [ip for ip in every if ip not in owner]
            order += sorted((ip for ip in every if ip in owner), key=lambda ip: self.until.get(owner[ip], 0))
        order = [ip for ip in order if free(ip)]
        if order and not only:
            # The Pi has met others on the network that may be asleep. Theirs come last.
            met = system.neighbours(self.net)
            order.sort(key=lambda ip: ip != wanted and met.get(ip, mac) != mac)
        for ip in order:
            if ip in self.offered:
                return ip
            who = holders(self.net, [ip]).get(ip, mac)
            if who == mac:
                return ip
            with self.lock:
                self.busy[ip] = who, time.monotonic() + 3600
            if time.monotonic() - now > 4:
                break           # the device will ask again
        return ''

    def grant(self, mac, ip, host):
        with self.lock:
            old = self.leases.get(mac)
            new = {'ip': ip, 'host': host or (old or {}).get('host', '')}
            self.until[mac] = time.monotonic() + LEASE
            if new == old:
                return
            for m in [m for m, v in self.leases.items() if v['ip'] == ip and m != mac]:
                del self.leases[m]
            self.leases[mac] = new
            while len(self.leases) > MOST:
                del self.leases[min(self.leases, key=lambda m: self.until.get(m, 0))]
            self.save()

    def save(self):
        try:
            write_file(self.path, json.dumps(self.leases))
        except Failure as e:
            self.failed(e)

    def reply(self, kind, m, ip):
        packed = lambda a: ipaddress.IPv4Address(a).packed
        own, lan = packed(self.net.addr), ipaddress.ip_network(self.net.lan)
        opts = [(53, bytes([kind])), (54, own)]
        if kind != NAK:
            seconds = [(51, LEASE), (58, LEASE // 2), (59, LEASE * 7 // 8)] if ip else []
            opts += [(k, struct.pack('!I', v)) for k, v in seconds]
            opts += [(1, lan.netmask.packed), (28, lan.broadcast_address.packed), (3, own), (6, own)]
        return message(2, m['xid'], m['flags'], m['mac'], opts, m['client'] if kind == ACK else '', ip, self.net.addr)


def listen(dev):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, dev.encode() + b'\0')
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(1)
        s.bind(('', 67))
        return s
    except OSError:
        s.close()
        raise Failure('dhcpBusy') from None


def clean(text):
    """The saved leases, or none."""
    try:
        found = json.loads(text or '{}')
        return {mac: {'ip': str(ipaddress.IPv4Address(v['ip'])), 'host': str(v.get('host') or '')[:32]} for mac, v in found.items()
                if len(mac) == 17 and bytes.fromhex(mac.replace(':', ''))}
    except (ValueError, TypeError, KeyError, AttributeError):
        return {}


def check(values, net):
    """Return clean settings, or raise."""
    on, first, last = values.get('on') is True, str(values.get('from') or '').strip(), str(values.get('to') or '').strip()
    if not net and on:
        raise Failure('waiting')
    try:
        if net:
            pool(net, first, last)
    except Failure:
        if on:
            raise
        # Turning it off has to work even after the network has changed.
        first = last = ''
    return {'on': on, 'from': first, 'to': last}


def ready(net):
    """Raise if handing out addresses would cause trouble here."""
    if not net:
        raise Failure('waiting')
    if system.borrowed(net):
        raise Failure('dhcpDynamic', net.addr)
    other = others(net)
    if other:
        raise Failure('dhcpOther', other)
