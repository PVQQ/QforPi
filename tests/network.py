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
import signal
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


worlds = []


def expect(name, got, want):
    good = re.search(want, str(got)) if isinstance(want, str) else got == want
    results.append(bool(good))
    print('%s %s%s' % ('ok  ' if good else 'FAIL', name, '' if good else ': got %r, want %r' % (got, want)), flush=True)
    if not good and worlds:
        with contextlib.suppress(Exception):
            print('     now ' + time.strftime('%H:%M:%S', time.gmtime()))
            for line in worlds[-1].panel.ok('report')['report'].partition('Recent events')[2].splitlines()[1:]:
                print('     ' + line, flush=True)


class World:
    def __init__(self, xray, rules, udp_dns=True, ipv6=SIX, advertise_dns=False):
        self.expected = set()       # errors that a test brings about
        self.folder = f = tempfile.mkdtemp(prefix='qforpi-test-')
        os.chmod(f, 0o755)
        self.xray, self.ipv6 = xray, ipv6
        lab.build(f, ipv6, advertise_dns)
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
        # What systemd would say
        os.makedirs(f + '/bin')
        with open(f + '/bin/systemctl', 'w') as s:
            s.write('#!/bin/sh\ncase "$1" in\nlist-jobs) cat %s/job 2>/dev/null;;\nshow) echo running;;\nstart) exit 1;;\nesac\n' % f)
        os.chmod(f + '/bin/systemctl', 0o755)
        self.env['PATH'] = f + '/bin:' + self.env['PATH']
        lab.spawn('pi', sys.executable, '-m', 'qforpi', 'passwd', env=self.env, stdin=os.popen('echo "test password"')).wait()
        end = time.time() + 30
        while ipv6 and time.time() < end and not ('default' in lab.ns('pi', 'ip -6 route show default') and
                                                  ' global ' in lab.ns('pi', 'ip -6 addr show dev eth0 -tentative')):
            time.sleep(0.3)
        self.start_qforpi()
        self.panel = self.wait_panel()
        worlds.append(self)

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

    def crash(self, clean_up=True):
        """End it without a warning, and do what systemd does after that."""
        self.qforpi.kill()
        self.qforpi.wait()
        lab.sh('pkill -KILL -u qforpi xray', False)
        if clean_up:
            self.clean_up('signal')

    def until_told(self, wanted=True, limit=60):
        """Wait until the client uses the Pi for IPv6, or does not any more."""
        end = time.time() + limit
        while time.time() < end:
            now = 'pref high' in lab.ns('client', 'ip -6 route show default')
            if now == wanted:
                break
            if wanted:
                self.client("web('%s')" % lab.MAINLAND)
            time.sleep(1)
        return now

    def clean_up(self, result, job=''):
        self.plan(job)
        lab.spawn('pi', sys.executable, '-m', 'qforpi', 'cleanup', env={**self.env, 'SERVICE_RESULT': result}).wait()
        self.plan('')

    def plan(self, job):
        with open(self.folder + '/job', 'w') as f:
            f.write('123 qforpi.service %s running\n' % job if job else '')

    def stop(self, job):
        """systemctl stop, or the first half of a restart"""
        self.plan(job)
        self.qforpi.terminate()
        self.qforpi.wait(20)
        self.clean_up('success', job)

    def direct(self, since=0):
        """How many connections to a site abroad did not come through the node"""
        with open(self.folder + '/log') as f:
            return [line for line in f.read().splitlines() if line.startswith('tcp %s %s ' % (lab.ROUTER_WAN, lab.SITE))][since:]

    def in_the_way(self):
        """A program that takes a port of Xray, so that it cannot start."""
        p = lab.spawn('pi', sys.executable, '-c', "import socket,time; s=socket.create_server(('127.0.0.1', 19531)); print('x', flush=True); time.sleep(600)", stdout=-1)
        p.stdout.readline()
        return p

    def stubborn_nft(self):
        """Put an nft in front of the real one that shows what there is, but changes nothing."""
        path = self.folder + '/bin/nft'
        with open(path, 'w') as f:
            f.write('#!/bin/sh\n[ "$1" = -f ] && { cat >/dev/null; echo "Error: no such module" >&2; exit 1; }\n'
                    'PATH=%s exec nft "$@"\n' % os.environ['PATH'])
        os.chmod(path, 0o755)

    def ruin(self, folder, text):
        """A program that is damaged"""
        with open(folder + '/qforpi/__main__.py', 'w') as f:
            f.write(text)

    def wait_panel(self):
        for _ in range(100):
            with contextlib.suppress(OSError):
                return Panel('test password')
            time.sleep(0.3)
        raise SystemExit('no panel\n' + open(self.folder + '/qforpi.err').read())

    def close(self):
        if self in worlds:
            worlds.remove(self)
        errors = open(self.folder + '/qforpi.err').read() + open(self.folder + '/internet.err').read()
        self.qforpi.terminate()
        try:
            self.qforpi.wait(20)
        except Exception:
            print('FAIL qforpi does not stop')
            results.append(False)
        for p in (self.node, self.internet):
            p.kill()
        lines = [line for line in errors.splitlines() if re.sub(r' \(\d+ times\)$', '', line) not in self.expected]
        expect('no errors were printed', '\n'.join(lines), r'^$')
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


