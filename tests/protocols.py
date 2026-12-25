"""Every protocol and transport against a real server, in the lab. The server is Xray
as well, so its side is written out here in full."""
import base64
import json
import os
import subprocess
from urllib.parse import quote

import lab

UID = '5783a3e7-e373-51cd-8642-c83782b807c5'
SS16, SS32 = base64.b64encode(b'0123456789abcdef').decode(), base64.b64encode(b'0123456789abcdef0123456789abcdef').decode()


def tool(xray, *args):
    out = subprocess.run([xray, *args], stdout=subprocess.PIPE, text=True).stdout
    return dict(line.split(':', 1) for line in out.splitlines() if ':' in line)


def find(values, *names):
    return next(v.strip().strip('"') for k, v in values.items() if any(n in k for n in names))


def servers(xray, folder):
    """Return the config of the server, and the links that fit it: {name: link}."""
    keys, wg_server, wg_client = tool(xray, 'x25519'), tool(xray, 'wg'), tool(xray, 'wg')
    private, public = find(keys, 'PrivateKey', 'Private key'), find(keys, 'Password', 'PublicKey', 'Public key')
    std = lambda k: base64.b64encode(base64.urlsafe_b64decode(k + '=' * (-len(k) % 4))).decode()
    vlessenc = subprocess.run([xray, 'vlessenc'], stdout=subprocess.PIPE, text=True).stdout.splitlines()
    dec = next(line.split('"')[3] for line in vlessenc if '"decryption"' in line)
    enc = next(line.split('"')[3] for line in vlessenc if '"encryption"' in line)
    cert = {'certificates': [{'certificateFile': folder + '/node.pem', 'keyFile': folder + '/node.key'}]}
    pin = subprocess.run("openssl x509 -in %s/node.pem -outform der | sha256sum | cut -c1-64" % folder, shell=True, stdout=subprocess.PIPE, text=True).stdout.strip()
    links, port = {}, 20000
    host = 'node.example.net'
    # REALITY borrows the handshake of a site, which has to be a modern one.
    inbounds = [{'listen': lab.NODE, 'port': 20901, 'protocol': 'trojan', 'settings': {'clients': [{'password': 'x'}]}, 'streamSettings': {
        'network': 'raw', 'security': 'tls', 'tlsSettings': {'alpn': ['h2', 'http/1.1'], 'certificates': [
            {'certificateFile': folder + '/google.pem', 'keyFile': folder + '/google.key'}]}}}]

    def add(name, protocol, settings, stream, link):
        nonlocal port
        port += 1
        inbounds.append({'listen': lab.NODE, 'port': port, 'protocol': protocol, 'settings': settings, 'streamSettings': stream})
        links[name] = link.replace('PORT', str(port)) + '#' + quote(name)

    reality = {'network': 'raw', 'security': 'reality', 'realitySettings': {
        'target': lab.NODE + ':20901', 'serverNames': ['www.google.com'], 'privateKey': private, 'shortIds': ['ab12']}}
    vless = lambda flow='': {'clients': [{'id': UID, 'flow': flow}], 'decryption': 'none'}
    base = 'vless://%s@%s:PORT?encryption=none' % (UID, host)
    rq = '&security=reality&pbk=%s&sid=ab12&sni=www.google.com&fp=chrome' % public
    tq = '&security=tls&sni=%s&pcs=%s' % (host, pin)
    tls = lambda net, **k: {'network': net, 'security': 'tls', 'tlsSettings': {**cert, **k}}
    add('vless reality vision', 'vless', vless('xtls-rprx-vision'), reality, base + rq + '&flow=xtls-rprx-vision&type=tcp')
    add('vless reality xhttp', 'vless', vless(), {**reality, 'network': 'xhttp', 'xhttpSettings': {'path': '/x'}}, base + rq + '&type=xhttp&path=%2Fx&mode=auto')
    add('vless reality grpc', 'vless', vless(), {**reality, 'network': 'grpc', 'grpcSettings': {'serviceName': 'svc'}}, base + rq + '&type=grpc&serviceName=svc&mode=gun')
    add('vless tls vision', 'vless', vless('xtls-rprx-vision'), tls('raw'), base + tq + '&flow=xtls-rprx-vision')
    add('vless tls ws', 'vless', vless(), {**tls('ws'), 'wsSettings': {'path': '/ws'}}, base + tq + '&type=ws&path=%2Fws%3Fed%3D2048&host=' + host)
    add('vless tls httpupgrade', 'vless', vless(), {**tls('httpupgrade'), 'httpupgradeSettings': {'path': '/up'}}, base + tq + '&type=httpupgrade&path=%2Fup')
    add('vless tls xhttp', 'vless', vless(), {**tls('xhttp', alpn=['h2']), 'xhttpSettings': {'path': '/x'}},
        base + tq + '&type=xhttp&path=%2Fx&alpn=h2&extra=' + quote(json.dumps({'xPaddingBytes': '100-200'})))
    add('vless tls xhttp h3', 'vless', vless(), {**tls('xhttp', alpn=['h3']), 'xhttpSettings': {'path': '/x'}}, base + tq + '&type=xhttp&path=%2Fx&alpn=h3')
    add('vless encryption', 'vless', {'clients': [{'id': UID}], 'decryption': dec}, {'network': 'raw'},
        'vless://%s@%s:PORT?encryption=%s&type=tcp' % (UID, host, enc))
    add('vless kcp encryption', 'vless', {'clients': [{'id': UID}], 'decryption': dec},
        {'network': 'kcp', 'finalmask': {'udp': [{'type': 'mkcp-legacy', 'settings': {'header': 'srtp'}}, {'type': 'mkcp-legacy', 'settings': {'value': 'seed1'}}]}},
        'vless://%s@%s:PORT?encryption=%s&type=kcp&headerType=srtp&seed=seed1' % (UID, host, enc))

    def vmess(**k):
        v = {'v': '2', 'ps': 'x', 'add': host, 'port': 'PORT', 'id': UID, 'aid': '0', 'scy': 'auto', 'net': 'tcp', 'type': 'none', 'host': '', 'path': '', 'tls': '', **k}
        return v
    vm = {'clients': [{'id': UID}]}
    for name, stream, k in (
            ('vmess tcp', {'network': 'raw'}, {}),
            ('vmess tcp http', {'network': 'raw', 'rawSettings': {'header': {'type': 'http'}}}, {'type': 'http', 'host': 'www.baidu.com', 'path': '/'}),
            ('vmess ws tls', {**tls('ws'), 'wsSettings': {'path': '/ws'}}, {'net': 'ws', 'path': '/ws', 'host': host, 'tls': 'tls', 'pcs': pin}),
            ('vmess grpc tls', {**tls('grpc'), 'grpcSettings': {'serviceName': 'svc'}}, {'net': 'grpc', 'path': 'svc', 'type': 'gun', 'tls': 'tls', 'sni': host, 'pcs': pin})):
        port += 1
        inbounds.append({'listen': lab.NODE, 'port': port, 'protocol': 'vmess', 'settings': vm, 'streamSettings': stream})
        links[name] = 'vmess://' + base64.b64encode(json.dumps({**vmess(**k), 'port': port, 'ps': name}).encode()).decode()
    add('trojan tls', 'trojan', {'clients': [{'password': 'p@ss w/ord'}]}, tls('raw'), 'trojan://%s@%s:PORT?sni=%s&pcs=%s' % (quote('p@ss w/ord', safe=''), host, host, pin))
    add('trojan ws tls', 'trojan', {'clients': [{'password': 'pw'}]}, {**tls('ws'), 'wsSettings': {'path': '/t'}}, 'trojan://pw@%s:PORT?type=ws&path=%%2Ft&host=%s&pcs=%s' % (host, host, pin))
    ss = lambda method, password: {'method': method, 'password': password, 'network': 'tcp,udp'}
    plain = {'network': 'raw'}
    add('ss aes-256-gcm', 'shadowsocks', ss('aes-256-gcm', 'secret'), plain, 'ss://%s@%s:PORT' % (base64.urlsafe_b64encode(b'aes-256-gcm:secret').decode().rstrip('='), host))
    add('ss 2022 aes-128', 'shadowsocks', ss('2022-blake3-aes-128-gcm', SS16), plain, 'ss://2022-blake3-aes-128-gcm:%s@%s:PORT' % (quote(SS16, safe=''), host))
    add('ss 2022 chacha20', 'shadowsocks', ss('2022-blake3-chacha20-poly1305', SS32), plain, 'ss://%s@%s:PORT/' % (base64.b64encode(('2022-blake3-chacha20-poly1305:' + SS32).encode()).decode(), host))
    hy = {'network': 'hysteria', 'security': 'tls', 'tlsSettings': {**cert, 'alpn': ['h3']}, 'hysteriaSettings': {'version': 2}}
    users = {'version': 2, 'users': [{'auth': 'hypass'}]}
    add('hysteria2', 'hysteria', users, hy, 'hysteria2://hypass@%s:PORT/?sni=%s&pinSHA256=%s' % (host, host, pin))
    add('hysteria2 obfs', 'hysteria', users, {**hy, 'finalmask': {'udp': [{'type': 'salamander', 'settings': {'password': 'ob fs'}}]}},
        'hy2://hypass@%s:PORT/?obfs=salamander&obfs-password=ob%%20fs&sni=%s&pinSHA256=%s&upmbps=50&downmbps=100' % (host, host, pin))
    add('socks', 'socks', {'auth': 'password', 'accounts': [{'user': 'u', 'pass': 'p'}], 'udp': True, 'ip': lab.NODE}, plain, 'socks://%s@%s:PORT' % (base64.b64encode(b'u:p').decode(), host))
    add('wireguard', 'wireguard', {'secretKey': std(find(wg_server, 'PrivateKey', 'Private key')), 'address': ['10.9.0.1/32'], 'noKernelTun': True,
                                   'peers': [{'publicKey': std(find(wg_client, 'Password', 'PublicKey', 'Public key')), 'allowedIPs': ['10.9.0.2/32']}]}, {},
        'wireguard://%s@%s:PORT?publickey=%s&address=10.9.0.2%%2F32&mtu=1280' % (
            quote(std(find(wg_client, 'PrivateKey', 'Private key')), safe=''), lab.NODE, quote(std(find(wg_server, 'Password', 'PublicKey', 'Public key')), safe='')))
    for i in inbounds:
        if not i['streamSettings']:
            del i['streamSettings']
    allow = {'finalRules': [{'action': 'allow'}]}
    config = {'log': {'loglevel': 'warning'}, 'inbounds': inbounds,
              'outbounds': [{'protocol': 'freedom', 'sendThrough': lab.NODE, 'settings': allow, 'tag': 'four'},
                            {'protocol': 'freedom', 'sendThrough': lab.NODE6, 'settings': allow, 'tag': 'six'}],
              'routing': {'rules': [{'type': 'field', 'ip': ['::/0'], 'outboundTag': 'six'}]}}
    path = folder + '/node.json'
    with open(path, 'w') as f:
        json.dump(config, f)
    os.chmod(path, 0o644)
    return path, links


def http_node():
    """An HTTP proxy has no link, so it comes from the form."""
    return {'type': 'http', 'name': 'http', 'host': lab.NODE, 'port': 20900, 'user': 'u', 'password': 'p'}
