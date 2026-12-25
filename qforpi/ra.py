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

LIFETIME = 900


def checksum(data):
    if len(data) % 2:
        data += b'\0'
    total = sum(struct.unpack('!%dH' % (len(data) // 2), data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def packet(target, mac, link6, lifetime, dns=''):
    """The Ethernet frame. A lifetime of 0 takes the advertisement back."""
    source, group = ipaddress.IPv6Address(link6).packed, ipaddress.IPv6Address('ff02::1').packed
    hardware = bytes.fromhex(mac.replace(':', ''))
    # Hop limit unspecified, preference high (RFC 4191). No prefix, so that devices keep
    # the addresses that the main router gave them.
    body = struct.pack('!BBHBBHII', 134, 0, 0, 0, 0x08, lifetime, 0, 0) + b'\x01\x01' + hardware
    if dns:
        body += struct.pack('!BBHI', 25, 3, 0, lifetime) + ipaddress.IPv6Address(dns).packed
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
                        s.send(packet(mac, self.net.mac, self.net.link6, lifetime, dns))
                        done.add(mac)
                    except (OSError, ValueError) as e:
                        self.report(e)
        except OSError as e:
            self.report(e)
        return done

    def update(self, net, macs, now):
        """Tell new devices at once, a few times in a row like any router, and then every
        minute. Take it back from those that no longer use the Pi. What has failed is due
        again the next time."""
        if self.net and self.net.key() != net.key():
            self.stop()
        self.net = net
        for m in [m for m in self.told if m not in macs]:
            del self.told[m]
            self.leaving[m] = now + LIFETIME
        for m in [m for m, until in self.leaving.items() if m in macs or until <= now]:
            del self.leaving[m]
        for m in self.send(list(self.leaving), 0, self.dns):
            del self.leaving[m]
        dns = net.global6[0] if net.global6 else ''
        if dns != self.dns:
            # The address has changed, which is not worth keeping for those that know it.
            self.send(list(self.told), 0, self.dns)
            self.dns, self.told = dns, {}
        due = [m for m in macs if m not in self.told or now - self.told[m][0] >= (10 if self.told[m][1] < 3 else 60)]
        done = self.send(due, LIFETIME, dns)
        for m in due:
            if m in done:
                self.told[m] = now, self.told.get(m, (0, 0))[1] + 1
                self.failed.pop(m, None)
            else:
                self.failed[m] = self.failed.get(m, 0) + 1
        self.failed = {m: n for m, n in self.failed.items() if m in macs}

    def stop(self):
        waiting = [*self.told, *self.leaving]
        for _ in range(3):
            done = self.send(waiting, 0, self.dns)
            waiting = [m for m in waiting if m not in done]
            if not waiting or not self.net:
                break
            time.sleep(0.1)
        self.told, self.failed, self.leaving, self.net, self.dns = {}, {}, {}, None, ''


# ------------------------------------------------------ whether it has worked

def ping(targets, source, dev, wait=1.0):
    """Ask several addresses for a sign of life, from one of our own. Return those that
    have answered."""
    found = set()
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
                    except OSError:
                        continue
                while time.monotonic() - start < wait * (turn + 1) / 2:
                    s.settimeout(max(0.01, start + wait * (turn + 1) / 2 - time.monotonic()))
                    try:
                        data, peer = s.recvfrom(1500)
                    except OSError:
                        break
                    if data[:1] == b'\x81' and data[4:6] == number:
                        found.add(peer[0].partition('%')[0])
    except OSError:
        pass
    return found


def check(net, macs):
    """Find out which devices send their IPv6 through the Pi. An echo from an address that
    only the Pi has can only be answered by way of the router that the device has chosen.
    Return {MAC: True or False}, or None for a device that answers no echo at all, as
    computers with Windows usually do."""
    out = dict.fromkeys(macs)
    if not net.global6 or not macs:
        return out
    # Their addresses for the internet are only known after they have answered from there.
    ping(ping(['ff02::1'], net.global6[0], net.dev), net.global6[0], net.dev, 0.6)
    near = [ipaddress.ip_network(n) for n in net.near6 if not n.startswith(('fe80', config.OWN6))]
    addresses = {a: mac for a, mac in system.neighbours(net).items()
                 if ':' in a and mac in out and any(ipaddress.ip_address(a) in n for n in near)}
    direct, through = (ping(list(addresses), source, net.dev) for source in (net.global6[0], config.OWN6))
    for a, mac in addresses.items():
        if a in through:
            out[mac] = True
        elif a in direct and out[mac] is None:
            out[mac] = False
    return out
