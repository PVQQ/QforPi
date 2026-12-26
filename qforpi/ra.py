"""Takes over the IPv6 of single devices with router advertisements.

A device that points its IPv4 gateway here still learns its IPv6 router from the
network, and would send IPv6 around the proxy. So each device that uses the Pi, and
no other, gets an advertisement which names the Pi as the preferred router. The
packet has the usual group address, but goes to the MAC address of that device alone
(RFC 6085)."""
import ipaddress
import os
import socket
import struct
import time

from . import config, system

# Seconds that a device believes an advertisement. The longer one is for those who never
# want to go around the Pi, not even while QforPi is broken. More than that is not allowed.
LIFETIME, LONG = 900, 9000


def checksum(data):
    if len(data) % 2:
        data += b'\0'
    total = sum(struct.unpack('!%dH' % (len(data) // 2), data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def packet(target, mac, link6, lifetime, dns='', old=()):
    """The Ethernet frame. A lifetime of 0 takes the advertisement back. old has addresses
    for DNS from before, which are taken back in any case."""
    source, group = ipaddress.IPv6Address(link6).packed, ipaddress.IPv6Address('ff02::1').packed
    hardware = bytes.fromhex(mac.replace(':', ''))
    # Hop limit unspecified, preference high (RFC 4191). No prefix, so that devices keep
    # the addresses that the main router gave them.
    body = struct.pack('!BBHBBHII', 134, 0, 0, 0, 0x08 if lifetime else 0, lifetime, 0, 0) + b'\x01\x01' + hardware
    for address, seconds in [(dns, lifetime)] * bool(dns) + [(a, 0) for a in old]:
        body += struct.pack('!BBHI', 25, 3, 0, seconds) + ipaddress.IPv6Address(address).packed
    pseudo = source + group + struct.pack('!II', len(body), 58)
    body = body[:2] + struct.pack('!H', checksum(pseudo + body)) + body[4:]
    header = struct.pack('!IHBB', 6 << 28, len(body), 58, 255) + source + group
    return bytes.fromhex(target.replace(':', '')) + hardware + b'\x86\xdd' + header + body


class Advertiser:
    def __init__(self, failed=lambda e: None):
        self.report = failed
        self.told = {}      # MAC: (when it was last told, how often)
        self.failed = {}    # MAC: how often in a row that has failed
        self.leaving = {}   # MAC: until when it may still take the Pi for its router
        self.net = None
        self.dns = ''
        self.believed = 0   # until when some device may trust what it was told
        self.old = {}       # address for DNS from before: the same for that one

    def send(self, targets, lifetime, dns=''):
        """Return the devices that the packet has left for. One that fails does not keep
        the others from getting theirs."""
        done = set()
        if not targets or not self.net:
            return done
        try:
            with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as s:
                s.settimeout(1)
                s.bind((self.net.dev, 0x86DD))
                for mac in targets:
                    try:
                        s.send(packet(mac, self.net.mac, self.net.link6, lifetime, dns, self.old))
                        done.add(mac)
                    except (OSError, ValueError) as e:
                        self.report(e)
        except OSError as e:
            self.report(e)
        return done

    def update(self, net, macs, now, lifetime=LIFETIME):
        """Tell new devices at once, a few times in a row like any router, and then every
        minute. Take it back from those that no longer use the Pi. What has failed is due
        again the next time."""
        if self.net and self.net.key() != net.key():
            self.stop()
        self.net = net
        dns = net.global6[0] if net.global6 else ''
        if dns != self.dns:
            if self.dns:
                # From now on, every advertisement also takes the old address back, until no
                # device can have it any more. So one that gets lost does no harm.
                self.old[self.dns] = self.believed
            self.dns = dns
            self.told = {m: (now - 60, 0) for m in self.told}
        self.old = dict([(a, until) for a, until in self.old.items() if until > now and a != dns][-8:])
        for m in [m for m in self.told if m not in macs]:
            del self.told[m]
            self.leaving[m] = self.believed
        for m in [m for m, until in self.leaving.items() if m in macs or until <= now]:
            del self.leaving[m]
        for m in self.send(list(self.leaving), 0, self.dns):
            del self.leaving[m]
        due = [m for m in macs if m not in self.told or now - self.told[m][0] >= (10 if self.told[m][1] < 3 else 60)]
        done = self.send(due, lifetime, dns)
        self.believed = max(self.believed, now + lifetime if done else 0)
        for m in due:
            if m in done:
                self.told[m] = now, self.told.get(m, (0, 0))[1] + 1
                self.failed.pop(m, None)
            else:
                self.failed[m] = self.failed.get(m, 0) + 1
        self.failed = {m: n for m, n in self.failed.items() if m in macs}

    def stop(self):
        """Take it back from all, a few times in a row. Should the Pi come back with another
        address, the one for DNS is still worth taking back."""
        waiting = [*self.told, *self.leaving]
        for _ in range(3 if waiting else 0):
            self.send(waiting, 0, self.dns)
            time.sleep(0.1)
        if self.dns:
            self.old[self.dns] = self.believed
        self.told, self.failed, self.leaving, self.net, self.dns = {}, {}, {}, None, ''


# ------------------------------------------------------ whether it has worked

def advertised_dns(data):
    """RDNSS options of one router advertisement, including withdrawals (RFC 8106).
    None for an incomplete or malformed advertisement, never an all-clear."""
    if len(data) < 16 or data[:2] != b'\x86\0':
        return None
    pos, servers = 16, {}
    while pos < len(data):
        if pos + 2 > len(data):
            return None
        kind, size = data[pos], data[pos + 1] * 8
        if not size or pos + size > len(data):
            return None
        if kind == 25:
            if size < 24 or (size - 8) % 16:
                return None
            lifetime = int.from_bytes(data[pos + 4:pos + 8], 'big')
            for start in range(pos + 8, pos + size, 16):
                address = ipaddress.IPv6Address(data[start:start + 16])
                if address.is_unspecified or address.is_multicast or address.is_loopback or address.ipv4_mapped:
                    return None
                servers[str(address)] = lifetime
        pos += size
    return servers


def other_dns(net, solicit):
    """Count distinct DNS servers other than this Pi in RAs seen during a manual check.
    None if no usable RA arrived. This says nothing about what a client actually uses."""
    if not net.link6:
        return None
    own = {net.link6, config.OWN6, *net.global6}
    seen, heard = {}, False
    try:
        index = socket.if_nametoindex(net.dev)
        with socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6) as s:
            # Linux verifies the ICMPv6 checksum. Accept only router advertisements.
            mask = [0xffffffff] * 8
            mask[134 // 32] ^= 1 << (134 % 32)
            s.setsockopt(socket.IPPROTO_ICMPV6, 1, struct.pack('=8I', *mask))  # ICMP6_FILTER
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, net.dev.encode() + b'\0')
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_RECVHOPLIMIT, 1)
            s.settimeout(1)
            if solicit:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
                s.sendto(b'\x85' + bytes(7), ('ff02::2', 0, 0, index))
            end = time.monotonic() + 2
            for _ in range(128):
                left = end - time.monotonic()
                if left <= 0:
                    break
                s.settimeout(left)
                try:
                    data, info, flags, peer = s.recvmsg(8192, socket.CMSG_SPACE(4))
                except socket.timeout:
                    break
                source = peer[0].partition('%')[0]
                if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or peer[3] != index or source in own:
                    continue
                if not ipaddress.IPv6Address(source).is_link_local or (
                        socket.IPPROTO_IPV6, socket.IPV6_HOPLIMIT, struct.pack('=i', 255)) not in info:
                    continue
                servers = advertised_dns(data)
                if servers is not None:
                    heard = True
                    for addr, seconds in servers.items():
                        if addr not in own:
                            seen[source, addr] = time.monotonic() + seconds
    except OSError:
        return None
    now = time.monotonic()
    return len({addr for (_, addr), until in seen.items() if until > now}) if heard else None


def ping(targets, source, dev, wait=1.0):
    """Ask several addresses for a sign of life, from one of our own. Return those that
    have answered, or None if this Pi could not run the test."""
    found, sent = set(), set()
    number = os.urandom(2)
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, dev.encode() + b'\0')
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 1)
            s.bind((source, 0))
            index, start = socket.if_nametoindex(dev), time.monotonic()
            for turn in range(2):
                for a in targets:
                    try:
                        s.sendto(b'\x80\0\0\0' + number + b'\0' + bytes([turn]) + b'QforPi', (a, 0, 0, index if a.startswith('ff') else 0))
                        sent.add(a)
                    except OSError:
                        continue
                while time.monotonic() - start < wait * (turn + 1) / 2:
                    s.settimeout(max(0.01, start + wait * (turn + 1) / 2 - time.monotonic()))
                    try:
                        data, peer = s.recvfrom(1500)
                    except socket.timeout:
                        break
                    if data[:1] == b'\x81' and data[4:6] == number:
                        found.add(peer[0].partition('%')[0])
    except OSError:
        return None
    return found if sent == set(targets) else None


