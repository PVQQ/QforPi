"""Runs the whole gateway between a client, a router, a node and a small internet.

usage: sudo python3 tests/network.py XRAY RULES [name of a test ...]
RULES holds geoip.dat and geosite.dat."""
import contextlib
import ctypes
import http.client
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import lab          # noqa: E402
import protocols    # noqa: E402

SIX = os.path.exists('/proc/sys/net/ipv6')
results = []


def in_space(space, work):
    """Call work with the network of a namespace, in a thread of its own."""
    out = []

    def enter():
        with open('/run/netns/q-' + space) as f:
            if ctypes.CDLL(None, use_errno=True).setns(f.fileno(), 0x40000000):
                out.append(OSError('setns'))
                return
        try:
            out.append(work())
        except Exception as e:
            out.append(e)
    t = threading.Thread(target=enter)
    t.start()
    t.join()
    if isinstance(out[0], Exception):
        raise out[0]
    return out[0]


class Panel:
    """The page, as a browser on the client sees it."""

    def __init__(self, password):
        self.cookie = ''
        status, body, headers = self.post('login', {'password': password})
        assert body == {'ok': True}, body
        self.cookie = headers['Set-Cookie'].split(';')[0]

    def post(self, path, body, headers=None, space='client'):
        def work():
            c = http.client.HTTPConnection(lab.PI, 8866, timeout=60)
            c.request('POST', '/api/' + path, json.dumps(body), headers if headers is not None else {'X-QforPi': '1', 'Cookie': self.cookie})
            r = c.getresponse()
            data = r.read()
            return r.status, json.loads(data) if data else None, r.headers
        return in_space(space, work)

    def call(self, action, **extra):
        status, body, _ = self.post('action', {'action': action, **extra})
        assert status == 200, (status, body)
        return body

    def ok(self, action, **extra):
        r = self.call(action, **extra)
        assert 'error' not in r, (action, r)
        return r

    def options(self, **change):
        return {**self.ok('state')['options'], **change}

    def wait(self, status='running', limit=60, **want):
        end = time.time() + limit
        while True:
            s = self.ok('state')
            if s['status'] == status and all(s[k] == v for k, v in want.items()):
                return s
            assert time.time() < end, (s['status'], s['detail'], {k: s[k] for k in want})
            time.sleep(0.4)

    def apply(self, action='apply', **change):
        s = self.ok(action, options=self.options(**change))
        return self.wait() if s['enabled'] else s


def expect(name, got, want):
    good = re.search(want, str(got)) if isinstance(want, str) else got == want
    results.append(bool(good))
    print('%s %s%s' % ('ok  ' if good else 'FAIL', name, '' if good else ': got %r, want %r' % (got, want)), flush=True)


class World:
    def __init__(self, xray, rules, udp_dns=True, ipv6=SIX):
        self.folder = f = tempfile.mkdtemp(prefix='qforpi-test-')
        os.chmod(f, 0o755)
        self.xray, self.ipv6 = xray, ipv6
        lab.build(f, ipv6)
        lab.certificates(f)
        os.makedirs(f + '/www')
        self.internet = lab.spawn('inet', sys.executable, HERE + '/lab.py', 'internet', f, *([] if udp_dns else ['no-udp-dns']),
                                  stderr=open(f + '/internet.err', 'w'))
        if ipv6:
            self.radvd = lab.spawn('router', 'radvd', '-n', '-C', f + '/radvd.conf', '-p', f + '/radvd.pid', '-u', 'root')
        path, self.links = protocols.servers(xray, f)
        config = json.load(open(path))
        config['inbounds'].append({'listen': lab.NODE, 'port': 20900, 'protocol': 'http', 'settings': {'users': [{'user': 'u', 'pass': 'p'}]}})
        json.dump(config, open(path, 'w'))
        self.start_node()
        os.makedirs(f + '/home', 0o700)
        os.makedirs(f + '/data')
        os.makedirs(f + '/run', 0o711)
        os.makedirs(f + '/rules')
        for name in ('geoip.dat', 'geosite.dat'):
            shutil.copy(rules + '/' + name, f + '/rules/' + name)
        self.env = {**os.environ, 'QFORPI_HOME': f + '/home', 'QFORPI_RUN': f + '/run', 'QFORPI_DATA': f + '/data', 'QFORPI_XRAY': xray, 'QFORPI_RULES': f + '/rules',
                    'QFORPI_DEBUG': '1', 'SSL_CERT_FILE': f + '/ca.pem', 'PYTHONPATH': os.path.dirname(HERE)}
        self.env = {k: v for k, v in self.env.items() if 'proxy' not in k.lower()}
        lab.spawn('pi', sys.executable, '-m', 'qforpi', 'passwd', env=self.env, stdin=os.popen('echo "test password"')).wait()
        self.start_qforpi()
        self.panel = self.wait_panel()

    def start_node(self):
        self.node = lab.spawn('inet', self.xray, 'run', '-config', self.folder + '/node.json', stdout=open(self.folder + '/node.log', 'a'))

    def start_qforpi(self):
        self.qforpi = lab.spawn('pi', sys.executable, '-m', 'qforpi', 'serve', env=self.env, stderr=open(self.folder + '/qforpi.err', 'a'), stdout=None)

    def restart(self):
        self.qforpi.terminate()
        self.qforpi.wait(20)
        self.start_qforpi()
        self.panel = self.wait_panel()
        self.panel.wait()

    def wait_panel(self):
        for _ in range(100):
            with contextlib.suppress(OSError):
                return Panel('test password')
            time.sleep(0.3)
        raise SystemExit('no panel\n' + open(self.folder + '/qforpi.err').read())

    def close(self):
        errors = open(self.folder + '/qforpi.err').read() + open(self.folder + '/internet.err').read()
        self.qforpi.terminate()
        try:
            self.qforpi.wait(20)
        except Exception:
            print('FAIL qforpi does not stop')
            results.append(False)
        for p in (self.node, self.internet):
            p.kill()
        expect('no errors were printed', errors, r'^$')
        lab.destroy()
        shutil.rmtree(self.folder, ignore_errors=True)

    def client(self, code, space='client', **k):
        return lab.client(space, 'print(%s)' % code, **k)

    def use(self, name, **options):
        """Add one node and choose it."""
        r = self.panel.ok('import', source=self.links[name], group='manual')
        return self.panel.apply('start', selected=r['focus'], **options)


