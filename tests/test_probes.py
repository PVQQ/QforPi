"""IPv6 checks on the local sockets and selection of standby nodes."""
import contextlib
import ipaddress
import socket
import struct
import threading
import time
import unittest
from unittest.mock import Mock, patch


def response(query, address='192.0.2.1'):
    data = ipaddress.ip_address(address).packed
    answer = b'\xc0\x0c' + query[-4:] + struct.pack('!IH', 60, len(data)) + data
    return query[:2] + b'\x81\x80\0\1\0\1\0\0\0\0' + query[12:] + answer


class Sockets(unittest.TestCase):
    def setUp(self):
        self.sockets = []

    def probe(self, wait=1):
        from qforpi import fetch

        with patch.object(socket, 'socket', side_effect=self.sockets + [FileNotFoundError()]):
            return fetch.has_ipv6('/test/check6', wait)

    def server(self, suffix, answer=None):
        # Stand in for the local connect only. Use real Unix sockets for the I/O.
        client, peer = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(peer.close)
        local = Mock(wraps=client, connect=Mock())
        self.addCleanup(local.connect.assert_called_once_with, '/test/check6' + suffix)
        self.sockets.append(contextlib.nullcontext(local))
        if not answer:
            return  # Xray accepted, but the server is silent.

        def serve():
            with peer.makefile('rb') as stream:
                question = stream.read(int.from_bytes(stream.read(2), 'big'))
            data = answer(question)
            frame = len(data).to_bytes(2, 'big') + data
            peer.sendall(frame[:1])
            peer.sendall(frame[1:])
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)

    def test_secondary_replies_while_first_is_silent(self):
        self.server('')
        self.server('-1', response)
        self.assertTrue(self.probe())

    def test_primary_alone(self):
        self.server('', response)
        self.assertTrue(self.probe())

    def test_ignore_wrong_id_and_wrong_question(self):
        self.server('', lambda q: response(bytes([q[0] ^ 1]) + q[1:]))
        self.server('-1', lambda q: response(q.replace(b'www', b'zzz')))
        self.assertFalse(self.probe())

    def test_silent_listeners_time_out(self):
        self.server('')
        self.server('-1')
        start = time.monotonic()
        self.assertFalse(self.probe(wait=0.05))
        self.assertLess(time.monotonic() - start, 0.5)

    def test_lookups_over_ipv6(self):
        from qforpi import fetch

        try:
            s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            self.addCleanup(s.close)
            s.bind(('::1', 0))
        except OSError:
            self.skipTest('IPv6 loopback unavailable')

        def serve():
            for _ in range(2):
                query, peer = s.recvfrom(512)
                s.sendto(response(query, '192.0.2.7' if query[-3] == 1 else '2001:db8::7'), peer)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        found = list(fetch.lookups(['n.example.com'], '::1', port=s.getsockname()[1]))
        self.assertEqual(found, [('n.example.com', ['192.0.2.7', '2001:db8::7'], 60)])


