"""The network of the Pi: addresses, kernel settings and nftables rules.

Two tables are ours. qforpi_base makes the Pi a gateway and stays while the proxy is
off, so that devices which point here keep their connection. qforpi holds the rules of
the proxy and is replaced as a whole, in one step, whenever something changes."""
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import time

from . import RUN, config

MARK = 0x40000000       # traffic for the transparent listeners
FORWARDED = 0x20000000  # traffic that this Pi forwards, to be masqueraded
INBOUND = 0x10000000    # TCP connections that somebody opened to a device from outside
TABLE = 19534
PREF = 109
# The installer makes this file when a stop will be followed by a start.
HOLD = RUN + '/hold'
# How long a device counts as using the Pi after its last packet.
SEEN = 900


def run(*args, stdin=None, timeout=20):
    """Run a command. Return whether it worked and what it printed."""
    try:
        p = subprocess.run(args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
        return p.returncode == 0, p.stdout if p.returncode == 0 else p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)


def query(*args):
    ok, out = run(*args)
    try:
        return json.loads(out) if ok and out.strip() else []
    except ValueError:
        return []


def read(path):
    try:
        with open(path, encoding='utf8') as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ''


# ----------------------------------------------------------------- addresses

class Net:
    """The network that the Pi shares with its clients, which is also its way out."""

    def __init__(self, dev, addr, prefix, router, mac, link6, global6, routed6):
        self.dev, self.addr, self.prefix, self.router, self.mac = dev, addr, prefix, router, mac
        self.link6, self.global6, self.routed6 = link6, global6, routed6

    @property
    def lan(self):
        return str(ipaddress.ip_interface('%s/%d' % (self.addr, self.prefix)).network)

    @property
    def near6(self):
        """The IPv6 networks of the home. A home network always has 64 bits."""
        return sorted({str(ipaddress.ip_interface(a + '/64').network) for a in self.global6} | {'fe80::/64', config.OWN6 + '/128'})

    def key(self):
        """What the rules and the listeners depend on."""
        return self.dev, self.addr, self.prefix, self.router, bool(self.global6), bool(self.routed6 and self.link6)


def find_net(wanted=''):
    """Return the Net behind the default route, or None and the reason."""
    routes = [r for r in query('ip', '-j', '-4', 'route', 'show', 'default')
              if r.get('gateway') and 'linkdown' not in r.get('flags', []) and wanted in ('', r.get('dev'))]
    if not routes:
        return None, 'noRoute'
    route = min(routes, key=lambda r: r.get('metric', 0))
    links = query('ip', '-j', 'addr', 'show', 'dev', route['dev'])
    if not links:
        return None, 'noRoute'
    link, info = links[0], links[0].get('addr_info', [])
    router = ipaddress.ip_address(route['gateway'])
    # Several addresses can be on one device. The one that shares a network with the
    # router is the one that clients can reach.
    own = [a for a in info if a.get('family') == 'inet' and
           router in ipaddress.ip_interface('%s/%d' % (a['local'], a['prefixlen'])).network]
    if not own:
        return None, 'noRoute'
    if any(a.get('local') == route['gateway'] for a in info):
        # The router hands out this Pi as the gateway, and the Pi asked it, too.
        return None, 'ownGateway'
    six = [a for a in info if a.get('family') == 'inet6' and not a.get('tentative') and not a.get('deprecated')]
    global6 = [a['local'] for a in six if a.get('scope') == 'global' and not a.get('temporary') and a['local'] != config.OWN6]
    # Prefer an address that other networks can reach.
    global6.sort(key=lambda a: ipaddress.ip_address(a) in ipaddress.ip_network('fc00::/7'))
    link6 = next((a['local'] for a in six if a.get('scope') == 'link'), '')
    routed6 = any(r.get('dev') == route['dev'] for r in query('ip', '-j', '-6', 'route', 'show', 'default'))
    if global6 and ipaddress.ip_address(global6[0]) in ipaddress.ip_network('fc00::/7'):
        routed6 = False
    return Net(route['dev'], own[0]['local'], own[0]['prefixlen'], route['gateway'], link.get('address', ''),
               link6, global6, routed6), ''


def borrowed(net):
    """Whether the address of the Pi is itself on loan from a DHCP server."""
    return any(a.get('local') == net.addr and a.get('dynamic') for link in query('ip', '-j', '-4', 'addr', 'show', 'dev', net.dev)
               for a in link.get('addr_info', []))


# ----------------------------------------------------------- kernel settings

