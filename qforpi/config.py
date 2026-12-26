"""The settings of the user, and the Xray configuration made from them."""
import ipaddress
import re
from urllib.parse import urlsplit

from . import Failure, geo, nodes

# Where Xray listens. The transparent ones are on loopback addresses, so nothing on
# the network can reach them except through our own rules.
TPROXY = 19531
EVERYTHING = 19530      # for devices whose traffic all goes through the node
RESOLVER = 19532
PROBE_DNS = 19533
# An address that only this Pi uses, for DNS over IPv6. The prefix of a home network
# can change at any time.
OWN6 = 'fd51:5069::1'

DEFAULTS = {
    'selected': '',
    'mode': 'split',        # split, global or custom
    'local': '223.5.5.5',   # DNS for direct names
    'remote': '1.1.1.1',    # DNS for proxied names, asked through the node
    'direct': '',           # the two lists of the user
    'proxy': '',
    'fallback': 'proxy',    # custom mode: where everything else goes
    'ipv6': 'proxy',        # proxy, block or direct
    'proxyAAAA': 'auto',    # auto, ipv4 or dual, for names resolved through a node
    # Vision hands HTTPS over TCP to the kernel, while every proxied QUIC packet is
    # encrypted again, so QUIC starts blocked and browsers use TCP.
    'quic': False,
    'udp': True,
    'dnsTCP': False,
    'keepDNS': False,       # leave queries to the Pi itself to Pi-hole and the like
    'resniff': False,       # connect to the name in the TLS hello, not to the address
    'failover': False,
    # While the proxy cannot run: empty for direct connections, block to let nothing out, or
    # always to do so even if QforPi itself does not come back from a crash.
    'strict': '',
    'boot': True,
    'fetch': 'auto',        # how downloads leave the Pi: auto, proxy or direct
    'nodesEvery': 0,        # days between updates, 0 for never
    'geoEvery': 0,
    'hour': 4,
    'geositeURL': '',
    'geoipURL': '',
}
# What Xray and the rules do not depend on.
PASSIVE = ('selected', 'failover', 'strict', 'boot', 'fetch', 'nodesEvery', 'geoEvery', 'hour', 'geositeURL', 'geoipURL')
CHOICES = {'mode': ('split', 'global', 'custom'), 'fallback': ('proxy', 'direct'), 'ipv6': ('proxy', 'block', 'direct'),
           'proxyAAAA': ('auto', 'ipv4', 'dual'),
           'strict': ('', 'block', 'always'),
           'fetch': ('auto', 'proxy', 'direct'), 'nodesEvery': (0, 1, 3, 7), 'geoEvery': (0, 1, 3, 7), 'hour': range(24)}
CATEGORY = re.compile(r'[a-z0-9][a-z0-9_.!-]*(@[a-z0-9_!-]+)?')
PRIVATE = ['0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12',
           '192.168.0.0/16', '224.0.0.0/4', '240.0.0.0/4']
PRIVATE6 = ['::/127', 'fc00::/7', 'fe80::/10', 'ff00::/8']


def valid_url(url):
    try:
        u = urlsplit(url)
        return u.scheme == 'https' and bool(u.hostname) and u.username is None and len(url) <= 4096 and url.isprintable()
    except ValueError:
        return False


def carry_over(values):
    """The settings of an older version in the form that this one has."""
    if isinstance(values.get('strict'), bool):
        return {**values, 'strict': 'block' if values['strict'] else ''}
    return values


def check(values):
    """Return complete settings, or raise."""
    s, values = dict(DEFAULTS), carry_over(values)
    for key, usual in DEFAULTS.items():
        if key not in values:
            continue
        v = values[key]
        if type(v) is not type(usual) or key in CHOICES and v not in CHOICES[key]:
            raise Failure('settings')
        s[key] = v.strip() if isinstance(v, str) else v
    for key in ('local', 'remote'):
        try:
            a = ipaddress.ip_address(s[key])
        except ValueError:
            raise Failure('settings') from None
        if a.is_loopback or a.is_multicast or a.is_unspecified or a.is_reserved:
            raise Failure('settings')
        if a.version == 6 and (a.is_link_local or a.ipv4_mapped or '%' in s[key] or str(a) == OWN6):
            raise Failure('settings')
        s[key] = str(a)
    for key in ('geositeURL', 'geoipURL'):
        if s[key] and not valid_url(s[key]):
            raise Failure('url')
    for key in ('direct', 'proxy'):
        entries(s[key])
    return s


