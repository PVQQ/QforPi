"""Everything that needs no network. Run with: python3 -m unittest discover -s tests"""
import base64
import contextlib
import importlib
import io
import ipaddress
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

folder = tempfile.mkdtemp()
os.environ.update(QFORPI_HOME=folder, QFORPI_RUN=folder, QFORPI_DATA=folder, QFORPI_RULES=folder)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from qforpi import (Failure, api, config, core, devices, dhcp, direct, fetch, geo, health, journal, names, netlink, nodes, ra, rules, service, store, system,    # noqa: E402
                    updates, web)

UID = '5783a3e7-e373-51cd-8642-c83782b807c5'
KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip('=')
REALITY = 'vless://%s@example.com:443?security=reality&pbk=%s&sid=ab&sni=www.apple.com&flow=xtls-rprx-vision&type=tcp#Tokyo' % (UID, KEY)


def b64(text):
    return base64.b64encode(text.encode()).decode()


def skipped(link):
    try:
        nodes.parse(link)
    except nodes.Skip as e:
        return str(e)


class Nodes(unittest.TestCase):
    def test_vless(self):
        n = nodes.parse(REALITY)
        self.assertEqual((n['type'], n['host'], n['port'], n['name'], n['net'], n['security']), ('vless', 'example.com', 443, 'Tokyo', 'raw', 'reality'))
        out = nodes.outbound(n, 'proxy', quic=True, timeout=10000)
        self.assertEqual(out['settings']['flow'], 'xtls-rprx-vision-udp443')
        self.assertEqual(out['streamSettings']['realitySettings']['password'], KEY)
        self.assertEqual(out['streamSettings']['sockopt'], {'domainStrategy': 'UseIPv4v6', 'tcpUserTimeout': 10000})
        # Names do not count, everything else does.
        self.assertEqual(nodes.parse(REALITY.replace('Tokyo', 'Osaka'))['id'], n['id'])
        self.assertNotEqual(nodes.parse(REALITY.replace('sid=ab', 'sid=cd'))['id'], n['id'])

    def test_what_cannot_work(self):
        self.assertEqual(skipped('vless://%s@8.8.8.8:80?type=tcp' % UID), 'plain')
        self.assertIsNone(skipped('vless://%s@192.168.1.9:80?type=tcp' % UID))
        self.assertEqual(skipped('trojan://x@8.8.8.8:80?security=none'), 'plain')
        self.assertEqual(skipped(REALITY.replace('type=tcp', 'type=ws')), 'transport')
        self.assertEqual(skipped(REALITY.replace('type=tcp', 'type=quic')), 'transport')
        for change in (('sid=ab', 'sid=abc'), (KEY, 'short'), ('sni=www.apple.com', ''), (UID, 'x'), (':443', ':0'), ('example.com', 'exa mple')):
            self.assertEqual(skipped(REALITY.replace(*change)), 'invalid', change)
        for link in ('tuic://a@b.com:1', 'ssr://abc', 'anytls://a@b.com:1', 'hysteria://a.com:1?auth=x'):
            self.assertEqual(skipped(link), 'protocol', link)
        self.assertEqual(skipped('ss://%s@a.com:1' % b64('rc4-md5:x')), 'protocol')
        self.assertEqual(skipped('ss://%s@a.com:1?plugin=obfs-local%%3Bobfs%%3Dhttp' % b64('aes-128-gcm:x')), 'transport')
        self.assertEqual(skipped('ss://%s@a.com:1' % b64('2022-blake3-aes-128-gcm:' + b64('short'))), 'invalid')

    def test_vmess(self):
        v = {'v': '2', 'ps': '香港', 'add': '1.2.3.4', 'port': 443, 'id': UID, 'aid': 0, 'net': 'ws', 'type': 'none', 'host': 'cdn.example.com', 'path': '/a?ed=2048', 'tls': 'tls'}
        n = nodes.parse('vmess://' + b64(json.dumps(v)))
        self.assertEqual((n['name'], n['port'], n['sni'], n['cipher']), ('香港', 443, 'cdn.example.com', 'auto'))
        self.assertEqual(nodes.outbound(n, 'x')['streamSettings']['wsSettings'], {'path': '/a?ed=2048', 'host': 'cdn.example.com'})
        self.assertEqual(skipped('vmess://' + b64(json.dumps({**v, 'net': 'h2'}))), 'transport')
        self.assertEqual(nodes.parse('vmess://%s@example.com:443?type=grpc&serviceName=x&security=tls' % UID)['service'], 'x')

    def test_shadowsocks(self):
        want = ('1.2.3.4', 8388, 'aes-256-gcm', 'p:w@d')
        read = lambda link: (lambda n: (n['host'], n['port'], n['method'], n['password']))(nodes.parse(link))
        self.assertEqual(read('ss://%s@1.2.3.4:8388#x' % b64('aes-256-gcm:p:w@d').rstrip('=')), want)
        self.assertEqual(read('ss://%s#x' % b64('aes-256-gcm:p:w@d@1.2.3.4:8388')), want)
        self.assertEqual(read('ss://aes-256-gcm:p%3Aw%40d@1.2.3.4:8388/#x'), want)
        two = ':'.join([b64('0' * 16), b64('1' * 16)])
        self.assertEqual(nodes.parse('ss://%s@1.2.3.4:1' % b64('2022-blake3-aes-128-gcm:' + two))['password'], two)

    def test_hysteria(self):
        n = nodes.parse('hysteria2://user:pa%40ss@example.com:443,5000-6000/?obfs=salamander&obfs-password=x&insecure=1&upmbps=50#a')
        self.assertEqual((n['port'], n['ports'], n['password'], n['insecure'], n['sni']), (443, '443,5000-6000', 'user:pa@ss', '1', 'example.com'))
        s = nodes.outbound(n, 'x')['streamSettings']
        self.assertEqual([m['type'] for m in s['finalmask']['udp']], ['salamander', 'udphop'])
        self.assertEqual(s['finalmask']['quicParams'], {'congestion': 'brutal', 'brutalUp': '50 mbps'})
        self.assertNotIn('pinnedPeerCertSha256', s['tlsSettings'])
        n = nodes.parse('hy2://x@example.com?pinSHA256=' + ':'.join(['AB'] * 32))
        self.assertEqual((n['port'], n['pcs'], n.get('insecure')), (443, 'ab' * 32, None))
        self.assertEqual(skipped('hy2://x@example.com:443,70000'), 'invalid')

    def test_wireguard(self):
        key = base64.b64encode(bytes(range(200, 232))).decode()
        n = nodes.parse('wireguard://%s@[2606:4700::1]:2408?publickey=%s&address=172.16.0.2/32,2606:4700:110::2/128&reserved=1,2,3' % (key.replace('/', '%2F').replace('+', '%2B'), key.replace('+', '%2B')))
        s = nodes.outbound(n, 'x')['settings']
        self.assertEqual((s['secretKey'], s['address'], s['reserved'], s['peers'][0]['endpoint']),
                         (key, ['172.16.0.2', '2606:4700:110::2'], [1, 2, 3], '[2606:4700::1]:2408'))
        self.assertTrue(nodes.shares_connection(n))

    def test_others(self):
        n = nodes.parse('socks://%s@1.2.3.4:1080#s' % b64('u:p'))
        self.assertEqual(nodes.outbound(n, 'x')['settings'], {'address': '1.2.3.4', 'port': 1080, 'user': 'u', 'pass': 'p'})
        n = nodes.parse('trojan://p%40w@example.com:443?type=ws&host=a.example.com&path=%2Fx&allowInsecure=1')
        self.assertEqual((n['security'], n['sni'], n['insecure'], n['password']), ('tls', 'a.example.com', '1', 'p@w'))
        pins = {nodes.server_key(n): 'cd' * 32}
        self.assertEqual(nodes.outbound(n, 'x', pins=pins)['streamSettings']['tlsSettings']['pinnedPeerCertSha256'], 'cd' * 32)
        own = nodes.normalize({'type': 'json', 'name': 'x', 'json': json.dumps({'tag': 'a', 'protocol': 'vless', 'settings': {'address': 'A.example.com', 'port': 1}})})
        self.assertEqual((own['host'], nodes.outbound(own, 'proxy')['tag']), ('a.example.com', 'proxy'))
        for bad in ('{"protocol":"freedom","settings":{}}', '[]', 'x', '{"protocol":"vless","settings":{},"streamSettings":{"sockopt":{"dialerProxy":"direct"}}}'):
            with self.assertRaises(nodes.Skip):
                nodes.normalize({'type': 'json', 'json': bad})

    def test_lists(self):
        text = '\n'.join([REALITY, REALITY, '# note', 'junk', 'ssr://x', 'trojan://x@1.1.1.1:1?security=none', 'vless://broken'])
        for body in (text, b64(text), '\ufeff' + b64(text).rstrip('='), b64(text).encode()):
            found, why = nodes.parse_all(body)
            self.assertEqual((len(found), why), (1, {'protocol': 1, 'plain': 1, 'invalid': 1}))
        for body in ('', 'hello', '<html>', b64('nothing')):
            with self.assertRaises(Failure):
                nodes.parse_all(body)

    def test_nothing_dangerous(self):
        """A subscription cannot bring what only the user may type."""
        own = json.dumps({'protocol': 'vless', 'settings': {'address': 'a.com', 'port': 1}})
        self.assertEqual(len(nodes.parse_all(own, own=True)[0]), 1)
        for body in (own, b64(own), '{"a":' * 5000):
            with self.assertRaises(Failure):
                nodes.parse_all(body)
        base = 'vless://%s@a.com:443?security=tls&type=xhttp&extra=' % UID
        self.assertIsNone(skipped(base + '{"xPaddingBytes":"1-2"}'))
        for extra in ('{"downloadSettings":{"tlsSettings":{"MasterKeyLog":"/x"}}}', '{"downloadSettings":{"sockopt":{"DialerProxy":"direct"}}}',
                      '{"downloadSettings":{"tlsSettings":{"ma\u017fterKeyLog":"/x"}}}', '[' * 4000, '3'):
            self.assertEqual(skipped(base + extra), 'invalid', extra[:60])
        self.assertEqual(skipped('hy2://x@a.com?fm={"udp":[{"type":"noise","settings":{"Script":"x"}}]}'), 'invalid')
        wg = {'type': 'json', 'json': json.dumps({'protocol': 'WireGuard', 'settings': {'NoKernelTun': False, 'peers': [{'endpoint': '1.2.3.4:5'}]}})}
        n = nodes.normalize(wg)
        self.assertEqual((json.loads(n['json'])['settings']['noKernelTun'], 'NoKernelTun' in n['json'], n['port']), (True, False, 5))
        for bad in ({'streamSettings': 'x'}, {'streamSettings': {'sockopt': {'DIALERPROXY': 'direct'}}}, {'settings': {'peers': [3]}, 'protocol': 'wireguard'}):
            with self.assertRaises(nodes.Skip):
                nodes.normalize({'type': 'json', 'json': json.dumps({'protocol': 'vless', 'settings': {}, **bad})})

    def test_forgiving(self):
        self.assertEqual(nodes.parse(REALITY.replace(UID, UID.replace('-', '')))['uuid'], UID)
        self.assertNotIn('fp', nodes.parse(REALITY.replace('sid=ab', 'sid=ab&fp=none')))
        self.assertNotIn('flow', nodes.parse('vless://%s@a.com:443?security=tls&type=ws&flow=xtls-rprx-vision' % UID))

    def test_names_do_not_leak(self):
        for name in ('', 'x' + UID, 'https://a', 'a\nb'):
            self.assertEqual(nodes.label(name, nodes.parse(REALITY)), 'VLESS · 443')

    def test_strange_input(self):
        """Nothing that a subscription contains may raise anything but Skip."""
        import random
        random.seed(1)
        seeds = [REALITY, 'ss://' + b64('aes-128-gcm:x@a.com:1'), 'vmess://' + b64('{"add":[],"port":{},"id":1}'), 'hy2://[::1]:x/?a=%zz', 'wireguard://a@b:1', 'socks://@:']
        for _ in range(4000):
            s = list(random.choice(seeds))
            for _ in range(random.randint(0, 6)):
                s[random.randrange(len(s))] = random.choice('@:/?#%[]&=-,\\"\x00é漢 0')
            try:
                nodes.parse_all(''.join(s))
            except Failure:
                pass


