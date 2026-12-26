"""Exercise the panel's diagnostics without reaching external services."""
import io
import ipaddress
import os
import tempfile
import time
import unittest
from unittest.mock import ANY, Mock, call, patch


def field(number, value):
    return bytes([number << 3 | 2, len(value)]) + value


def group(name, *items):
    return field(1, field(1, name.encode()) + b''.join(field(2, i) for i in items))


def site(kind, word, tag=''):
    attr = field(3, field(1, tag.encode())) if tag else b''
    return bytes([8, kind]) + field(2, word.encode()) + attr


def network(cidr):
    n = ipaddress.ip_network(cidr)
    return field(1, n.network_address.packed) + bytes([16, n.prefixlen])


class Panel(unittest.TestCase):
    def setUp(self):
        from qforpi import api, service, store, system
        self.state = store.State()
        self.s = self.state.settings
        self.svc = service.Service(Mock(look=lambda: self.state, broken=False), 8866)
        self.api = api.Api(self.svc)
        self.svc.net = system.Net('eth0', '192.168.1.2', 24, '192.168.1.1', '00:11:22:33:44:55', '', [], False)
        self.svc.status = 'running'
        self.svc.socket = Mock(return_value='/test/relay')

    def action(self, action, **args):
        return self.api.call(dict(action=action, **args))


class Routes(Panel):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        names = patch('qforpi.service.rules_dir', return_value=folder.name)
        names.start()
        self.addCleanup(names.stop)
        self.domains = os.path.join(folder.name, 'geosite.dat')
        with open(self.domains, 'wb') as f:
            f.write(group('CN', site(2, 'example.cn'), site(3, 'cdn.example.org'), site(0, 'marker')))
            f.write(group('VIDEO', site(2, 'media.example.cn', 'local'), site(2, 'live.example.cn')))
            f.write(group('OPTIONAL', site(1, '^(a+)+$')))
        with open(os.path.join(folder.name, 'geoip.dat'), 'wb') as f:
            f.write(group('PRIVATE', network('192.0.2.0/24')))
            f.write(group('CN', network('1.0.1.0/24'), network('2400::/12')))
            f.write(group('VIDEO', network('1.0.1.0/25')))

    def test_bad_input(self):
        from qforpi import Failure
        for v in (None, 42, {}, [], '', 'a' * 260, 'https://example.org', '127.0.0.256', '8.8.8.8:53', '8.8.8.8/32', 'fe80::1%eth0'):
            with self.subTest(value=v), self.assertRaisesRegex(Failure, 'entry'):
                self.action('routeTest', target=v)

    @patch('socket.getaddrinfo', side_effect=AssertionError('must not look up the target'))
    def test_saved_policy_and_attributes(self, lookup):
        route = lambda target: self.action('routeTest', target=target)
        self.assertEqual(route('WWW.Example.Cn.'), {'route': 'direct', 'rule': 'geosite:cn'})
        self.assertEqual(route('notexample.cn'), {'route': 'proxy', 'rule': ''})
        self.assertEqual(route('cdn.example.org')['route'], 'direct')
        self.assertEqual(route('a.cdn.example.org')['route'], 'proxy')
        self.assertEqual(route('a.markers.org')['route'], 'direct')
        self.s.update(proxy='geosite:video@local test.example.cn', direct='example.cn')
        self.assertEqual(route('media.example.cn'), {'route': 'proxy', 'rule': 'geosite:video@local'})
        self.assertEqual(route('live.example.cn'), {'route': 'direct', 'rule': 'domain:example.cn'})
        self.assertEqual(route('test.example.cn'), {'route': 'proxy', 'rule': 'domain:test.example.cn'})
        self.s.update(mode='custom', fallback='direct', proxy='xn--bcher-kva.de')
        self.assertEqual(route('bücher.de')['route'], 'proxy')
        self.assertEqual(route('google.com'), {'route': 'direct', 'rule': ''})
        self.s.update(mode='global')
        self.assertEqual(route('example.cn'), {'route': 'proxy', 'rule': ''})

    def test_geoip(self):
        route = lambda target: self.action('routeTest', target=target)
        self.assertEqual(route('2400::11'), {'route': 'direct', 'rule': 'geoip:cn'})
        self.assertEqual(route('2606:4700:4700::1111')['route'], 'proxy')
        self.s.update(proxy='geoip:video 2400:1::/32 192.0.2.0/24', direct='1.0.1.0/24')
        self.assertEqual(route('1.0.1.25'), {'route': 'proxy', 'rule': 'geoip:video'})
        self.assertEqual(route('1.0.1.250'), {'route': 'direct', 'rule': '1.0.1.0/24'})
        self.assertEqual(route('2400:1::ff'), {'route': 'proxy', 'rule': '2400:1::/32'})
        self.assertEqual(route('192.0.2.1'), {'route': 'direct', 'rule': 'geoip:private'})
        self.s.update(mode='global')
        for v in ('192.168.1.2', 'fe80::1', 'fd12::42'):
            self.assertEqual(route(v)['route'], 'direct')
        self.assertEqual(route('1.0.1.250')['route'], 'proxy')

    def test_partial_and_missing_data(self):
        self.s.update(proxy='geosite:optional')
        self.assertTrue(self.action('routeTest', target='example.cn')['approximate'])
        self.s.update(proxy='')
        for broken in (b'', b'not a file', group('CN', b'\x12\xf0'), group('OTHER', site(3, 'example.cn'))):
            with open(self.domains, 'wb') as f:
                f.write(broken)
            self.assertEqual(self.action('routeTest', target='example.cn')['route'], 'unknown')
        os.unlink(self.domains)
        self.assertEqual(self.action('routeTest', target='example.cn')['route'], 'unknown')


