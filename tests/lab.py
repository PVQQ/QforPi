"""A small internet in network namespaces, to test the gateway with real packets.

  client (gateway: Pi) --+
  other (gateway: router) +-- router --- internet: DNS servers, web sites, node server
  Pi ---------------------+

Everything on the internet answers with the address that it was contacted from, so a
test can tell whether a connection came through the node. Needs root."""
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading

ROUTER_WAN, NODE, NODE6 = '121.0.0.2', '45.76.100.10', '2001:19f0:5:1::10'
SITE, SITE6 = '93.184.215.14', '2606:2800:21f:cb07::1'          # abroad
MAINLAND, MAINLAND6 = '180.101.50.188', '2400:da00::6666'       # in China
GOOGLE, POISON = '142.250.72.4', '31.13.94.37'
DNS_CN, DNS_FAR = '223.5.5.5', '1.1.1.1'
DNS_CN6, DNS_FAR6 = '2400:3200::1', '2606:4700:4700::1111'
DNS_ALT6 = '2001:4860:4860::8888'
LAN6 = '2001:470:1f05:1::'
PI, CLIENT, OTHER = '192.168.1.5', '192.168.1.20', '192.168.1.30'
SPACES = ('inet', 'router', 'pi', 'client', 'other')


def sh(command, check=True):
    p = subprocess.run(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if check and p.returncode:
        raise SystemExit('%s\n%s' % (command, p.stdout))
    return p.stdout


def ns(space, command, check=True):
    return sh('ip netns exec q-%s %s' % (space, command), check)


def spawn(space, *args, **kw):
    kw.setdefault('stdout', subprocess.DEVNULL)
    kw.setdefault('stderr', subprocess.DEVNULL)
    return subprocess.Popen(['ip', 'netns', 'exec', 'q-' + space, *args], **kw)


def build(folder, ipv6=True, advertise_dns=False):
    destroy()
    for s in SPACES:
        sh('ip netns add q-' + s)
        ns(s, 'ip link set lo up')
    for s, server in (('inet', DNS_FAR), ('pi', DNS_CN), ('client', PI), ('other', '192.168.1.1')):
        os.makedirs('/etc/netns/q-' + s, exist_ok=True)
        with open('/etc/netns/q-%s/resolv.conf' % s, 'w') as f:
            f.write('nameserver %s\noptions timeout:3 attempts:1\n' % server)
    sh('ip link add wan netns q-router type veth peer name eth0 netns q-inet')
    ns('router', 'ip link add br0 type bridge')
    ns('router', 'ip link set br0 up')
    # Frames between devices at home are none of the business of the router.
    for k in ('iptables', 'ip6tables'):
        ns('router', 'sysctl -qw net.bridge.bridge-nf-call-%s=0' % k, False)
    for s in ('pi', 'client', 'other'):
        sh('ip link add p-%s netns q-router type veth peer name eth0 netns q-%s' % (s, s))
        ns('router', 'ip link set p-%s master br0 up' % s)
    ns('router', 'ip addr add 192.168.1.1/24 dev br0')
    ns('router', 'ip addr add %s/24 dev wan' % ROUTER_WAN)
    ns('router', 'ip link set wan up')
    ns('inet', 'ip link set eth0 up')
    ns('inet', 'ip addr add 121.0.0.1/24 dev eth0')
    for a in (NODE, SITE, MAINLAND, GOOGLE, POISON, DNS_CN, DNS_FAR):
        ns('inet', 'ip addr add %s/32 dev lo' % a)
    ns('router', 'ip route add default via 121.0.0.1')
    ns('router', 'sysctl -qw net.ipv4.ip_forward=1')
    ns('router', '''nft -f - <<'R'
table ip nat {
 chain post { type nat hook postrouting priority 100; oifname "wan" masquerade; }
 chain pre { type nat hook prerouting priority -100; iifname "wan" tcp dport 2222 dnat to %s:2222; }
}
R''' % CLIENT)
    for s, addr, gateway in (('pi', PI, '192.168.1.1'), ('client', CLIENT, PI), ('other', OTHER, '192.168.1.1')):
        ns(s, 'ip link set eth0 up')
        ns(s, 'ip addr add %s/24 dev eth0' % addr)
        ns(s, 'ip route add default via ' + gateway)
    if ipv6:
        for a in (NODE6, SITE6, MAINLAND6, DNS_CN6, DNS_FAR6, DNS_ALT6):
            ns('inet', 'ip -6 addr add %s/128 dev lo nodad' % a)
        ns('inet', 'ip -6 addr add 2001:db8:ffff::1/64 dev eth0 nodad')
        ns('inet', 'ip -6 route add %s/64 via 2001:db8:ffff::2' % LAN6)
        ns('router', 'ip -6 addr add 2001:db8:ffff::2/64 dev wan nodad')
        ns('router', 'ip -6 addr add %s1/64 dev br0 nodad' % LAN6)
        ns('router', 'ip -6 route add default via 2001:db8:ffff::1')
        ns('router', 'sysctl -qw net.ipv6.conf.all.forwarding=1')
        with open(folder + '/radvd.conf', 'w') as f:
            dns = 'RDNSS %s { AdvRDNSSLifetime 30; };' % DNS_CN6 if advertise_dns else ''
            f.write('interface br0 { AdvSendAdvert on; MinRtrAdvInterval 3; MaxRtrAdvInterval 4; prefix %s/64 {}; %s };\n' % (LAN6, dns))
        os.chmod(folder + '/radvd.conf', 0o644)


def destroy():
    for s in SPACES:
        for pid in sh('ip netns pids q-%s 2>/dev/null' % s, False).split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        sh('ip netns del q-%s 2>/dev/null' % s, False)
        shutil.rmtree('/etc/netns/q-' + s, ignore_errors=True)


# ------------------------------------------------------- what runs on the internet

NAMES = {'www.google.com': (GOOGLE, None), 'www.example.com': (SITE, SITE6), 'www.baidu.com': (MAINLAND, MAINLAND6),
         'node.example.net': (NODE, None), 'sub.node.example.net': (GOOGLE, None), 'only6.example.com': (None, SITE6), 'cn6.baidu.com': (None, MAINLAND6)}


def answer(query, poisoned):
    pos, labels = 12, []
    while query[pos]:
        labels.append(query[pos + 1:pos + 1 + query[pos]].decode())
        pos += query[pos] + 1
    kind = int.from_bytes(query[pos + 1:pos + 3], 'big')
    question, name = query[12:pos + 5], '.'.join(labels).lower()
    known, record = NAMES.get(name), b''
    if name.endswith('.silent'):
        return b''
    if name.endswith('.nodes.example.net'):
        n = int(name[1:].split('.')[0])
        known = '45.77.%d.%d' % (n >> 8, n & 255), None
    if known:
        four, six = known
        # What a resolver inside the wall says about names abroad.
        if poisoned and 'baidu' not in name and 'node' not in name:
            four, six = four and POISON, None
        if kind == 1 and four:
            record = b'\xc0\x0c\0\1\0\1\0\0\0\x3c\0\4' + socket.inet_aton(four)
        if kind == 28 and six:
            record = b'\xc0\x0c\0\x1c\0\1\0\0\0\x3c\0\x10' + socket.inet_pton(socket.AF_INET6, six)
        if kind == 16:
            text = ('v=test poisoned=%d' % poisoned).encode()
            record = b'\xc0\x0c\0\x10\0\1\0\0\0\x3c' + (len(text) + 1).to_bytes(2, 'big') + bytes([len(text)]) + text
    return query[:2] + (b'\x81\x80' if known else b'\x81\x83') + b'\0\1' + (b'\0\1' if record else b'\0\0') + b'\0\0\0\0' + question + record


def internet(folder, udp_dns=True):
    """Runs inside the namespace of the internet."""
    import ssl
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder + '/google.pem', folder + '/google.key')
    log = open(folder + '/log', 'a', buffering=1)

    def tcp(address, port, handler):
        family = socket.AF_INET6 if ':' in address else socket.AF_INET
        s = socket.socket(family)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((address, port))
        s.listen(50)

        def loop():
            while True:
                c, peer = s.accept()
                threading.Thread(target=guard, args=(handler, c, peer[0], address, port), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()

    def guard(handler, c, peer, address, port):
        try:
            with c:
                c.settimeout(20)
                handler(c, peer, address, port)
        except (OSError, ValueError, IndexError):
            pass

    def web(c, peer, address, port):
        log.write('tcp %s %s %d\n' % (peer, address, port))
        head = c.recv(4096)
        if b'big' in head:
            c.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n')
            for _ in range(320):
                c.sendall(b'x' * 65536)
            return
        body = ('%s %s' % (peer, address)).encode()
        c.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s' % (len(body), body))

    def echo(c, peer, address, port):
        while True:
            data = c.recv(4096)
            if not data:
                return
            c.sendall(data)

    def google(c, peer, address, port):
        log.write('google %s\n' % peer)
        with context.wrap_socket(c, server_side=True) as s:
            path = s.recv(4096).split(b' ')[1].decode()
            if path != '/generate_204':
                log.write('get %s\n' % path)
                with open(folder + '/www' + path, 'rb') as f:
                    data = f.read()
                s.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(data) + data)
                return
            s.sendall(b'HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n')

    def dns_tcp(c, peer, address, port):
        while True:
            size = c.recv(2, socket.MSG_WAITALL)
            if len(size) < 2:
                return
            query = c.recv(int.from_bytes(size, 'big'), socket.MSG_WAITALL)
            log.write('dns-tcp %s %s\n' % (peer, address))
            reply = answer(query, address in (DNS_CN, DNS_CN6))
            c.sendall(len(reply).to_bytes(2, 'big') + reply)

    def udp(address, port, reply):
        s = socket.socket(socket.AF_INET6 if ':' in address else socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((address, port))

        def loop():
            while True:
                try:
                    data, peer = s.recvfrom(4096)
                    log.write('udp %s %s %d\n' % (peer[0], address, port))
                    out = reply(data, peer[0])
                    if out:
                        s.sendto(out, peer)
                except (OSError, IndexError):
                    pass
        threading.Thread(target=loop, daemon=True).start()

    six = 'inet6 ' + SITE6 in sh('ip -6 addr show dev lo')
    for a in [SITE, MAINLAND, POISON] + ([SITE6, MAINLAND6] if six else []):
        tcp(a, 7, echo)
        for port in (80, 443, 2222):
            tcp(a, port, web)
        for port in (443, 5000):
            udp(a, port, lambda data, peer: peer.encode())
    tcp(GOOGLE, 443, google)
    for a in [DNS_CN, DNS_FAR] + ([DNS_CN6, DNS_FAR6, DNS_ALT6] if six else []):
        tcp(a, 53, dns_tcp)
        far = a in (DNS_FAR, DNS_FAR6, DNS_ALT6)
        udp(a, 53, (lambda data, peer, a=a: answer(data, a in (DNS_CN, DNS_CN6))) if udp_dns or not far else (lambda data, peer: b''))
    signal.pause()


def certificates(folder):
    # OpenSSL 1.1 would add its own extensions to those given with -addext.
    sh(r'''cd %s && printf '[req]\ndistinguished_name=dn\nx509_extensions=ca\n[dn]\n[ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,digitalSignature\nsubjectKeyIdentifier=hash\n' >ca.cnf &&
openssl req -x509 -config ca.cnf -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 30 -subj /CN=QforPi-test-CA -keyout ca.key -out ca.pem &&
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj /CN=www.google.com -keyout google.key -out google.csr &&
printf 'subjectAltName=DNS:www.google.com,DNS:sub.node.example.net\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n' >ext && openssl x509 -req -in google.csr -CA ca.pem -CAkey ca.key -days 30 -extfile ext -out google.pem &&
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 30 -subj /CN=node.example.net -addext subjectAltName=DNS:node.example.net -keyout node.key -out node.pem &&
chmod 644 *.pem *.key''' % folder)


# ------------------------------------------------------------- what a client can do

def client(space, code, timeout=15):
    """Run a snippet of Python in a namespace and return what it prints."""
    head = 'import socket,sys\n' + CLIENT_CODE
    p = subprocess.run(['ip', 'netns', 'exec', 'q-' + space, sys.executable, '-c', head + code], stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, timeout=timeout + 15)
    return p.stdout.strip().splitlines()[-1] if p.stdout.strip() else ''


CLIENT_CODE = '''
def family(a): return socket.AF_INET6 if ':' in a else socket.AF_INET
def web(a, port=80, timeout=6, host=''):
    s = socket.socket(family(a)); s.settimeout(timeout)
    try:
        s.connect((a, port)); s.sendall(b'GET / HTTP/1.0\\r\\n' + (b'Host: %s\\r\\n' % host.encode() if host else b'') + b'\\r\\n')
        data = b''
        while True:
            part = s.recv(4096)
            if not part: break
            data += part
            head, _, body = data.partition(b'\\r\\n\\r\\n')
            if b'Content-Length: %d\\r' % len(body) in head + b'\\r': break
        return data.decode().split('\\r\\n\\r\\n')[1] or 'empty'
    except ConnectionRefusedError: return 'refused'
    except OSError as e: return 'failed %s' % e
def big(a):
    s = socket.socket(family(a)); s.settimeout(20); s.connect((a, 80)); s.sendall(b'GET /big HTTP/1.0\\r\\n\\r\\n')
    n = 0
    while True:
        part = s.recv(65536)
        if not part: return n
        n += len(part)
def udp(a, port=5000, timeout=3):
    s = socket.socket(family(a), socket.SOCK_DGRAM); s.settimeout(timeout)
    try:
        s.connect((a, port)); s.send(b'hello'); return s.recv(1500).decode()
    except ConnectionRefusedError: return 'refused'
    except OSError as e: return 'failed %s' % e
def lookup(name, kind=1, server='@PI@', timeout=4):
    q = b'\\x12\\x34\\1\\0\\0\\1\\0\\0\\0\\0\\0\\0' + b''.join(bytes([len(p)]) + p.encode() for p in name.split('.')) + b'\\0' + kind.to_bytes(2, 'big') + b'\\0\\1'
    s = socket.socket(family(server), socket.SOCK_DGRAM); s.settimeout(timeout)
    try:
        s.connect((server, 53)); s.send(q); r = s.recv(1500)
    except OSError as e: return 'failed %s' % e
    if r[6:8] == b'\\0\\0': return 'none %d' % (r[3] & 15)
    if kind == 1: return socket.inet_ntoa(r[-4:])
    if kind == 28: return socket.inet_ntop(socket.AF_INET6, r[-16:])
    return repr(r[len(q):])
'''.replace('@PI@', PI)


if __name__ == '__main__' and sys.argv[1:2] == ['internet']:
    internet(sys.argv[2], sys.argv[3:] != ['no-udp-dns'])