class Config(unittest.TestCase):
    def build(self, link=REALITY, **change):
        s = config.check({**config.DEFAULTS, **change})
        return s, config.build(nodes.parse(link), s, '192.168.1.5', '/run/x', ['a.example.com'], '192.168.1.1', change.get('six', 'proxy'))

    def test_check(self):
        for bad in ({'local': '::1'}, {'local': '127.0.0.1'}, {'remote': 'x'}, {'mode': 'x'}, {'hour': 24}, {'udp': 1}, {'direct': 'a b'}, {'direct': 'geoip:cn@x'},
                    {'proxy': 'geosite:'}, {'geoipURL': 'http://a.com/x'}, {'geositeURL': 'https://u@a.com/x'}, {'direct': ' '.join(['a.com'] * 513)}):
            with self.assertRaises(Failure, msg=str(bad)):
                config.check(bad)
        self.assertEqual(config.entries('Example.com 1.2.3.4/8 2001:db8::1 geosite:google@cn geoip:telegram'),
                         (['domain:example.com', 'geosite:google@cn'], ['1.0.0.0/8', '2001:db8::1/128', 'geoip:telegram']))

    def test_routes(self):
        s, c = self.build(proxy='a.com 9.9.9.0/24', direct='geosite:apple')
        rules = [(r.get('inboundTag') or r.get('domain') or r.get('ip') or 'rest', r.get('network', ''), r.get('balancerTag') or r['outboundTag']) for r in c['routing']['rules']]
        self.assertEqual(rules, [
            (['resolver', 'resolver6'], '', 'dns'), (['relay', 'check', 'check6', 'check6-1'], '', 'proxy'), (['check-dns', 'foreign-dns'], '', 'proxy-dns'),
            (['local-dns'], '', 'direct'), (['geoip:private'], '', 'direct'),
            (['everything', 'everything6'], 'udp', 'proxy-udp'), (['everything', 'everything6'], 'tcp,udp', 'proxy'),
            (['domain:a.com'], 'udp', 'proxy-udp'), (['domain:a.com'], 'tcp,udp', 'proxy'), (['9.9.9.0/24'], 'udp', 'proxy-udp'), (['9.9.9.0/24'], 'tcp,udp', 'proxy'),
            (['geosite:apple'], 'tcp,udp', 'direct'), (['geosite:cn'], 'tcp,udp', 'direct'), (['geoip:cn'], 'tcp,udp', 'direct'),
            ('rest', 'udp', 'proxy-udp'), ('rest', 'tcp,udp', 'proxy')])
        self.assertEqual(c['dns']['servers'][-1]['address'], 'tcp://1.1.1.1')
        # The server of the node is looked up before any rule that leads through the node.
        self.assertEqual([(d['address'], d['domains'][0]) for d in c['dns']['servers'][:3]],
                         [('192.168.1.1', 'domain:lan'), ('223.5.5.5', 'full:a.example.com'), ('1.1.1.1', 'domain:a.com')])
        self.assertEqual({o['tag'] for o in c['outbounds']}, {'proxy.1', 'proxy-udp.1', 'proxy-dns.1', 'direct', 'dns.1'})
        self.assertEqual([b['selector'] for b in c['routing']['balancers']], [['proxy.'], ['proxy-udp.'], ['proxy-dns.'], ['dns.']])

    def test_one_connection(self):
        """Nodes that share a connection have one outbound, and nothing refers to others."""
        _, c = self.build('hy2://x@example.com')
        tags = {o['tag'] for o in c['outbounds']}
        self.assertEqual(tags, {'proxy.1', 'direct', 'dns.1'})
        self.assertLessEqual({r.get('outboundTag') or r['balancerTag'] + '.1' for r in c['routing']['rules']}, tags)

    def test_quic_and_dns(self):
        s = config.DEFAULTS
        self.assertEqual([config.proxy_dns({**s, **c}) for c in ({}, {'udp': False}, {'dnsTCP': True}, {'mode': 'custom', 'fallback': 'direct'}, {'mode': 'custom', 'fallback': 'direct', 'proxy': 'a.com'})],
                         ['udp', 'tcp', 'tcp', 'off', 'udp'])
        self.assertEqual([config.allows_quic({**s, **c}) for c in ({}, {'quic': True}, {'quic': True, 'udp': False})], [False, True, False])


def rule_file(kind, items):
    """Write a rule file: {name: values}."""
    size = lambda n: bytes([n]) if n < 128 else bytes([n & 127 | 128, n >> 7])
    field = lambda n, data: bytes([n << 3 | 2]) + size(len(data)) + data
    out = b''
    for name, values in items.items():
        body = field(1, name.upper().encode() if name != 'lower' else name.encode())
        for v in values:
            if kind == 'ip':
                n = ipaddress.ip_network(v)
                body += field(2, field(1, n.network_address.packed) + bytes([2 << 3, n.prefixlen]))
            else:
                t, _, value = v.partition(':')
                body += field(2, (bytes([8, int(t)]) if int(t) else b'') + field(2, value.encode()))
        out += field(1, body)
    return out


class Geo(unittest.TestCase):
    ip = rule_file('ip', {'CN': ['1.0.1.0/24', '1.0.2.0/23', '1.0.8.0/21', '2400::/12'], 'private': ['10.0.0.0/8'], 'telegram': ['1.0.9.0/24']})

    def test_ranges(self):
        text = lambda pairs: [str(ipaddress.ip_address(a)) + '-' + str(ipaddress.ip_address(b)) for a, b in pairs]
        s = {**config.DEFAULTS}
        four, six = config.kernel_ranges(s, self.ip)
        self.assertEqual(text(four), ['1.0.1.0-1.0.3.255', '1.0.8.0-1.0.15.255'])
        self.assertEqual(text(six), ['2400::-240f:ffff:ffff:ffff:ffff:ffff:ffff:ffff'])
        four, six = config.kernel_ranges({**s, 'proxy': '1.0.2.5 geoip:telegram 2400:3200::/32'}, self.ip)
        self.assertEqual(text(four), ['1.0.1.0-1.0.2.4', '1.0.2.6-1.0.3.255', '1.0.8.0-1.0.8.255', '1.0.10.0-1.0.15.255'])
        self.assertEqual(len(six), 2)
        self.assertEqual(config.kernel_ranges({**s, 'proxy': 'a.com'}, self.ip), ([], []))
        with self.assertRaises(ValueError):
            geo.ranges(self.ip[:-3], 'nothing')

    def test_subtract(self):
        self.assertEqual(geo.subtract([(0, 9), (20, 29)], [(0, 0), (5, 21), (29, 40)]), [(1, 4), (22, 28)])
        self.assertEqual(geo.subtract([(0, 9), (20, 29)], [(3, 3)]), [(0, 2), (4, 9), (20, 29)])
        self.assertEqual(geo.subtract([(5, 9)], [(0, 20)]), [])

    def test_domains(self):
        data = rule_file('site', {'CN': ['2:qq.com'], 'gfw': ['2:google.com', '3:only.example.org', '0:word', '1:^x$'], 'lower': ['2:x.com']})
        self.assertEqual(geo.categories(data), {'cn', 'gfw'})
        self.assertEqual(geo.categories(data + b'junk'), set())
        names = ['www.google.com', 'google.com', 'notgoogle.com', 'only.example.org', 'a.only.example.org', 'www.qq.com']
        self.assertEqual(geo.listed(data, names, {'gfw'}), {'www.google.com', 'google.com', 'only.example.org'})


class Store(unittest.TestCase):
    def state(self):
        s = store.State()
        g = s.new_group('https://a.example.com/sub')
        s.store_group(g, '\n'.join([REALITY, REALITY.replace('sid=ab#', 'sid=cd#').replace('Tokyo', 'Osaka').replace('sid=ab', 'sid=cd')]))
        return s, g

    def test_groups(self):
        s, g = self.state()
        self.assertEqual((g['name'], len(g['nodes'])), ('a.example.com', 2))
        with self.assertRaises(Failure):
            s.new_group('https://a.example.com/sub')
        self.assertEqual(s.new_group('https://a.example.com/other')['name'], 'a.example.com (2)')
        for bad in ('手动', 'a.example.com', '', 'x' * 65):
            with self.assertRaises(Failure):
                s.check_name(bad)

    def test_follow(self):
        s, g = self.state()
        s.choose(g['nodes'][0])
        moved, _ = s.store_group(g, REALITY.replace(':443', ':8443'))
        self.assertTrue(moved)
        self.assertEqual((s.node['port'], s.settings['selected']), (8443, g['nodes'][0]['id']))
        moved, _ = s.store_group(g, REALITY.replace('Tokyo', 'Paris'))
        self.assertFalse(moved)
        self.assertEqual(s.node['name'], 'Tokyo')
        self.assertEqual(s.find(s.node['id'])[0], s.node)

    def test_in_use(self):
        s, g = self.state()
        s.choose(g['nodes'][0])
        s.enabled = True
        with self.assertRaises(Failure):
            s.delete_group(g['id'], '')
        s.enabled = False
        with self.assertRaises(Failure):
            s.delete_group(g['id'], g['nodes'][1]['id'])
        s.delete_group(g['id'], '')
        self.assertEqual((s.node, s.settings['selected'], s.groups), ({}, '', []))

    def test_edit(self):
        s, g = self.state()
        n = nodes.normalize({**g['nodes'][0], 'name': 'Mine', 'port': 1443})
        s.save_node(g['nodes'][0]['id'], n, '')
        self.assertEqual((len(g['nodes']), [m['name'] for m in s.manual]), (2, ['Mine']))
        again = nodes.normalize({**n, 'name': 'Renamed'})
        s.save_node(n['id'], again, '')
        self.assertEqual([m['name'] for m in s.manual], ['Renamed'])
        s.choose(again)
        s.save_node(again['id'], nodes.normalize({**again, 'port': 2443}), again['id'])
        self.assertEqual(len(s.manual), 2)

    def test_disk(self):
        a = store.Store()
        s = a.read()
        s.enabled = True
        a.save(s)
        self.assertTrue(store.Store().read().enabled)
        self.assertEqual(os.stat(a.path).st_mode & 0o777, 0o600)
        with open(a.path, 'w') as f:
            f.write('{broken')
        b = store.Store()
        self.assertTrue(b.broken)
        with self.assertRaises(Failure):
            b.save(b.read())
        os.unlink(a.path)


