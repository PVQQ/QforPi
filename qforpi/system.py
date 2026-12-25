"""The network of the Pi: addresses, kernel settings, routes and the tables of nftables."""
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import time

from . import RUN, config
from .rules import MARK

TABLE = 19534
PREF = 109
# The installer makes this file when a stop will be followed by a start.
HOLD = RUN + '/hold'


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


# -------------------------------------------------------------------- tables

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


def restarting():
    try:
        return time.time() - os.stat(HOLD).st_mtime < 300
    except OSError:
        return False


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