def check(net, macs):
    """Find out which devices send their IPv6 through the Pi. An echo from an address that
    only the Pi has can only be answered by way of the router that the device has chosen.
    Return {MAC: True or False}, or None for a device that answers no echo at all, as
    computers with Windows usually do."""
    out = dict.fromkeys(macs)
    if not net.global6 or not macs:
        return out
    near = [ipaddress.ip_network(n) for n in net.near6 if not n.startswith(('fe80', config.OWN6))]
    # A newly connected device can have a default router before its global
    # address appears in the neighbour table. Allow one more discovery pass.
    # Use only the latest mapping and fresh replies for the actual verdict.
    for _ in range(2):
        peers = ping(['ff02::1'], net.global6[0], net.dev)
        ping(peers or (), net.global6[0], net.dev, 0.6)
        addresses = {a: mac for a, mac in system.neighbours(net).items()
                     if ':' in a and mac in out and any(ipaddress.ip_address(a) in n for n in near)}
        if len(set(addresses.values())) == len(out):
            break
    if not addresses:
        return out
    direct, through = (ping(list(addresses), source, net.dev) for source in (net.global6[0], config.OWN6))
    if through is None:
        return out
    for a, mac in addresses.items():
        if a in through:
            out[mac] = True
        elif direct and a in direct and out[mac] is None:
            out[mac] = False
    return out