class Rest(unittest.TestCase):
    def test_due(self):
        at = lambda *t: time.mktime(t + (0, 0, 0, -1))
        now = at(2026, 5, 10, 12, 0)
        self.assertTrue(updates.due(at(2026, 5, 10, 3, 0), 1, 4, now))
        self.assertFalse(updates.due(at(2026, 5, 10, 5, 0), 1, 4, now))
        self.assertFalse(updates.due(at(2026, 5, 9, 5, 0), 3, 4, now))
        self.assertTrue(updates.due(at(2026, 5, 8, 3, 0), 3, 4, now))
        self.assertFalse(updates.due(0, 0, 4, now))
        early = at(2026, 5, 10, 2, 0)
        self.assertFalse(updates.due(at(2026, 5, 9, 5, 0), 1, 4, early))

    def test_automatic(self):
        """What is due is fetched once, and saved."""
        import types
        ask, updates.core.accepts = updates.core.accepts, lambda n: n['port'] != 9443
        self.addCleanup(setattr, updates.core, 'accepts', ask)
        updates.tried.clear()
        s = store.Store()
        state = s.read()
        g = state.new_group('https://a.example.com/sub')
        state.store_group(g, REALITY)
        state.choose(g['nodes'][0])
        g['updated'] = 1
        state.settings.update(nodesEvery=1, geoEvery=0)
        s.save(state)
        asked, told, events = [], [], []

        def get(url, limit):
            asked.append(url)
            return REALITY.replace(':443', ':8443').encode(), []
        svc = types.SimpleNamespace(store=s, status='off', route=lambda *_: types.SimpleNamespace(get=get),
                                    changed=lambda: told.append(1), record=lambda *a: events.append(a))
        updates.automatic(svc)
        self.assertEqual(asked, [])
        svc.status = 'running'
        updates.automatic(svc)
        updates.automatic(svc)
        self.assertEqual((asked, told, events), (['https://a.example.com/sub'], [1], [('autoNodes',)]))
        self.assertEqual(s.read().node['port'], 8443)
        # A node that Xray refuses does not replace one that works.
        state = s.read()
        moved, _ = state.store_group(state.groups[0], REALITY.replace(':443', ':9443'), updates.core.accepts)
        self.assertEqual((moved, state.node['port'], state.groups[0]['nodes'][0]['port']), (False, 8443, 9443))
        os.unlink(s.path)

    def test_rules_after_a_reinstall(self):
        state = types.SimpleNamespace(geo='a')
        self.assertEqual(service.rules_dir(state), folder)
        os.mkdir(folder + '/geo-a')
        open(folder + '/geo-a/geosite.dat', 'w').close()
        self.assertEqual(service.rules_dir(state), folder + '/geo-a')

    def test_versions(self):
        self.assertTrue(updates.newer('0.10.0', '0.9.9') and updates.newer('26.12.22', '26.11.9') and updates.newer('1.0.0', ''))
        self.assertFalse(updates.newer('0.1.0', '0.1.0') or updates.newer('nightly', '0.1.0') or updates.newer('0.1', '0.0.9'))

    def test_advertisement(self):
        frame = ra.packet('aa:bb:cc:dd:ee:01', '02:00:00:00:00:05', 'fe80::5', 900, '2001:db8::5')
        self.assertEqual((frame[:6].hex(), frame[12:14].hex(), frame[21], len(frame)), ('aabbccddee01', '86dd', 255, 14 + 40 + 16 + 8 + 24))
        body = frame[54:]
        self.assertEqual((body[0], body[5] & 0x18, int.from_bytes(body[6:8], 'big')), (134, 8, 900))
        pseudo = frame[22:54] + len(body).to_bytes(4, 'big') + bytes([0, 0, 0, 58])
        self.assertEqual(ra.checksum(pseudo + body), 0)
        # Taken back together with the resolver.
        body = ra.packet('aa:bb:cc:dd:ee:01', '02:00:00:00:00:05', 'fe80::5', 0, '2001:db8::5')[54:]
        self.assertEqual((body[6:8], body[24], body[28:32]), (b'\0\0', 25, b'\0\0\0\0'))

    def test_dns_replies(self):
        from qforpi import fetch
        head = b'\x51\x50\x81\x80\0\1\0\3\0\0\0\0' + fetch.QUERY[12:]
        record = lambda kind, data: b'\xc0\x0c' + bytes([0, kind, 0, 1, 0, 0, 0, 9]) + len(data).to_bytes(2, 'big') + data
        reply = head + record(5, b'\1x\xc0\x0c') + record(1, bytes([1, 2, 3, 4])) + record(28, bytes(15) + b'\1')
        self.assertEqual((fetch.addresses(reply), fetch.addresses(reply, 28)), (['1.2.3.4'], ['::1']))
        for i in range(len(reply)):
            fetch.addresses(reply[:i])

    def test_password(self):
        a = web.Auth()
        a.set('correct horse')
        a.verify('correct horse', '1')
        token = a.session()
        self.assertTrue(a.valid(token) and web.Auth().valid(token))
        self.assertFalse(a.valid('') or a.valid(token[:-1] + 'x') or a.valid('1.' + a.sign('1')) or a.valid('٣.x'))
        a.set('another one')
        self.assertFalse(a.valid(token))
        for want in ['wrongPassword'] * 5 + ['tooMany']:
            with self.assertRaises(Failure) as e:
                a.verify('x', '2')
            self.assertEqual(e.exception.key, want)

    def test_pages(self):
        pages = web.make_pages()
        self.assertEqual(set(pages), {'/', '/app.js', '/style.css', '/icon.svg'})
        self.assertNotIn(b'__LABELS__', pages['/app.js'][0])


NET = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', 'dc:a6:32:11:22:33', 'fe80::1', ['2001:db8:1:2::5'], True)
PHONE, TV, ROUTER = 'a4:83:e7:00:00:01', 'a4:83:e7:00:00:02', '00:11:22:33:44:55'


class Devices(unittest.TestCase):
    def test_settings(self):
        clean = devices.check({PHONE: {'name': '  My   phone ', 'mode': 'proxy', 'x': 1}, TV: {'name': '', 'mode': ''}})
        self.assertEqual(clean, {PHONE: {'name': 'My phone', 'mode': 'proxy'}})
        self.assertEqual((devices.chosen(clean, 'proxy'), devices.chosen(clean, 'direct')), ({PHONE}, frozenset()))
        for bad in ({'x': {}}, {PHONE.upper(): {}}, {PHONE: {'mode': 'x'}}, {PHONE: {'name': 3}}, {PHONE: 3}, [], {PHONE: {'name': 'a\u202eb'}}):
            with self.assertRaises(Failure):
                devices.check(bad)

    def test_rules(self):
        s = config.DEFAULTS
        plain, own = (rules.proxy(NET, s, ([(1 << 24, (1 << 24) + 255)], []), set(), 'proxy', False, a, n) for a, n in (((), ()), ({PHONE}, {TV})))
        self.assertNotIn('ether saddr', plain)
        self.assertEqual(own.count('ether saddr { %s } return' % TV), 3)
        self.assertEqual(own.count('ether saddr != { %s } ip daddr @cn4 return' % PHONE), 2)
        first = own.index('ether saddr { %s } meta nfproto ipv4 meta l4proto { tcp, udp } tproxy ip to 127.0.0.1:%d' % (PHONE, config.EVERYTHING))
        self.assertLess(first, own.index(' meta nfproto ipv4 meta l4proto { tcp, udp } tproxy ip to 127.0.0.1:%d' % config.TPROXY))

    def traffic(self):
        """A pretended kernel, and a function that looks at it."""
        counters, clock, kernel = {'up': {}, 'down4': {}, 'down6': {}}, [1000.0], types.SimpleNamespace(table=5)
        for target, name, new in ((system, 'learned', lambda name: dict(counters[name])), (system, 'neighbours', lambda net: {'2001:db8::9': TV}),
                                  (system, 'base_table', lambda: kernel.table), (devices.time, 'monotonic', lambda: clock[0])):
            self.addCleanup(setattr, target, name, getattr(target, name))
            setattr(target, name, new)
        for path in (folder + '/traffic.json', folder + '/quick/traffic.json'):
            if os.path.exists(path):
                os.unlink(path)
        os.makedirs(folder + '/quick', exist_ok=True)
        self.addCleanup(setattr, devices, 'RUN', devices.RUN)
        devices.RUN = folder + '/quick'

        def look(t, up, down4, down6=None, **more):
            counters.update(up=up, down4=down4, down6=down6 or {})
            clock[0] += 10
            t.sample(NET, [(PHONE, '192.168.1.20')], **more)
            return t.usage()
        return kernel, look

    def test_traffic(self):
        kernel, look = self.traffic()
        t = devices.Traffic()
        kernel.table = None
        look(t, {}, {})
        kernel.table = 5
        look(t, {PHONE: 1000, ROUTER: 9999}, {'192.168.1.20': 50000})
        u = look(t, {PHONE: 2000, ROUTER: 99999}, {'192.168.1.20': 150000}, {'2001:db8::9': 700})
        self.assertEqual(u, {PHONE: {'rate': [10000, 100], 'today': [150000, 2000], 'days': [150000, 2000]}})
        # Rules made anew count from zero, even if more has passed by the next look.
        kernel.table = 6
        self.assertEqual(look(t, {PHONE: 2500}, {})[PHONE], {'rate': [0, 250], 'today': [150000, 4500], 'days': [150000, 4500]})
        t.forget(PHONE)
        self.assertEqual(t.usage(), {})

    def test_traffic_is_counted_once(self):
        kernel, look = self.traffic()
        t = devices.Traffic()
        # The version before this one has left its counters, but not what it has read of them.
        self.assertEqual(look(t, {PHONE: 1000}, {}), {})
        self.assertEqual(look(t, {PHONE: 1500}, {})[PHONE]['days'], [0, 500])
        # A new start with the same rules, once in order and once after a crash
        t.save()
        self.assertEqual(look(devices.Traffic(), {PHONE: 1500}, {})[PHONE]['days'], [0, 500])
        t = devices.Traffic()
        self.assertEqual(look(t, {PHONE: 1800}, {})[PHONE]['days'], [0, 800])
        self.assertEqual(look(devices.Traffic(), {PHONE: 2000}, {})[PHONE]['days'], [0, 1000])
        # The rules are new as well, or the Pi has been started again
        kernel.table = 9
        self.assertEqual(look(devices.Traffic(), {PHONE: 5000}, {})[PHONE]['days'], [0, 6000])
        os.unlink(folder + '/quick/traffic.json')
        self.assertEqual(devices.Traffic().usage()[PHONE]['days'], [0, 500])
        # Another version has written the file in between.
        t = devices.Traffic()
        look(t, {PHONE: 5000}, {})
        look(t, {PHONE: 5100}, {})
        with open(folder + '/traffic.json', 'w') as f:
            json.dump({devices.day(): {PHONE: [0, 7000]}}, f)
        os.utime(folder + '/traffic.json', (1, 1))
        self.assertEqual(look(devices.Traffic(), {PHONE: 6000}, {})[PHONE]['days'], [0, 7000])

    def test_traffic_of_30_days(self):
        kernel, look = self.traffic()
        t = devices.Traffic()
        t.table = 5
        t.days = {devices.day(ago): {PHONE: [1, 1]} for ago in (400, 60, 30, 29, 1, 0, -300)}
        self.assertEqual(t.usage()[PHONE]['days'][0], 3)        # the last of them is in the future
        t.days[devices.day(-1)] = {PHONE: [500, 500]}           # and so is tomorrow
        self.assertEqual(t.usage()[PHONE]['days'], [3, 3])
        del t.days[devices.day(-1)]
        self.assertEqual(look(t, {PHONE: 100}, {})[PHONE]['days'], [3, 103])
        # What passes before the clock is right belongs to the day on which it is.
        self.assertEqual(look(t, {PHONE: 150}, {}, dated=False)[PHONE]['days'], [3, 103])
        self.assertEqual(look(devices.Traffic(), {PHONE: 170}, {}, dated=False)[PHONE]['days'], [3, 103])
        self.assertEqual(look(devices.Traffic(), {PHONE: 170}, {})[PHONE]['today'], [1, 171])

    def test_traffic_with_a_wrong_clock(self):
        kernel, look = self.traffic()
        t, real = devices.Traffic(), time.time()
        t.table = 5
        month = {devices.day(ago): {PHONE: [1, 1]} for ago in range(30)}
        t.days = dict(month)
        self.addCleanup(setattr, devices.time, 'localtime', time.localtime)
        localtime = time.localtime
        for shift in (-200, 400):
            devices.time.localtime = lambda sec=None, shift=shift: localtime(real + shift * 86400 if sec is None else sec)
            look(t, {PHONE: 1000 + shift}, {})
        devices.time.localtime = localtime
        # Nothing that was right is gone. In the end only the newest are kept.
        self.assertEqual({d: v for d, v in t.days.items() if d in month}, month)
        self.assertEqual(t.usage()[PHONE]['days'], [30, 30])
        t.days.update({'2019-%02d-%02d' % (m, d): {} for m in (1, 2) for d in range(1, 29)})
        look(t, {PHONE: 5000}, {})
        self.assertEqual((len(t.days), set(month) <= set(t.days)), (devices.KEEP, True))

    def test_days_around_a_change_of_the_clock(self):
        old = os.environ.get('TZ')
        self.addCleanup(lambda: (os.environ.pop('TZ') if old is None else os.environ.update(TZ=old), time.tzset()))
        os.environ['TZ'] = 'Europe/Berlin'
        time.tzset()
        found = [devices.day(ago) for ago in range(400)]
        self.assertEqual(len(set(found)), 400)
        self.assertEqual(found, sorted(found, reverse=True))


