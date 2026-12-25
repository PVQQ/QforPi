"""Nodes: share links, the manual form, and the Xray outbounds made from them.

A node is a flat dict of strings, except the port. Every way in ends in
normalize(), so what is stored is always something that Xray accepts.
"""
import base64
import binascii
import hashlib
import ipaddress
import json
import re
from urllib.parse import parse_qsl, unquote

from . import Failure

MAX_BYTES = 1 << 20
MAX_NODES = 256
UUID = re.compile(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
LABEL = re.compile(r'[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9])?')
PORTS = re.compile(r'\d{1,5}(-\d{1,5})?(,\d{1,5}(-\d{1,5})?)*')
RATE = re.compile(r'\d{1,6}(\.\d{1,3})?')

NAMES = {'vless': 'VLESS', 'vmess': 'VMess', 'trojan': 'Trojan', 'shadowsocks': 'Shadowsocks',
         'hysteria2': 'Hysteria2', 'socks': 'SOCKS', 'http': 'HTTP', 'wireguard': 'WireGuard', 'json': 'Xray JSON'}
SS_KEYS = {'2022-blake3-aes-128-gcm': 16, '2022-blake3-aes-256-gcm': 32, '2022-blake3-chacha20-poly1305': 32}
SS_METHODS = {'aes-128-gcm', 'aes-256-gcm', 'chacha20-poly1305', 'chacha20-ietf-poly1305',
              'xchacha20-poly1305', 'xchacha20-ietf-poly1305', *SS_KEYS}
FINGERPRINTS = {'chrome', 'firefox', 'safari', 'ios', 'android', 'edge', '360', 'qq', 'random', 'randomized',
                'randomizednoalpn'}
NETS = {'': 'raw', 'tcp': 'raw', 'raw': 'raw', 'ws': 'ws', 'websocket': 'ws', 'grpc': 'grpc', 'gun': 'grpc',
        'httpupgrade': 'httpupgrade', 'xhttp': 'xhttp', 'splithttp': 'xhttp', 'kcp': 'kcp', 'mkcp': 'kcp'}
XHTTP_MODES = {'', 'auto', 'packet-up', 'stream-up', 'stream-one'}
KCP_HEADERS = {'', 'none', 'dns', 'dtls', 'srtp', 'utp', 'wechat', 'wechat-video', 'wireguard'}
# The outbounds that lead to a server. Others would send traffic elsewhere.
JSON_PROTOCOLS = {'vless', 'vmess', 'trojan', 'shadowsocks', 'hysteria', 'socks', 'http', 'wireguard', 'masque'}

TRANSPORT = ('net', 'path', 'hostname', 'service', 'authority', 'mode', 'extra', 'header', 'seed')
SECURITY = ('security', 'sni', 'fp', 'alpn', 'pcs', 'vcn', 'ech', 'insecure', 'pbk', 'sid', 'spx', 'pqv')
STREAM = TRANSPORT + SECURITY + ('fm',)
FIELDS = {
    'vless': ('uuid', 'flow', 'encryption') + STREAM,
    'vmess': ('uuid', 'cipher') + STREAM,
    'trojan': ('password',) + STREAM,
    'shadowsocks': ('method', 'password') + STREAM,
    'hysteria2': ('password', 'obfs', 'ports', 'up', 'down', 'sni', 'pcs', 'vcn', 'ech', 'insecure', 'fm'),
    'socks': ('user', 'password'),
    'http': ('user', 'password') + SECURITY,
    'wireguard': ('secret', 'pubkey', 'psk', 'address', 'reserved', 'mtu'),
    'json': ('json',),
}


class Skip(Exception):
    """A link that cannot be used. The reason is one of protocol, transport, plain, invalid."""


def need(ok, why='invalid'):
    if not ok:
        raise Skip(why)


def is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_domain(host):
    return (0 < len(host) <= 253 and '.' in host and not is_ip(host) and
            all(LABEL.fullmatch(p) for p in host.split('.')))


def clean(text, limit):
    return len(text) <= limit and not any(ord(c) < 32 or ord(c) == 127 for c in text)


def unbase64(text, strict=False):
    """Decode either alphabet with or without padding."""
    text = re.sub(r'\s', '', text).replace('-', '+').replace('_', '/').rstrip('=')
    try:
        return base64.b64decode(text + '=' * (-len(text) % 4), validate=True)
    except (binascii.Error, ValueError):
        if strict:
            raise Skip('invalid') from None
        return None


def text64(text):
    raw = unbase64(text)
    if raw is None:
        return None
    try:
        return raw.decode('utf8')
    except UnicodeDecodeError:
        return None


def key32(text):
    """A 32-byte key in base64 or hex, returned as standard base64."""
    text = text.strip().replace(' ', '+')
    raw = bytes.fromhex(text) if re.fullmatch(r'[0-9a-fA-F]{64}', text) else unbase64(text, True)
    need(len(raw) == 32)
    return base64.b64encode(raw).decode()


def is_json_object(text):
    try:
        return isinstance(json.loads(text), dict)
    except (ValueError, RecursionError):
        return False


def keys(value):
    """All names in a JSON value, without case, because Xray ignores it even for letters
    such as the long s."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k).casefold()
            yield from keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from keys(v)


# Options that read or write files, run scripts, or leave by another way. They have no
# place in what a subscription sends.
FORBIDDEN = {'masterkeylog', 'certificates', 'certificatefile', 'keyfile', 'dialerproxy', 'script', 'sockopt', 'echsockopt'}


def is_harmless(text):
    return is_json_object(text) and len(text) <= 8192 and not FORBIDDEN & set(keys(json.loads(text)))


def is_private(host):
    if is_ip(host):
        a = ipaddress.ip_address(host)
        return a.is_private or a.is_loopback or a.is_link_local
    return host.endswith(('.lan', '.local', '.home.arpa', '.internal'))


# ---------------------------------------------------------------- validation

def normalize(raw):
    """Check a dict of fields and return the node, or raise Skip."""
    kind = raw.get('type')
    need(kind in FIELDS, 'protocol')
    n = {k: str(raw.get(k) or '').strip() for k in FIELDS[kind]}
    n = {k: v for k, v in n.items() if v}
    n['type'] = kind
    get = lambda k: n.get(k, '')
    if kind == 'json':
        check_json(n)
    else:
        n['host'] = str(raw.get('host') or '').strip().strip('[]').lower().rstrip('.')
        need(is_ip(n['host']) or is_domain(n['host']))
        try:
            n['port'] = int(raw.get('port') or 0)
        except (TypeError, ValueError):
            raise Skip('invalid') from None
        need(0 < n['port'] < 65536)
    if kind in ('vless', 'vmess'):
        n['uuid'] = get('uuid').lower()
        if re.fullmatch('[0-9a-f]{32}', n['uuid']):
            n['uuid'] = '-'.join([n['uuid'][a:b] for a, b in ((0, 8), (8, 12), (12, 16), (16, 20), (20, 32))])
        need(UUID.fullmatch(n['uuid']))
    if kind == 'vless':
        need(get('flow') in ('', 'xtls-rprx-vision', 'xtls-rprx-vision-udp443'))
        # The setting for QUIC decides about the suffix.
        if get('flow'):
            n['flow'] = 'xtls-rprx-vision'
        if get('encryption') in ('', 'none'):
            n.pop('encryption', None)
        else:
            need(re.fullmatch(r'mlkem768x25519plus\.(native|xorpub|random)\.[01]rtt(\.[\w-]+)*\.[\w-]{43,}', get('encryption')))
    if kind == 'vmess':
        n['cipher'] = get('cipher').lower() or 'auto'
        # Xray has dropped the ciphers none and zero. Auto takes their place.
        if n['cipher'] not in ('aes-128-gcm', 'chacha20-poly1305'):
            n['cipher'] = 'auto'
    if kind == 'shadowsocks':
        n['method'] = get('method').lower()
        need(n['method'] in SS_METHODS, 'protocol')
        if n['method'] in SS_KEYS:
            parts = get('password').split(':')
            need(len(parts) == 1 or 'aes' in n['method'])
            for part in parts:
                need(len(unbase64(part, True)) == SS_KEYS[n['method']])
    if kind in ('trojan', 'shadowsocks', 'hysteria2'):
        need(get('password') and clean(get('password'), 1024))
    if kind in ('socks', 'http'):
        need(clean(get('user'), 255) and clean(get('password'), 255) and (get('user') or not get('password')))
    if kind == 'hysteria2':
        need(clean(get('obfs'), 1024))
        need(not get('ports') or PORTS.fullmatch(get('ports')) and
             all(0 < int(p) < 65536 for p in re.split('[-,]', get('ports'))))
        need(all(not get(k) or RATE.fullmatch(get(k)) and float(get(k)) >= 1 for k in ('up', 'down')))
    if kind == 'wireguard':
        check_wireguard(n)
    if 'net' in FIELDS[kind]:
        check_transport(n)
    if 'sni' in FIELDS[kind]:
        check_security(n)
    if kind in ('vless', 'trojan') and get('security') == '' and not get('encryption'):
        # Xray refuses the whole config with such a node in it.
        need(is_private(n['host']), 'plain')
    if get('fm'):
        need(is_harmless(n['fm']) and set(json.loads(n['fm'])) <= {'tcp', 'udp', 'quicParams'})
    n = {k: v for k, v in n.items() if v}
    n['id'] = hashlib.sha256(json.dumps(n, sort_keys=True).encode()).hexdigest()[:24]
    n['name'] = label(raw.get('name'), n)
    return n


def label(name, n):
    name = str(name or '').strip()
    secrets = [n[k] for k in ('uuid', 'password', 'secret', 'pbk') if len(n.get(k, '')) > 5]
    if not name or not clean(name, 192) or '://' in name or any(s in name for s in secrets):
        return NAMES[n['type']] + (' · %d' % n['port'] if n.get('port') else '')
    return name


def check_transport(n):
    get = lambda k: n.get(k, '')
    need(get('net').lower() in NETS, 'transport')
    net = n['net'] = NETS[get('net').lower()]
    used = {'raw': ('header', 'path', 'hostname'), 'ws': ('path', 'hostname'), 'httpupgrade': ('path', 'hostname'),
            'xhttp': ('path', 'hostname', 'mode', 'extra'), 'grpc': ('service', 'authority', 'mode'),
            'kcp': ('header', 'seed')}[net]
    for k in TRANSPORT[1:]:
        if k not in used:
            n.pop(k, None)
    need(all(clean(get(k), 2048) for k in ('path', 'hostname', 'service', 'authority', 'seed')))
    if net != 'raw' and not get('encryption'):
        # Vision needs TLS or REALITY right on the connection.
        n.pop('flow', None)
    if net == 'raw':
        need(get('header') in ('', 'none', 'http'), 'transport')
        if get('header') != 'http':
            for k in ('header', 'path', 'hostname'):
                n.pop(k, None)
    elif net == 'kcp':
        need(get('header') in KCP_HEADERS, 'transport')
        if get('header') == 'none':
            del n['header']
    elif net == 'grpc':
        n['mode'] = 'multi' if get('mode') == 'multi' else ''
    elif net == 'xhttp':
        need(get('mode') in XHTTP_MODES, 'transport')
        need(not get('extra') or is_harmless(n['extra']))


def check_security(n):
    get = lambda k: n.get(k, '')
    if n['type'] == 'hysteria2':
        security = 'tls'
    else:
        security = get('security').lower()
        need(security in ('', 'none', 'tls', 'reality'), 'transport')
        n['security'] = security = '' if security == 'none' else security
    if not security:
        for k in SECURITY:
            n.pop(k, None)
        return
    if get('sni'):
        n['sni'] = n['sni'].lower().rstrip('.')
        need(is_domain(n['sni']) or is_ip(n['sni']))
    if get('fp'):
        n['fp'] = n['fp'].lower() if n['fp'].lower() in FINGERPRINTS else ''
    if security == 'reality':
        need(n['net'] in ('raw', 'xhttp', 'grpc'), 'transport')
        n['pbk'] = get('pbk').rstrip('=')
        raw = unbase64(n['pbk'], True)
        need(len(raw) == 32 and any(raw))
        n['pbk'] = base64.urlsafe_b64encode(raw).decode().rstrip('=')
        need(re.fullmatch(r'([0-9a-fA-F]{2}){0,8}', get('sid')))
        need(get('sni'))
        if not get('spx').startswith('/') or not clean(get('spx'), 512) or re.search(r'%(?![0-9a-fA-F]{2})', get('spx')):
            # Xray crashes on a path that is no URL. It only matters for visits to
            # a server that turns out not to be the node.
            n['spx'] = '/'
        if get('pqv'):
            need(len(unbase64(n['pqv'], True)) == 1952)
        for k in ('alpn', 'pcs', 'vcn', 'ech', 'insecure'):
            n.pop(k, None)
        return
    for k in ('pbk', 'sid', 'spx', 'pqv'):
        n.pop(k, None)
    if get('alpn'):
        n['alpn'] = ','.join(filter(None, (p.strip() for p in n['alpn'].split(','))))
        need(all(p in ('h3', 'h2', 'http/1.1') for p in n['alpn'].split(',')))
    if get('pcs'):
        pins = [p.replace(':', '').lower() for p in re.split(r'[,~\s]+', n['pcs']) if p]
        need(all(re.fullmatch('[0-9a-f]{64}', p) for p in pins))
        n['pcs'] = ','.join(pins)
    need(clean(get('vcn'), 1024) and clean(get('ech'), 4096))
    n['insecure'] = '1' if get('insecure').lower() in ('1', 'true') and not get('pcs') else ''


def check_wireguard(n):
    get = lambda k: n.get(k, '')
    n['secret'], n['pubkey'] = key32(get('secret')), key32(get('pubkey'))
    if get('psk'):
        n['psk'] = key32(n['psk'])
    addresses = [a for a in re.split(r'[,\s]+', get('address')) if a]
    need(addresses)
    try:
        # Xray takes single addresses here, with or without the prefix.
        n['address'] = ','.join(str(ipaddress.ip_interface(a).ip) for a in addresses)
    except ValueError:
        raise Skip('invalid') from None
    if get('reserved'):
        value = n['reserved']
        parts = re.findall(r'\d+', value) if re.fullmatch(r'[\[\]\d,\s]+', value) else list(unbase64(value, True))
        need(len(parts) == 3 and all(0 <= int(p) < 256 for p in parts))
        n['reserved'] = ','.join(str(p) for p in parts)
    if get('mtu'):
        need(n['mtu'].isdigit() and 576 <= int(n['mtu']) <= 9000)


def check_json(n):
    """An outbound in Xray's own format, for what the form does not cover."""
    text = n.get('json', '')
    need(len(text) <= 16384)
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        raise Skip('invalid') from None
    if isinstance(value, dict) and isinstance(value.get('outbounds'), list) and value['outbounds']:
        value = value['outbounds'][0]
    need(isinstance(value, dict))
    need(str(value.get('protocol')).lower() in JSON_PROTOCOLS, 'protocol')
    value.pop('tag', None)
    value.pop('mux', None)
    need('dialerproxy' not in keys(value))
    settings, stream = value.get('settings'), value.get('streamSettings', {})
    need(isinstance(settings, dict) and isinstance(stream, dict))
    if value['protocol'].lower() == 'wireguard':
        # Xray would otherwise create a network interface, and change the kernel for it.
        for k in [k for k in settings if k.lower() == 'nokerneltun']:
            del settings[k]
        settings['noKernelTun'] = True
    n['json'] = json.dumps(value, ensure_ascii=False, sort_keys=True)
    host, port = str(settings.get('address') or ''), settings.get('port')
    if value['protocol'].lower() == 'wireguard':
        peers = settings.get('peers')
        need(isinstance(peers, list) and peers and isinstance(peers[0], dict))
        host, port = split_host(str(peers[0].get('endpoint') or ''))
    if (is_ip(host) or is_domain(host.lower())) and str(port).isdigit() and 0 < int(port) < 65536:
        n['host'], n['port'] = host.lower(), int(port)


# --------------------------------------------------------------- share links

def split_host(text):
    """Return the host and the port, which stays text as it may name a range."""
    m = re.fullmatch(r'\[([0-9a-fA-F:.]+)\](?::([\d,-]+))?', text) or re.fullmatch(r'([^:\[\]]+)(?::([\d,-]+))?', text)
    return (m[1], m[2] or '') if m else ('', '')


def split_link(line):
    """scheme://user@host:port/?query#name, decoded except for the user part."""
    scheme, _, rest = line.partition('://')
    rest, _, name = rest.partition('#')
    rest, _, query = rest.partition('?')
    user, at, server = rest.rpartition('@')
    host, port = split_host(server.partition('/')[0])
    q = {k.lower() if k.lower() in ('type', 'security') else k: v for k, v in parse_qsl(query, keep_blank_values=True)}
    return scheme.lower(), user if at else '', host, port, q, unquote(name)


def stream(q, security=''):
    """The parameters that VLESS, VMess, Trojan and Shadowsocks links share."""
    get = lambda *names: next((q[k] for k in names if q.get(k)), '')
    n = {'net': get('type'), 'path': get('path'), 'hostname': get('host'), 'service': get('serviceName'),
         'authority': get('authority'), 'mode': get('mode'), 'extra': get('extra'), 'header': get('headerType'),
         'seed': get('seed'), 'security': q.get('security', security), 'sni': get('sni', 'peer', 'servername'),
         'fp': get('fp'), 'alpn': get('alpn'), 'pcs': get('pcs'), 'vcn': get('vcn'), 'ech': get('ech'),
         'insecure': get('allowInsecure', 'insecure', 'allow_insecure'), 'pbk': get('pbk'), 'sid': get('sid'),
         'spx': get('spx'), 'pqv': get('pqv'), 'fm': get('fm')}
    return n


def guess_sni(n):
    """Without a name for TLS, most clients take the one in the Host header."""
    if n.get('security') == 'tls' and not n.get('sni'):
        for host in (n.get('hostname', ''), n['host']):
            if is_domain(host.lower()):
                n['sni'] = host
                break
    return n


def parse_vmess(line):
    raw = text64(line[8:].partition('#')[0])
    if raw is None or not raw.lstrip().startswith('{'):
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        raise Skip('invalid') from None
    get = lambda k: str(v.get(k) if v.get(k) is not None else '')
    net = get('net').lower() or 'tcp'
    n = {'type': 'vmess', 'name': get('ps'), 'host': get('add'), 'port': get('port'), 'uuid': get('id'),
         'cipher': get('scy') or get('security'), 'net': net, 'hostname': get('host'), 'path': get('path'),
         'security': get('tls'), 'sni': get('sni'), 'alpn': get('alpn'), 'fp': get('fp'), 'pcs': get('pcs'),
         'insecure': get('insecure') or get('allowInsecure')}
    if net in ('tcp', 'raw', 'kcp', 'mkcp'):
        n['header'], n['seed'] = get('type'), get('path')
    elif net == 'grpc':
        n['service'], n['authority'], n['mode'] = get('path'), get('host'), get('type')
    elif net in ('xhttp', 'splithttp'):
        n['mode'] = get('type') if get('type') in XHTTP_MODES else ''
    return n


def parse_ss(line):
    body, _, name = line[5:].partition('#')
    if '@' not in body:
        whole = text64(body.partition('?')[0].rstrip('/'))
        need(whole and '@' in whole)
        user, _, server = whole.rpartition('@')
        host, port, q = *split_host(server), {}
    else:
        _, user, host, port, q, _ = split_link(line)
        user = unquote(user)
        if ':' not in user:
            user = text64(user) or ''
    method, _, password = user.partition(':')
    need(not q.get('plugin'), 'transport')
    return {**stream(q), 'type': 'shadowsocks', 'name': unquote(name), 'host': host, 'port': port,
            'method': method, 'password': password}


def parse(line):
    """Return the node in one line, or raise Skip."""
    need(len(line) <= 8192)
    scheme = line.partition('://')[0].lower()
    if scheme == 'vmess':
        n = parse_vmess(line)
        if n:
            return normalize(guess_sni(n))
    if scheme == 'ss':
        return normalize(guess_sni(parse_ss(line)))
    _, user, host, port, q, name = split_link(line)
    n = {'name': name, 'host': host, 'port': port}
    if scheme == 'vless':
        n.update(stream(q), type='vless', uuid=unquote(user), flow=q.get('flow'), encryption=q.get('encryption'))
    elif scheme == 'vmess':
        n.update(stream(q), type='vmess', uuid=unquote(user), cipher=q.get('encryption'))
    elif scheme == 'trojan':
        n.update(stream(q, 'tls'), type='trojan', password=unquote(user))
    elif scheme in ('hysteria2', 'hy2'):
        need(q.get('obfs', '') in ('', 'none', 'salamander'), 'transport')
        first, _, more = port.partition(',')
        n.update(type='hysteria2', port=first.partition('-')[0] or 443, password=unquote(user),
                 ports=q.get('mport') or (port if more or '-' in port else ''),
                 obfs=q.get('obfs-password') if q.get('obfs') == 'salamander' else '',
                 sni=q.get('sni') or q.get('peer'), pcs=q.get('pinSHA256') or q.get('pcs'), vcn=q.get('vcn'),
                 ech=q.get('ech'), insecure=q.get('insecure') or q.get('allowInsecure'), fm=q.get('fm'),
                 up=re.sub(r'\s*[mM]bps$', '', q.get('upmbps') or ''), down=re.sub(r'\s*[mM]bps$', '', q.get('downmbps') or ''))
        if not n['sni'] and is_domain(host.lower()):
            n['sni'] = host
    elif scheme in ('socks', 'socks5'):
        user = user if ':' in user else text64(unquote(user)) or user
        name, _, password = user.partition(':')
        n.update(type='socks', user=unquote(name), password=unquote(password))
    elif scheme in ('wireguard', 'wg'):
        get = lambda *names: next((q[k] for k in names if q.get(k)), '')
        n.update(type='wireguard', secret=unquote(user), pubkey=get('publickey', 'publicKey'), mtu=get('mtu'),
                 psk=get('presharedkey', 'presharedKey'), address=get('address', 'ip'), reserved=get('reserved'))
    else:
        raise Skip('protocol')
    return normalize(guess_sni(n))


def parse_all(body, own=False):
    """Read links or a subscription. Return the nodes and why others were left out. Only
    what the user has typed may be an outbound in Xray's own format."""
    if isinstance(body, bytes):
        if len(body) > MAX_BYTES:
            raise Failure('size')
        body = body.decode('utf8', 'replace')
    data = body.lstrip('\ufeff').strip()
    if own and data.startswith('{') and is_json_object(data):
        try:
            return [normalize({'type': 'json', 'json': data, 'name': json.loads(data).get('tag')})], {}
        except Skip as e:
            raise Failure('nodes', str(e)) from None
    if '://' not in data:
        data = text64(data)
        if not data:
            raise Failure('nodes')
    nodes, seen, skipped = [], set(), {}
    for line in data.splitlines():
        line = line.strip()
        if not line or line.startswith(('#', '//')) or '://' not in line:
            continue
        try:
            n = parse(line)
        except Skip as e:
            skipped[str(e)] = skipped.get(str(e), 0) + 1
            continue
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError):
            skipped['invalid'] = skipped.get('invalid', 0) + 1
            continue
        if n['id'] in seen:
            continue
        if len(nodes) >= MAX_NODES:
            raise Failure('size')
        seen.add(n['id'])
        nodes.append(n)
    if not nodes:
        raise Failure('nodes', max(skipped, key=skipped.get) if skipped else '')
    return nodes, skipped