def test_protocols(w):
    p = w.panel
    r = p.ok('import', source='\n'.join(w.links.values()) + '\ntuic://x@y:1\nssr://abc\nvless://%s@8.8.8.8:80?type=tcp' % protocols.UID, group='manual')
    expect('all links are read', (r['added'], r['skipped']), (len(w.links), {'protocol': 2, 'plain': 1}))
    r = p.ok('saveNode', id='', node=protocols.http_node())
    for n in r['nodes']:
        t = p.call('test', id=n['id'])
        expect('test ' + n['name'], t.get('ms', t), r'^[1-9]\d*$')
    first = True
    for n in r['nodes']:
        # Real traffic of a client: TCP, DNS and UDP.
        if first:
            p.apply('start', selected=n['id'])
            first = False
        else:
            p.ok('use', id=n['id'])
        s = p.wait()
        got = w.client("web('%s'), lookup('www.example.com'), udp('%s')" % (lab.SITE, lab.SITE))
        udp = 'failed' if n['type'] == 'HTTP' else lab.NODE
        expect('traffic ' + n['name'], got, r"^%s %s %s %s" % (re.escape(lab.NODE), re.escape(lab.SITE), re.escape(lab.SITE), udp))
        want = 'tcp-after-probe' if n['type'] == 'HTTP' else 'udp'
        expect('dns ' + n['name'], s['dns'], '^%s$' % want)


def test_split(w):
    p, c = w.panel, w.client
    r = p.ok('import', source=w.links['vless reality vision'], group='manual')
    off = "web('%s'), web('%s'), lookup('www.example.com'), udp('%s')" % (lab.SITE, lab.MAINLAND, lab.SITE)
    expect('off: plain gateway', c(off), r'^%s \S+ %s \S+ %s %s$' % (lab.ROUTER_WAN, lab.ROUTER_WAN, lab.POISON, lab.ROUTER_WAN))
    p.apply('start', selected=r['focus'], ipv6='direct')
    expect('proxied and direct', c("web('%s'), web('%s')" % (lab.SITE, lab.MAINLAND)), '^%s \\S+ %s ' % (lab.NODE, lab.ROUTER_WAN))
    expect('other devices are left alone', c("web('%s'), lookup('www.example.com', server='192.168.1.1')" % lab.SITE, 'other'), '^' + lab.ROUTER_WAN)
    expect('names abroad are clean, others local', c("lookup('www.example.com'), lookup('www.baidu.com'), lookup('www.google.com', server='8.8.8.8')"),
           '^%s %s %s$' % (lab.SITE, lab.MAINLAND, lab.GOOGLE))
    expect('AAAA is empty', c("lookup('www.example.com', 28), lookup('www.baidu.com', 28)"), '^none 0 none 0$')
    expect('TXT is passed on, HTTPS is empty', c("lookup('www.example.com', 16), lookup('www.example.com', 65)"), 'poisoned=0.* none 0$')
    expect('udp', c("udp('%s'), udp('%s'), udp('%s', 443), udp('%s', 443)" % (lab.SITE, lab.MAINLAND, lab.SITE, lab.MAINLAND)),
           '^%s %s refused %s$' % (lab.NODE, lab.ROUTER_WAN, lab.ROUTER_WAN))
    log = open(w.folder + '/log').read()
    asked = {(m[1], m[2]) for m in re.finditer(r'dns-tcp (\S+) (\S+)|udp (\S+) (\S+) 53', log)}
    expect('no name abroad was asked in the open', any('%s %s 53' % (lab.ROUTER_WAN, lab.DNS_FAR) in line for line in log.splitlines()), False)
    s = p.ok('state')
    expect('the client is listed', [d['ip'] for d in s['devices']], [lab.CLIENT])
    expect('checks', (p.ok('check')['http'], p.ok('dnsCheck')['address']), (204, lab.GOOGLE))
    # A forwarded port on the router leads to a client that uses the Pi.
    server = lab.spawn('client', sys.executable, '-c', '''
import socket
s=socket.socket(); s.setsockopt(1,2,1); s.bind(('',2222)); s.listen()
while True:
    c,a=s.accept(); d=c.recv(100); c.sendall(b'hello '+d); c.close()''')
    time.sleep(0.5)
    got = lab.client('inet', "s=socket.create_connection(('%s',2222),5,source_address=('%s',0)); s.settimeout(5); s.send(b'x'); print(s.recv(100))" % (lab.ROUTER_WAN, lab.SITE))
    server.kill()
    expect('forwarded port still works', got, "hello x")
    expect('no redirects', lab.ns('client', 'ip route get 180.101.50.188'), 'via ' + lab.PI)
    # The lists of the user
    p.apply(proxy=lab.MAINLAND, direct=lab.SITE)
    expect('own lists by address', c("web('%s'), web('%s')" % (lab.SITE, lab.MAINLAND)), '^%s \\S+ %s ' % (lab.ROUTER_WAN, lab.NODE))
    p.apply(proxy='geosite:baidu', direct='example.com')
    expect('own lists by name', c("lookup('www.example.com'), lookup('www.baidu.com')"), '^%s %s$' % (lab.POISON, lab.MAINLAND))
    expect('bad entries are named', (p.call('apply', options=p.options(proxy='geosite:nonsense')), p.call('apply', options=p.options(direct='a b..c'))),
           ({'error': 'entry', 'value': 'geosite:nonsense'}, {'error': 'entry', 'value': 'a'}))
    p.apply(proxy='', direct='', mode='global')
    expect('global', c("web('%s'), web('%s'), lookup('www.baidu.com')" % (lab.SITE, lab.MAINLAND)), '^%s \\S+ %s \\S+ %s$' % (lab.NODE, lab.NODE, lab.MAINLAND))
    expect('own node stays direct', c("(lambda s: s.connect(('%s', 20001)) or 'open')(socket.socket())" % lab.NODE), '^open$')
    p.apply(mode='custom', fallback='direct', proxy=lab.SITE)
    expect('custom', c("web('%s'), web('%s'), lookup('www.example.com')" % (lab.SITE, lab.POISON)), '^%s \\S+ %s \\S+ %s$' % (lab.NODE, lab.ROUTER_WAN, lab.POISON))
    p.apply(mode='split', fallback='proxy', proxy='', quic=True)
    expect('quic allowed', c("udp('%s', 443)" % lab.SITE), '^%s$' % lab.NODE)
    p.apply(quic=False, udp=False)
    expect('udp off', c("web('%s'), udp('%s'), udp('%s', 443)" % (lab.SITE, lab.SITE, lab.SITE)), '^%s \\S+ %s refused$' % (lab.NODE, lab.ROUTER_WAN))
    p.apply(udp=True, resniff=True)
    p.ok('stop')
    expect('stopped: plain gateway again', c(off), r'^%s \S+ %s \S+ %s %s$' % (lab.ROUTER_WAN, lab.ROUTER_WAN, lab.POISON, lab.ROUTER_WAN))
    expect('nothing is left', lab.ns('pi', 'nft list tables') + lab.ns('pi', 'ip rule'), r'^table inet qforpi_base\n0:.*\n32766:.*\n32767:.*\n$')