class DHCP(unittest.TestCase):
    def setUp(self):
        self.taken, self.old = {}, (dhcp.holders, system.neighbours)
        dhcp.holders = lambda net, ips, wait=0: {ip: self.taken[ip] for ip in ips if ip in self.taken}
        system.neighbours = lambda net: self.met
        self.met = {}
        self.s = dhcp.Server()
        self.s.net, self.s.range, self.s.leases, self.s.until = NET, dhcp.pool(NET), {}, {}

    def tearDown(self):
        dhcp.holders, system.neighbours = self.old

    def ask(self, kind, mac, wanted='', client='', server='', host=''):
        opts = [(53, bytes([kind]))] + [(k, ipaddress.IPv4Address(v).packed) for k, v in ((50, wanted), (54, server)) if v] + ([(12, host.encode())] if host else [])
        m = dhcp.parse(dhcp.message(1, b'abcd', b'\0\0', mac, opts, client))
        self.assertEqual((m['mac'], m['kind'], m['wanted'], m['client']), (mac, kind, wanted, client))
        reply = self.s.answer(m)
        return dhcp.parse(reply) if reply else None

    def get(self, mac, wanted='', host=''):
        offer = self.ask(dhcp.DISCOVER, mac, wanted)
        ack = self.ask(dhcp.REQUEST, mac, offer['yours'], server=self.s.net.addr, host=host)
        self.assertEqual((offer['kind'], ack['kind'], ack['yours']), (dhcp.OFFER, dhcp.ACK, offer['yours']))
        return ack['yours']

    def test_lease(self):
        self.assertEqual([str(ip) for ip in self.s.range], ['192.168.1.100', '192.168.1.199'])
        self.assertEqual(self.get(PHONE, host='iPhone'), '192.168.1.100')
        self.assertEqual(self.get(TV), '192.168.1.101')
        self.assertEqual(self.get(PHONE), '192.168.1.100')
        self.assertEqual(dhcp.Server().leases[PHONE], {'ip': '192.168.1.100', 'host': 'iPhone'})
        raw = self.s.answer(dhcp.parse(dhcp.message(1, b'abcd', b'\0\0', PHONE, [(53, b'\1')])))
        o = dhcp.options(raw[240:])
        self.assertEqual((o[1], o[3], o[6], o[54]), (b'\xff\xff\xff\0', bytes([192, 168, 1, 5]), bytes([192, 168, 1, 5]), bytes([192, 168, 1, 5])))
        self.assertGreaterEqual(len(raw), 300)

    def test_address_from_the_router_is_kept(self):
        self.assertEqual(self.get(PHONE, '192.168.1.37'), '192.168.1.37')
        self.assertEqual(self.ask(dhcp.REQUEST, TV, '192.168.1.38')['kind'], dhcp.ACK)
        self.assertEqual(self.ask(dhcp.REQUEST, TV, client='192.168.1.38')['kind'], dhcp.ACK)
        self.assertEqual(self.ask(dhcp.REQUEST, '02:00:00:00:00:03', '192.168.1.38')['kind'], dhcp.NAK)

    def test_never_twice(self):
        for ip in (NET.addr, NET.router, '192.168.1.255', '10.0.0.3'):
            self.assertEqual(self.ask(dhcp.REQUEST, TV, ip)['kind'], dhcp.NAK)
        self.taken = {'192.168.1.100': ROUTER, '192.168.1.44': ROUTER}
        self.assertEqual(self.get(PHONE, '192.168.1.44'), '192.168.1.101')
        # An offer that waits for its answer is not made to somebody else.
        one, two = (self.ask(dhcp.DISCOVER, mac)['yours'] for mac in (TV, '02:00:00:00:00:03'))
        self.assertEqual((one, two), ('192.168.1.102', '192.168.1.103'))
        self.assertIsNone(self.ask(dhcp.REQUEST, TV, one, server='192.168.1.1'))
        self.get(TV)
        self.assertIsNone(self.ask(dhcp.DECLINE, TV, one))
        self.assertNotEqual(self.get(TV), one)

    def test_others_come_first(self):
        """Devices that have an address from the router keep it, awake or not."""
        self.taken = {'192.168.1.%d' % i: '02:00:00:00:01:%02x' % i for i in range(100, 130)}
        self.met = {'192.168.1.130': TV, '192.168.1.131': PHONE}
        self.assertEqual(self.get('02:00:00:00:00:04'), '192.168.1.132')
        self.assertEqual(self.get('02:00:00:00:01:64'), '192.168.1.100')
        self.assertEqual(self.get(TV, '192.168.1.130'), '192.168.1.130')
        self.taken['192.168.1.44'] = ROUTER
        self.assertEqual(self.get('02:00:00:00:00:05', '192.168.1.44'), '192.168.1.133')

    def test_behind_a_repeater(self):
        """It answers for the devices behind it, which must not lose their addresses."""
        one, two = self.get(PHONE), self.get(TV)
        self.taken = {one: ROUTER, two: ROUTER, '192.168.1.110': ROUTER}
        class Closed:
            def recv(self, size):
                raise OSError
        self.s.serve(Closed())
        self.assertEqual(set(self.s.busy), {'192.168.1.110'})
        self.assertEqual((self.get(PHONE), self.get(TV)), (one, two))
        self.s.busy[one] = ROUTER, dhcp.time.monotonic() + 99
        self.assertEqual(self.ask(dhcp.REQUEST, PHONE, client=one)['kind'], dhcp.ACK)

    def test_small_and_full(self):
        self.s.net = system.Net('eth0', '10.0.0.2', 29, '10.0.0.1', NET.mac, '', [], False)
        self.s.range = dhcp.pool(self.s.net)
        macs = ['02:00:00:00:00:%02x' % i for i in range(6)]
        self.assertEqual({self.get(m) for m in macs[:4]}, {'10.0.0.%d' % i for i in range(3, 7)})
        self.assertIsNone(self.ask(dhcp.DISCOVER, macs[4]))
        self.ask(dhcp.RELEASE, macs[1])
        self.assertEqual(self.get(macs[5]), '10.0.0.4')

    def test_settings(self):
        self.assertEqual(dhcp.check({'on': True, 'from': '192.168.1.50 ', 'to': '192.168.1.60'}, NET), {'on': True, 'from': '192.168.1.50', 'to': '192.168.1.60'})
        for a, b in (('192.168.1.60', '192.168.1.50'), ('192.168.2.1', '192.168.2.9'), ('x', ''), ('192.168.1.0', '192.168.1.9')):
            with self.assertRaises(Failure):
                dhcp.check({'on': True, 'from': a, 'to': b}, NET)
        self.assertEqual(dhcp.check({'on': False, 'from': '192.168.2.1', 'to': 'x'}, NET), {'on': False, 'from': '', 'to': ''})
        for junk in (b'', b'\1\1\6', bytes(300), dhcp.message(1, b'abcd', b'\0\0', PHONE, [])):
            self.assertIsNone(dhcp.parse(junk))


class Backup(unittest.TestCase):
    def test_round_trip(self):
        s = store.State()
        s.add_manual([nodes.parse(link) for link in (REALITY, 'hy2://x@a.com?insecure=1&obfs=salamander&obfs-password=y', 'ss://' + b64('aes-256-gcm:pw') + '@1.2.3.4:8388#SS',
                                                     'vmess://' + b64(json.dumps({'add': 'a.com', 'port': 443, 'id': UID, 'net': 'ws', 'path': '/x', 'tls': 'tls'})))])
        s.manual.append(nodes.normalize({'type': 'json', 'json': json.dumps({'protocol': 'vless', 'settings': {'address': 'a.com', 'port': 1}})}))
        g = s.new_group('https://a.com/sub')
        s.store_group(g, REALITY.encode())
        s.choose(g['nodes'][0])
        s.settings.update(mode='global', failover=True)
        s.enabled, s.devices, s.dhcp['from'], s.geo = True, {PHONE: {'name': 'A', 'mode': 'direct'}}, '192.168.1.50', 'b'
        s.pins['a.com:443'] = 'ab' * 32
        data = json.loads(json.dumps({'qforpi': '9', **store.backup(s)}))
        new = store.from_backup(data)
        s.geo = ''
        self.assertEqual(vars(new), vars(s))
        for change in ({'groups': [{}]}, {'manual': [{'type': 'vless'}]}, {'manual': 3}, {'settings': {'mode': 'x'}}, {'devices': {'x': {}}}, {'pins': {'a': 'b'}},
                       {'node': {**s.node, 'id': '"><script>'}}, {'groups': [{**g, 'url': 'file:///etc/passwd'}]}, {'groups': [{**g, 'id': '../x'}]}, {'manual': s.manual + s.manual[:1]}):
            with self.assertRaises(Failure, msg=str(change)[:80]) as e:
                store.from_backup({**data, **change})
            self.assertEqual(e.exception.key, 'badBackup')
        for junk in (None, [], 'x', 3):
            with self.assertRaises(Failure):
                store.from_backup(junk)


