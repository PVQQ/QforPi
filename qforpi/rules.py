"""The text of our nftables rules.

Two tables are ours. qforpi_base makes the Pi a gateway and stays while the proxy is
off, so that devices which point here keep their connection. qforpi holds the rules of
the proxy and is replaced as a whole, in one step, whenever something changes."""
import ipaddress

from . import config

MARK = 0x40000000       # traffic for the transparent listeners
FORWARDED = 0x20000000  # traffic that this Pi forwards, to be masqueraded
INBOUND = 0x10000000    # TCP connections that somebody opened to a device from outside
# How long a device counts as using the Pi after its last packet.
SEEN = 900


def base(net, dns):
    """Forward for clients. Masquerading makes replies come back through the Pi. Without
    it they would skip it, which many routers do not get along with. A TCP connection
    that was opened from outside, as with a forwarded port, shows up here with its second
    packet. It has to keep the address that it was made for, and to stay off the proxy.

    dns answers clients that ask the Pi while the proxy is off.

    The sets up and down count the bytes of each device, for the page. seen6 has those
    that send their IPv6 here."""
    # Plain IPv4 forwarding cannot DNAT to an IPv6 resolver. This also applies
    # when the stand-alone recovery command has to rebuild the base table.
    if dns and ':' in dns:
        dns = net.router
    six = '\n  meta nfproto ipv6 return' if not net.global6 else ''
    inbound = ''
    for version, name, family in (('ipv4', 'in4', 'ip'), ('ipv6', 'in6', 'ip6')):
        ends = '%s saddr . tcp sport . %s daddr . tcp dport' % (family, family)
        inbound += '''
  meta nfproto %(version)s tcp flags & (syn | ack) == (syn | ack) update @%(name)s { %(ends)s }
  meta nfproto %(version)s %(ends)s @%(name)s update @%(name)s { %(ends)s } meta mark set meta mark | %(mark)#x''' % {
            'version': version, 'name': name, 'ends': ends, 'mark': INBOUND}
    ask = ''
    if dns:
        ask = '''
 chain dns {
  type nat hook prerouting priority dstnat + 5; policy accept;
  iifname != "%s" return
  ip daddr %s udp dport 53 dnat ip to %s
  ip daddr %s tcp dport 53 dnat ip to %s
 }''' % (net.dev, net.addr, dns, net.addr, dns)
    return '''
 set seen { type ether_addr . ipv4_addr; flags dynamic,timeout; timeout %(seen)ds; size 1024; }
 chain seen {
  type filter hook prerouting priority mangle - 10; policy accept;
  iifname != "%(dev)s" return
  meta nfproto != ipv4 return
  ip saddr != %(lan)s return
  ip daddr { %(lan)s, 224.0.0.0/3 } return
  fib daddr type != unicast return
  update @seen { ether saddr . ip saddr }
 }
 set seen6 { type ether_addr; flags dynamic,timeout; timeout %(seen)ds; size 1024; }
 set up { type ether_addr; flags dynamic,timeout; timeout 1d; size 1024; }
 set down4 { type ipv4_addr; flags dynamic,timeout; timeout 1d; size 1024; }
 set down6 { type ipv6_addr; flags dynamic,timeout; timeout 1d; size 4096; }
 chain up {
  type filter hook prerouting priority mangle - 9; policy accept;
  iifname != "%(dev)s" return
  fib daddr type != unicast return
  ip daddr %(lan)s return
  ip6 daddr { %(near6)s } return
  meta nfproto ipv6 update @seen6 { ether saddr }
  update @up { ether saddr counter }
 }
 chain down {
  type filter hook postrouting priority mangle; policy accept;
  oifname != "%(dev)s" return
  ip saddr %(lan)s return
  ip daddr %(lan)s update @down4 { ip daddr counter }
  ip6 saddr { %(near6)s } return
  ip6 daddr { %(near6)s } update @down6 { ip6 daddr counter }
 }
 set in4 { type ipv4_addr . inet_service . ipv4_addr . inet_service; flags dynamic,timeout; timeout 1d; size 65535; }
 set in6 { type ipv6_addr . inet_service . ipv6_addr . inet_service; flags dynamic,timeout; timeout 1d; size 65535; }
 chain inbound {
  type filter hook prerouting priority mangle - 5; policy accept;
  iifname != "%(dev)s" return
  meta l4proto != tcp return
  fib daddr type != unicast return%(inbound)s
 }
 chain forward {
  type filter hook forward priority filter; policy accept;
  iifname != "%(dev)s" return
  oifname != "%(dev)s" return%(six)s
  tcp flags & (syn | ack | fin | rst) != syn return
  meta mark set meta mark | %(mark)#x
 }
 chain postrouting {
  type nat hook postrouting priority srcnat; policy accept;
  meta mark & %(mark)#x == %(mark)#x masquerade
 }
 chain output {
  type filter hook output priority filter; policy accept;
  icmpv6 type nd-redirect drop
 }%(ask)s''' % {'seen': SEEN, 'dev': net.dev, 'lan': net.lan, 'near6': ', '.join(net.near6), 'six': six, 'mark': FORWARDED, 'ask': ask, 'inbound': inbound}