def test_robust(w):
    """What happens when things around the gateway change."""
    p, c = w.panel, w.client
    w.use('vless reality vision')
    far = "web('%s')" % lab.SITE
    lab.ns('pi', 'nft flush ruleset')
    time.sleep(7)
    expect('rules come back', c(far), '^' + lab.NODE)
    lab.sh('pkill -KILL -u qforpi xray')
    expect('nothing gets out meanwhile', lab.ROUTER_WAN in c("web('%s', timeout=2)" % lab.SITE), False)
    p.wait()
    expect('xray comes back', c(far), '^' + lab.NODE)
    # What a restart of systemd-networkd does to rules that are not its own
    lab.ns('pi', 'ip rule del pref 109')
    time.sleep(7)
    expect('policy rule comes back', c(far), '^' + lab.NODE)
    lab.ns('pi', 'ip route flush table 19534')
    time.sleep(7)
    expect('its route, too', c(far), '^' + lab.NODE)
    # What Docker does
    lab.ns('pi', 'iptables -P FORWARD DROP')
    lab.ns('pi', 'iptables -P INPUT DROP')
    lab.ns('pi', 'iptables -A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT')
    lab.ns('pi', 'iptables -A INPUT -i lo -j ACCEPT')
    w.restart()
    p = w.panel
    expect('other firewalls let it through', c("web('%s'), web('%s'), udp('%s')" % (lab.SITE, lab.MAINLAND, lab.SITE)), '^%s \\S+ %s \\S+ %s$' % (lab.NODE, lab.ROUTER_WAN, lab.NODE))
    # During an upgrade the installer asks for this. Nothing may leave in between.
    open(w.folder + '/run/hold', 'w').close()
    w.qforpi.terminate()
    w.qforpi.wait(20)
    expect('held during an upgrade', c("web('%s', timeout=2), lookup('www.example.com', timeout=2)" % lab.SITE), '^failed.* failed')
    w.start_qforpi()
    os.unlink(w.folder + '/run/hold')
    p = w.panel = w.wait_panel()
    p.wait()
    expect('and works after it', c(far), '^' + lab.NODE)
    # The next version cannot start its proxy while the installer still waits for it.
    open(w.folder + '/run/hold', 'w').close()
    w.qforpi.terminate()
    w.qforpi.wait(20)
    busy = lab.spawn('pi', sys.executable, '-c', "import socket,time; s=socket.create_server(('127.0.0.1', 19531)); time.sleep(300)")
    time.sleep(0.5)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    end = time.time() + 90
    while p.ok('state')['status'] in ('starting', 'waiting') and time.time() < end:
        time.sleep(1)
    expect('a proxy that cannot start does not block', c(far), '^' + lab.ROUTER_WAN)
    os.unlink(w.folder + '/run/hold')
    busy.kill()
    busy.wait()
    p.apply('start')
    expect('another try is made at once', c(far), '^' + lab.NODE)
    # A new address for the Pi
    lab.ns('pi', 'ip addr del 192.168.1.5/24 dev eth0')
    lab.ns('pi', 'ip addr add 192.168.1.5/25 dev eth0')
    lab.ns('pi', 'ip route replace default via 192.168.1.1')
    time.sleep(8)
    p.wait()
    expect('after a change of the network', c("web('%s'), lookup('www.example.com')" % lab.SITE), '^%s \\S+ %s$' % (lab.NODE, lab.SITE))
    # Killed without a chance to clean up
    w.qforpi.kill()
    lab.sh('pkill -KILL -u qforpi xray', False)
    time.sleep(0.5)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    expect('after a crash', c(far), '^' + lab.NODE)
    # The Pi asks itself for the way out
    lab.ns('pi', 'ip route replace default via 192.168.1.5', False)
    big = w.client("len(web('%s')) > 0" % lab.MAINLAND)
    expect('still answers', big, 'True|False')