class Candidates(unittest.TestCase):
    def setUp(self):
        from qforpi import failover, nodes, store

        state = self.state = store.State()
        state.manual = self.items = [nodes.parse('trojan://test@n%d.example.com:443' % i) for i in range(5)]
        state.choose(self.items[0])
        state.settings.update(failover=True, proxyAAAA='auto')
        svc = self.svc = Mock(mode6='proxy', node6=False, live=state.node, asked=1, settings=state.settings, dns='tcp')
        svc.store.read.return_value = state
        svc.live_id.side_effect = lambda: svc.live['id']
        self.watch = failover.Failover(svc)
        self.watch.reachable = Mock(return_value=False)

    def test_only_working_nodes_get_both_ipv6_tests_through_the_same_outbound(self):
        from qforpi import Failure, config, core, fetch

        batch = self.items[:2]
        self.assertEqual(len(config.build_probe(batch, '/test')['inbounds']), 2)
        running = Mock(dir='/test')

        def start(build, assets):
            running.config = build(running.dir)
            return running

        def https(path, limit):
            if path == '/test/0':
                raise Failure('check')
            return 31, 204, 'TLSv1.3'
        ipv6 = set()
        with patch.object(core, 'Core', start), patch.object(fetch, 'check', https), patch.object(fetch, 'has_ipv6', return_value=True) as check:
            self.assertEqual(core.probe(batch, {}, '::1', ipv6=ipv6), [0, 31])
        check.assert_called_once_with('/test/1-6')
        self.assertEqual(ipv6, {batch[1]['id']})
        running.stop.assert_called_once()
        routes = {r['outboundTag']: r['inboundTag'] for r in running.config['routing']['rules']}
        self.assertEqual(routes, {'direct': ['local-dns'], '0': ['0', '0-6', '0-6-1'], '1': ['1', '1-6', '1-6-1']})
        for tag in ('0', '1'):
            checks = [c['settings'] for c in running.config['inbounds'] if c['tag'] in routes[tag][1:]]
            self.assertEqual(checks, [dict(address=a, port=53, network='tcp') for a in config.V6_PROBES])

    @patch('qforpi.core.probe_width', return_value=4)
    def test_first_working_batch_wins_in_page_order(self, width):
        from qforpi import core

        for mode, policy, dual, chosen in [('proxy', 'auto', [2, 3], 2), ('proxy', 'dual', [2, 3], 2),
                                             ('proxy', 'auto', [], 1), ('proxy', 'ipv4', None, 1),
                                             ('block', 'auto', None, 1), ('', 'dual', None, 1)]:
            with self.subTest(mode=mode, policy=policy, dual=dual):
                self.watch.reset()
                self.svc.mode6 = mode
                self.state.settings['proxyAAAA'] = policy

                def probe(items, pins, dns, ipv6, remote):
                    self.assertEqual(items, self.items[:4])
                    self.assertEqual(ipv6, None if dual is None else set())
                    self.assertEqual(remote, '')
                    if dual:
                        ipv6.update(items[i]['id'] for i in dual)
                    return [0, 55, 99, 1]
                with patch.object(core, 'probe', probe):
                    self.watch.look_after(self.state, self.svc.have)
                self.assertEqual(self.watch.wanted(self.state), self.items[chosen])

    def test_do_not_take_away_live_session_in_a_batch(self):
        from qforpi import Failure, core, fetch

        active = self.svc.live = {'type': 'wireguard', 'id': 'g1:same'}
        duplicate = dict(active, id='g2:same')
        self.svc.socket.return_value = '/live/check'
        with patch.object(fetch, 'check', side_effect=Failure('check')) as check, patch.object(core, 'probe', return_value=[33]) as probe:
            self.assertEqual(self.watch.probe([active, self.items[1], duplicate], self.state), [0, 33, 0])
        check.assert_called_once_with('/live/check', 6)
        self.assertEqual(probe.call_args.args[0], self.items[1:2])

    def test_recovered_live_node_wins_even_if_only_the_backup_has_ipv6(self):
        def probe(batch, state, ipv6, check_dns):
            ipv6.add(batch[1]['id'])
            return [100, 1]
        self.watch.probe = probe
        self.watch.reachable.side_effect = [False, True]
        self.watch.look_after(self.state, self.svc.have)
        self.assertIsNone(self.watch.standby)
        self.svc.record.assert_not_called()

    def test_hot_return_to_chosen_node_rechecks_ipv6(self):
        from qforpi import core, failover

        self.svc.live = self.items[1]
        self.watch.standby = {'node': self.items[1], 'for': self.items[0]['id']}
        self.watch.steady = failover.STEADY - 1
        self.watch.reachable.return_value = True
        with patch.object(core, 'probe', return_value=[80]):
            self.watch.look_after(self.state, self.svc.have)
        self.assertIsNone(self.watch.standby)
        self.assertEqual(self.svc.live, self.items[0])
        self.svc.core.switch.assert_called_once()
        self.svc.ask_ipv6_again.assert_called_once()

    def test_return_does_not_reuse_the_other_nodes_policy(self):
        from qforpi import failover

        for was_dual in (True, False):
            self.svc.live, self.svc.node6, self.svc.have = self.items[1], was_dual, 'standby'
            self.watch.standby = {'node': self.items[1], 'for': self.items[0]['id']}
            self.watch.steady = failover.STEADY - 1

            def probe(batch, state, ipv6, check_dns):
                self.assertIsInstance(ipv6, set)
                if not was_dual:
                    ipv6.add(state.node['id'])
                return [80]
            self.watch.probe = probe
            self.watch.come_back(self.state, lambda: True)
            self.svc.core.switch.assert_not_called()
            self.assertIsNone(self.svc.have)
            self.assertIsNone(self.watch.standby)

    def test_live_check_requires_the_selected_ipv6_resolver_only_when_used(self):
        from qforpi import failover, fetch

        self.svc.mode6 = ''
        self.svc.socket.side_effect = lambda name: '/live/' + name
        self.state.settings.update(remote='2001:db8::53', proxyAAAA='ipv4')
        watch = failover.Failover(self.svc)
        with patch.object(fetch, 'check', return_value=(9, 204, 'TLSv1.3')), patch.object(fetch, 'tcp_dns', return_value=False) as dns:
            self.assertFalse(watch.reachable())
            self.assertEqual(dns.call_count, failover.TRIES)
            dns.assert_called_with('/live/check-remote')
            dns.reset_mock()
            self.state.settings.update(mode='custom', fallback='direct', proxy='')
            self.assertTrue(watch.reachable())
            self.state.settings.update(mode='split', remote='1.1.1.1')
            self.assertTrue(watch.reachable())
            dns.assert_not_called()

    @patch('qforpi.core.probe_width', return_value=2)
    def test_search_continues_until_the_selected_ipv6_resolver_answers(self, width):
        from qforpi import core, fetch

        remote = '2001:db8::53'
        self.state.settings['remote'] = remote

        def start(build, assets):
            path = '/batch%d' % len(batches)
            conf = build(path)
            batches.append(conf)
            return Mock(dir=path, config=conf)

        for mode, policy, works in [('', 'ipv4', True), ('block', 'auto', True), ('proxy', 'auto', True), ('proxy', 'dual', False)]:
            with self.subTest(mode=mode, policy=policy, works=works):
                self.watch.reset()
                self.svc.mode6 = mode
                self.state.settings['proxyAAAA'] = policy
                batches = []
                dns = lambda path: works and path == '/batch1/1-remote'
                with patch.object(core, 'Core', start), patch.object(fetch, 'check', return_value=(11, 204, 'TLSv1.3')), \
                        patch.object(fetch, 'tcp_dns', dns), patch.object(fetch, 'has_ipv6') as general:
                    self.watch.look_after(self.state, self.svc.have)
                self.assertEqual(self.watch.wanted(self.state), self.items[3 if works else 0])
                self.assertEqual(len(batches), 2 if works else 3)
                if mode == 'proxy' and works:
                    general.assert_called_once_with('/batch1/1-6')
                else:
                    general.assert_not_called()
                for conf in batches:
                    checks = [c for c in conf['inbounds'] if c['tag'].endswith('-remote')]
                    self.assertEqual(len(checks), len(conf['outbounds']) - 1)
                    for c in checks:
                        self.assertEqual(c['settings'], dict(address=remote, port=53, network='tcp'))
                        rule = next(r for r in conf['routing']['rules'] if c['tag'] in r['inboundTag'])
                        self.assertEqual(rule['outboundTag'] + '-remote', c['tag'])

    @patch('qforpi.core.probe_width', return_value=3)
    def test_private_dns_is_not_a_public_ipv6_probe(self, width):
        from qforpi import core, fetch

        start = lambda build, assets: Mock(dir='/test', config=build('/test'))
        for remote, chosen in [('fd00::53', 2), ('2606:4700:4700::1111', 1)]:
            self.state.settings['remote'] = remote
            self.watch.reset()
            with patch.object(core, 'Core', start), patch.object(fetch, 'check', return_value=(9, 204, 'TLSv1.3')), \
                    patch.object(fetch, 'tcp_dns', side_effect=lambda path: path != '/test/0-remote'), \
                    patch.object(fetch, 'has_ipv6', side_effect=lambda path: path == '/test/2-6') as general:
                self.watch.look_after(self.state, self.svc.have)
                self.assertEqual(self.watch.wanted(self.state), self.items[chosen])
                self.assertEqual(general.call_count, 2 if chosen == 2 else 0)

    def test_unreachable_ipv6_resolver_breaks_the_recovery_streak(self):
        from qforpi import core, failover, fetch

        self.svc.live, self.svc.mode6 = self.items[1], ''
        self.watch.standby = {'node': self.svc.live, 'for': self.items[0]['id']}
        self.watch.steady = failover.STEADY - 1
        self.state.settings.update(remote='2001:db8::53', proxyAAAA='ipv4')
        start = lambda build, assets: Mock(dir='/test', config=build('/test'))
        with patch.object(core, 'Core', start), patch.object(fetch, 'check', return_value=(9, 204, 'TLSv1.3')), \
                patch.object(fetch, 'tcp_dns', return_value=False) as dns:
            self.watch.come_back(self.state, lambda: True)
            dns.assert_called_once_with('/test/0-remote')
            self.assertEqual(self.watch.probe([self.state.node], self.state), [9])  # Manual test.
            self.assertEqual(dns.call_count, 1)
        self.assertEqual(self.watch.steady, 0)
        self.assertEqual(self.watch.wanted(self.state), self.svc.live)
        self.svc.core.switch.assert_not_called()