def entries(raw):
    """Read one list of the user. Return the rules for domains and for addresses."""
    words = raw.lower().split()
    if len(raw) > 16384 or len(words) > 512:
        raise Failure('listSize')
    domains, ips = [], []
    for v in words:
        kind, colon, name = v.partition(':')
        if colon and kind == 'geosite' and CATEGORY.fullmatch(name):
            domains.append(v)
        elif colon and kind == 'geoip' and CATEGORY.fullmatch(name) and not set(name) & set('@!'):
            ips.append(v)
        elif nodes.is_domain(v):
            domains.append('domain:' + v)
        else:
            try:
                ips.append(str(ipaddress.ip_network(v, strict=False)))
            except ValueError:
                raise Failure('entry', v) from None
    return domains, ips


def check_categories(s, read):
    """Raise if a list names a category that the rule files lack, because Xray would
    not start. read returns a file by its name."""
    used = [entries(s[k]) for k in ('proxy', 'direct')]
    for i, (prefix, name) in enumerate((('geosite:', 'geosite.dat'), ('geoip:', 'geoip.dat'))):
        wanted = [v for lists in used for v in lists[i] if v.startswith(prefix)]
        known = geo.categories(read(name)) if wanted else ()
        for v in wanted:
            if v[len(prefix):].partition('@')[0] not in known:
                raise Failure('entry', v)


def lists(s):
    """The lists that apply in the current mode. Proxied entries go first."""
    if s['mode'] == 'global':
        return ([], []), ([], [])
    return entries(s['proxy']), entries(s['direct'])


def proxy_dns(s):
    """The transport tried first for proxied lookups, or off if nothing uses it."""
    if s['mode'] == 'custom' and s['fallback'] == 'direct' and not s['proxy'].split():
        return 'off'
    return 'udp' if s['udp'] and not s['dnsTCP'] else 'tcp'


def allows_quic(s):
    """QUIC must not leave around the proxy while UDP is not taken over."""
    return s['quic'] and (s['udp'] or proxy_dns(s) == 'off')


def kernel_ranges(s, geoip):
    """The mainland ranges that the kernel may forward by itself in split mode. It
    sees addresses only, so it has to keep off as soon as a domain is proxied."""
    proxied = lists(s)[0]
    if s['mode'] != 'split' or proxied[0]:
        return [], []
    found = dict(zip((4, 6), geo.ranges(geoip, 'cn')))
    for v in proxied[1]:
        if v.startswith('geoip:'):
            cut = dict(zip((4, 6), geo.ranges(geoip, v[6:])))
        else:
            version, pair = geo.network(v)
            cut = {version: [pair]}
        for version, pairs in cut.items():
            found[version] = geo.subtract(found[version], pairs)
    return found[4], found[6]


def node_outbounds(node, s, pins, six='', turn=1):
    """Every way to the node, and the outbound for DNS, which uses the first of them.

    Rules lead to groups instead of outbounds, which have the number of a turn in their
    names. So new connections can move to another node while others stay where they are.

    A connection that dies silently stays in use for as long as clients keep sending,
    until the kernel gives up after about 15 minutes. UDP clients never notice, so
    those outbounds have a timeout. TCP clients do, and a timeout would end sessions
    that could survive a short outage."""
    make = lambda tag, timeout=0: nodes.outbound(node, tag, s['quic'], timeout, pins)
    out = [make('proxy')]
    transport = proxy_dns(s)
    if not nodes.shares_connection(node):
        if s['udp']:
            out.append(make('proxy-udp', 10000))
        if transport == 'udp':
            out.append(make('proxy-dns', 10000))
    far = transport != 'off'
    dns = {'protocol': 'dns', 'tag': 'dns',
           'settings': {'rewriteNetwork': 'tcp', 'rewriteAddress': s['remote'] if far else s['local'], 'rewritePort': 53,
                        'rules': [{'action': 'hijack', 'qType': '1,28' if six == 'proxy' else 1},
                                  # Mail, services and the like are asked as they are. An HTTPS record
                                  # could hide the names that the routing needs, so it stays empty.
                                  {'action': 'direct', 'qType': '2,5,6,15,16,33,35,257'},
                                  {'action': 'return', 'rCode': 0}]}}
    if far:
        dns['streamSettings'] = {'sockopt': {'dialerProxy': 'proxy.%d' % turn}}
    out.append(dns)
    for o in out:
        o['tag'] += '.%d' % turn
    return out


def group(tag):
    return tag.rpartition('.')[0]


def tunnel(tag, listen, at=None, **settings):
    """A listener on a socket file, or on an address and the port at. The settings name
    the target."""
    inbound = {'tag': tag, 'listen': listen, 'protocol': 'dokodemo-door', 'settings': settings}
    if at:
        inbound['port'] = at
    return inbound