def transfer(w):
    """Local, single-stream VLESS/REALITY + Vision. No public speed test server."""
    size = 20 * 1024 * 1024

    def download():
        start = time.monotonic()
        with contextlib.closing(http.client.HTTPConnection(lab.SITE, 80, timeout=30)) as client:
            client.request('GET', '/big')
            with client.getresponse() as response:
                assert response.status == 200
                count = 0
                while count < size:
                    block = response.read(min(65536, size - count))
                    assert block, count
                    count += len(block)
                # The server delimits the body with EOF. The proxy can keep the
                # connection open long after the final byte has arrived.
                elapsed = time.monotonic() - start
                assert not response.read(1), 'unexpected data after 20 MiB'
        return size * 8 / elapsed / 1e6

    def sources():
        with open(w.folder + '/log') as f:
            return [line.split()[1] for line in f if line.startswith('tcp ') and line.split()[2:] == [lab.SITE, '80']]

    start = len(sources())
    rates = sorted(in_space('client', download) for _ in range(3))
    # Reject a fast direct connection or a failed transfer as a measurement.
    peers = sources()[start:]
    assert peers == [lab.NODE] * 3, peers
    h = w.panel.ok('health')
    assert min(h['self'], h['xray']) > 0, 'gateway or Xray not running'
    return rates[1], h