def test_surroundings(w):
    """Homes that are not as simple as the drawing."""
    p, c = w.panel, w.client
    far = "web('%s')" % lab.SITE
    # A connection from before the proxy, and one that somebody opened from outside.
    old = lab.spawn('client', sys.executable, '-c', '''
import socket,time
s=socket.create_connection(('%s',7)); s.settimeout(30); open('%s/up','w').close()
while True:
    time.sleep(.5)
    try: s.send(b' ')
    except OSError as e: open('%s/gone','w').write(type(e).__name__); break''' % (lab.SITE, w.folder, w.folder))
    server = lab.spawn('client', sys.executable, '-c', '''
import socket
s=socket.socket(); s.setsockopt(1,2,1); s.bind(('',2222)); s.listen()
while True:
    c,a=s.accept()
    while True:
        d=c.recv(100)
        if not d: break
        c.sendall(b'hello '+d)''')
    time.sleep(1)
    visitor = in_space('inet', lambda: socket.create_connection((lab.ROUTER_WAN, 2222), 5, source_address=(lab.SITE, 0)))
    visitor.send(b'1')
    expect('visitor before', visitor.recv(100), b'hello 1')
    w.use('vless reality vision')
    time.sleep(2)
    try:
        visitor.send(b'2')
        got = visitor.recv(100)
    except OSError as e:
        got = repr(e)
    expect('visitor stays connected', got, b'hello 2')
    # A restart or a change of the network renews the rules, but not what they have learned.
    w.restart()
    try:
        visitor.send(b'3')
        got = visitor.recv(100)
    except OSError as e:
        got = repr(e)
    expect('visitor stays connected after a restart', got, b'hello 3')
    expect('an old direct connection does not', os.path.exists(w.folder + '/up') and os.path.exists(w.folder + '/gone'), True)
    old.kill()
    server.kill()
    # Wi-Fi and a cable in the same network
    lab.sh('ip link add p-wifi netns q-router type veth peer name wlan0 netns q-pi')
    lab.ns('router', 'ip link set p-wifi master br0 up')
    lab.ns('pi', 'ip link set wlan0 up')
    lab.ns('pi', 'ip addr add 192.168.1.6/24 dev wlan0')
    lab.ns('pi', 'sysctl -qw net.ipv4.conf.wlan0.rp_filter=0')
    own = lab.ns('pi', 'cat /sys/class/net/eth0/address').strip()
    for i in range(4):
        lab.ns('client', 'ip neigh flush all')
        c("udp('%s', timeout=0.2)" % lab.PI)
        expect('only the cable answers for its address', lab.ns('client', 'ip neigh show ' + lab.PI), own)
    expect('and all goes through the proxy', c(far), '^' + lab.NODE)
    lab.ns('pi', 'ip link del wlan0')
    # Docker comes with rules of its own, and the cable is swapped for another device
    lab.ns('pi', 'iptables -P FORWARD DROP')
    lab.ns('pi', 'ip link set eth0 down')
    lab.ns('pi', 'ip link set eth0 name end0')
    lab.ns('pi', 'ip link set end0 up')
    lab.ns('pi', 'ip route replace default via 192.168.1.1')
    time.sleep(12)
    p.wait()
    expect('another device', c("web('%s'), web('%s')" % (lab.SITE, lab.MAINLAND)), '^%s \\S+ %s ' % (lab.NODE, lab.ROUTER_WAN))
    expect('no stale exceptions', 'eth0' in lab.ns('pi', 'iptables -S'), False)
    # Pi-hole, which the Pi itself uses as well, asks QforPi
    hole = lab.spawn('pi', sys.executable, '-c', '''
import socket
s=socket.socket(2,2); s.bind(('0.0.0.0',53))
while True:
    q,a=s.recvfrom(1500)
    if b'\\3ads' in q: s.sendto(q[:2]+b'\\x81\\x83'+q[4:],a); continue
    u=socket.socket(2,2); u.settimeout(5); u.sendto(q,('%s',19532))
    try: s.sendto(u.recv(1500),a)
    except OSError: pass''' % lab.PI)
    with open('/etc/netns/q-pi/resolv.conf', 'w') as f:
        f.write('nameserver 127.0.0.1\n')
    time.sleep(0.5)
    w.restart()
    p = w.panel
    expect('its own DNS is seen', p.ok('state')['ownDNS'], True)
    p.apply(keepDNS=True)
    expect('Pi-hole blocks, QforPi answers the rest', c("lookup('ads.example.com'), lookup('www.example.com'), web('%s')" % lab.SITE), '^none 3 %s %s' % (lab.SITE, lab.NODE))
    p.apply(keepDNS=False)
    expect('or QforPi answers all', c("lookup('www.google.com'), web('%s')" % lab.SITE), '^%s %s' % (lab.GOOGLE, lab.NODE))
    hole.kill()
    # A program that only serves DNS to virtual machines
    vm = lab.spawn('pi', sys.executable, '-c', "import socket,time\ns=socket.socket(2,2); s.bind(('127.0.0.9',53)); time.sleep(99)")
    p.ok('stop')
    w.qforpi.terminate()
    w.qforpi.wait(20)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    time.sleep(1)
    expect('DNS for others is not ours', (p.ok('state')['ownDNS'], c("lookup('www.baidu.com')")), (False, lab.MAINLAND))
    vm.kill()
    # A node that Xray does not take
    s = p.ok('import', source='vless://%s@node.example.net:443?security=tls&type=xhttp&extra=%%7B%%22xPaddingBytes%%22%%3A%%7B%%7D%%7D#odd' % protocols.UID, group='manual')
    expect('a node that cannot work is not used', p.call('use', id=s['focus'])['error'], 'refusedNode')


def test_failover(w):
    p, c = w.panel, w.client
    r = p.ok('import', source='\n'.join([w.links['trojan tls'], w.links['vless reality vision'], w.links['ss aes-256-gcm']]), group='manual')
    ids = {n['name']: n['id'] for n in r['nodes']}
    p.apply('start', selected=ids['vless reality vision'], failover=True)
    port = int(re.search(r':(\d+)\?', w.links['vless reality vision'])[1])
    rule = "nft -f - <<'R'\ntable inet cut {\n chain a {\n type filter hook input priority -5\n tcp dport %d drop\n }\n}\nR" % port
    lab.ns('inet', rule)
    s = p.wait(limit=140, standby=ids['trojan tls'])
    expect('moves to the first node that works', c("web('%s')" % lab.SITE), '^' + lab.NODE)
    lab.ns('inet', 'nft delete table inet cut')
    long = lab.spawn('client', sys.executable, '-c', '''
import socket, time
s = socket.create_connection(('%s', 7), 5)
while True:
    s.send(b'x')
    if not s.recv(10): break
    time.sleep(0.5)''' % lab.SITE, stderr=-3)
    s = p.wait(limit=400, standby='')
    time.sleep(4)
    expect('and back without cutting connections', (s['options']['selected'] == ids['vless reality vision'], long.poll()), (True, None))
    long.kill()
    expect('works after that', c("web('%s')" % lab.SITE), '^' + lab.NODE)


def test_no_udp_dns(w):
    s = w.use('vless reality vision')
    expect('falls back to DNS over TCP', (s['dns'], w.client("lookup('www.example.com')")), ('tcp-after-probe', lab.SITE))