def proxy_aaaa(s, six, node6, lan6=True):
    """Direct names have their own policy. Only managed networks get proxied AAAA."""
    return (lan6 and six == 'proxy' and proxy_dns(s) != 'off' and
            (s['proxyAAAA'] == 'dual' or s['proxyAAAA'] == 'auto' and bool(node6)))


def build(node, s, lan, sockets, names=(), router='', six='', pins=None, node6=False, lan6=True):
    """Build the configuration.

    lan is the IPv4 address that answers DNS, sockets the folder for listeners that
    only this program uses, names the servers of the nodes, and router the resolver
    that knows the names of the home network. six is proxy, block or empty."""
    outbounds = node_outbounds(node, s, pins, six)
    tags = [group(o['tag']) for o in outbounds]
    via_udp = 'proxy-udp' if 'proxy-udp' in tags else 'proxy'
    via_dns = 'proxy-dns' if 'proxy-dns' in tags else 'proxy'
    transport = proxy_dns(s)
    google = {'address': 'www.google.com', 'port': 443, 'network': 'tcp'}
    inbounds = [tunnel('resolver', lan, RESOLVER, address='1.1.1.1', port=53, network='tcp,udp'),
                tunnel('check', sockets + '/check', **google),
                {'tag': 'relay', 'listen': sockets + '/relay', 'protocol': 'http'}]
    if transport == 'udp':
        # Asked once at the start, before any traffic is taken over.
        inbounds.append(tunnel('check-dns', '127.0.0.1', PROBE_DNS, address=s['remote'], port=53, network='udp'))
    check_remote = remote6(s)
    if check_remote:
        inbounds.append(tunnel('check-remote', sockets + '/check-remote', address=s['remote'], port=53, network='tcp'))
    if six:
        inbounds.append(tunnel('resolver6', OWN6, RESOLVER, address='1.1.1.1', port=53, network='tcp,udp'))
    if six == 'proxy':
        # Tells whether the server of the node has IPv6.
        inbounds.extend(ipv6_listeners(sockets))
    # Where names are looked up at home unless listed, those abroad can lead to a wrong
    # address. A device that must use the node for everything then has to go by the name.
    distrust = s['resniff'] or s['mode'] == 'custom' and s['fallback'] == 'direct'
    for tag, port, look, resniff in (('clients', TPROXY, s['mode'] != 'global' or s['resniff'], s['resniff']),
                                     ('everything', EVERYTHING, distrust, True)):
        for name, listen in [(tag, '127.0.0.1')] + ([(tag + '6', '::1')] if six == 'proxy' else []):
            c = tunnel(name, listen, port, network='tcp,udp' if s['udp'] else 'tcp', followRedirect=True)
            c['streamSettings'] = {'sockopt': {'tproxy': 'tproxy'}}
            # Without routing by domain there is no need to look.
            if look:
                c['sniffing'] = {'enabled': True, 'destOverride': ['tls', 'http', 'quic'], 'routeOnly': not resniff}
            inbounds.append(c)

    routes = []

    def rule(to, **match):
        routes.append({'type': 'field', 'balancerTag' if to in tags else 'outboundTag': to, **match})

    def send(to, **match):
        if to == 'proxy' and via_udp != 'proxy':
            rule(via_udp, network='udp', **match)
        rule(to, network='tcp,udp', **match)

    def tag(names, to):
        rule(to, inboundTag=names)

    # Lookups that Xray makes itself carry the tag of their resolver. These rules come
    # before any that go by destination.
    tag(['resolver', 'resolver6'], 'dns')
    tag(['relay', 'check', *ipv6_names()] + (['check-remote'] if check_remote else []), 'proxy')
    tag(['check-dns', 'foreign-dns'], via_dns)
    tag(['local-dns'], 'direct')
    routes.append({'type': 'field', 'ip': ['geoip:private'], 'outboundTag': 'direct'})
    send('proxy', inboundTag=['everything', 'everything6'])

    both = 'UseIP' if six == 'proxy' else 'UseIPv4'
    through_node = 'UseIP' if proxy_aaaa(s, six, node6, lan6) else 'UseIPv4'
    home = {'address': router or 'localhost', 'tag': 'local-dns', 'skipFallback': True, 'finalQuery': True,
            'domains': ['domain:lan', 'domain:local', 'domain:home.arpa', 'regexp:^[^.]+$'], 'queryStrategy': both}
    resolvers = [home]
    if names:
        # Xray itself looks here for the server of the node, so this has to come before all
        # that leads through the node.
        resolvers.append({**home, 'address': s['local'], 'domains': ['full:' + v for v in names], 'queryStrategy': 'UseIP'})

    def resolve(to, domains=None):
        direct = {'address': s['local'], 'tag': 'local-dns', 'finalQuery': True, 'queryStrategy': both}
        host = s['remote']
        tcp = {'address': 'tcp://' + ('[%s]:53' % host if ':' in host else host),
               'tag': 'foreign-dns', 'finalQuery': True, 'queryStrategy': through_node}
        group = [direct] if to == 'direct' else [tcp]
        if to == 'proxy' and transport == 'udp':
            # Xray opens a connection for each tcp:// query, UDP queries share one. TCP
            # covers a lost answer.
            group.insert(0, {'address': host, 'tag': 'foreign-dns', 'timeoutMs': 2000, 'queryStrategy': through_node})
        for server in group:
            if domains:
                server.update(domains=domains, skipFallback=True)
            resolvers.append(server)

    for to, (domains, ips) in zip(('proxy', 'direct'), lists(s)):
        if domains:
            resolve(to, domains)
            send(to, domain=domains)
        if ips:
            send(to, ip=ips)
    if s['mode'] == 'split':
        resolve('direct', ['geosite:cn'])
        send('direct', domain=['geosite:cn'])
        send('direct', ip=['geoip:cn'])
    rest = s['fallback'] if s['mode'] == 'custom' else 'proxy'
    resolve(rest)
    send(rest)

    direct = {'protocol': 'freedom', 'tag': 'direct'}
    if s['resniff']:
        direct['streamSettings'] = {'sockopt': {'domainStrategy': 'UseIP'}}
    return {
        'log': {'loglevel': 'none'},
        'api': {'tag': 'api', 'listen': sockets + '/api', 'services': ['HandlerService', 'RoutingService']},
        'dns': {'servers': resolvers, 'queryStrategy': 'UseIP', 'disableFallbackIfMatch': True},
        'routing': {'domainStrategy': 'AsIs', 'rules': routes, 'balancers': [{'tag': t, 'selector': [t + '.']} for t in tags]},
        'inbounds': inbounds,
        'outbounds': outbounds + [direct],
    }