def elements(pairs, version):
    kind = ipaddress.IPv4Address if version == 4 else ipaddress.IPv6Address
    return ', '.join(str(kind(a)) if a == b else '%s-%s' % (kind(a), kind(b)) for a, b in pairs)


def interval_set(name, kind, items):
    return ' set %s { type %s; flags interval;%s }\n' % (name, kind, ' elements = { %s }' % items if items else '')


def node_list(servers, version):
    return ', '.join('%s . %d' % pair for pair in sorted(servers) if (':' in pair[0]) == (version == 6))


def new_nodes(servers):
    """Commands that change only the servers of the nodes in the rules of the proxy."""
    out = ''
    for version in (4, 6):
        text = node_list(servers, version)
        out += 'flush set inet qforpi nodes%d\n' % version + ('add element inet qforpi nodes%d { %s }\n' % (version, text) if text else '')
    return out


def macs(found):
    return '{ %s }' % ', '.join(sorted(found))


def proxy(net, s, cn, servers, six, keep_dns=False, always=(), never=()):
    """The rules while the proxy runs. cn holds the ranges that the kernel forwards by
    itself, servers the (address, port) pairs of the nodes. six is empty, block, proxy,
    or node if the server of the node has no IPv6. With keep_dns another program on this
    Pi goes on answering the queries that are meant for the Pi. always and never hold the
    MAC addresses of devices that have a rule of their own."""
    dev = net.dev
    out = interval_set('cn4', 'ipv4_addr', elements(cn[0], 4)) + interval_set('cn6', 'ipv6_addr', elements(cn[1], 6))
    for name, kind, version in (('nodes4', 'ipv4_addr', 4), ('nodes6', 'ipv6_addr', 6)):
        text = node_list(servers, version)
        out += ' set %s { type %s . inet_service;%s }\n' % (name, kind, ' elements = { %s }' % text if text else '')
    # Private networks, mainland addresses and the servers of the nodes stay away from
    # Xray. The last ones keep a device with a proxy of its own from using two.
    others = 'ether saddr != %s ' % macs(always) if always else ''
    around = ['ip daddr { %s } return' % ', '.join(config.PRIVATE), 'ip6 daddr { %s } return' % ', '.join(config.PRIVATE6),
              others + 'ip daddr @cn4 return', 'ip daddr . th dport @nodes4 return']
    if six != 'block':
        around += [others + 'ip6 daddr @cn6 return', 'ip6 daddr . th dport @nodes6 return']
    if six == 'node' and config.proxy_dns(s) == 'off':
        # Only the explicitly proxied devices depend on this node.
        around.append(others + 'meta nfproto ipv6 return')
    free = ['ether saddr %s return' % macs(never)] if never else []
    quic = config.allows_quic(s)
    taken = '{ tcp, udp }' if s['udp'] else 'tcp'
    lines = ['iifname != "%s" return' % dev, *free]
    if keep_dns:
        lines.append('fib daddr type local return')
    targets = [('ipv4', 'ip', net.addr)] + ([('ipv6', 'ip6', '[%s]' % config.OWN6)] if six else [])
    lines += ['meta nfproto %s %s dport 53 dnat %s to %s:%d' % (version, proto, family, target, config.RESOLVER)
              for version, family, target in targets for proto in ('udp', 'tcp')]
    out += chain('dns', 'nat hook prerouting priority dstnat - 5', lines)

    # The resolver is for our own rules and for programs on this Pi, in containers too.
    out += chain('input', 'filter hook input priority filter - 10', [
        'iifname "%s" meta l4proto { tcp, udp } th dport %d ct status & dnat == 0 drop' % (dev, config.RESOLVER)])

    families = [('ipv4', 'ip', '127.0.0.1')] + ([('ipv6', 'ip6', '[::1]')] if six == 'proxy' else [])
    take = ['%smeta nfproto %s meta l4proto {} tproxy %s to %s:%d meta mark set meta mark | %#x accept'
            % (who, version, family, target, port, MARK)
            for who, port in ([('ether saddr %s ' % macs(always), config.EVERYTHING)] if always else []) + [('', config.TPROXY)]
            for version, family, target in families]
    # What is refused passes by here and is refused where it would be forwarded, because
    # only there can every kernel send an error back. A TCP connection is ours from its
    # first packet to its last. One that is older than the rules goes to the listener as
    # well, which does not know it and resets it. The device then connects again.
    out += chain('clients', 'filter hook prerouting priority mangle', [
        'iifname != "%s" return' % dev,
        'meta l4proto != %s return' % taken,
        'ct direction reply return',
        *(t.replace('meta l4proto {}', 'meta l4proto tcp ct mark & %#x == %#x' % (MARK, MARK)) for t in take),
        'meta l4proto tcp ct mark & %#x == %#x drop' % (MARK, MARK),
        'meta mark & %#x != 0 return' % INBOUND,
        *free,
        'th dport 53 return',
        'fib daddr type != unicast return',
        *around,
        *([] if six == 'proxy' else ['meta nfproto ipv6 return']),
        *([] if quic else ['udp dport 443 return']),
        'meta l4proto tcp ct mark set ct mark | %#x' % MARK,
        *(t.replace('{}', taken) for t in take),
        # Without a listener, as while Xray starts again, the rules above do not apply.
        'drop'])

    refuse = []
    if six in ('block', 'node'):
        refuse += ['meta mark & %#x != 0 return' % INBOUND,
                   'meta nfproto ipv6 meta l4proto tcp reject with tcp reset',
                   'meta nfproto ipv6 meta l4proto != tcp reject with icmpv6 type admin-prohibited']
    if not quic:
        refuse.append('udp dport 443 reject with icmpx type port-unreachable')
    elif always and not s['udp']:
        refuse.append('ether saddr %s udp dport 443 reject with icmpx type port-unreachable' % macs(always))
    # A packet meant for a local listener can reach FORWARD if its policy route
    # goes away. Keep it from going out directly while the service repairs the route.
    out += chain('forward', 'filter hook forward priority filter - 10', [
        'iifname != "%s" return' % dev, 'meta mark & %#x != 0 drop' % MARK,
        'ct direction reply return', *free, *around, *refuse])
    return out