def test_throughput(w):
    w.use('vless reality vision')
    rate, h = transfer(w)
    board = h['hardware']
    expect('page size matches the kernel', board['pageSize'], os.sysconf('SC_PAGE_SIZE'))
    expect('gateway and proxy both running', min(h['self'], h['xray']) > 0, True)
    print('Benchmark %s, %d KiB pages, VLESS REALITY Vision, HTTP single stream, median of 3 x 20 MiB on one host: '
          '%.1f Mbit/s, RSS Xray %.1f MiB, QforPi %.1f MiB' %
          (board['machine'], board['pageSize'] // 1024, rate, h['xray'] / 2**20, h['self'] / 2**20))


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
    w.expected = {'error in proxy: xrayEnded', 'error in proxy: core', 'error in proxy: timeout'}
    w.use('vless reality vision')
    far = "web('%s')" % lab.SITE
    lab.ns('pi', 'nft flush ruleset')
    time.sleep(1.5)
    expect('rules come back at once', c(far), '^' + lab.NODE)
    time.sleep(6)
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
    busy = w.in_the_way()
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
    # A new address for the Pi, or rather a new prefix
    core = lab.ns('pi', 'pgrep -u qforpi xray')
    lab.ns('pi', 'ip addr del 192.168.1.5/24 dev eth0')
    lab.ns('pi', 'ip addr add 192.168.1.5/25 dev eth0')
    lab.ns('pi', 'ip route replace default via 192.168.1.1')
    time.sleep(8)
    p.wait()
    expect('its connections stay', lab.ns('pi', 'pgrep -u qforpi xray') == core, True)
    expect('after a change of the network', c("web('%s'), lookup('www.example.com')" % lab.SITE), '^%s \\S+ %s$' % (lab.NODE, lab.SITE))
    # Killed without a chance to clean up
    w.crash(clean_up=False)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    expect('after a crash', c(far), '^' + lab.NODE)
    # The Pi asks itself for the way out
    lab.ns('pi', 'ip route replace default via 192.168.1.5', False)
    big = w.client("len(web('%s')) > 0" % lab.MAINLAND)
    expect('still answers', big, 'True|False')


def test_strict(w):
    """Nothing goes out directly while the proxy cannot run."""
    p, c = w.panel, w.client
    w.expected = {'error in proxy: xrayEnded', 'error in proxy: core', 'error in proxy: timeout'}
    second = lab.ns('other', 'cat /sys/class/net/eth0/address').strip()
    lab.ns('other', 'ip route replace default via ' + lab.PI)
    all_ways = "web('%s', timeout=2), udp('%s', timeout=1), lookup('www.example.com', timeout=1), lookup('www.example.com', server='8.8.8.8', timeout=1)" % (lab.SITE, lab.SITE)
    far, near, nothing = "web('%s')" % lab.SITE, "web('%s')" % lab.MAINLAND, '^failed.* failed.* failed.* failed'
    w.use('vless reality vision', strict=True)      # as a page of 0.3.1 says it
    expect('a choice of an older version', p.ok('state')['options']['strict'], 'block')
    p.ok('device', mac=second, name='TV', mode='direct')
    expect('works as usual', (c(far), c(near), c(far, 'other')), "'%s \\S+', '%s \\S+', '%s " % (lab.NODE, lab.ROUTER_WAN, lab.ROUTER_WAN))
    if w.ipv6:
        w.until_told()
    # A crash of the service, and the moment until systemd starts it again
    w.crash()
    expect('a crash lets nothing out', c(all_ways), nothing)
    expect('but the mainland and a direct device', (c(near), c(far, 'other')), "'%s \\S+', '%s " % (lab.ROUTER_WAN, lab.ROUTER_WAN))
    busy = w.in_the_way()
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    end = time.time() + 90
    while p.ok('state')['status'] in ('off', 'starting', 'waiting') and time.time() < end:
        time.sleep(1)
    s = p.ok('state')
    expect('neither does a proxy that cannot start', (s['status'] in ('core', 'timeout'), s['blocked'], c(all_ways)), "True, True, 'failed.* failed.* failed.* failed")
    expect('still the mainland and a direct device', (c(near), c(far, 'other')), "'%s \\S+', '%s " % (lab.ROUTER_WAN, lab.ROUTER_WAN))
    expect('others follow at once', p.ok('device', mac=second, mode='') and c("web('%s', timeout=2)" % lab.SITE, 'other'), '^failed')
    lab.ns('pi', 'nft flush ruleset')
    time.sleep(1.5)
    expect('nor a firewall that was cleared', c(all_ways), nothing)
    # Twice, as "systemctl restart nftables" does, with a repair in between or not
    for pause in (0.1, 0.15, 0.25):
        time.sleep(2)
        for _ in range(2):
            lab.ns('pi', 'nft flush ruleset')
            time.sleep(pause)
        time.sleep(1.5)
        expect('not even if it was cleared twice', c("web('%s', timeout=1)" % lab.SITE), '^failed')
    # In the middle of a start, too, when the loop is busy
    p.ok('apply', options=p.options())
    lab.ns('pi', 'nft flush ruleset')
    time.sleep(0.7)
    expect('not even during a start', c("web('%s', timeout=1)" % lab.SITE), '^failed')
    if w.ipv6:
        w.until_told()
        expect('nor IPv6', (c("web('%s', timeout=2)" % lab.SITE6), 'pref high' in lab.ns('client', 'ip -6 route show default')), "'failed.*True")
    p.ok('apply', options=p.options(strict=''))
    end = time.time() + 90
    while p.ok('state')['status'] in ('starting', 'waiting') and time.time() < end:
        time.sleep(1)
    expect('without strict mode it goes out', (p.ok('state')['blocked'], c(far)), "False, '%s " % lab.ROUTER_WAN)
    busy.kill()
    busy.wait()
    p.apply('start', strict='block')
    expect('and it works again', c(far), '^' + lab.NODE)
    h = p.ok('health')
    expect('the page tells what went wrong', {(e['where'], e['what']) for e in h['errors']} <= {('proxy', 'core'), ('proxy', 'timeout'), ('proxy', 'xrayEnded')} and len(h['errors']) > 0, True)
    expect('and forgets it', p.ok('clearErrors')['errors'], [])
    p.ok('stop')
    expect('off means off', c(far), '^' + lab.ROUTER_WAN)
    p.apply('start')
    # nftables does not let go of the rules.
    w.expected.add('error in proxy: firewall')
    w.stubborn_nft()
    s = p.ok('stop')
    expect('the page does not say off before it is', (s['status'], c("web('%s', timeout=2)" % lab.SITE)), "'firewall', 'failed")
    os.unlink(w.folder + '/bin/nft')
    end = time.time() + 20
    while p.ok('state')['status'] != 'off' and time.time() < end:
        time.sleep(0.5)
    expect('and it is as soon as that works', (p.ok('state')['status'], c(far)), "'off', '" + lab.ROUTER_WAN)
    p.ok('clearErrors')
    p.apply('start')

    # A missing policy route, first before the loop can react, then while ip
    # refuses to put it back. The second case must be visible on the page.
    path = w.folder + '/bin/ip'
    with open(path, 'w') as f:
        f.write('#!/bin/sh\n[ "$1 $2 $3" = "-4 rule add" ] && exit 1\nexec %s "$@"\n' % shutil.which('ip'))
    os.chmod(path, 0o755)
    before = len(w.direct())
    w.qforpi.send_signal(signal.SIGSTOP)
    try:
        lab.ns('pi', 'ip rule del pref 109')
        expect('marked traffic stays here without a route', c("web('%s', timeout=1)" % lab.SITE), '^failed')
    finally:
        w.qforpi.send_signal(signal.SIGCONT)
    p.wait('firewall', blocked=True)
    expect('a failed repair holds traffic', c("web('%s', timeout=1)" % lab.SITE), '^failed')
    expect('nothing went direct during repair', w.direct(before), [])
    os.unlink(path)
    p.wait(limit=100)
    expect('proxy works again after repair', c(far), '^' + lab.NODE)

    # A client that tries all the time, while all kinds of things happen
    before = len(w.direct())
    busy = lab.spawn('client', sys.executable, '-c', """
import socket, time
while True:
    s = socket.socket(); s.settimeout(0.3)
    try: s.connect(('%s', 80)); s.send(b'GET / HTTP/1.0\\r\\n\\r\\n'); s.recv(100)
    except OSError: pass
    s.close(); time.sleep(0.02)""" % lab.SITE)
    lab.sh('pkill -KILL -u qforpi xray')
    time.sleep(1)
    p.wait()
    r = p.ok('import', source=w.links['trojan tls'], group='manual')
    p.ok('use', id=r['focus'])
    p.wait()
    p.ok('device', mac=second, mode='proxy')
    p.apply(mode='global')
    p.apply(mode='split')
    lab.ns('pi', 'ip rule del pref 109')
    time.sleep(6)
    w.stop('restart')
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    w.crash()
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    expect('nothing got out in all this time', w.direct(before), [])
    # Another interface takes over, and back again
    lab.sh('ip link add p-wifi netns q-router type veth peer name wlan0 netns q-pi')
    lab.ns('router', 'ip link set p-wifi master br0 up')
    lab.ns('pi', 'ip link set wlan0 up')
    lab.ns('pi', 'ip addr add 192.168.1.6/24 dev wlan0')
    lab.ns('pi', 'ip route del default')
    time.sleep(1)
    before = len(w.direct())
    time.sleep(1)
    lab.ns('pi', 'ip route add default via 192.168.1.1 dev wlan0')
    time.sleep(6)
    p.wait()
    expect('the new address works', w.client("web('%s')" % lab.SITE, 'other'), '.')
    lab.ns('pi', 'ip route del default')
    time.sleep(1)
    lab.ns('pi', 'ip route add default via 192.168.1.1 dev eth0')
    time.sleep(1.8)
    before = len(w.direct())
    time.sleep(6)
    p.wait()
    expect('nor with a new interface', (w.direct(before), c(far)), "\\[\\], '" + lab.NODE)
    # The router names the Pi as the gateway to the Pi as well.
    before = len(w.direct())
    lab.ns('pi', 'ip route del default')
    lab.ns('pi', 'ip route add default via 192.168.1.5', False)
    time.sleep(7)
    lab.ns('pi', 'ip route del default', False)
    lab.ns('pi', 'ip route add default via 192.168.1.1')
    time.sleep(3)
    p.wait()
    expect('nor without a network', w.direct(before), [])
    busy.kill()

    # The block after a crash ends by itself, however many times systemd tries again.
    w.crash(clean_up=False)
    with open(w.folder + '/run/strict') as f:
        text = f.read()
    with open(w.folder + '/run/strict', 'w') as f:
        f.write(text.replace('300s', '7s'))
    start = time.time()
    w.clean_up('exit-code')
    now = c("web('%s', timeout=1)" % lab.SITE)
    expect('it is blocked first', (now, time.time() - start < 7), "'failed.*True")
    while time.time() - start < 7.5:
        w.clean_up('exit-code')
    expect('the block ends by itself', c(far), '^' + lab.ROUTER_WAN)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    # Never direct: the same without an end, but a command on the Pi lifts it.
    p.apply(strict='always')
    time.sleep(1)
    w.crash()
    held = lab.ns('pi', 'nft list table inet qforpi')
    expect('or never', ('chain hold' in held, 'timeout' in held, c("web('%s', timeout=1)" % lab.SITE)), "True, False, 'failed")
    lab.spawn('pi', sys.executable, '-m', 'qforpi', 'direct', env=w.env).wait()
    expect('until somebody lifts it', c(far), '^' + lab.ROUTER_WAN)
    w.clean_up('exit-code')
    expect('which another crash does not undo', c(far), '^' + lab.ROUTER_WAN)
    # After a boot with a service that does not start, the Pi is not even a gateway.
    lab.ns('pi', 'nft flush ruleset')
    lab.ns('pi', 'sysctl -qw net.ipv4.ip_forward=0')
    offline = c("web('%s', timeout=1)" % lab.SITE)
    lab.spawn('pi', sys.executable, '-m', 'qforpi', 'direct', env=w.env).wait()
    expect('the command makes it one', (offline, c(far)), "'failed.*'" + lab.ROUTER_WAN)
    # The same, but nftables does not take the rules. Neither the command nor the script
    # around it, for a program that is broken, may say that all is well.
    w.stubborn_nft()
    lab.ns('pi', 'nft flush ruleset')
    p1 = lab.spawn('pi', sys.executable, '-m', 'qforpi', 'direct', env=w.env, stdout=-1)
    said = p1.communicate()[0].decode()
    expect('and says so if that fails', (p1.returncode, '没有成功' in said, '现在直连' in said), (3, True, False))
    with open(os.path.dirname(HERE) + '/install.sh', encoding='utf8') as f:
        script = f.read().partition("/usr/local/bin/qforpi <<'C'\n")[2].partition('\nC\n')[0]
    os.makedirs(w.folder + '/ruin/qforpi')
    w.ruin(w.folder + '/ruin', 'nonsense(')
    with open(w.folder + '/command', 'w') as f:
        f.write(script.replace('/opt/qforpi', w.folder + '/ruin').replace('/run/qforpi', w.folder + '/run'))

    def command():
        p = lab.spawn('pi', 'sh', w.folder + '/command', 'direct', env={**w.env, 'PYTHONPATH': ''}, stdout=-1)
        said = p.communicate()[0].decode()
        return p.returncode, '没有成功' in said, '断网已经解除' in said
    expect('so does the script', command(), (3, True, False))
    os.unlink(w.folder + '/bin/nft')
    lab.ns('pi', 'nft add table inet qforpi_base')
    lab.ns('pi', 'nft add table inet qforpi')
    expect('which works otherwise', command(), (0, False, True))
    # Python runs an empty file without an error.
    lab.ns('pi', 'nft add table inet qforpi')
    w.ruin(w.folder + '/ruin', '')
    expect('even if the program is an empty file', command(), (0, False, True))
    lab.ns('pi', 'nft add table inet qforpi')
    shutil.rmtree(w.folder + '/ruin')
    expect('or is not there at all', command(), (0, False, True))
    expect('and has lifted the block', lab.ns('pi', 'nft list tables'), '^table inet qforpi_base\n$')
    lab.ns('pi', 'nft flush ruleset')
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    time.sleep(2)
    expect('the proxy stays off', (p.ok('state')['enabled'], c(far)), "False, '" + lab.ROUTER_WAN)
    p.apply('start')
    expect('until it is turned on again', c(far), '^' + lab.NODE)
    # The program itself is broken. Then a script does the least.
    broken = w.folder + '/broken'
    os.makedirs(broken + '/systemd')
    os.makedirs(broken + '/qforpi')
    shutil.copy(os.path.dirname(HERE) + '/systemd/cleanup.sh', broken + '/systemd/')
    w.ruin(broken, 'nonsense(')
    env = {**w.env, 'SERVICE_RESULT': 'exit-code', 'PYTHONPATH': ''}
    w.crash(clean_up=False)
    lab.spawn('pi', 'sh', broken + '/systemd/cleanup.sh', env=env).wait()
    now = c("web('%s', timeout=1)" % lab.SITE)
    w.plan('stop')
    lab.spawn('pi', 'sh', broken + '/systemd/cleanup.sh', env=env).wait()
    w.plan('')
    expect('stopped with a broken program', c(far), '^' + lab.ROUTER_WAN)
    lab.ns('pi', 'nft -f %s/run/strict' % w.folder)
    open(w.folder + '/run/hold', 'w').close()
    w.plan('stop')
    lab.spawn('pi', 'sh', broken + '/systemd/cleanup.sh', env=env).wait()
    w.plan('')
    os.unlink(w.folder + '/run/hold')
    expect('but not for an upgrade', c("web('%s', timeout=1)" % lab.SITE), '^failed')
    os.unlink(w.folder + '/run/strict')
    w.ruin(broken, '')
    lab.spawn('pi', 'sh', broken + '/systemd/cleanup.sh', env=env).wait()
    expect('with a broken program, too', (now, c(far)), "'failed.*'" + lab.ROUTER_WAN)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    if w.ipv6:
        w.until_told()
        time.sleep(12)
        expect('IPv6 holds longer, too', max(map(int, re.findall(r'expires (\d+)sec', lab.ns('client', 'ip -6 route show default')))) > 8000, True)
    # systemctl stop
    w.stop('stop')
    expect('stopped on purpose', c(far), '^' + lab.ROUTER_WAN)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    w.crash(clean_up=False)
    w.clean_up('timeout', 'stop')
    expect('stopped, but it took too long', c(far), '^' + lab.ROUTER_WAN)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    w.crash(clean_up=False)
    late = threading.Timer(1, lambda: w.plan('stop'))
    late.start()
    lab.spawn('pi', sys.executable, '-m', 'qforpi', 'cleanup', env={**w.env, 'SERVICE_RESULT': 'signal'}).wait()
    w.plan('')
    expect('stopped just after a crash', c(far), '^' + lab.ROUTER_WAN)
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    expect('nothing is left of it', c(far), '^' + lab.NODE)


def test_crowd(w):
    """Hundreds of nodes, most of them with names that lead nowhere or are never answered."""
    p, c = w.panel, w.client
    link = 'trojan://x@%s:443?sni=x.example.com#%s'
    links = [link % (h, h) for i in range(240) for h in ('z%d.nodes.example.net' % i,)]
    w.use('vless reality vision')
    start = time.time()
    w.restart()
    p, alone = w.panel, time.time() - start
    p.ok('import', source='\n'.join(links), group='manual')
    with open(w.folder + '/www/crowd', 'w') as f:
        f.write('\n'.join(link % (h, h) for i in range(250) for h in ('q%d.silent' % i,)))
    p.ok('import', source='https://www.google.com/crowd', name='crowd')

    def facts():
        text = p.ok('report')['report']
        return {k: int(v) for k, v in re.findall(r'(threads|programs|node_names|looked_up)=(\d+)', text)}
    start = time.time()
    w.restart()
    p = w.panel
    took, most, end = time.time() - start, 0, time.time() + 60
    expect('the start does not wait for them', (took < alone + 3, c("web('%s')" % lab.SITE)), "True, '" + lab.NODE)
    while True:
        f = facts()
        most = max(most, f['threads'])
        found = len(re.findall(r'45\.77\.', lab.ns('pi', 'nft list set inet qforpi nodes4')))
        if found >= 240 or time.time() > end:
            break
        time.sleep(0.5)
    expect('all are looked up', (found, f['node_names']), (240, 491))
    expect('without a crowd of threads', most < 20, True)
    time.sleep(12)
    a = facts()
    time.sleep(40)
    b = facts()
    expect('hardly any programs are started when nothing happens', b['programs'] - a['programs'] <= 12, True)
    # New rules must not take much memory in the kernel, not even for a moment.
    slab = lambda: int(re.search(r'Slab: *(\d+)', open('/proc/meminfo').read())[1])
    mac = p.ok('state')['devices'][0]['mac']
    peak, base, done = [0], slab(), threading.Event()

    def watch():
        while not done.is_set():
            peak[0] = max(peak[0], slab() - base)
            time.sleep(0.001)
    t = threading.Thread(target=watch)
    t.start()
    for mode in ('proxy', 'direct', ''):
        p.ok('device', mac=mac, mode=mode)
    done.set()
    t.join()
    expect('new rules take little memory', peak[0] < 50000, True)
    print('     kernel memory for new rules %.1f MB' % (peak[0] / 1024))
    print('     threads %d, programs in 40 seconds %d, started after %.1f s' % (most, b['programs'] - a['programs'], took))
    print('     ' + next(line for line in p.ok('report')['report'].splitlines() if line.startswith('memory_free')))


def test_surroundings(w):
    """Homes that are not as simple as the drawing."""
    p, c = w.panel, w.client
    w.expected = {'error in ipv6: ENODEV', 'error in ipv6: ENETDOWN', 'error in ipv6: ENXIO'}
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


def test_stop(w):
    """It has to end at once, whatever it is doing at that moment."""
    p, slowest = w.panel, 0
    w.use('vless reality vision')
    w.client("web('%s')" % lab.SITE)
    time.sleep(6)
    mac = p.ok('state')['devices'][0]['mac']
    for i in range(30):
        p.post('action', {'action': 'device', 'mac': mac, 'name': str(i)}, space='pi')
        start = time.time()
        w.qforpi.terminate()
        w.qforpi.wait(20)
        slowest = max(slowest, time.time() - start)
        w.start_qforpi()
        p = w.panel = w.wait_panel()
        if i % 3:
            p.wait()
    expect('it ends in time', slowest < 12, True)
    print('     slowest stop %.1f s' % slowest)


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

    # Verify the forwarding path as well as the saved settings. A second tab
    # must not overwrite a confirmed change with an earlier form.
    old = p.wait()
    route = lambda: w.client("web('%s')" % lab.MAINLAND).split()[0]
    expect('split route on the client', route(), '^' + lab.ROUTER_WAN)
    expect('split route in the preview', p.ok('routeTest', target=lab.MAINLAND)['route'], '^direct$')

    def stage(base, mode):
        trial = p.ok('apply', revision=base['optionsRevision'], guard=True, options={**base['options'], 'mode': mode})
        assert 0 < trial['rollback']['seconds'] <= 90
        return p.wait(optionsRevision=trial['optionsRevision'])

    first = stage(old, 'global')
    expect('trial forwards through the node', route(), '^' + lab.NODE)
    expect('trial is absent from backups', p.ok('backup')['data']['settings'], old['options'])
    p.ok('revertSettings', id=first['rollback']['id'])
    p.wait(optionsRevision=old['optionsRevision'], rollback=None)
    expect('undo restores client routing', route(), '^' + lab.ROUTER_WAN)

    trial = stage(old, 'global')
    expect('local rule preview', [p.ok('routeTest', target=v)['route'] for v in ('8.8.8.8', 'www.google.com')], ['proxy', 'proxy'])
    audit = p.ok('dnsAudit')
    expect('DNS audit uses the gateway', (audit['ok'], audit['route'], audit['server']), (True, 'proxy', lab.DNS_FAR))
    kept = p.ok('confirmSettings', id=trial['rollback']['id'])
    expect('confirmed the active options', (kept['rollback'], kept['optionsRevision']), (None, trial['optionsRevision']))
    stale = p.call('apply', options=old['options'], revision=old['optionsRevision'], guard=True)
    expect('stale form is rejected', stale.get('error'), '^conflict$')
    stage(kept, 'split')
    w.restart()
    recovered = w.panel.wait()
    expect('restart discards only the unconfirmed change', (recovered['optionsRevision'], recovered['rollback'], route()),
           (kept['optionsRevision'], None, lab.NODE))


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
    time.sleep(17)
    before = p.ok('state', watch=True)
    c("big('%s')" % lab.SITE)
    time.sleep(1)
    w.crash()
    w.start_qforpi()
    p = w.panel = w.wait_panel()
    p.wait()
    time.sleep(2)
    expect('a crash neither loses nor doubles it', round((use(mac, p.ok('state', watch=True))[0] - use(mac, before)[0]) / size, 1), 1.0)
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


def test_dualstack(w):
    p, c = w.panel, w.client
    s = w.use('vless reality vision')
    expect('defaults to automatic dual stack', (s['options']['proxyAAAA'], s['node6'], s['dual']), ('auto', True, True))
    for _ in range(3):
        r = p.ok('ipv6Check', diagnose=True)
        if r['rdnss'] is not None:
            break
    expect('the router is advertising another resolver', r['rdnss'], 1)
    pid = lab.ns('pi', 'pgrep -u qforpi xray')
    lab.ns('pi', 'ip route del default')
    s = p.wait('waiting', limit=20)
    expect('route loss clears live status', (s['net'], s['ipv6'], s['node6'], s['dual']), (None, '', None, None))
    lab.ns('pi', 'ip route add default via 192.168.1.1')
    p.wait()
    expect('a short outage keeps the gateway process', lab.ns('pi', 'pgrep -u qforpi xray'), '^' + pid.strip() + '$')
    query = "lookup('www.example.com', 28), lookup('www.baidu.com', 28)"
    both = '^%s %s$' % (lab.SITE6, lab.MAINLAND6)
    expect('AAAA for proxied and direct names', c(query), both)
    expect('a name with only an AAAA record', c("lookup('only6.example.com', 28)"), '^%s$' % lab.SITE6)
    p.apply(proxyAAAA='ipv4')
    expect('A only for proxied names', c(query), '^none 0 %s$' % lab.MAINLAND6)
    for tcp in (True, False):
        s = p.apply(proxyAAAA='auto', local=lab.DNS_CN6, remote=lab.DNS_FAR6, dnsTCP=tcp)
        expect('IPv6 resolvers with ' + ('TCP' if tcp else 'UDP'), c(query), both)
        expect('remote DNS transport', s['dns'], '^tcp$' if tcp else '^udp$')
        expect('IPv4 result via IPv6 DNS', c("lookup('www.example.com')"), '^%s$' % lab.SITE)
    # A single resolver outage does not mean a node lacks IPv6.
    lab.ns('inet', 'ip -6 addr del %s/128 dev lo' % lab.DNS_FAR6)
    s = p.apply(local=lab.DNS_CN, remote=lab.DNS_FAR)
    expect('second IPv6 probe suffices', (s['node6'], s['dual']), (True, True))
    lab.ns('inet', 'ip -6 addr del %s/128 dev lo' % lab.DNS_ALT6)
    s = p.apply(dnsTCP=True)
    expect('no reachable target suppresses proxied AAAA', (s['node6'], s['dual']), (False, False))
    expect('direct AAAA still available', c(query), '^none 0 %s$' % lab.MAINLAND6)
    s = p.apply(proxyAAAA='dual')
    expect('explicit dual stack keeps the warning', (s['node6'], s['dual'], s['ipv6']), (False, True, 'node'))
    expect('explicit dual stack uses both DNS families', c(query), both)
    p.apply(ipv6='block')
    expect('block overrides dual stack', c(query), '^none 0 none 0$')
    p.apply(ipv6='proxy', proxyAAAA='auto', mode='custom', fallback='direct', proxy='')
    expect('direct-only LAN has a route', w.until_told(), True)
    mac = next(d['mac'] for d in p.ok('state')['devices'] if d['ip'] == lab.CLIENT)
    v6 = "web('%s')" % lab.SITE6
    expect('direct-only without node IPv6', c(v6), '^2001:470:')
    p.ok('device', mac=mac, mode='proxy')
    expect('a forced proxy cannot use direct IPv6', c(v6), '^refused$')
    p.ok('device', mac=mac, mode='')
    expect('removing the force restores direct IPv6', c(v6), '^2001:470:')
    s = p.ok('stop')
    expect('no live IPv6 claim while stopped', (s['ipv6'], s['dual'], s['node6']), ('', None, None))


def test_ipv6(w):
    p, c = w.panel, w.client
    s = w.use('vless reality vision', ipv6='proxy')
    end = time.time() + 40
    while time.time() < end:
        if ('pref high' in lab.ns('client', 'ip -6 route show default') and
                ' global ' in lab.ns('client', 'ip -6 addr show dev eth0 -tentative')):
            break
        c("web('%s')" % lab.MAINLAND)
        time.sleep(1)
    expect('the client prefers the Pi', lab.ns('client', 'ip -6 route show default'), 'pref high')
    expect('another device does not', 'pref high' in lab.ns('other', 'ip -6 route show default'), False)
    expect('the first client IPv6 request reaches the mainland', c("web('%s')" % lab.MAINLAND6), '^2001:470:1f05:1:')
    row = p.ok('state')['devices'][0]
    expect('the page shows it', (row['ip'], row['ipv6']), (lab.CLIENT, 'taken'))
    fresh = p.ok('ipv6Check')
    if fresh['devices'].get(row['mac']) != 'taken':
        print('     IPv6 neighbours at the gateway:', lab.ns('pi', 'ip -6 neigh show dev eth0'))
    expect('and the device confirms it', fresh, {'devices': {row['mac']: 'taken'}, 'rival': False})
    # A switch with RA Guard
    own = lab.ns('pi', 'cat /sys/class/net/eth0/address').strip()
    if 'rror' not in lab.sh("""ip netns exec q-router nft -f - <<'R'
table bridge guard {
 chain f { type filter hook forward priority 0; ether saddr %s icmpv6 type nd-router-advert drop; }
}
R""" % own, False):
        # A recent IPv6 connection must not override this fresh check.
        lab.ns('client', 'ip -6 route del default via %s dev eth0' % re.search(r'via (\S+).*pref high', lab.ns('client', 'ip -6 route show default'))[1])
        expect('a device that was not reached is found', p.ok('ipv6Check')['devices'], {row['mac']: 'around'})
        lab.ns('router', 'nft delete table bridge guard')
        end = time.time() + 70
        while 'pref high' not in lab.ns('client', 'ip -6 route show default') and time.time() < end:
            c("web('%s')" % lab.MAINLAND)
            time.sleep(1)
        expect('told again', 'pref high' in lab.ns('client', 'ip -6 route show default'), True)
    else:
        print('skip RA Guard: this kernel has no bridge tables')
    expect('proxied IPv6', c("web('%s'), udp('%s')" % (lab.SITE6, lab.SITE6)), '^%s \\S+ %s$' % (lab.NODE6, lab.NODE6))
    expect('direct IPv6 to the mainland', c("web('%s')" % lab.MAINLAND6), '^2001:470:1f05:1:')
    expect('quic', c("udp('%s', 443), udp('%s', 443)" % (lab.SITE6, lab.MAINLAND6)), '^(refused|failed.*) 2001:470')
    expect('AAAA for both paths', c("lookup('www.example.com', 28), lookup('www.baidu.com', 28)"), '^%s %s$' % (lab.SITE6, lab.MAINLAND6))
    own = re.search(r'inet6 (2001:470\S+)/64', lab.ns('pi', 'ip -6 addr show dev eth0'))[1]
    expect('DNS over IPv6', c("lookup('www.example.com', server='%s'), lookup('www.google.com', server='2001:4860:4860::8844')" % own), '^%s %s$' % (lab.SITE, lab.GOOGLE))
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
    # The Pi gets another address, as after a new prefix from the provider.
    def announcements(seconds):
        """The addresses for DNS in what the client hears from the Pi"""
        out, end = [], time.time() + seconds
        with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x86DD)) as s:
            s.bind(('eth0', 0x86DD))
            s.settimeout(0.5)
            while time.time() < end:
                with contextlib.suppress(OSError):
                    data = s.recv(2000)
                    if data[6:12].hex(':') == own_mac and data[20] == 58 and data[54] == 134:
                        at, found = 70, {}
                        while at < len(data):
                            if data[at] == 25:
                                found[socket.inet_ntop(socket.AF_INET6, data[at + 8:at + 24])] = int.from_bytes(data[at + 4:at + 8], 'big')
                            at += data[at + 1] * 8
                        out.append((int.from_bytes(data[60:62], 'big'), found))
        return out
    own_mac = lab.ns('pi', 'cat /sys/class/net/eth0/address').strip()
    before = next(iter(in_space('client', lambda: announcements(62))[-1][1]))
    lab.ns('pi', 'sysctl -qw net.ipv6.conf.eth0.autoconf=0')
    lab.ns('pi', 'ip -6 addr flush dev eth0 scope global')
    time.sleep(2)
    lab.ns('pi', 'ip -6 addr add %s77/64 dev eth0' % lab.LAN6)
    heard = in_space('client', lambda: announcements(25))
    expect('the old address for DNS is taken back', (len(heard) > 1, all(x[0] == 900 and x[1] == {lab.LAN6 + '77': 900, before: 0} for x in heard[-2:])), (True, True))
    expect('and all goes on', c("web('%s'), lookup('www.example.com', server='%s77')" % (lab.SITE6, lab.LAN6)), '^%s \\S+ %s$' % (lab.NODE6, lab.SITE))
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
    # The router loses its IPv6 for a while. This is no reason to cut the connections.
    p.apply(ipv6='proxy')
    core = lab.ns('pi', 'pgrep -u qforpi xray')
    lab.ns('pi', 'ip -6 route del default')
    w.radvd.send_signal(signal.SIGSTOP)
    expect('no IPv6 on the network', (w.until_told(False), p.ok('state')['net']['ipv6']), (False, False))
    w.radvd.send_signal(signal.SIGCONT)
    expect('back again without a new start', (w.until_told(), lab.ns('pi', 'pgrep -u qforpi xray') == core), (True, True))
    p.ok('stop')
    time.sleep(1)
    expect('given back at the end', 'pref high' in lab.ns('client', 'ip -6 route show default'), False)
    expect('the Pi keeps its own route', lab.ns('pi', 'ip -6 route show default'), 'via fe80')


def main():
    if not __debug__:
        sys.exit('Network tests require assertions. Run without -O or PYTHONOPTIMIZE.')
    xray, rules, names = sys.argv[1], sys.argv[2], sys.argv[3:]
    tests = {k[5:]: v for k, v in globals().items() if k.startswith('test_')}
    for name in names or tests:
        if name in ('ipv6', 'dualstack') and not SIX:
            print('skip ipv6: this kernel has none')
            continue
        print('== ' + name, flush=True)
        w = World(xray, rules, udp_dns=name != 'no_udp_dns', ipv6=SIX and name != 'crowd', advertise_dns=name == 'dualstack')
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