def test_panel(w):
    p = w.panel
    status, body, _ = p.post('action', {'action': 'state'}, {'X-QforPi': '1'})
    expect('needs a session', (status, body), (401, {'error': 'login'}))
    expect('needs the header', p.post('action', {'action': 'state'}, {'Cookie': p.cookie})[0], 403)
    for _ in range(5):
        r = p.post('login', {'password': 'nope'}, {'X-QforPi': '1'})[1]
    expect('wrong password', r['error'], 'wrongPassword')
    expect('too many', p.post('login', {'password': 'test password'}, {'X-QforPi': '1'})[1]['error'], 'tooMany')
    expect('unknown action', p.call('__init__')['error'] + p.call('xyz')['error'], 'settingssettings')
    expect('nothing chosen', p.call('start', options=p.options())['error'], 'chooseFirst')
    expect('plain http is refused', p.call('import', source='http://a.b/c')['error'], 'url')
    r = p.ok('import', source=w.links['trojan tls'].replace('pcs=', 'allowInsecure=1&x='), group='manual')
    n = r['focus']
    expect('a certificate nobody vouches for', p.ok('test', id=n)['ms'], 0)
    p.ok('trust', id=n)
    expect('works once it is trusted', p.ok('test', id=n)['ms'], r'^[1-9]')
    node = p.ok('detail', id=n)['node']
    expect('refused by Xray', p.call('saveNode', id='', node={'type': 'json', 'json': '{"protocol":"vless","settings":{"vnext":[]}}', 'name': 'x'})['error'], 'refusedNode')
    full = {'type': 'json', 'name': 'own', 'json': json.dumps({'outbounds': [{'protocol': 'trojan', 'settings': {'address': 'node.example.net', 'port': node['port'], 'password': node['password']},
            'streamSettings': {'security': 'tls', 'tlsSettings': {'serverName': 'node.example.net', 'pinnedPeerCertSha256': re.search('pcs=(\\w+)', w.links['trojan tls'])[1]}}}]})}
    r = p.ok('saveNode', id='', node=full)
    expect('own JSON', p.ok('test', id=r['focus'])['ms'], r'^[1-9]')
    p.apply('start', selected=r['focus'])
    expect('own JSON carries traffic', w.client("web('%s'), udp('%s')" % (lab.SITE, lab.SITE)), '^%s \\S+ %s$' % (lab.NODE, lab.NODE))
    expect('a node in use cannot go', p.call('deleteNode', id=r['focus'])['error'], 'inUse')
    text = p.ok('report')['report']
    expect('the report keeps secrets', [x for x in (lab.CLIENT, lab.PI, lab.NODE, 'node.example', node['password']) if x in text], [])
    s, body, _ = p.post('password', {'old': 'test password', 'new': 'short'})
    expect('short password', body['error'], 'shortPassword|tooMany')


def test_updates(w):
    """Subscriptions and rules from a server, directly and through the node."""
    import base64
    p, site = w.panel, 'https://sub.node.example.net/'
    put = lambda name, data: open(w.folder + '/www/' + name, 'wb').write(data)
    names = ['trojan tls', 'vless reality vision', 'hysteria2']
    put('sub', base64.b64encode('\n'.join(w.links[k] for k in names).encode()))
    r = p.ok('import', source=site + 'sub')
    expect('subscription', (r['added'], r['skipped'], r['groups'][0]['name']), (3, {}, 'sub.node.example.net'))
    gid, ids = r['group'], {n['name']: n['id'] for n in r['nodes']}
    expect('only once', p.call('import', source=site + 'sub')['error'], 'groupExists')
    p.apply('start', selected=ids['vless reality vision'], fetch='proxy')
    # The provider moves the node to another port. The name stays.
    put('sub', '\n'.join([w.links['trojan tls'], w.links['vless tls vision'].replace('vless%20tls', 'vless%20reality'), 'ssr://old']).encode())
    r = p.ok('import', group=gid)
    expect('follows its node', (r['added'], r['moved'], r['skipped']), (2, True, {'protocol': 1}))
    p.wait()
    expect('and uses it', w.client("web('%s')" % lab.SITE), '^' + lab.NODE)
    expect('fetched through the node', open(w.folder + '/log').read().rsplit('get /sub', 1)[0].splitlines()[-1], 'google ' + lab.NODE)
    p.ok('renameGroup', group=gid, name='机场')
    expect('no group while it is in use', p.call('deleteGroup', group=gid)['error'], 'inUse')
    for name in ('geoip.dat', 'geosite.dat'):
        shutil.copy(w.folder + '/rules/' + name, w.folder + '/www/' + name)
    # The usual list, and one more category at its end.
    with open(w.folder + '/www/geosite.dat', 'ab') as f:
        f.write(b'\n\x1a\n\x04MINE\x12\x12\x08\x02\x12\x0eno.example.com')
    r = p.ok('geo', options={'geositeURL': site + 'geosite.dat', 'geoipURL': site + 'geoip.dat'})
    s = p.wait()
    expect('own rules', (s['customGeo'], s['geo']['from'], s['geo']['sites'] > 1000), (True, 'sub.node.example.net', True))
    p.apply(proxy='geosite:mine')
    expect('a new category works', w.client("web('%s')" % lab.SITE), '^' + lab.NODE)
    expect('it cannot go while it is needed', p.call('resetGeo'), {'error': 'geoEntry', 'value': 'geosite:mine'})
    put('geosite.dat', b'nonsense')
    expect('broken rules are refused', p.call('geo', options={'geositeURL': site + 'geosite.dat', 'geoipURL': ''}).get('error'), 'geoError|fetch')
    p.apply(proxy='')
    p.ok('resetGeo')
    s = p.wait()
    expect('back to the first rules', (s['customGeo'], s['geo'].get('from', '')), (False, ''))
    p.ok('stop')
    expect('proxy only', p.call('import', group=gid)['error'], 'needProxy')
    expect('a server that is gone', p.call('import', source='https://nowhere.example.com/')['error'], 'needProxy')
    p.ok('apply', options=p.options(fetch='auto'))
    expect('a name that is gone', p.call('import', source='https://nowhere.example.com/')['error'], 'fetch')
    expect('then the group can go', [g for g in p.ok('deleteGroup', group=gid)['groups']], [])