V6_PROBES = ('2606:4700:4700::1111', '2001:4860:4860::8888')


def ipv6_names(name='check6'):
    """Socket names for the different destinations of one IPv6 test."""
    return [name] + ['%s-%d' % (name, i) for i in range(1, len(V6_PROBES))]


def ipv6_listeners(sockets, name='check6'):
    return [tunnel(tag, sockets + '/' + tag, address=address, port=53, network='tcp')
            for tag, address in zip(ipv6_names(name), V6_PROBES)]


def remote6(s):
    """An IPv6 resolver that the node has to reach even for IPv4 lookups."""
    return s['remote'] if ':' in s['remote'] and proxy_dns(s) != 'off' else ''


def build_probe(items, sockets, pins=None, dns='223.5.5.5', ipv6=False, remote=''):
    """Each node's HTTPS and DNS tests share its one outbound."""
    inbounds, outbounds = [], []
    # Without this, looking up the server of a node would lead through a node.
    routes = [{'type': 'field', 'inboundTag': ['local-dns'], 'outboundTag': 'direct'}]
    for i, n in enumerate(items):
        name = str(i)
        checks = [tunnel(name, '%s/%s' % (sockets, name), address='www.google.com', port=443, network='tcp')]
        if remote:
            tag = name + '-remote'
            checks.append(tunnel(tag, sockets + '/' + tag, address=remote, port=53, network='tcp'))
        if ipv6:
            checks += ipv6_listeners(sockets, name + '-6')
        inbounds.extend(checks)
        outbounds.append(nodes.outbound(n, name, pins=pins))
        routes.append({'type': 'field', 'inboundTag': [c['tag'] for c in checks], 'outboundTag': name})
    outbounds.append({'protocol': 'freedom', 'tag': 'direct'})
    return {'log': {'loglevel': 'none'}, 'dns': {'servers': [{'address': dns, 'tag': 'local-dns'}]}, 'inbounds': inbounds, 'outbounds': outbounds,
            'routing': {'rules': routes}}


def build_rules_test(s):
    """Uses the rule files as build does, to see whether they load."""
    domains, ips = ['geosite:cn'], ['geoip:cn', 'geoip:private']
    for key in ('proxy', 'direct'):
        d, i = entries(s[key])
        domains, ips = domains + d, ips + i
    return {'outbounds': [{'protocol': 'freedom', 'tag': 'direct'}], 'routing': {'rules': [
        {'type': 'field', 'domain': domains, 'outboundTag': 'direct'},
        {'type': 'field', 'ip': ips, 'outboundTag': 'direct'}]}}