# ----------------------------------------------------------------- outbounds

def server_key(n):
    """What a certificate that the user trusts is remembered for."""
    return '%s:%s|%s' % (n.get('host'), n.get('port'), n.get('sni', ''))


def reality_hello(name):
    """android and 360 have no TLS 1.3, and the random ones may draw a hello that
    newer REALITY servers refuse."""
    return 'chrome' if name in ('', 'android', '360', 'random', 'randomized', 'randomizednoalpn') else name


def tls_settings(n, pins):
    t = {'serverName': n.get('sni', '')}
    if n.get('fp'):
        t['fingerprint'] = n['fp']
    if n.get('alpn'):
        t['alpn'] = n['alpn'].split(',')
    # A pin replaces the check that a link with allowInsecure asks to skip, which
    # Xray no longer offers.
    pin = n.get('pcs') or (pins.get(server_key(n)) if n.get('insecure') else '')
    if pin:
        t['pinnedPeerCertSha256'] = pin
    if n.get('vcn'):
        t['verifyPeerCertByName'] = n['vcn']
    if n.get('ech'):
        t['echConfigList'] = n['ech']
    return t


def stream_settings(n, pins):
    get = lambda k: n.get(k, '')
    if n['type'] == 'hysteria2':
        mask = json.loads(n['fm']) if get('fm') else {}
        udp = list(mask.get('udp') or [])
        if get('obfs'):
            udp.append({'type': 'salamander', 'settings': {'password': n['obfs']}})
        if get('ports'):
            udp.append({'type': 'udphop', 'settings': {'mode': 'intervalRemote', 'remotePorts': n['ports']}})
        quic = dict(mask.get('quicParams') or {})
        if get('up'):
            quic.update(congestion='brutal', brutalUp=n['up'] + ' mbps')
        if get('down'):
            quic['brutalDown'] = n['down'] + ' mbps'
        s = {'network': 'hysteria', 'security': 'tls', 'tlsSettings': {**tls_settings(n, pins), 'alpn': ['h3']},
             'hysteriaSettings': {'version': 2, 'auth': n['password']}}
        mask.update({k: v for k, v in (('udp', udp), ('quicParams', quic)) if v})
        return {**s, 'finalmask': mask} if mask else s
    s = {'network': get('net') or 'raw'}
    net, path, host = s['network'], get('path'), get('hostname')
    mask = json.loads(n['fm']) if get('fm') else {}
    if net == 'raw' and get('header') == 'http':
        request = {'path': path.split(',') if path else ['/']}
        if host:
            request['headers'] = {'Host': host.split(',')}
        s['rawSettings'] = {'header': {'type': 'http', 'request': request}}
    elif net == 'ws':
        s['wsSettings'] = {'path': path, 'host': host}
    elif net == 'httpupgrade':
        s['httpupgradeSettings'] = {'path': path, 'host': host}
    elif net == 'grpc':
        s['grpcSettings'] = {'serviceName': get('service'), 'authority': get('authority'), 'multiMode': get('mode') == 'multi'}
    elif net == 'xhttp':
        s['xhttpSettings'] = {'path': path, 'host': host, 'mode': get('mode') or 'auto'}
        if get('extra'):
            s['xhttpSettings']['extra'] = json.loads(n['extra'])
    elif net == 'kcp':
        s['kcpSettings'] = {}
        if 'udp' not in mask:
            # What used to be the header and the seed of mKCP.
            udp = [{'type': 'mkcp-legacy', 'settings': {'value': get('seed')}}]
            if get('header'):
                udp.insert(0, {'type': 'mkcp-legacy', 'settings': {'header': n['header'].replace('-video', '')}})
            mask['udp'] = udp
    if get('security') == 'tls':
        s.update(security='tls', tlsSettings=tls_settings(n, pins))
    elif get('security') == 'reality':
        s.update(security='reality', realitySettings={
            'serverName': n['sni'], 'fingerprint': reality_hello(get('fp')), 'password': n['pbk'],
            'shortId': get('sid'), 'spiderX': get('spx') or '/'})
        if get('pqv'):
            s['realitySettings']['mldsa65Verify'] = n['pqv']
    if mask:
        s['finalmask'] = mask
    return s


