"""Takes over the IPv6 of single devices with router advertisements.

A device that points its IPv4 gateway here still learns its IPv6 router from the
network, and would send IPv6 around the proxy. So each device that uses the Pi, and
no other, gets an advertisement which names the Pi as the preferred router. The
packet has the usual group address, but goes to the MAC address of that device alone
(RFC 6085)."""
import ipaddress
import socket
import struct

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
    def __init__(self):
        self.told = {}      # MAC: when it was last told
        self.net = None
        self.dns = ''

    def send(self, targets, lifetime, dns=''):
        if not targets or not self.net:
            return
        try:
            with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as s:
                s.bind((self.net.dev, 0x86DD))
                for mac in targets:
                    s.send(packet(mac, self.net.mac, self.net.link6, lifetime, dns))
        except (OSError, ValueError):
            pass

    def update(self, net, macs, now):
        """Tell new devices at once and the others every minute. Take it back from those
        that no longer use the Pi."""
        if self.net and self.net.key() != net.key():
            self.stop()
        self.net = net
        gone = [m for m in self.told if m not in macs]
        self.send(gone, 0, self.dns)
        for m in gone:
            del self.told[m]
        due = [m for m in macs if now - self.told.get(m, -60) >= 60]
        dns = net.global6[0] if net.global6 else ''
        if dns != self.dns:
            # The address has changed, which is not worth keeping for those that know it.
            self.send(list(self.told), 0, self.dns)
            self.dns, due = dns, list(macs)
        self.send(due, LIFETIME, dns)
        for m in due:
            self.told[m] = now

    def stop(self):
        self.send(list(self.told), 0, self.dns)
        self.told, self.net, self.dns = {}, None, ''