def sysctl(name, value):
    """Set a value and remember the old one for restore()."""
    path = '/proc/sys/' + name
    old = read(path)
    if old == '' or old == value:
        return old == value
    saved = saved_settings()
    if name not in saved:
        saved[name] = old
        try:
            with open(RUN + '/sysctl.json', 'w', encoding='utf8') as f:
                json.dump(saved, f)
        except OSError:
            pass
    try:
        with open(path, 'w', encoding='utf8') as f:
            f.write(value)
        return True
    except OSError:
        return False


def saved_settings():
    try:
        with open(RUN + '/sysctl.json', encoding='utf8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def restore(names=None):
    saved = saved_settings()
    for name in list(saved):
        if names is None or name in names:
            try:
                with open('/proc/sys/' + name, 'w', encoding='utf8') as f:
                    f.write(saved[name])
            except OSError:
                pass
            del saved[name]
    try:
        with open(RUN + '/sysctl.json', 'w', encoding='utf8') as f:
            json.dump(saved, f)
    except OSError:
        pass


def be_router(net):
    """Forward packets, and never tell clients about the shorter way to the router."""
    sysctl('net/ipv4/ip_forward', '1')
    for dev in ('all', net.dev):
        sysctl('net/ipv4/conf/%s/send_redirects' % dev, '0')
    # With a cable and Wi-Fi in the same network, Linux answers for the address of one on
    # the other as well, and clients would end up where no rule applies.
    sysctl('net/ipv4/conf/all/arp_ignore', '1')
    sysctl('net/ipv4/conf/all/arp_announce', '2')
    if read('/proc/sys/net/ipv6/conf/all/forwarding') == '0':
        # A router stops listening to other routers unless told otherwise. Set this
        # first, or the kernel drops the routes that it has learned.
        for dev in {net.dev, 'default', *os.listdir('/sys/class/net')}:
            if read('/proc/sys/net/ipv6/conf/%s/accept_ra' % dev) == '1':
                sysctl('net/ipv6/conf/%s/accept_ra' % dev, '2')
        sysctl('net/ipv6/conf/all/forwarding', '1')


WINDOW = 16 << 20


def widen(on):
    """One connection moves at most one window per round trip. The usual limit of 4 to
    6 MiB is about 250 Mbit/s at 150 ms. Raise it while the proxy runs. The kernel still
    bounds the memory of all connections together."""
    names = ['net/ipv4/tcp_rmem', 'net/ipv4/tcp_wmem']
    if not on:
        restore(names)
        return
    memory = next((int(line.split()[1]) for line in read('/proc/meminfo').splitlines() if line.startswith('MemTotal:')), 0)
    for name in names if memory >= 400000 else []:
        values = read('/proc/sys/' + name).split()
        if len(values) == 3 and int(values[2]) < WINDOW:
            sysctl(name, '%s\t%s\t%d' % (values[0], values[1], WINDOW))


# --------------------------------------------------------------------- rules

def nft(text):
    ok, out = run('nft', '-f', '-', stdin=text)
    return '' if ok else out or 'nft'


def replace(name, body):
    """Put a whole table in place of the old one in a single transaction."""
    return nft('table inet %s {}\ndelete table inet %s\ntable inet %s {\n%s\n}\n' % (name, name, name, body))


def learned(name):
    """What the base table has put in one of its sets: {element: bytes}."""
    found = {}
    for item in (query('nft', '-j', 'list', 'set', 'inet', 'qforpi_base', name) or {}).get('nftables', []):
        for e in item.get('set', {}).get('elem', []):
            e = e.get('elem', e) if isinstance(e, dict) else {'val': e}
            val = e.get('val')
            key = tuple(val['concat']) if isinstance(val, dict) and val.get('concat') else val
            if isinstance(key, (str, tuple)):
                found[key] = (e.get('counter') or {}).get('bytes', 0)
    return found


def renew(body):
    """Replace the base table, but keep the connections that were opened from outside."""
    # nft 0.9.8 cannot flush a table and fill it again in one go, so the sets are copied.
    keep = ''.join('add element inet qforpi_base %s { %s }\n' % (name, ', '.join(' . '.join(map(str, e)) for e in found))
                   for name in ('in4', 'in6') for found in [learned(name)] if found)
    return nft('table inet qforpi_base {}\ndelete table inet qforpi_base\ntable inet qforpi_base {\n%s\n}\n%s' % (body, keep)) and replace('qforpi_base', body)


def tables():
    ok, out = run('nft', 'list', 'tables')
    return {line.split()[-1] for line in out.splitlines() if line.startswith('table inet ')} if ok else set()


def drop_table(name):
    nft('table inet %s {}\ndelete table inet %s\n' % (name, name))


def base_rules(net, dns):
    """Forward for clients. Masquerading makes replies come back through the Pi. Without
    it they would skip it, which many routers do not get along with. A TCP connection
    that was opened from outside, as with a forwarded port, shows up here with its second
    packet. It has to keep the address that it was made for, and to stay off the proxy.

    dns answers clients that ask the Pi while the proxy is off.

    The sets up and down count the bytes of each device, for the page."""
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
 set up { type ether_addr; flags dynamic,timeout; timeout 1d; size 1024; }
 set down4 { type ipv4_addr; flags dynamic,timeout; timeout 1d; size 1024; }
 set down6 { type ipv6_addr; flags dynamic,timeout; timeout 1d; size 4096; }
 chain up {
  type filter hook prerouting priority mangle - 9; policy accept;
  iifname != "%(dev)s" return
  fib daddr type != unicast return
  ip daddr %(lan)s return
  ip6 daddr { %(near6)s } return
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


def macs(found):
    return '{ %s }' % ', '.join(sorted(found))


def proxy_rules(net, s, cn, servers, six, keep_dns=False, always=(), never=()):
    """The rules while the proxy runs. cn holds the ranges that the kernel forwards by
    itself, servers the (address, port) pairs of the nodes. six is empty, block, proxy,
    or node if the server of the node has no IPv6. With keep_dns another program on this
    Pi goes on answering the queries that are meant for the Pi. always and never hold the
    MAC addresses of devices that have a rule of their own."""
    dev = net.dev
    v4 = [(a, p) for a, p in servers if ':' not in a]
    v6 = [(a, p) for a, p in servers if ':' in a]
    out = interval_set('cn4', 'ipv4_addr', elements(cn[0], 4)) + interval_set('cn6', 'ipv6_addr', elements(cn[1], 6))
    for name, kind, items in (('nodes4', 'ipv4_addr', v4), ('nodes6', 'ipv6_addr', v6)):
        text = ', '.join('%s . %d' % pair for pair in sorted(items))
        out += ' set %s { type %s . inet_service;%s }\n' % (name, kind, ' elements = { %s }' % text if text else '')
    # Private networks, mainland addresses and the servers of the nodes stay away from
    # Xray. The last ones keep a device with a proxy of its own from using two.
    others = 'ether saddr != %s ' % macs(always) if always else ''
    around = ['ip daddr { %s } return' % ', '.join(config.PRIVATE), 'ip6 daddr { %s } return' % ', '.join(config.PRIVATE6),
              others + 'ip daddr @cn4 return', 'ip daddr . th dport @nodes4 return']
    if six != 'block':
        around += [others + 'ip6 daddr @cn6 return', 'ip6 daddr . th dport @nodes6 return']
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
    out += chain('forward', 'filter hook forward priority filter - 10', [
        'iifname != "%s" return' % dev, 'ct direction reply return', *free, *around, *refuse])
    return out


def restarting():
    try:
        return time.time() - os.stat(HOLD).st_mtime < 300
    except OSError:
        return False


def hold_rules(net, never=()):
    """While the proxy is about to start, nothing leaves the home network. Otherwise
    devices would connect directly in the meantime, and learn wrong addresses."""
    return chain('hold', 'filter hook prerouting priority mangle', [
        'iifname != "%s" return' % net.dev,
        'meta mark & %#x != 0 return' % INBOUND,
        *(['ether saddr %s return' % macs(never)] if never else []),
        'meta l4proto { tcp, udp } th dport 53 drop',
        'fib daddr type != unicast return',
        'ip daddr { %s } return' % ', '.join(config.PRIVATE),
        'ip6 daddr { %s } return' % ', '.join(config.PRIVATE6),
        'meta l4proto { tcp, udp } drop'])


def chain(name, hook, lines):
    return ' chain %s {\n  type %s; policy accept;\n%s }\n' % (name, hook, ''.join('  %s\n' % line for line in lines))


def policy_routes(on):
    """Marked packets go to the local listeners, whatever their address."""
    for family, everything in (('-4', '0.0.0.0/0'), ('-6', '::/0')):
        rule = ('pref', str(PREF), 'fwmark', '%#x/%#x' % (MARK, MARK), 'lookup', str(TABLE))
        while run('ip', family, 'rule', 'del', *rule)[0]:
            pass
        run('ip', family, 'route', 'flush', 'table', str(TABLE))
        if on:
            ok = run('ip', family, 'route', 'add', 'local', everything, 'dev', 'lo', 'table', str(TABLE))[0]
            ok = ok and run('ip', family, 'rule', 'add', *rule)[0]
            if not ok and family == '-4':
                return False
    return True


def routes_intact(six):
    """Whether what policy_routes and own_address did is still there. systemd-networkd
    for one removes rules that it does not know when it starts."""
    for family in ('-4', '-6') if six else ('-4',):
        rules, table = (run('ip', family, *q)[1] for q in (('rule', 'show', 'pref', str(PREF)), ('route', 'show', 'table', str(TABLE))))
        if '%#x' % MARK not in rules or 'local' not in table:
            return False
    own = ipaddress.IPv6Address(config.OWN6).packed.hex()
    return not six or any(line.startswith(own) for line in read('/proc/net/if_inet6').splitlines())


def own_address(on):
    if on:
        return run('ip', '-6', 'addr', 'replace', config.OWN6 + '/128', 'dev', 'lo')[0]
    return run('ip', '-6', 'addr', 'del', config.OWN6 + '/128', 'dev', 'lo')[0]


def devices():
    """The devices that use the Pi as their gateway: [(MAC, IPv4)]."""
    return sorted(learned('seen'), key=lambda p: ipaddress.ip_address(p[1]))


def neighbours(net):
    """Which MAC address each address on the network belongs to."""
    return {n['dst']: n['lladdr'] for n in query('ip', '-j', 'neigh', 'show', 'dev', net.dev) if n.get('lladdr') and n.get('dst')}


def make_way(net, port, on=True, dhcp=False):
    """Docker, ufw and others drop what they do not know. An accept in our own table
    cannot overrule that, so add one to theirs. The comment says what it was made for."""
    mark = 'qforpi-%s-%d' % (net.dev if net else '', port)
    for tool in ('iptables', 'ip6tables'):
        if not shutil.which(tool):
            continue
        ok, out = run(tool, '-w', '3', '-S')
        if not ok:
            continue
        lines = out.splitlines()
        rules = [('FORWARD', ['-i', net.dev, '-o', net.dev]), ('INPUT', ['-i', net.dev, '-m', 'mark', '--mark', '%#x/%#x' % (MARK, MARK)]),
                 ('INPUT', ['-i', net.dev, '-p', 'udp', '--dport', str(config.RESOLVER)]),
                 ('INPUT', ['-i', net.dev, '-p', 'tcp', '-m', 'multiport', '--dports', '%d,%d' % (config.RESOLVER, port)])] if net else []
        if dhcp and tool == 'iptables':
            rules.append(('INPUT', ['-i', net.dev, '-p', 'udp', '--dport', '67']))
        for chain in ('FORWARD', 'INPUT'):
            mine = [line for line in lines if line.startswith('-A ' + chain + ' ') and '--comment qforpi' in line.replace('"', '')]
            strict = '-P %s DROP' % chain in lines or any(
                line.startswith('-A ' + chain + ' ') and line.split(' -j ')[-1].split()[0] in ('DROP', 'REJECT') for line in lines)
            wanted = [r for c, r in rules if c == chain] if on and strict else []
            top = [line for line in lines if line.startswith('-A ' + chain + ' ')][:len(wanted)]
            if len(mine) == len(wanted) and all('--comment %s ' % mark in line.replace('"', '') for line in top):
                continue
            for line in mine:
                run(tool, '-w', '3', '-D', *line.replace('"', '').split()[1:])
            for r in reversed(wanted):
                run(tool, '-w', '3', '-I', chain, '1', *r, '-m', 'comment', '--comment', mark, '-j', 'ACCEPT')


def answers_dns(addr):
    """Whether some program on this Pi serves DNS to others, such as Pi-hole. One that
    only serves a bridge for virtual machines does not count."""
    own = int.from_bytes(ipaddress.IPv4Address(addr).packed, sys.byteorder)
    hosts = {'0' * 8, '0' * 32, '%08X' % own}
    return any(line.split()[1] in {h + ':0035' for h in hosts}
               for name in ('udp', 'udp6') for line in read('/proc/net/' + name).splitlines()[1:])


def remember(pairs):
    """Put devices back on the list, which a new table starts without."""
    if pairs:
        nft('add element inet qforpi_base seen { %s }' % ', '.join('%s . %s' % pair for pair in pairs))


def clean_up(everything=False, leaving=False):
    """Leave nothing of the proxy behind. A plain gateway remains unless told otherwise.
    A service that makes room for its next version leaves the rules that hold traffic."""
    if everything or not leaving or not restarting():
        drop_table('qforpi')
    policy_routes(False)
    own_address(False)
    widen(False)
    if everything:
        drop_table('qforpi_base')
        make_way(None, 0, False)
        restore()