def test_devices(w):
    """Rules for single devices, and what they use."""
    p, c = w.panel, w.client
    mac, second = (lab.ns(s, 'cat /sys/class/net/eth0/address').strip() for s in ('client', 'other'))
    lab.ns('other', 'ip route replace default via ' + lab.PI)
    w.use('vless reality vision')
    both = "web('%s'), web('%s')" % (lab.SITE, lab.MAINLAND)
    normal, node, wan = '^%s \\S+ %s ' % (lab.NODE, lab.ROUTER_WAN), lab.NODE, lab.ROUTER_WAN
    expect('both follow the rules', (c(both), c(both, 'other')), re.escape('(') + "'%s \\S+ %s \\S+', '%s \\S+ %s \\S+'" % (node, wan, node, wan))
    core = lab.ns('pi', 'pgrep -u qforpi xray')
    p.ok('device', mac=mac, name='Phone', mode='proxy')
    time.sleep(6)
    s = p.ok('state')
    row = next(d for d in s['devices'] if d['mac'] == mac)
    expect('its row', (row['name'], row['mode'], row['online'], row['ip']), ('Phone', 'proxy', True, lab.CLIENT))
    # A change of the prefix of the Pi makes its rules anew. Nobody is forgotten.
    lab.ns('pi', 'ip addr del 192.168.1.5/24 dev eth0')
    lab.ns('pi', 'ip addr add 192.168.1.5/23 dev eth0')
    lab.ns('pi', 'ip route replace default via 192.168.1.1')
    time.sleep(8)
    p.wait()
    expect('still known after a change of the network', [d['online'] for d in p.ok('state')['devices'] if d['mac'] == mac], [True])
    expect('always proxy', c(both + ", udp('%s'), udp('%s', 443), lookup('www.baidu.com')" % (lab.MAINLAND, lab.MAINLAND)),
           '^%s \\S+ %s \\S+ %s refused %s$' % (node, node, node, lab.MAINLAND))
    expect('the other one is not affected', c(both, 'other'), normal)
    if w.ipv6:
        end = time.time() + 40
        while 'pref high' not in lab.ns('client', 'ip -6 route show default') and time.time() < end:
            c("web('%s')" % lab.MAINLAND)
            time.sleep(1)
        expect('always proxy with IPv6', c("web('%s')" % lab.MAINLAND6), '^%s ' % lab.NODE6)
    p.apply(mode='custom', fallback='direct')
    # At home the name leads to a wrong address, so the node has to look it up.
    expect('by name where addresses may be wrong', c("lookup('www.example.com'), web('%s', host='www.example.com')" % lab.POISON), '^%s %s %s' % (lab.POISON, node, lab.SITE))
    expect('while others go direct', c("web('%s', host='www.example.com')" % lab.POISON, 'other'), '^%s %s' % (wan, lab.POISON))
    p.apply(mode='split', fallback='proxy')
    core = lab.ns('pi', 'pgrep -u qforpi xray')
    p.ok('device', mac=mac, mode='direct')
    expect('always direct', c(both + ", udp('%s', 443), lookup('www.example.com')" % lab.SITE), '^%s \\S+ %s \\S+ %s %s$' % (wan, wan, wan, lab.POISON))
    expect('the other one is still not affected', c(both, 'other'), normal)
    if w.ipv6:
        time.sleep(5)
        expect('direct IPv6 goes to the router', 'pref high' in lab.ns('client', 'ip -6 route show default'), False)
    open(w.folder + '/run/hold', 'w').close()
    w.qforpi.terminate()
    w.qforpi.wait(20)
    expect('direct during an upgrade, too', (c(both), c("web('%s', timeout=2)" % lab.SITE, 'other')), "'%s \\S+ %s \\S+', 'failed" % (wan, wan))
    w.start_qforpi()
    os.unlink(w.folder + '/run/hold')
    p = w.panel = w.wait_panel()
    p.wait()
    expect('kept after a restart', (c(both), c(both, 'other')), re.escape('(') + "'%s \\S+ %s \\S+', '%s \\S+ %s \\S+'" % (wan, wan, node, wan))
    core = lab.ns('pi', 'pgrep -u qforpi xray')
    s = p.ok('device', mac=mac, mode='')
    expect('the name stays', next((d['name'], d['mode']) for d in s['devices'] if d['mac'] == mac), ('Phone', ''))
    expect('back to the rules without a new start', (c(both), lab.ns('pi', 'pgrep -u qforpi xray') == core), "'%s \\S+ %s .*True" % (node, wan))
    expect('nonsense is refused', [p.call('device', mac=m, mode=k).get('error') for m, k in (('x', ''), (mac, 'y'), (None, ''))], ['settings'] * 3)

    # What each of them uses
    use = lambda who, s: next(d['today'] for d in s['devices'] if d['mac'] == who)
    before = p.ok('state', watch=True)
    size = 320 * 65536
    expect('downloads', (c("big('%s'), big('%s')" % (lab.SITE, lab.MAINLAND)), c("big('%s')" % lab.SITE, 'other')),
           r"^\('%d.. %d..', '%d..'\)$" % ((size // 100,) * 3))
    time.sleep(2)
    after = p.ok('state', watch=True)
    down = [use(who, after)[0] - use(who, before)[0] for who in (mac, second)]
    expect('are counted for each', [round(n / size, 1) for n in down], [2.0, 1.0])
    expect('and nothing for others', [d['mac'] for d in after['devices'] if any(d['today']) and d['mac'] not in (mac, second)], [])
    busy = lab.spawn('client', sys.executable, '-c', lab.CLIENT_CODE.join(['import socket\n', "for _ in range(400): big('%s')" % lab.SITE]))
    end, rate = time.time() + 20, 0
    while rate < 100000 and time.time() < end:
        time.sleep(1.6)
        rate = next(d['rate'][0] for d in p.ok('state', watch=True)['devices'] if d['mac'] == mac)
    busy.kill()
    expect('the speed', rate > 100000, True)
    if w.ipv6:
        time.sleep(3)
        after = p.ok('state', watch=True)
        c("big('%s')" % lab.SITE6)
        time.sleep(2)
        expect('IPv6 counts', round((use(mac, p.ok('state', watch=True))[0] - use(mac, after)[0]) / size, 1), 1.0)
    w.restart()
    p = w.panel
    expect('kept over a restart', use(mac, p.ok('state')) >= use(mac, after), True)
    s = p.ok('forgetDevice', mac=mac)
    expect('forgotten', next((d['name'], d['today'][0] < 100000) for d in s['devices'] if d['mac'] == mac), ('', True))


def test_dhcp(w):
    """The Pi hands out addresses."""
    p, c = w.panel, w.client
    w.use('vless reality vision')
    script = w.folder + '/lease'
    with open(script, 'w') as f:
        f.write("""#!/bin/sh
[ "$1" = bound ] || [ "$1" = renew ] || exit 0
ip addr flush dev $interface
ip addr add $ip/$mask dev $interface
ip route replace default via $router
echo "$ip $mask $router $dns $lease $serverid" > %s/leased
""" % w.folder)
    os.chmod(script, 0o755)

    def lease(space='client', *more):
        lab.ns(space, 'rm -f %s/leased' % w.folder)
        lab.ns(space, 'udhcpc -i eth0 -n -q -t 4 -T 2 -s %s %s 2>&1' % (script, ' '.join(more)), False)
        try:
            with open(w.folder + '/leased') as f:
                return f.read().strip()
        except OSError:
            return ''

    router = lab.spawn('router', sys.executable, '-c', """
import os, sys, time
sys.path.insert(0, %r); os.environ['QFORPI_HOME'] = '/nonexistent'
from qforpi import dhcp, system
# Like dnsmasq, which looks first whether the address is free
class Slow(dhcp.Server):
    def answer(self, m):
        time.sleep(3.1)
        return super().answer(m)
s = Slow(); mac = open('/sys/class/net/br0/address').read().strip()
s.follow(system.Net('br0', '192.168.1.1', 24, '192.168.1.254', mac, '', [], False), {'on': True, 'from': '', 'to': ''})
time.sleep(300)""" % os.path.dirname(HERE))
    for _ in range(60):
        if ':67 ' in lab.ns('router', 'ss -lnu'):
            break
        time.sleep(0.5)
    time.sleep(3)
    expect('refused while the router does it', p.call('dhcp', on=True), {'error': 'dhcpOther', 'value': '192.168.1.1'})
    router.kill()
    router.wait()
    lab.ns('pi', 'ip addr change 192.168.1.5/24 dev eth0 valid_lft 1000 preferred_lft 1000')
    expect('refused with an address on loan', p.call('dhcp', on=True), {'error': 'dhcpDynamic', 'value': lab.PI})
    lab.ns('pi', 'ip addr change 192.168.1.5/24 dev eth0 valid_lft forever preferred_lft forever')
    expect('nothing was changed', (p.ok('state')['dhcp']['on'], lease()), (False, ''))
    expect('bad range', p.call('dhcp', on=True, **{'from': '10.0.0.1', 'to': '10.0.0.9'}), {'error': 'dhcpRange', 'value': ''})
    lab.ns('pi', 'iptables -P INPUT DROP')
    lab.ns('pi', 'iptables -A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT')
    lab.ns('pi', 'iptables -A INPUT -i lo -j ACCEPT')
    w.restart()
    p = w.panel
    s = p.ok('dhcp', on=True)
    expect('runs', (s['dhcp']['on'], s['dhcp']['running'], s['dhcp']['range']), (True, True, ['192.168.1.100', '192.168.1.199']))
    time.sleep(1)
    # Somebody has already taken the first address without asking.
    lab.ns('other', 'ip addr add 192.168.1.100/24 dev eth0')
    expect('a lease', lease('client', '-x', 'hostname:my-phone'), '^192.168.1.101 (255.255.255.0|24) 192.168.1.5 192.168.1.5 7200 192.168.1.5$')
    expect('and it works', c("web('%s'), web('%s'), lookup('www.example.com')" % (lab.SITE, lab.MAINLAND)), '^%s \\S+ %s \\S+ %s$' % (lab.NODE, lab.ROUTER_WAN, lab.SITE))
    time.sleep(6)
    row = next((d for d in p.ok('state')['devices'] if d['ip'] == '192.168.1.101'), {})
    expect('known by its name', row.get('host'), 'my-phone')
    expect('the same address again', lease(), '^192.168.1.101 ')
    w.restart()
    p = w.panel
    expect('even after a restart', lease(), '^192.168.1.101 ')
    expect('a device that comes from the router keeps its address', lease('other', '-r', '192.168.1.30'), '^192.168.1.30 ')
    s = p.ok('dhcp', on=False)
    expect('off again', (s['dhcp']['on'], s['dhcp']['running'], lease()), (False, False, ''))
    expect('port closed', ':67' in lab.ns('pi', 'ss -lnu'), False)


def test_backup(w):
    """Everything comes back from a file."""
    p, c = w.panel, w.client
    mac = lab.ns('client', 'cat /sys/class/net/eth0/address').strip()
    p.ok('import', source=w.links['trojan tls'], group='manual')
    s = w.use('vless reality vision', failover=True, direct=lab.SITE)
    p.ok('device', mac=mac, name='Phone', mode='proxy')
    file = p.ok('backup')
    expect('a file', (file['name'], 'geo' in file['data']), r"^\('qforpi-\d{8}.json', False\)$")
    # A new card
    w.qforpi.terminate()
    w.qforpi.wait(20)
    os.unlink(w.folder + '/home/state.json')
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    expect('empty at first', (p.ok('state')['nodes'], p.ok('state')['enabled']), ([], False))
    r = p.ok('restore', data=json.loads(json.dumps(file['data'])))
    p.wait()
    new = p.ok('state')
    expect('all is back', ([n['name'] for n in new['nodes']], new['options'] == s['options'], r['notes']), (['trojan tls', 'vless reality vision'], True, []))
    expect('and works', c("web('%s'), web('%s')" % (lab.SITE, lab.MAINLAND)), '^%s \\S+ %s ' % (lab.NODE, lab.NODE))
    expect('a damaged file is refused', p.call('restore', data={**file['data'], 'manual': [{'type': 'x'}]}), {'error': 'badBackup', 'value': ''})
    expect('and changes nothing', len(p.ok('state')['nodes']), 2)
    data = {**file['data'], 'settings': {**file['data']['settings'], 'proxy': 'geosite:my-own'}, 'dhcp': {'on': True, 'from': '10.0.0.1', 'to': '10.0.0.2'}}
    r = p.ok('restore', data=data)
    expect('what does not fit here stays off', (r['notes'], r['enabled'], r['dhcp']['on']), ([['restoreRules', 'geosite:my-own'], ['restoreDHCP', '']], False, False))
    # Rules that have been downloaded stay in use.
    os.makedirs(w.folder + '/data/geo-a')
    for name in ('geoip.dat', 'geosite.dat'):
        shutil.copy(w.folder + '/rules/' + name, w.folder + '/data/geo-a/' + name)
    w.qforpi.terminate()
    w.qforpi.wait(20)
    state = json.load(open(w.folder + '/home/state.json'))
    json.dump({**state, 'geo': 'a'}, open(w.folder + '/home/state.json', 'w'))
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.ok('restore', data=file['data'])
    expect('the rules stay', p.ok('state')['customGeo'], True)
    # A damaged state
    w.qforpi.terminate()
    w.qforpi.wait(20)
    open(w.folder + '/home/state.json', 'w').write('{"groups": 3')
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    expect('damaged', p.ok('state')['broken'], True)
    expect('repaired by a backup', p.ok('restore', data=file['data'])['broken'], False)
    p.wait()
    expect('works again', c("web('%s')" % lab.MAINLAND), '^' + lab.NODE)


def test_ipv6(w):
    p, c = w.panel, w.client
    s = w.use('vless reality vision', ipv6='proxy')
    end = time.time() + 40
    while 'pref high' not in lab.ns('client', 'ip -6 route show default') and time.time() < end:
        c("web('%s')" % lab.MAINLAND)
        time.sleep(1)
    expect('the client prefers the Pi', lab.ns('client', 'ip -6 route show default'), 'pref high')
    expect('another device does not', 'pref high' in lab.ns('other', 'ip -6 route show default'), False)
    expect('proxied IPv6', c("web('%s'), udp('%s')" % (lab.SITE6, lab.SITE6)), '^%s \\S+ %s$' % (lab.NODE6, lab.NODE6))
    expect('direct IPv6 to the mainland', c("web('%s')" % lab.MAINLAND6), '^2001:470:1f05:1:')
    expect('quic', c("udp('%s', 443), udp('%s', 443)" % (lab.SITE6, lab.MAINLAND6)), '^(refused|failed.*) 2001:470')
    expect('AAAA only for direct names', c("lookup('www.example.com', 28), lookup('www.baidu.com', 28)"), '^none 0 %s$' % lab.MAINLAND6)
    own = re.search(r'inet6 (2001:470\S+)/64', lab.ns('pi', 'ip -6 addr show dev eth0'))[1]
    expect('DNS over IPv6', c("lookup('www.example.com', server='%s'), lookup('www.google.com', server='2001:4860:4860::8888')" % own), '^%s %s$' % (lab.SITE, lab.GOOGLE))
    expect('no redirects', lab.ns('client', 'ip -6 route get ' + lab.MAINLAND6), 'via fe80')
    expect('others are left alone', c("web('%s')" % lab.SITE6, 'other'), '^2001:470:1f05:1:')
    # An upgrade must not send the IPv6 of the devices back to the router meanwhile.
    open(w.folder + '/run/hold', 'w').close()
    w.qforpi.terminate()
    w.qforpi.wait(20)
    expect('held during an upgrade', c("web('%s', timeout=2), web('%s', timeout=2)" % (lab.SITE6, lab.MAINLAND6)), '^failed.* failed')
    expect('and not sent back to the router', lab.ns('client', 'ip -6 route show default'), 'pref high')
    w.start_qforpi()
    os.unlink(w.folder + '/run/hold')
    p = w.panel = w.wait_panel()
    p.wait()
    expect('and works after it', c("web('%s')" % lab.SITE6), '^%s ' % lab.NODE6)
    expect('the device is still known', p.ok('state')['devices'][0]['ip'], lab.CLIENT)
    p.apply(ipv6='block')
    expect('blocked', c("web('%s'), web('%s'), lookup('www.baidu.com', 28), web('%s')" % (lab.SITE6, lab.MAINLAND6, lab.SITE)), '^refused refused none 0 ' + lab.NODE)
    p.apply(ipv6='proxy')
    # The server of the node loses IPv6
    lab.ns('inet', 'ip -6 addr del %s/128 dev lo' % lab.NODE6)
    p.apply(ipv6='block')
    s = p.apply(ipv6='proxy')
    expect('node without IPv6', (s['ipv6'], c("web('%s'), web('%s')" % (lab.SITE6, lab.MAINLAND6))[:20]), ('node', 'refused 2001:470:1f0'))
    p.apply(ipv6='direct')
    time.sleep(7)
    expect('given back', 'pref high' in lab.ns('client', 'ip -6 route show default'), False)
    expect('not managed', c("web('%s')" % lab.SITE6), '^2001:470:1f05:1:')
    p.apply(ipv6='block')
    time.sleep(7)
    expect('taken again', 'pref high' in lab.ns('client', 'ip -6 route show default'), True)
    p.ok('stop')
    time.sleep(1)
    expect('given back at the end', 'pref high' in lab.ns('client', 'ip -6 route show default'), False)
    expect('the Pi keeps its own route', lab.ns('pi', 'ip -6 route show default'), 'via fe80')


def main():
    xray, rules, names = sys.argv[1], sys.argv[2], sys.argv[3:]
    tests = {k[5:]: v for k, v in globals().items() if k.startswith('test_')}
    for name in names or tests:
        if name == 'ipv6' and not SIX:
            print('skip ipv6: this kernel has none')
            continue
        print('== ' + name, flush=True)
        w = World(xray, rules, udp_dns=name != 'no_udp_dns')
        try:
            tests[name](w)
        except (AssertionError, KeyError, TypeError, OSError) as e:
            results.append(False)
            print('FAIL %s stopped: %r' % (name, e))
            print(open(w.folder + '/qforpi.err').read()[-3000:])
            if os.environ.get('KEEP'):
                input('kept in ' + w.folder)
        finally:
            w.close()
    print('%d of %d passed' % (sum(results), len(results)))
    sys.exit(not all(results))


if __name__ == '__main__':
    main()