class Lookups(unittest.TestCase):
    def server(self, answer):
        """A DNS server on this machine. answer gets the name and the type, and returns
        addresses, or nothing to stay silent."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(('127.0.0.1', 0))
        self.addCleanup(s.close)
        box = types.SimpleNamespace(port=s.getsockname()[1], asked=[], open=0, most=0)
        lock = threading.Lock()

        def reply(data, peer):
            at, parts = 12, []
            while data[at]:
                parts.append(data[at + 1:at + 1 + data[at]].decode())
                at += data[at] + 1
            name, kind = '.'.join(parts), data[at + 2]
            with lock:
                box.asked.append((name, kind))
                box.open += 1
                box.most = max(box.most, box.open)
            found = answer(name, kind)
            with lock:
                box.open -= 1
            if found is None:
                return
            out = b''.join(b'\xc0\x0c' + struct.pack('!HHIH', kind, 1, 777, len(a)) + a for a in (ipaddress.ip_address(x).packed for x in found))
            s.sendto(data[:2] + b'\x81\x80\0\1' + struct.pack('!H', len(found)) + bytes(4) + data[12:at + 5] + out, peer)

        def run():
            with contextlib.suppress(OSError):
                while True:
                    threading.Thread(target=reply, args=s.recvfrom(2048), daemon=True).start()
        threading.Thread(target=run, daemon=True).start()
        return box

    def test_few_at_a_time(self):
        def slow(name, kind):
            time.sleep(0.01)
            return ['45.0.0.%d' % int(name[1:].split('.')[0])] if kind == 1 else []
        box, before = self.server(slow), threading.active_count()
        got = {n: (a, s) for n, a, s in fetch.lookups(['n%d.example.net' % i for i in range(200)], '127.0.0.1', port=box.port)}
        self.assertEqual(len(got), 200)
        self.assertEqual(got['n7.example.net'], (['45.0.0.7'], 777))
        self.assertLessEqual(box.most, 32)
        self.assertLessEqual(threading.active_count(), before + 33)

    def test_answers_get_lost(self):
        first = set()

        def lossy(name, kind):
            if name == 'gone.example.net' or (name, kind) not in first and not first.add((name, kind)) and name[1] in '13579':
                return None
            return ['45.0.0.1'] if kind == 1 else ['2001:db8::1']
        box = self.server(lossy)
        got = {n: a for n, a, _ in fetch.lookups(['n1.x', 'n2.x', 'n3.x', 'gone.example.net'], '127.0.0.1', wait=1.0, port=box.port)}
        self.assertEqual(got, {'n1.x': ['45.0.0.1', '2001:db8::1'], 'n2.x': ['45.0.0.1', '2001:db8::1'], 'n3.x': ['45.0.0.1', '2001:db8::1'], 'gone.example.net': None})

    def test_silent_server(self):
        box, start = self.server(lambda name, kind: None), time.monotonic()
        got = list(fetch.lookups(['n%d.x' % i for i in range(500)], '127.0.0.1', wait=0.2, port=box.port))
        # Only those that had their turn
        self.assertLessEqual(len(got), 40)
        self.assertEqual({a for _, a, _ in got}, {None})
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertLessEqual(len(box.asked), 80)

    def names(self, answers):
        """A Names whose server gives these answers, and the names that it was asked for."""
        asked, news, clock = [], [], [1000.0]

        def lookups(wanted, server):
            asked.append(list(wanted))
            for n in wanted:
                yield (n, *answers.get(n, (None, 0)))
        for target, name, new in ((names.fetch, 'lookups', lookups), (names.fetch, 'udp_dns', lambda address: bool(answers)), (names.time, 'monotonic', lambda: clock[0])):
            self.addCleanup(setattr, target, name, getattr(target, name))
            setattr(target, name, new)
        return names.Names(lambda: news.append(1), news.append), asked, news, clock

    def test_names(self):
        answers = {'a.net': (['45.0.0.1'], 60), 'b.net': (['45.0.0.2'], 9999), 'c.net': ([], 0)}
        n, asked, news, clock = self.names(answers)
        n.want(['a.net', 'b.net', 'c.net', 'd.net'], '223.5.5.5', 'b.net')
        n.refresh(list(n.due))
        self.assertEqual({k: v - 1000 for k, v in n.due.items()}, {'a.net': 300, 'b.net': 1800, 'c.net': 600, 'd.net': 120})
        self.assertEqual((n.version, news), (2, [1]))
        n.wait('d.net', 0)
        # The address changes. The old one stays for an hour.
        answers['a.net'] = ['45.0.0.9'], 60
        clock[0] += 300
        n.refresh(['a.net'])
        self.assertEqual(list(n.known['a.net']), ['45.0.0.9', '45.0.0.1'])
        clock[0] += names.KEEP - 100
        n.refresh(['a.net'])
        n.expire()
        self.assertEqual(list(n.known['a.net']), ['45.0.0.9'])
        # No answer takes nothing away. The next try takes longer each time.
        del answers['a.net']
        for seconds in (120, 240, 480, 960, 1800, 1800):
            n.refresh(['a.net'])
            self.assertEqual((list(n.known['a.net']), n.due['a.net'] - clock[0]), (['45.0.0.9'], seconds))
        # Names that nobody needs are forgotten.
        n.want(['c.net'], '223.5.5.5')
        self.assertEqual((n.known, list(n.due)), ({}, ['c.net']))

    def test_dead_names_do_not_hide_others(self):
        """With a server that answers, but not for the names that come first"""
        box = self.server(lambda name, kind: None if name[0] == 'a' else ['45.0.0.1'])
        lookups, dns = fetch.lookups, fetch.udp_dns
        self.addCleanup(setattr, fetch, 'lookups', lookups)
        self.addCleanup(setattr, fetch, 'udp_dns', dns)
        fetch.lookups = lambda names, server: lookups(names, server, wait=1.0, port=box.port)
        fetch.udp_dns = lambda address: b'x'
        n, closing = names.Names(), threading.Event()
        n.want(['a%d.x' % i for i in range(20)] + ['b%d.x' % i for i in range(40)], '127.0.0.1')
        threading.Thread(target=n.watch, args=(closing,), daemon=True).start()
        end = time.monotonic() + 40
        while len(n.known) < 40 and time.monotonic() < end:
            time.sleep(0.05)
        closing.set()
        n.wake.set()
        self.assertEqual(len(n.known), 40)

    def test_names_after_a_change(self):
        n, asked, news, clock = self.names({})
        n.want(['a.net', 'b.net'], '1.0.0.1', 'b.net')
        # The server is changed while the old one is being waited for.
        names.fetch.udp_dns = lambda address: n.want(['a.net', 'b.net'], '1.0.0.2', 'b.net')
        n.refresh(['b.net', 'a.net'])
        self.assertEqual((n.due, news), ({'b.net': 0, 'a.net': 0}, []))
        # The node that is about to be used does not wait for its turn.
        n.due.update({'a.net': 9999, 'b.net': 9999})
        n.asked.add('b.net')
        n.want(['a.net', 'b.net'], '1.0.0.2', 'b.net')
        self.assertEqual((n.due, n.asked), ({'b.net': 0, 'a.net': 9999}, set()))

    def test_a_mistake_does_not_end_the_lookups(self):
        n, asked, news, clock = self.names({'a.net': (['45.0.0.1'], 60)})
        turns = []

        def lookups(wanted, server):
            turns.append(wanted)
            if len(turns) == 1:
                raise ValueError('x')
            return iter([('a.net', ['45.0.0.1'], 60)])
        names.fetch.lookups = lookups
        closing = threading.Event()
        n.want(['a.net'], '1.0.0.1', 'a.net')
        threading.Thread(target=n.watch, args=(closing,), daemon=True).start()
        end = time.time() + 5
        while not news and time.time() < end:
            time.sleep(0.01)
        n.wake.set()
        while not n.known and time.time() < end:
            time.sleep(0.01)
        closing.set()
        n.wake.set()
        self.assertEqual((type(news[0]), list(n.known)), (ValueError, ['a.net']))

    def test_addresses_end_without_an_answer(self):
        """The name may be gone for good, or the server silent. Neither keeps an address."""
        for last in (([], 0), (None, 0)):
            answers = {'a.net': (['45.0.0.1'], 60), 'b.net': (['45.0.0.2'], 60)}
            n, asked, news, clock = self.names(answers)
            n.want(['a.net', 'b.net'], '223.5.5.5')
            n.refresh(['a.net', 'b.net'])
            answers['a.net'] = last
            state = store.State()
            state.manual = [nodes.parse('trojan://x@a.net:443'), nodes.parse('trojan://x@b.net:443')]
            seen = {}
            for minute in range(1, 26 * 60):
                clock[0] += 60
                n.expire()
                n.refresh([name for name, when in n.due.items() if when <= clock[0]])
                seen[minute] = {ip for ip, _ in n.servers(state, {}, ['a.net', 'b.net'])}
            self.assertEqual((seen[50], seen[70], seen[26 * 60 - 1]), ({'45.0.0.1', '45.0.0.2'}, {'45.0.0.2'}, {'45.0.0.2'}), last)

    def test_the_thread_ends_them(self):
        n, asked, news, clock = self.names({'a.net': (['45.0.0.1'], 60)})
        n.want(['a.net'], '223.5.5.5')
        n.refresh(['a.net'])
        names.fetch.lookups = lambda wanted, server: iter([])
        n.due['a.net'], closing = 1e9, threading.Event()
        clock[0] += names.KEEP
        n.wake.clear()
        threading.Thread(target=n.watch, args=(closing,), daemon=True).start()
        end = time.time() + 5
        while n.known and time.time() < end:
            time.sleep(0.01)
        closing.set()
        n.wake.set()
        self.assertEqual((n.known, news), ({}, [1, 1]))

    def test_names_without_a_server(self):
        n, asked, news, clock = self.names({})
        n.want(['n%d.net' % i for i in range(300)], '223.5.5.5')
        n.refresh(list(n.due)[:names.BATCH])
        self.assertEqual(news[0].key, 'noAnswer')
        self.assertEqual(set(n.due.values()), {1000 + names.SILENT})

    def test_servers(self):
        n = self.names({})[0]
        state = store.State()
        state.manual = [nodes.parse('trojan://x@%s:%d' % pair) for pair in (('45.0.0.5', 443), ('a.net', 8443), ('8.8.8.8', 443), ('b.net', 1))]
        n.known = {'a.net': {'45.0.0.1': 0, '2606:4700::9': 0, '10.0.0.1': 0}, 'b.net': {'45.0.0.2': 0}}
        want = {('45.0.0.5', 443), ('45.0.0.1', 8443), ('2606:4700::9', 8443)}
        self.assertEqual(n.servers(state, {}, ['a.net']), want)
        self.assertIs(n.servers(state, {}, ['a.net']), n.servers(state, {}, ['a.net']))
        text = rules.new_nodes(want)
        self.assertIn('flush set inet qforpi nodes4\nadd element inet qforpi nodes4 { 45.0.0.1 . 8443, 45.0.0.5 . 443 }\n', text)
        self.assertIn('nodes6 { 2606:4700::9 . 8443 }', text)


class Page(unittest.TestCase):
    """What the page is told."""

    def setUp(self):
        st = store.Store()
        state = st.read()
        state.manual = [nodes.parse(REALITY.replace('example.com', 'secret-host.net').replace('Tokyo', 'secret-name'))]
        state.choose(state.manual[0])
        state.devices = {PHONE: {'name': 'secret-phone', 'mode': ''}}
        st.save(state)
        self.svc = service.Service(st, 8866)
        self.svc.net, self.svc.six = system.Net('enxb827eb123456', '192.168.1.5', 24, '192.168.1.1', 'b8:27:eb:12:34:56', 'fe80::1', ['2001:db8:1:2::5'], True), 'proxy'
        self.svc.clients = [(PHONE, '192.168.1.20'), (TV, '192.168.1.21'), (ROUTER, '192.168.1.22')]
        self.svc.advertiser.told = {PHONE: (0, 1), TV: (0, 1), ROUTER: (0, 1)}
        self.api = api.Api(self.svc)

    def replace(self, target, name, new):
        self.addCleanup(setattr, target, name, getattr(target, name))
        setattr(target, name, new)

    def test_report_keeps_secrets(self):
        self.replace(system, 'tables', lambda: (_ for _ in ()).throw(OSError(105, 'secret')))
        self.replace(system, 'learned', lambda name: {})
        with contextlib.redirect_stderr(io.StringIO()):
            self.svc.journal.error('update', Failure('fetch', 'https://secret/'))
        text = self.api.call({'action': 'report'})['report']
        for secret in ('secret', '192.168.', '2001:db8', 'b8:27', 'b827eb', UID, KEY, PHONE):
            self.assertNotIn(secret, text)
        for part in ('network=enx*', 'tables=ENOBUFS', 'update: fetch x1', 'protocol=none'):
            self.assertIn(part, text)

    def test_ipv6_check(self):
        self.svc.status = 'running'
        self.replace(ra, 'check', lambda net, macs: {PHONE: False, TV: False, ROUTER: None})
        self.replace(system, 'learned', lambda name: {TV: 0})
        self.replace(system, 'eager_router', lambda net: True)
        self.assertEqual(self.api.call({'action': 'ipv6Check'}), {'devices': {PHONE: 'around', TV: 'around', ROUTER: 'unknown'}, 'rival': True})
        rows = {d['mac']: d['ipv6'] for d in self.api.call({'action': 'state'})['devices']}
        self.assertEqual(rows, {PHONE: 'told', TV: 'taken', ROUTER: 'told'})
        self.svc.six = ''
        with self.assertRaises(Failure):
            self.api.call({'action': 'ipv6Check'})

    def test_errors_can_be_cleared(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.svc.journal.error('update', Failure('fetch'))
        self.assertEqual([e['what'] for e in self.api.call({'action': 'health'})['errors']], ['fetch'])
        self.assertEqual(self.api.call({'action': 'clearErrors'})['errors'], [])

    def test_blocked(self):
        self.assertFalse(self.svc.blocked)
        self.svc.failed = True
        self.assertFalse(self.svc.blocked)
        self.svc.shut = True
        self.assertTrue(self.svc.blocked)


class Restarts(unittest.TestCase):
    """What cuts connections, and what does not"""

    def test_reasons(self):
        svc = service.Service(store.Store(), 8866)
        state = store.State()
        state.node = nodes.parse(REALITY)
        net = lambda **k: system.Net(**{**dict(dev='eth0', addr='192.168.1.5', prefix=24, router='192.168.1.1', mac='x', link6='fe80::1', global6=['2001:db8::5'], routed6=True), **k})
        want = lambda n, s=state: svc.fingerprint(s, s.node, n)
        svc.have = want(net())
        same = lambda **k: want(net(**k)) == svc.have
        self.assertEqual((same(), same(prefix=25), same(dev='wlan0'), same(global6=['2001:db8::6'])), (True,) * 4)
        # IPv6 that comes later needs a start, but not if it goes away for a while.
        self.assertFalse(same(routed6=False))
        svc.core, svc.mode6 = True, 'proxy'
        self.assertEqual((same(routed6=False), same(global6=[])), (True, True))
        self.assertEqual(svc.reason(want(net(addr='192.168.1.6'))), 'network:addr')
        state.settings['ipv6'] = 'direct'
        self.assertEqual(svc.reason(want(net())), 'settings+ipv6')
        svc.have = want(net())
        self.assertEqual((same(routed6=False), same(global6=[])), (True, True))
        state.settings['strict'], state.settings['failover'] = 'always', True
        self.assertTrue(same())


class Failures(unittest.TestCase):
    """The three choices for a proxy that cannot run"""

    def test_settings_of_older_versions(self):
        self.assertEqual([config.check({'strict': v})['strict'] for v in (False, True, '', 'block', 'always')], ['', 'block', '', 'block', 'always'])
        with self.assertRaises(Failure):
            config.check({'strict': 'x'})
        old = store.State({'settings': {'strict': True}})
        self.assertEqual(old.settings['strict'], 'block')
        data = {**store.backup(store.State()), 'settings': {**config.DEFAULTS, 'strict': True}}
        self.assertEqual(store.from_backup(data).settings['strict'], 'block')
        self.assertEqual(store.State({'settings': {'strict': False}}).settings['strict'], '')
        self.assertEqual(store.State().settings['strict'], '')

    def test_what_is_left_for_a_crash(self):
        svc, state = service.Service(store.Store(), 8866), store.State()
        state.node, state.enabled = nodes.parse(REALITY), True
        found = []
        for choice in ('', 'block', 'always', 'block', ''):
            state.settings['strict'] = choice
            svc.strict_file(NET, state)
            text = system.read(system.STRICT)
            found.append(('drop' in text, 'timeout 300s' in text))
        self.assertEqual(found, [(False, False), (True, True), (True, False), (True, True), (False, False)])

    def test_ipv6_of_the_devices(self):
        """What the loop has the devices told, while all is well and when IPv6 goes away"""
        gone = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', 'dc:a6:32:11:22:33', 'fe80::1', [], True)
        for choice, lifetime, stops in (('', 900, 1), ('block', 900, 0), ('always', 9000, 0)):
            svc, state, told = service.Service(store.Store(), 8866), store.State(), []
            state.enabled, state.node, state.devices = True, nodes.parse(REALITY), {TV: {'name': '', 'mode': 'direct'}}
            state.settings['strict'] = choice
            svc.clients, svc.six, svc.hosts = [(PHONE, '192.168.1.20'), (TV, '192.168.1.21')], 'proxy', []
            svc.seen_state, svc.live = state, state.node
            svc.seen_live = svc.live
            svc.write_rules = lambda *a: None
            svc.advertiser = types.SimpleNamespace(net=1, update=lambda net, macs, now, lifetime: told.append((macs, lifetime)), stop=lambda: told.append('stop'))
            svc.maintain(state, NET, 1000, False)
            svc.maintain(state, gone, 1005, False)      # a new prefix takes a moment
            self.assertEqual(told, [({PHONE}, lifetime)])
            svc.maintain(state, gone, 1020, False)
            self.assertEqual(told[1:], ['stop'] * stops)

    def test_the_end_of_a_block_does_not_move(self):
        """However often the service crashes, the time counts from the first one."""
        done, ran = [], [False]
        for name, new in {'read': lambda path: 'table', 'planned': lambda: 'start', 'shutting_down': lambda: False, 'restarting': lambda: False,
                          'nft': lambda text: done.append('hold') or '', 'run': lambda *a, **k: (ran[0], ''), 'clean_up': lambda keep=False: done.append(keep)}.items():
            self.addCleanup(setattr, system, name, getattr(system, name))
            setattr(system, name, new)
        system.after_service('exit-code')
        ran[0] = True       # the set is there now
        system.after_service('exit-code')
        system.after_service('exit-code')
        self.assertEqual(done, ['hold', True, True, True])

    def test_the_way_out_does_not_ask_xray(self):
        st = store.Store()
        state = st.read()
        state.manual, state.enabled = [nodes.parse(REALITY)], True
        state.choose(state.manual[0])
        state.settings['strict'] = 'always'
        st.save(state)
        svc, asked = service.Service(st, 8866), []
        svc.changed = lambda **k: None
        self.addCleanup(setattr, core, 'refuses', core.refuses)
        core.refuses = lambda n: asked.append(n) or 'broken'
        a = api.Api(svc)
        a.call({'action': 'apply', 'options': {**state.settings, 'strict': ''}})
        self.assertEqual((st.look().settings['strict'], asked), ('', []))
        with self.assertRaises(Failure):        # but another node has to work
            other = nodes.parse('trojan://x@example.org:443')
            state = st.read()
            state.manual.append(other)
            st.save(state)
            a.call({'action': 'apply', 'options': {**state.settings, 'selected': other['id']}})
        self.assertEqual(len(asked), 1)


class Direct(unittest.TestCase):
    """The command that lifts a block"""

    def lift(self, starts=True, saves=True, net=NET, enabled=True, answers='off', writes=True, forward='1', reads=True, stays=False,
             damage=None, old=False, why='noRoute'):
        st = store.Store()
        state = st.read()
        state.node, state.enabled, state.settings['strict'], state.dhcp['on'] = nodes.parse(REALITY), enabled, 'always', True
        st.save(state)
        with open(system.STRICT, 'w') as f:
            f.write('table')
        if damage in ('cut', 'letters'):
            self.addCleanup(lambda: os.path.exists(st.path) and os.unlink(st.path))
            with open(st.path, 'r+b') as f:
                f.seek(-9, 2)
                f.write(b'\xff') if damage == 'letters' else f.truncate()
        done, kernel = [], types.SimpleNamespace(tables={'qforpi': 1, **({'qforpi_base': 1} if old else {})}, forward='0')

        def run(*a, **k):
            if a[:2] == ('systemctl', 'start'):
                done.append('start')
                with open(folder + '/status', 'w') as f:
                    f.write(answers)
                kernel.forward = '1'
                if starts and answers == 'off' and writes:
                    kernel.tables['qforpi_base'] = 2
            return (starts if a[1:2] == ('start',) else True), ''

        def tables():
            if not reads:
                raise OSError(105, 'full')
            return kernel.tables

        def renew(body):
            done.append('qforpi_base')
            if not writes:
                return 'Error: Could not process rule'
            kernel.tables['qforpi_base'] = 3
            return ''

        def broken():
            raise NameError('damaged')

        def fails(state):
            raise Failure('disk')
        read = system.read
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for target, name, new in ((system, 'run', run), (system, 'tables', tables), (system, 'find_net', lambda dev: (net, '' if net else why)),
                                      (system, 'clean_up', lambda *a, **k: stays or kernel.tables.pop('qforpi', None)), (system, 'answers_dns', lambda addr: False),
                                      (system, 'renew', renew),
                                      (system, 'be_router', lambda net: setattr(kernel, 'forward', forward)), (system, 'make_way', lambda *a: None),
                                      (system, 'read', lambda path: kernel.forward if path.endswith('ip_forward') else read(path)),
                                      (direct, 'time', types.SimpleNamespace(sleep=lambda s: None))) + (() if saves else ((store.Store, 'put', lambda self, s: fails(s)),)) + (
                                          ((store, 'Store', broken),) if damage == 'program' else ()):
                stack.callback(setattr, target, name, getattr(target, name))
                setattr(target, name, new)
            with contextlib.redirect_stdout(out):
                code = direct.lift(8866, '')
        return code, done, out.getvalue(), store.Store().read().enabled, os.path.exists(system.STRICT)

    def test_like_the_page(self):
        code, done, out, enabled, held = self.lift()
        self.assertEqual((code, done, enabled, held), (direct.WORKED, ['start'], False, False))
        self.assertIn('要重新打开，到管理页启用', out)
        self.assertNotIn('DHCP', out)       # which goes on

    def test_service_that_does_not_come_back(self):
        for how in ({'starts': False}, {'answers': 'starting'}):
            code, done, out, enabled, held = self.lift(**how)
            self.assertEqual((code, done, enabled, held), (direct.WORKED, ['start', 'qforpi_base'], False, False))
            self.assertIn('重新运行一遍安装命令', out)
            self.assertIn('重新打开 DHCP', out)

    def test_settings_that_cannot_be_saved(self):
        """The service would read that the proxy is on, and block again."""
        code, done, out, enabled, held = self.lift(saves=False)
        self.assertEqual((code, done, enabled, held), (direct.WORKED, ['qforpi_base'], True, False))
        self.assertIn('还会按原来的设置运行', out)

    def test_no_network(self):
        """The service comes back all the same, but nobody gets anywhere through this Pi."""
        for starts in (True, False):
            code, done, out, enabled, held = self.lift(starts=starts, net=None)
            self.assertEqual((code, enabled, held), (direct.GONE_WRONG, False, False))
            self.assertIn('树莓派自己没有连上网络', out)
            self.assertNotIn('现在直连', out)
            self.assertEqual('重新打开 DHCP' in out, not starts)
        # The table from before stays as it is then.
        self.assertEqual(self.lift(net=None, writes=False, old=True)[1], ['start'])
        self.assertIn('网关改成主路由的 IP', self.lift(net=None, why='ownGateway')[2])

    def test_damage(self):
        code, done, out, enabled, held = self.lift(damage='program')
        self.assertEqual((code, done), (direct.WORKED, ['qforpi_base']))
        self.assertIn('程序坏了', out)
        self.assertIn('重新打开 DHCP', out)
        # The service starts, with settings that do not hand out addresses.
        for damage in ('cut', 'letters'):
            code, done, out, enabled, held = self.lift(damage=damage)
            self.assertEqual((code, done), (direct.WORKED, ['start']))
            self.assertIn('要重新打开，到管理页启用', out)
            self.assertIn('重新打开 DHCP', out)
            os.unlink(store.Store().path)

    def test_rules_for_an_old_address(self):
        """What is there from before does not count as a success."""
        for answers in ('off', 'starting'):
            code, done, out, enabled, held = self.lift(answers=answers, writes=False, old=True)
            self.assertEqual((code, done), (direct.GONE_WRONG, ['start', 'qforpi_base']))
            self.assertIn('没有成功', out)

    def test_success_is_what_the_kernel_has(self):
        for how in ({'writes': False}, {'forward': '0'}, {'starts': True, 'writes': False}, {'reads': False}, {'stays': True},
                    {'starts': True, 'stays': True}):
            with self.subTest(**how):
                code, done, out, enabled, held = self.lift(**{'starts': False, **how})
                self.assertEqual(code, direct.GONE_WRONG)
                self.assertIn('没有成功', out)
                self.assertNotIn('现在直连', out)
                # The advice to use automatic addresses needs somebody who hands them out.
                self.assertIn('重新打开 DHCP', out)


class Scripts(unittest.TestCase):
    """The shell scripts that take over when the program is damaged. Files stand for the tables."""

    def setUp(self):
        self.place = tempfile.mkdtemp(dir=folder)
        for name in ('opt/qforpi', 'opt/systemd', 'bin', 'tables', 'net/ipv4', 'net/ipv6/conf/all', 'run', 'etc'):
            os.makedirs(self.place + '/' + name)
        self.put('etc/state.json', '{"dhcp": {"on": true, "from": ""}}')
        for name, text in {'nft': '[ "$1 $2" = "list table" ] && exec test -e %s/tables/$4\n[ "$1" = delete ] && exec rm %s/tables/$4\nexit 1' % ((self.place,) * 2),
                           'systemctl': 'exit 0', 'sleep': 'exit 0', 'id': 'echo 0'}.items():
            self.put('bin/' + name, '#!/bin/sh\n' + text + '\n')
            os.chmod(self.place + '/bin/' + name, 0o755)

    def put(self, name, text=''):
        with open(self.place + '/' + name, 'w') as f:
            f.write(text)

    def there(self, name):
        return os.path.exists(self.place + '/' + name)

    def call(self, name, text, program, *args, base=True):
        """Run a script with a program like that, and with a block in place."""
        for table in ('qforpi', 'qforpi_base')[:1 + base]:
            self.put('tables/' + table)
        self.put('net/ipv4/ip_forward', '0')
        self.put('net/ipv6/conf/all/forwarding', '0')
        self.put('opt/qforpi/__main__.py', program)
        for path, own in (('/opt/qforpi', 'opt'), ('/run/qforpi', 'run'), ('/etc/qforpi', 'etc'), ('/proc/sys/net', 'net')):
            text = text.replace(path, self.place + '/' + own)
        self.put(name, text)
        env = {'PATH': self.place + '/bin:' + os.environ['PATH'], 'QFORPI_RUN': self.place + '/run', 'LC_ALL': 'C.UTF-8'}
        p = subprocess.run(['sh', self.place + '/' + name, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        return p.returncode, p.stdout.decode()

    def test_command(self):
        with open(ROOT + '/install.sh', encoding='utf8') as f:
            text = f.read().partition("/usr/local/bin/qforpi <<'C'\n")[2].partition('\nC\n')[0] + '\n'
        ends = lambda code: "print('from Python')\nraise SystemExit(%d)" % code
        self.assertEqual(self.call('command', text, ends(direct.WORKED), 'direct'), (0, 'from Python\n'))
        self.assertEqual(self.call('command', text, ends(direct.GONE_WRONG), 'direct'), (3, 'from Python\n'))
        self.assertTrue(self.there('tables/qforpi'))
        self.put('run/shut')
        for program in ('', 'nonsense(', 'raise SystemExit(1)'):
            code, out = self.call('command', text, program, 'direct')
            self.assertEqual((code, self.there('tables/qforpi')), (0, False))
            self.assertIn('断网已经解除', out)
            self.assertIn('重新打开 DHCP', out)
            with open(self.place + '/net/ipv4/ip_forward') as f4, open(self.place + '/net/ipv6/conf/all/forwarding') as f6:
                self.assertEqual((f4.read(), f6.read()), ('1\n', '1\n'))
        os.unlink(self.place + '/tables/qforpi_base')
        code, out = self.call('command', text, '', 'direct', base=False)
        self.assertEqual((code, '没有成功' in out, '断网已经解除' in out), (3, True, False))
        self.assertEqual(self.call('command', text, "import sys\nprint(sys.argv[1:])", 'status'), (0, "['status']\n"))
        missing = text.replace('cd /opt/qforpi', 'cd /opt/qforpi/gone')
        self.assertEqual(self.call('command', missing, '', 'direct')[0], 0)
        self.assertFalse(self.there('tables/qforpi'))
        self.assertEqual(self.call('command', missing, '', 'status'), (1, ''))

    def test_cleanup(self):
        with open(ROOT + '/systemd/cleanup.sh', encoding='utf8') as f:
            text = f.read()
        self.assertEqual((self.call('opt/systemd/cleanup.sh', text, "print('done')"), self.there('tables/qforpi')), ((0, ''), True))
        for program in ('', 'nonsense(', "print('something else')"):
            self.assertEqual((self.call('opt/systemd/cleanup.sh', text, program), self.there('tables/qforpi')), ((0, ''), False))

    def test_the_word_for_the_script(self):
        main = importlib.import_module('qforpi.__main__')
        for target, name, new in ((system, 'after_service', lambda result: None), (os, 'geteuid', lambda: 0), (sys, 'argv', ['qforpi', 'cleanup'])):
            self.addCleanup(setattr, target, name, getattr(target, name))
            setattr(target, name, new)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main.main()
        self.assertEqual(out.getvalue(), 'done\n')

    def test_password_that_cannot_be_saved(self):
        main = importlib.import_module('qforpi.__main__')
        self.addCleanup(setattr, web, 'write_file', web.write_file)
        self.addCleanup(setattr, sys, 'stdin', sys.stdin)

        def full(path, text):
            raise Failure('disk')
        web.write_file = full
        for password, reason in (('long enough', '存储卡'), ('short', '8 到 128')):
            sys.stdin = io.StringIO(password + '\n')
            with self.assertRaises(SystemExit) as e:
                main.passwd([])
            self.assertIn(reason, e.exception.code)


class PolicyRoutes(unittest.TestCase):
    def test_both_families_when_needed(self):
        def run(*args):
            if 'del' in args or '-6' in args and 'add' in args:
                return False, 'not available'
            return True, ''
        with patch.object(system, 'run', run), patch.object(system, 'routes_intact', return_value=True):
            self.assertFalse(system.policy_routes(True, 'proxy'))
            self.assertTrue(system.policy_routes(True, ''))
            self.assertTrue(system.policy_routes(True, 'block'))

    def test_route_and_rule_must_match(self):
        rule = '109:\tfrom all fwmark 0x40000000/0x40000000 lookup 19534'
        route = 'local default dev lo scope host'
        addr = ipaddress.IPv6Address(config.OWN6).packed.hex() + ' 01 80 00 80 lo'
        for family in ('-4', '-6'):
            def run(_ip, version, *args):
                if version == family:
                    return True, r if 'rule' in args else t
                return True, rule if 'rule' in args else route
            with patch.object(system, 'run', run), patch.object(system, 'read', return_value=addr):
                for r, t in ((rule, route), (rule.replace('19534', '100'), route), (rule.replace('/0x40000000', ''), route),
                             (rule + ' suppress_prefixlength 0', route), (rule, 'local 192.0.2.1 dev lo'), (rule, 'local default dev eth0')):
                    with self.subTest(family=family, rule=r, table=t):
                        self.assertEqual(system.routes_intact('proxy'), (r, t) == (rule, route))
                if family == '-6':
                    self.assertTrue(system.routes_intact('block'))
                    with patch.object(system, 'read', return_value=''):
                        self.assertFalse(system.routes_intact('block'))

    def test_missing_after_a_successful_write(self):
        with patch.object(system, 'run', lambda *args: ('del' not in args, '')), patch.object(system, 'routes_intact', return_value=False):
            self.assertFalse(system.policy_routes(True, 'proxy'))

    def test_failed_repair(self):
        for strict, addr, route in (('always', True, False), ('block', False, True), ('', True, False)):
            with self.subTest(strict=strict), contextlib.ExitStack() as stack:
                state = store.State()
                state.enabled, state.node, state.settings['strict'] = True, nodes.parse(REALITY), strict
                svc = service.Service(types.SimpleNamespace(look=lambda: state), 8866)
                svc.net, svc.core, svc.mode6 = NET, Mock(alive=True), 'proxy'
                svc.asked6 = time.monotonic()
                svc.rules, svc.have = ('installed',), svc.fingerprint(state, state.node, NET)
                svc.settings, svc.hosts = state.settings, []
                svc.seen_state, svc.seen_live, svc.live = state, state.node, state.node
                svc.devices, svc.be_gateway, svc.strict_file, svc.traffic = Mock(return_value=[]), Mock(), Mock(), Mock()
                svc.write_rules, svc.advertiser = Mock(), Mock()
                for name, value in {'find_net': (NET, ''), 'tables': {'qforpi_base': 1, 'qforpi': 2}, 'routes_intact': False,
                                    'own_address': addr, 'policy_routes': route, 'replace': '', 'clean_up': None}.items():
                    stack.enter_context(patch.object(system, name, return_value=value))
                with self.assertRaises(Failure) as e:
                    svc.tick()
                svc.fail(e.exception, svc.asked)
                self.assertEqual((svc.status, svc.blocked), ('firewall', bool(strict)))
                self.assertIsNone(svc.have)
                self.assertGreater(svc.retry, time.monotonic())
                system.clean_up.assert_called_once_with(keep=bool(strict))


class TurnedOff(unittest.TestCase):
    """The page says that the proxy is off only if its rules are gone."""

    def test_rules_that_stay(self):
        svc, kernel = service.Service(store.Store(), 8866), {'qforpi_base': 1, 'qforpi': 2}
        stuck = [True]
        for target, name, new in ((system, 'find_net', lambda dev: (NET, '')), (system, 'tables', lambda: dict(kernel)),
                                  (system, 'clean_up', lambda **k: stuck[0] or kernel.pop('qforpi', None)),
                                  (svc, 'be_gateway', lambda *a, **k: None), (svc, 'strict_file', lambda *a: None), (svc, 'devices', lambda net: [])):
            self.addCleanup(setattr, target, name, getattr(target, name))
            setattr(target, name, new)
        # Left behind by one that was killed, and just after the page has turned it off
        for status in ('off', 'running'):
            kernel['qforpi'], stuck[0], svc.stale = 2, True, True
            svc.set_status(status)
            for _ in range(2):
                with self.assertRaises(Failure) as e:
                    svc.tick()
                svc.fail(e.exception, svc.asked)
                self.assertEqual((e.exception.key, svc.status, svc.held), ('firewall', 'firewall', None))
            stuck[0] = False
            svc.tick()
            self.assertEqual((svc.status, 'qforpi' in kernel), ('off', False))


class AfterTheService(unittest.TestCase):
    """What systemd calls once the service has ended"""

    def after(self, result, job='', strict=True, down=False, hold=False, later='', broken=False):
        done, jobs = [], [job, job] + [later] * 20
        for name, new in {'read': lambda path: 'table' if strict else '', 'planned': lambda: jobs.pop(0), 'shutting_down': lambda: down,
                          'restarting': lambda: hold, 'nft': lambda text: done.append('hold') or ('error' if broken else ''),
                          'stop_forwarding': lambda: done.append('shut'), 'clean_up': lambda keep=False: done.append('keep' if keep else 'free')}.items():
            self.addCleanup(setattr, system, name, getattr(system, name))
            setattr(system, name, new)
        self.addCleanup(setattr, system, 'run', system.run)
        system.run = lambda *a, **k: (False, '')
        self.addCleanup(setattr, system, 'time', system.time)
        system.time = types.SimpleNamespace(sleep=lambda seconds: None, time=time.time)
        system.after_service(result)
        return done

    def test_strict(self):
        self.assertEqual(self.after('signal'), ['hold', 'keep'])
        self.assertEqual(self.after('success', 'restart'), ['hold', 'keep'])
        self.assertEqual(self.after('success'), ['hold', 'keep'])                       # somebody has ended the process
        self.assertEqual(self.after('success', 'stop'), ['free'])
        self.assertEqual(self.after('timeout', 'stop'), ['free'])
        self.assertEqual(self.after('signal', later='stop'), ['hold', 'keep', 'free'])  # stopped a moment after a crash
        self.assertEqual(self.after('success', 'stop', down=True), ['hold', 'shut', 'keep'])
        self.assertEqual(self.after('signal', broken=True), ['hold', 'shut', 'keep'])
        self.assertEqual(self.after('success', 'stop', hold=True), ['hold', 'keep'])    # an upgrade
        self.assertEqual(self.after(''), ['free'])                                      # by hand

    def test_not_strict(self):
        self.assertEqual(self.after('signal', strict=False), ['free'])
        self.assertEqual(self.after('success', 'restart', strict=False), ['free'])
        self.assertEqual(self.after('success', 'stop', strict=False, hold=True), ['keep'])


class Faults(unittest.TestCase):
    def test_journal(self):
        j, out, clock = journal.Journal(), io.StringIO(), [0.0]
        self.addCleanup(setattr, journal.time, 'monotonic', journal.time.monotonic)
        journal.time.monotonic = lambda: clock[0]
        with contextlib.redirect_stderr(out):
            for _ in range(500):
                j.error('ipv6', OSError(100, 'x'))
            j.error('traffic', Failure('disk', '/secret/path'))
            try:
                {}['secret']
            except KeyError as e:
                j.error('service', e)
        self.assertEqual([(e['where'], e['what'], e['count']) for e in j.list()][1:], [('traffic', 'disk', 1), ('ipv6', 'ENETDOWN', 500)])
        self.assertEqual(j.list()[0]['what'], 'KeyError')
        self.assertEqual(out.getvalue().count('\n'), 3)
        self.assertNotIn('secret', out.getvalue())
        with contextlib.redirect_stderr(out):
            for i in range(500):
                j.error('x%d' % i, 'y')
            clock[0] += 3601
            j.error('ipv6', OSError(100, 'x'))
        self.assertEqual((len(j.list()), out.getvalue().count('\n')), (journal.KINDS, journal.MOST + 1))
        j.clear()
        self.assertEqual(j.list(), [])

    def test_place_of_a_mistake(self):
        try:
            geo.network('x')
        except ValueError as e:
            self.assertRegex(journal.describe(e), r'^ValueError at geo.py:\d+$')

    def test_announcements(self):
        sent, broken, reports = [], set(), []

        class Socket:
            def __init__(self, *a): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def settimeout(self, s): pass
            def bind(self, a):
                if 'all' in broken:
                    raise OSError(100, 'down')

            def send(self, data):
                mac = data[:6].hex(':')
                if mac in broken:
                    raise OSError(105, 'full')
                sent.append((mac, int.from_bytes(data[60:62], 'big')))
        self.addCleanup(setattr, ra, 'socket', ra.socket)
        ra.socket = types.SimpleNamespace(socket=Socket, AF_PACKET=17, SOCK_RAW=3)
        a = ra.Advertiser(reports.append)
        broken.add(PHONE)
        a.update(NET, {PHONE, TV}, 100)
        # One failure is no reason to forget about the others.
        self.assertEqual((sent, set(a.told), a.failed), ([(TV, 900)], {TV}, {PHONE: 1}))
        a.update(NET, {PHONE, TV}, 105)
        self.assertEqual((a.failed, len(reports)), ({PHONE: 2}, 2))
        broken.clear()
        a.update(NET, {PHONE, TV}, 110)
        self.assertEqual((sent[1:], a.failed), ([(PHONE, 900), (TV, 900)], {}) if sent[1][0] == PHONE else ([(TV, 900), (PHONE, 900)], {}))
        # Three times in a row, then every minute
        del sent[:]
        for now in range(115, 240, 5):
            a.update(NET, {TV}, now)
        self.assertEqual(sent, [(PHONE, 0), (TV, 900), (TV, 900)])
        # Taking it back is repeated as well.
        broken.add('all')
        del sent[:]
        a.update(NET, set(), 240)
        self.assertEqual((sent, set(a.leaving)), ([], {TV}))
        broken.clear()
        a.update(NET, set(), 245)
        self.assertEqual((sent, a.leaving), ([(TV, 0)], {}))

    def test_the_address_of_the_pi_changes(self):
        """Whatever gets lost, the old address for DNS is taken back again and again."""
        sent, broken = [], set()

        def send(data):
            body, options, at = data[54:], {}, 16
            while at < len(body):
                kind, size = body[at], body[at + 1] * 8
                if kind == 25:
                    options[str(ipaddress.ip_address(body[at + 8:at + 24]))] = int.from_bytes(body[at + 4:at + 8], 'big')
                at += size
            self.assertEqual(ra.checksum(data[22:54] + struct.pack('!II', len(body), 58) + body), 0)
            if data[:6].hex(':') in broken:
                raise OSError(105, 'full')
            sent.append((data[:6].hex(':'), int.from_bytes(body[6:8], 'big'), options))
        sock = types.SimpleNamespace(__enter__=None, settimeout=lambda s: None, bind=lambda a: None, send=send)
        self.addCleanup(setattr, ra, 'socket', ra.socket)
        ra.socket = types.SimpleNamespace(socket=lambda *a: contextlib.nullcontext(sock), AF_PACKET=17, SOCK_RAW=3)
        net = lambda dns, addr='192.168.1.5': system.Net('eth0', addr, 24, '192.168.1.1', 'dc:a6:32:11:22:33', 'fe80::1', [dns], True)
        one, two, a = '2001:db8:1::5', '2001:db8:2::5', ra.Advertiser()
        a.update(net(one), {PHONE, TV}, 1000)
        self.assertEqual(sent[-1][1:], (900, {one: 900}))
        # The very packet that brings the news does not arrive at one device, and another one leaves.
        broken.update({PHONE, TV})
        a.update(net(two), {PHONE, TV}, 1100)
        a.update(net(two), {PHONE}, 1105)
        broken.clear()
        del sent[:]
        a.update(net(two), {PHONE}, 1110)
        self.assertEqual(sorted(sent), sorted([(TV, 0, {two: 0, one: 0}), (PHONE, 900, {two: 900, one: 0})]))
        for now in range(1115, 2100, 5):
            a.update(net(two), {PHONE}, now)
        self.assertGreater(sum(one in options for _, _, options in sent), 10)
        self.assertEqual(sent[-1], (PHONE, 900, {two: 900}))    # nobody can have it any more
        # Back to the first one, and with another network at the same time
        a.update(net(one, '192.168.1.6'), {PHONE}, 2100)
        self.assertEqual(sent[-1], (PHONE, 900, {one: 900, two: 0}))
        a.update(net(one, '192.168.1.6'), {PHONE}, 2200, ra.LONG)
        self.assertEqual(sent[-1], (PHONE, 9000, {one: 9000, two: 0}))
        # The user changes the choice. A device may still trust what it was told before.
        a.update(net(one, '192.168.1.6'), {PHONE}, 2300)
        a.update(net(two, '192.168.1.6'), {PHONE}, 2400)
        self.assertEqual(a.old[one], 2200 + ra.LONG)
        # IPv6 is gone for a moment, and with it the Pi. Then there is a new address.
        del sent[:]
        a.stop()
        self.assertEqual((sent, a.net, a.told), ([(PHONE, 0, {two: 0, one: 0})] * 3, None, {}))
        a.update(net('2001:db8:3::5', '192.168.1.6'), {PHONE}, 2410)
        self.assertEqual(sent[-1], (PHONE, 900, {'2001:db8:3::5': 900, two: 0, one: 0}))

    def test_netlink(self):
        packed = struct.pack('=HH', 9, 1) + b'seen\0' + bytes(3) + struct.pack('=HH', 12, 0x8002) + bytes(range(8))
        self.assertEqual(list(netlink.attributes(packed)), [(1, b'seen\0'), (2, bytes(range(8)))])
        self.assertEqual(netlink.text(1, 'seen'), packed[:12])
        self.assertEqual(netlink.read_key(bytes.fromhex('a483e7000001') + bytes(2) + bytes([192, 168, 1, 20]), 'm4'), (PHONE, '192.168.1.20'))
        self.assertEqual(netlink.read_key(bytes([1, 2, 3, 4]) + b'\x01\xbb\0\0', '4p'), ('1.2.3.4', 443))
        self.assertEqual(netlink.read_key(ipaddress.ip_address('2001:db8::9').packed, '6'), '2001:db8::9')
        # The router gives an IPv6 address more time every now and then. That is no news.
        w = netlink.Watch.__new__(netlink.Watch)
        w.addresses = {}

        def news(kind, flags, address=bytes(16)):
            body = bytes([10, 64, flags, 0]) + struct.pack('=I', 2) + struct.pack('=HH', 20, 1) + address + struct.pack('=HHI', 8, 8, flags)
            return not w.repeated(struct.pack('=IHHII', 16 + len(body), kind, 0, 0, 0) + body)
        self.assertEqual([news(20, 0), news(20, 0), news(20, 32), news(20, 32), news(20, 0, bytes([1] * 16)), news(21, 0), news(20, 32), news(24, 0), news(24, 0)],
                         [True, False, True, False, True, True, True, True, True])

    def test_ipv6_verdicts(self):
        """An echo from an address that only the Pi has shows which way a device uses."""
        near, far = '2001:db8:1:2:', '2001:db8:9:9:'
        addresses = {near + ':a': PHONE, near + ':b': TV, near + ':c': ROUTER, far + ':d': PHONE, '192.168.1.20': PHONE}
        answers = {NET.global6[0]: {near + ':a', near + ':b'}, config.OWN6: {near + ':a'}}
        asked = []
        for name, new in (('ping', lambda targets, source, dev, wait=1.0: asked.append(set(targets)) or answers[source] & (set(targets) or answers[source])),):
            self.addCleanup(setattr, ra, name, getattr(ra, name))
            setattr(ra, name, new)
        self.addCleanup(setattr, system, 'neighbours', system.neighbours)
        system.neighbours = lambda net: addresses
        self.assertEqual(ra.check(NET, [PHONE, TV, ROUTER]), {PHONE: True, TV: False, ROUTER: None})
        self.assertEqual((asked[0], asked[-1]), ({'ff02::1'}, {near + ':a', near + ':b', near + ':c'}))

    def test_health(self):
        self.addCleanup(setattr, health, 'throttled', health.throttled)
        self.addCleanup(setattr, health, 'seen', 0)
        health.throttled = lambda: 0x50005
        self.assertEqual(health.trouble(), (['power', 'slow'], ['power', 'slow']))
        health.throttled = lambda: 0
        self.assertEqual(health.trouble(), ([], ['power', 'slow']))
        health.throttled = lambda: 0x50005
        found = health.look(health.Load())
        self.assertEqual((found['trouble'], found['before'], found['cpu']), (['power', 'slow'], [], None))
        self.assertGreater(found['memory'][1], found['memory'][0])
        load, text, old = health.Load(), ['cpu  100 0 100 800 0 0 0 0 0 0'], system.read
        self.addCleanup(setattr, system, 'read', old)
        system.read = lambda path: text[0]
        self.assertIsNone(load.percent())
        load.when -= 5
        text[0] = 'cpu  150 0 150 900 0 0 0 0 0 0'
        self.assertEqual(load.percent(), 50)
        system.read = lambda path: 'MemTotal:         437000 kB\nMemAvailable:   200000 kB'
        self.assertEqual(core.thrift(), {'GOMEMLIMIT': '142MiB'})
        system.read = lambda path: 'MemTotal:        3884000 kB'
        self.assertEqual(core.thrift(), {})

    def test_strict_rules(self):
        cn = [(1 << 24, (1 << 24) + 255)], []
        start, longer = rules.hold(NET, {TV}), rules.hold(NET, {TV}, {PHONE}, cn)
        self.assertNotIn('cn4', start)
        self.assertIn('ether saddr != { %s } ip daddr @cn4 return' % PHONE, longer)
        for text in (start, longer):
            self.assertLess(text.index('ether saddr { %s } return' % TV), text.index('th dport 53 drop'))
            self.assertTrue(text.rstrip().endswith('meta l4proto { tcp, udp } drop\n }'))
            self.assertNotIn('holding', text)
        ends = rules.hold(NET, {TV}, limit=300)
        self.assertIn('elements = { tcp timeout 300s, udp timeout 300s }', ends)
        self.assertLess(ends.index('meta l4proto != @holding return'), ends.index('ether saddr'))

    def test_signals_do_not_wait_for_themselves(self):
        """The signal comes while the main thread holds the very lock that the action needs."""
        lock, done, old = threading.Lock(), threading.Event(), signal.getsignal(signal.SIGUSR1)

        def action():
            with lock:
                done.set()
        system.on_signals({signal.SIGUSR1: action})
        self.addCleanup(signal.signal, signal.SIGUSR1, old)
        self.addCleanup(signal.set_wakeup_fd, -1)
        with lock:
            os.kill(os.getpid(), signal.SIGUSR1)
            time.sleep(0.1)
            self.assertFalse(done.is_set())
        self.assertTrue(done.wait(5))

    def test_state_for_looking(self):
        st = store.Store()
        state = st.read()
        state.manual = [nodes.parse(REALITY)]
        st.save(state)
        one = st.look()
        self.assertIs(one, st.look())
        self.assertEqual(one.manual, state.manual)
        state.manual = []
        st.save(state)
        self.assertEqual(st.look().manual, [])


if __name__ == '__main__':
    unittest.main()