def outbound(n, tag, quic=False, timeout=0, pins=None):
    """Connect to the node. The timeout in milliseconds ends dead TCP connections."""
    pins = pins or {}
    kind, get = n['type'], lambda k: n.get(k, '')
    # Look up the server with the DNS of Xray. The one of the system can be a program on
    # this Pi that asks Xray in turn.
    sockopt = {'domainStrategy': 'UseIPv4v6'}
    if kind == 'json':
        out = {**json.loads(n['json']), 'tag': tag}
        if 'sockopt' not in keys(out):
            out['streamSettings'] = {**out.get('streamSettings', {}), 'sockopt': sockopt}
        return out
    server = {'address': n['host'], 'port': n['port']}
    out = {'tag': tag, 'protocol': kind, 'settings': server}
    if kind == 'wireguard':
        host = '[%s]' % n['host'] if ':' in n['host'] else n['host']
        peer = {'publicKey': n['pubkey'], 'endpoint': '%s:%d' % (host, n['port']), 'keepAlive': 25}
        if get('psk'):
            peer['preSharedKey'] = n['psk']
        out['settings'] = {'secretKey': n['secret'], 'address': n['address'].split(','), 'peers': [peer],
                           'mtu': int(get('mtu') or 1280), 'noKernelTun': True}
        if get('reserved'):
            out['settings']['reserved'] = [int(p) for p in n['reserved'].split(',')]
        out['streamSettings'] = {'sockopt': sockopt}
        return out
    if kind == 'vless':
        flow = get('flow') + ('-udp443' if quic and get('flow') else '')
        server.update(id=n['uuid'], flow=flow, encryption=get('encryption') or 'none')
    elif kind == 'vmess':
        server.update(id=n['uuid'], security=n['cipher'])
    elif kind == 'trojan':
        server['password'] = n['password']
    elif kind == 'shadowsocks':
        server.update(method=n['method'], password=n['password'])
    elif kind == 'hysteria2':
        out['protocol'] = 'hysteria'
        server['version'] = 2
    elif get('user'):
        server.update({'user': n['user'], 'pass': get('password')})
    if timeout and kind != 'hysteria2':
        sockopt['tcpUserTimeout'] = timeout
    out['streamSettings'] = {**stream_settings(n, pins), 'sockopt': sockopt}
    return out


def shares_connection(n):
    """True where one outbound has to carry everything. A WireGuard server keeps a
    single session per key, and Hysteria shares its connection anyway."""
    return n['type'] in ('hysteria2', 'wireguard', 'json')