class ExitChecks(Panel):
    @patch('qforpi.diagnostics.exit_address', return_value='')
    def test_explicit_consent_and_no_fallback(self, read):
        from qforpi import Failure
        for consent in (False, None, 'true', 1):
            with self.assertRaisesRegex(Failure, 'settings'):
                self.action('exitCheck', consent=consent)
        read.assert_not_called()
        self.s.update(mode='custom', fallback='direct')
        self.action('exitCheck', consent=True, url='https://localhost')
        read.assert_has_calls([call(v, relay, ANY) for v in (4, 6) for relay in ('', '/test/relay')], any_order=True)
        self.assertEqual(read.call_count, 4)
        for status, relay in [('off', '/test/relay'), ('running', '')]:
            read.reset_mock()
            self.svc.status, self.svc.socket.return_value = status, relay
            result = self.action('exitCheck', consent=True)
            self.assertEqual((result['proxy4'], result['proxy6']), ('', ''))
            read.assert_has_calls([call(v, '', ANY) for v in (4, 6)], any_order=True)
            self.assertEqual(read.call_count, 2)

    @patch('qforpi.fetch.Connection')
    def test_verify_trace(self, client):
        from qforpi.diagnostics import exit_address
        check = lambda family=4: exit_address(family, '/tmp/relay', time.monotonic() + 5)
        response = client.return_value.getresponse.return_value.__enter__.return_value
        response.status, response.length = 200, None
        response.read.return_value = b'colo=TEST\nip=8.8.8.8\n'
        self.assertEqual(check(), '8.8.8.8')
        client.assert_called_once_with('1.1.1.1', 443, '/tmp/relay', ANY)
        client.return_value.request.assert_called_once_with('GET', '/cdn-cgi/trace', headers=ANY)
        self.assertEqual(check(6), '')
        response.read.return_value = b'ip=2606:4700:4700::1111\n'
        self.assertEqual(check(6), '2606:4700:4700::1111')
        client.assert_called_with('2606:4700:4700::1111', 443, '/tmp/relay', ANY)
        for ip in (b'', b'127.0.0.1', b'10.0.0.1', b'224.0.0.1', b'8.8.8.8\nip=9.9.9.9', b'1.1.1.1\n' + b'x' * 2048):
            response.read.return_value = b'ip=' + ip
            self.assertEqual(check(), '')
        response.status, response.read.return_value = 302, b'ip=8.8.8.8'
        self.assertEqual(check(), '')
        client.side_effect = TimeoutError()
        self.assertEqual(check(), '')

    def test_https_authority_and_node_tunnel(self):
        from qforpi import diagnostics
        # Exercise the shipped HTTP framing. Substitute only socket I/O and TLS.
        for family, host in diagnostics._TRACE.items():
            authority = '[%s]' % host if family == 6 else host
            for relay in ('', '/test/relay'):
                raw, page = Mock(), Mock()
                raw.recv.side_effect = [bytes([b]) for b in b'HTTP/1.1 200 OK\r\n\r\n']
                page.makefile.return_value = io.BytesIO(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nip=' + host.encode() + b'\n')
                with patch('socket.create_connection', return_value=raw) as direct, patch('socket.socket', return_value=raw), \
                        patch('ssl.SSLContext.wrap_socket', return_value=page) as tls:
                    self.assertEqual(diagnostics.exit_address(family, relay, time.monotonic() + 5), host)
                self.assertEqual(tls.call_args.kwargs['server_hostname'], host)
                self.assertIn(('Host: ' + authority + '\r\n').encode(), page.sendall.call_args.args[0])
                if relay:
                    direct.assert_not_called()
                    raw.connect.assert_called_once_with(relay)
                    self.assertIn(('CONNECT ' + authority + ':443 ').encode(), raw.sendall.call_args.args[0])
                else:
                    self.assertEqual(direct.call_args.args[0], (host, 443))

    def test_discard_old_result(self):
        from qforpi import Failure
        with patch('qforpi.diagnostics.exits', side_effect=lambda _: setattr(self.svc, 'status', 'waiting')):
            with self.assertRaisesRegex(Failure, 'ipv6Changed'):
                self.action('exitCheck', consent=True)


class Audit(Panel):
    def setUp(self):
        super().setUp()
        self.api.do_ipv6Check = Mock(return_value={'devices': {'a': 'around', 'b': 'unknown'}, 'rdnss': 1, 'rival': False})

    @patch('qforpi.fetch.lookups', return_value=[('www.google.com', ['1.2.3.4'], 30)])
    def test_check_measures_gateway_and_reports_expected_server(self, lookup):
        from qforpi import config
        self.s.update(mode='global')
        result = self.action('dnsAudit')
        lookup.assert_called_once_with(['www.google.com'], self.svc.net.addr, port=config.RESOLVER, wait=ANY, tries=ANY)
        self.api.do_ipv6Check.assert_called_once_with({'diagnose': True})
        self.assertEqual((result['ok'], result['route'], result['server']), (True, 'proxy', self.s['remote']))
        self.assertEqual((result['bypass'], result['rdnss'], result['rival']), (1, 1, False))
        self.svc.own_dns = True
        self.s.update(mode='custom', fallback='direct')
        result = self.action('dnsAudit')
        self.assertEqual((result['directOnly'], result['ownDNS'], result['server']), (True, False, self.s['local']))
        self.s.update(mode='global', keepDNS=True)
        self.svc.hosts = ['www.google.com']
        result = self.action('dnsAudit')
        self.assertEqual((result['directOnly'], result['ownDNS'], result['route']), (False, True, 'direct'))

    @patch('qforpi.fetch.lookups', side_effect=OSError())
    def test_failed_lookup_status_and_late_reply(self, lookup):
        from qforpi import Failure
        self.svc.status = 'off'
        with self.assertRaisesRegex(Failure, 'dnsFail'):
            self.action('dnsAudit')
        lookup.assert_not_called()
        self.svc.status = 'running'
        self.s.update(mode='custom', direct='google.com')
        result = self.action('dnsAudit')
        self.assertFalse(result['ok'])
        self.assertEqual(result['route'], 'direct')
        lookup.side_effect = lambda *a, **k: setattr(self.svc, 'asked', 1) or []
        with self.assertRaisesRegex(Failure, 'ipv6Changed'):
            self.action('dnsAudit')
