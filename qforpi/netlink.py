"""Asks the kernel directly, instead of starting ip or nft every few seconds.

On a small Pi those programs would be most of the work of a gateway that has nothing
to do. The kernel also tells when somebody has changed the network."""
import errno
import ipaddress
import select
import socket
import struct

ROUTE, NETFILTER = 0, 12
INET = 1                            # the family of our tables
TABLES, ELEMENTS = 10 << 8 | 1, 10 << 8 | 13        # questions to nftables
NEIGHBOURS = 30                                     # and to the network
NO_ARP = 0x40
DUMP, INTERRUPTED = 0x301, 0x10
# Links, addresses, routes and policy rules
GROUPS = sum(1 << (n - 1) for n in (1, 5, 7, 8, 9, 11, 19))


def attributes(data):
    """Yield the type and the value of each attribute."""
    at = 0
    while at + 4 <= len(data):
        size, kind = struct.unpack_from('=HH', data, at)
        if size < 4:
            return
        yield kind & 0x3FFF, data[at + 4:at + size]
        at += size + 3 & ~3


def text(kind, value):
    data = value.encode() + b'\0'
    return struct.pack('=HH', 4 + len(data), kind) + data + bytes(-len(data) % 4)


def ask(protocol, kind, body):
    """Return what the kernel lists as the answer to a question."""
    out = []
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, protocol) as s:
        s.settimeout(5)
        s.send(struct.pack('=IHHII', 16 + len(body), kind, DUMP, 1, 0) + body)
        while True:
            data, at = s.recv(1 << 17), 0
            while at + 16 <= len(data):
                size, reply, flags = struct.unpack_from('=IHH', data, at)
                if flags & INTERRUPTED:
                    raise InterruptedError(errno.EINTR, 'changed meanwhile')
                if reply == 3:
                    return out
                if reply == 2:
                    raise OSError(-struct.unpack_from('=i', data, at + 16)[0], 'netlink')
                out.append(data[at + 16:at + size])
                at += size + 3 & ~3


def patiently(*question):
    for _ in range(4):
        try:
            return ask(*question)
        except InterruptedError:
            continue
    raise OSError(errno.EBUSY, 'netlink')


def nftables(kind, body=b''):
    header = struct.pack('!BBH', INET, 0, 0)
    return [dict(attributes(entry[4:])) for entry in patiently(NETFILTER, kind, header + body)]


def tables():
    """Our kind of tables, with the number that the kernel has given to each of them. A
    table that was made anew has another one."""
    found = {}
    for parts in nftables(TABLES):
        found[bytes(parts[1]).rstrip(b'\0').decode()] = int.from_bytes(parts.get(4, b''), 'big')
    return found


def read_key(data, parts):
    """A part of a key takes 4 bytes, or a multiple of that. parts has a letter for each:
    m for a MAC address, p for a port, 4 and 6 for addresses."""
    out, at = [], 0
    for part in parts:
        size = {'m': 6, 'p': 2, '4': 4, '6': 16}[part]
        value = data[at:at + size]
        out.append(value.hex(':') if part == 'm' else int.from_bytes(value, 'big') if part == 'p' else str(ipaddress.ip_address(value)))
        at += size + 3 & ~3
    return tuple(out) if len(out) > 1 else out[0]


def elements(table, name, parts):
    """Return {element: bytes that were counted} of a set."""
    found = {}
    for reply in nftables(ELEMENTS, text(1, table) + text(2, name)):
        for _, element in attributes(reply.get(3, b'')):
            fields = dict(attributes(element))
            key = dict(attributes(fields.get(1, b''))).get(1)
            if key is None:
                continue
            count = 0
            expression = dict(attributes(fields.get(7, b'')))
            if expression.get(1, b'').rstrip(b'\0') == b'counter':
                count = int.from_bytes(dict(attributes(expression.get(2, b''))).get(1, b''), 'big')
            found[read_key(key, parts)] = count
    return found


def neighbours(dev):
    """Which MAC address each address on a network belongs to."""
    found, index = {}, socket.if_nametoindex(dev)
    for entry in patiently(ROUTE, NEIGHBOURS, bytes(12)):
        _, link, state = struct.unpack_from('=B3xiH', entry)
        parts = dict(attributes(entry[12:]))
        if link == index and not state & NO_ARP and len(parts.get(2, b'')) == 6 and len(parts.get(1, b'')) in (4, 16):
            found[str(ipaddress.ip_address(parts[1]))] = parts[2].hex(':')
    return found


class Watch:
    """Hears of every change to the network. It does not listen to nftables. That would
    make the kernel write a message for each address in every set that somebody loads,
    which takes 90 MB for the addresses of the mainland alone."""

    def __init__(self):
        self.addresses = {}
        self.socket = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_NONBLOCK, ROUTE)
        self.socket.bind((0, GROUPS))

    def wait(self, limit=None):
        """Return whether something has changed. What exactly does not matter."""
        changed = False
        for _ in range(10000 if select.select([self.socket], [], [], limit)[0] else 0):
            try:
                data = self.socket.recv(1 << 16)
            except BlockingIOError:
                break
            except OSError:
                data = b''      # more has changed than fits
            changed = not self.repeated(data) or changed
        return changed

    def repeated(self, data):
        """Whether this only gives an address more time, as each announcement of the router
        does for IPv6."""
        if len(data) < 24 or struct.unpack_from('=IH', data)[1] not in (20, 21):
            return False
        size, kind = struct.unpack_from('=IH', data)
        parts = dict(attributes(data[24:size]))
        key = data[16:17] + data[20:24] + parts.get(1, b'')
        if kind == 21:
            self.addresses.pop(key, None)
            return False
        now = data[18:19], parts.get(8)
        same = self.addresses.get(key) == now
        self.addresses[key] = now
        return same and size + 3 & ~3 >= len(data)

    def close(self):
        self.socket.close()