def hold(net, never=(), always=(), cn=((), ()), limit=0):
    """While the proxy is about to start, nothing leaves the home network. Otherwise
    devices would connect directly in the meantime, and learn wrong addresses. In strict
    mode it stays like that while the proxy cannot run, except for the addresses in cn,
    which would not use it anyway. With a limit it ends by itself after so many seconds.
    That is for the time after a crash, when nobody may be left to end it."""
    others = 'ether saddr != %s ' % macs(always) if always else ''
    sets, free = '', []
    for name, kind, family, version, pairs in (('cn4', 'ipv4_addr', 'ip', 4, cn[0]), ('cn6', 'ipv6_addr', 'ip6', 6, cn[1])):
        if pairs:
            sets += interval_set(name, kind, elements(pairs, version))
            free.append(others + '%s daddr @%s return' % (family, name))
    if limit:
        sets += ' set holding { type inet_proto; flags timeout; elements = { tcp timeout %ds, udp timeout %ds } }\n' % (limit, limit)
    return sets + chain('hold', 'filter hook prerouting priority mangle', [
        'iifname != "%s" return' % net.dev,
        *(['meta l4proto != @holding return'] if limit else []),
        'meta mark & %#x != 0 return' % INBOUND,
        *(['ether saddr %s return' % macs(never)] if never else []),
        'meta l4proto { tcp, udp } th dport 53 drop',
        'fib daddr type != unicast return',
        'ip daddr { %s } return' % ', '.join(config.PRIVATE),
        'ip6 daddr { %s } return' % ', '.join(config.PRIVATE6),
        *free,
        'meta l4proto { tcp, udp } drop'])


def chain(name, hook, lines):
    return ' chain %s {\n  type %s; policy accept;\n%s }\n' % (name, hook, ''.join('  %s\n' % line for line in lines))
