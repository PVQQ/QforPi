"""LAN diagnostics. No privileges, network or live router required."""
import ipaddress
import socket
import struct
import unittest
from unittest.mock import MagicMock, Mock, patch


class Diagnostics(unittest.TestCase):
    def setUp(self):
        from qforpi import api, service, store, system
        self.state = store.State()
        self.svc = service.Service(Mock(look=lambda: self.state, broken=False), 8866)
        self.api = api.Api(self.svc)
        self.net = self.svc.net = system.Net('eth0', '192.168.1.2', 24, '192.168.1.1', '00:11:22:33:44:55',
                                             'fe80::2', ['2001:db8::2'], True)
        self.mac = '00:11:22:33:44:66'
        self.svc.clients = [(self.mac, '192.168.1.20')]
        self.svc.advertiser.told = {self.mac: (1, 1)}
        self.svc.six, self.svc.dual, self.svc.node6, self.svc.dns = 'proxy', True, True, 'tcp'
        self.svc.sends_ipv6 = Mock(return_value={self.mac})

    def test_effective_state(self):
        from qforpi import Failure
        for status in ('off', 'waiting', 'starting', 'core'):
            self.svc.status = status
            data = self.api.summary()
            self.assertEqual((data['ipv6'], data['node6'], data['dual'], data['dns'], data['devices'][0]['ipv6']), ('', None, None, '', ''))
            with self.assertRaises(Failure):
                self.api.call({'action': 'ipv6Check'})
        self.svc.status = 'running'
        self.net.routed6 = False
        self.assertEqual(self.api.summary()['devices'][0]['ipv6'], '')
        self.svc.sends_ipv6.assert_not_called()
        self.net.routed6 = True
        self.svc.node6, self.svc.six = False, 'node'
        self.state.settings['proxyAAAA'] = 'dual'
        data = self.api.summary()
        self.assertEqual((data['ipv6'], data['node6'], data['dual']), ('node', False, True))
        self.state.settings['ipv6'] = 'direct'
        self.assertEqual(self.api.summary()['ipv6'], '')

    @patch('qforpi.system.eager_router', return_value=None)
    @patch('qforpi.ra.other_dns', return_value=None)
    @patch('qforpi.ra.check')
    def test_scope_and_solicitation_limit(self, check, dns, route):
        req = {'action': 'ipv6Check', 'diagnose': True}
        self.assertEqual(self.api.call(req), {'devices': {}, 'rival': None, 'rdnss': None})
        dns.assert_called_once_with(self.net, True)
        self.svc.status = 'running'
        self.state.devices[self.mac] = {'mode': 'direct'}
        self.assertEqual(self.api.summary()['devices'][0]['ipv6'], '')
        self.api.call(req)
        dns.assert_called_with(self.net, False)
        check.assert_not_called()
        self.state.devices.clear()
        check.return_value = {self.mac: None}
        self.assertEqual(self.api.call(req)['devices'], {self.mac: 'unknown'})
        self.svc.net = None
        self.assertEqual(self.api.call(req), {'devices': {}, 'rival': None, 'rdnss': None})
        self.assertEqual(dns.call_count, 3)

    @patch('qforpi.system.tables', return_value={})
    @patch('qforpi.system.eager_router')
    @patch('qforpi.ra.other_dns')
    @patch('qforpi.ra.check')
    def test_retained_network_is_not_active(self, check, dns, route, tables):
        from qforpi import Failure
        self.svc.status, self.svc.why = 'running', 'noRoute'
        self.svc.own_dns = True
        self.state.devices[self.mac] = {'name': 'Phone', 'mode': ''}
        self.svc.traffic.sample = Mock()
        data = self.api.call({'action': 'state', 'watch': True})
        self.assertEqual((data['status'], data['net'], data['ipv6'], data['node6'], data['dual']), ('waiting', None, '', None, None))
        self.assertFalse(data['devices'][0]['online'] or data['devices'][0]['ipv6'] or data['dhcp']['range'] or data['ownDNS'])
        with self.assertRaisesRegex(Failure, 'ipv6Off'):
            self.api.call({'action': 'ipv6Check'})
        self.assertEqual(self.api.call({'action': 'ipv6Check', 'diagnose': True}), {'devices': {}, 'rival': None, 'rdnss': None})
        report = self.api.call({'action': 'report'})['report']
        for expected in ('state=waiting', 'network=none', 'proxy_aaaa_active=unknown', 'ipv6_rules=none', 'devices=0 ipv6_told=0 ipv6_here=0'):
            self.assertIn(expected, report)
        for func in (self.svc.traffic.sample, self.svc.sends_ipv6, route, dns, check):
            func.assert_not_called()
        self.svc.why = 'ownGateway'
        self.assertEqual(self.api.summary()['status'], 'ownGateway')
        self.svc.why = ''
        self.assertEqual(self.api.summary()['ipv6'], 'proxy')

    @patch('qforpi.system.eager_router', return_value=False)
    def test_changed_during_check(self, route):
        from qforpi import Failure, ra
        self.svc.status = 'running'
        with patch.object(ra, 'check', side_effect=lambda *_: setattr(self.svc, 'status', 'off') or {}):
            with self.assertRaisesRegex(Failure, 'ipv6Changed'):
                self.api.call({'action': 'ipv6Check'})

    @patch('qforpi.system.query')
    def test_route_preference_unknown(self, query):
        from qforpi import system
        for prefs, expected in (([], None), ([{}], None), ([{'pref': 'medium'}], False),
                                ([{}, {'pref': 'high'}], True)):
            query.return_value = prefs
            self.assertIs(system.eager_router(self.net), expected)

    def test_invalid_router_advertisements(self):
        from qforpi import ra
        header = b'\x86' + bytes(15)
        for data in [b'', b'\x86', bytes(16), header + b'\x19', header + b'\x19\0',
                     header + b'\x19\x02' + bytes(14), header + b'\x19\x03' + bytes(21),
                     header + b'\x19\x03' + bytes(22)]:
            self.assertIsNone(ra.advertised_dns(data))
        self.assertEqual(ra.advertised_dns(header), {})

    def test_local_probe_error_is_inconclusive(self):
        from qforpi import ra, system
        ip = '2001:db8::20'
        with patch.object(ra, 'ping', side_effect=[{ip}, {ip}, {ip}, None]), patch.object(system, 'neighbours', return_value={ip: self.mac}):
            self.assertEqual(ra.check(self.net, [self.mac]), {self.mac: None})

    def test_late_neighbour_needs_a_fresh_echo(self):
        from qforpi import config, ra, system
        ip = '2001:db8::20'
        for direct, through, expected in [({ip}, {ip}, True), ({ip}, set(), False), (set(), set(), None)]:
            replies = [set(), set(), {ip}, {ip}, direct, through]
            with patch.object(ra, 'ping', side_effect=replies) as probe, \
                    patch.object(system, 'neighbours', side_effect=[{}, {ip: self.mac}]):
                self.assertIs(ra.check(self.net, [self.mac])[self.mac], expected)
                probe.assert_called_with([ip], config.OWN6, self.net.dev)

    def test_no_neighbour_stops_after_two_discovery_rounds(self):
        from qforpi import ra, system
        with patch.object(ra, 'ping', return_value=set()) as probe, \
                patch.object(system, 'neighbours', return_value={'fe80::1': self.mac}) as lookup:
            self.assertEqual(ra.check(self.net, [self.mac]), {self.mac: None})
            self.assertEqual(lookup.call_count, 2)
            self.assertEqual(probe.call_count, 4)

    @patch('socket.if_nametoindex', return_value=7)
    @patch('socket.socket')
    def test_other_dns(self, make_socket, index):
        from qforpi import ra
        def frame(*addresses, router='fe80::1', hop=255, interface=7, seconds=100, flags=0):
            data = b'\x86' + bytes(15)
            if addresses:
                data += struct.pack('!BBHI', 25, 1 + 2 * len(addresses), 0, seconds)
                data += b''.join(ipaddress.IPv6Address(a).packed for a in addresses)
            return data, [(socket.IPPROTO_IPV6, socket.IPV6_HOPLIMIT, struct.pack('=i', hop))], flags, (router, 0, 0, interface)

        s = make_socket.return_value.__enter__.return_value = MagicMock()
        dns = '2001:db8::53'
        s.recvmsg.side_effect = [frame(dns, router='fe80::2'), frame(dns, hop=64), frame(dns, interface=10),
                                 frame(dns, router='2001:db8::1'), frame(dns, flags=socket.MSG_TRUNC), socket.timeout()]
        self.assertIsNone(ra.other_dns(self.net, False))
        s.sendto.assert_not_called()
        s.recvmsg.side_effect = [frame(dns, '2001:db8::2'), frame(dns, seconds=0), socket.timeout()]
        self.assertEqual(ra.other_dns(self.net, True), 0)
        s.sendto.assert_called_once_with(b'\x85' + bytes(7), ('ff02::2', 0, 0, 7))
        s.recvmsg.side_effect = [frame(dns, 'fe80::1'), frame(dns, router='fe80::5'), frame(dns, seconds=0), socket.timeout()]
        self.assertEqual(ra.other_dns(self.net, False), 2)
        make_socket.side_effect = PermissionError()
        self.assertIsNone(ra.other_dns(self.net, True))
