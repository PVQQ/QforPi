"""Resolver policies of old and new installations, and changes while running."""
import unittest
from unittest.mock import Mock, patch


class DualStack(unittest.TestCase):
    def test_upgrade_and_validation(self):
        from qforpi import config, Failure, store
        for mode in ('proxy', 'direct', 'block'):
            settings = store.State({'settings': {'ipv6': mode}}).settings
            self.assertEqual((settings['ipv6'], settings['proxyAAAA']), (mode, 'auto'))
        self.assertEqual(config.check({'remote': '2606:4700:4700:0::1111'})['remote'], '2606:4700:4700::1111')
        for address in ('::1', '::', 'ff02::1', '::ffff:127.0.0.1', 'fe80::1', 'fe80::1%eth0', '2001::1%eth0', config.OWN6):
            for key in ('local', 'remote'):
                with self.assertRaises(Failure, msg=address):
                    config.check({key: address})
        with self.assertRaises(Failure):
            config.check({'proxyAAAA': 'unknown'})

    def test_query_strategy(self):
        from qforpi import config, nodes
        node = nodes.parse('trojan://test@example.org:443')
        for policy in ('auto', 'ipv4', 'dual'):
            for mode in ('proxy', 'block', ''):
                for available in (True, False):
                    s = config.check({'proxyAAAA': policy, 'local': '2400:3200::1', 'remote': '2606:4700:4700::1111'})
                    c = config.build(node, s, '192.168.1.5', '/tmp', six=mode, node6=available)
                    servers = c['dns']['servers']
                    far = [d for d in servers if d['tag'] == 'foreign-dns']
                    dual = mode == 'proxy' and (policy == 'dual' or policy == 'auto' and available)
                    self.assertEqual([d['queryStrategy'] for d in far], ['UseIP' if dual else 'UseIPv4'] * 2)
                    self.assertEqual(far[1]['address'], 'tcp://[2606:4700:4700::1111]:53')
                    self.assertEqual(servers[1]['queryStrategy'], 'UseIP' if mode == 'proxy' else 'UseIPv4')
                    for name in config.ipv6_names():
                        self.assertEqual(any(i['tag'] == name for i in c['inbounds']), mode == 'proxy')

    def test_plain_gateway_forwards_ipv4_dns(self):
        from qforpi import rules, system
        net = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', 'x', '', [], False)
        self.assertEqual(rules.base(net, '2400:3200::1'), rules.base(net, net.router))
        self.assertIn('dnat ip to 192.168.1.1', rules.base(net, '2400:3200::1'))

    def test_loss_recovery_and_stale_results(self):
        from qforpi import service, store, system
        svc, state = service.Service(Mock(), 8866), store.State()
        net = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', 'x', 'fe80::1', ['2001:db8::5'], True)
        svc.settings, svc.mode6, svc.live = state.settings, 'proxy', {'id': 'new'}
        svc.dual = svc.node6 = True
        svc.core, svc.asked6 = Mock(turn=2), 1000
        svc.results6.extend([(Mock(), 2, svc.live, False), (svc.core, 1, svc.live, False),
                             (svc.core, 2, {'id': 'old'}, False)])
        with patch.object(svc, 'start_core') as restart, patch.object(svc, 'set_status'):
            svc.refresh_ipv6(state, net, 1001)
            self.assertFalse(svc.missed6)
            for seconds, ok in [(2, False), (3, True), (4, False), (5, False), (6, True)]:
                svc.results6.append((svc.core, 2, svc.live, ok))
                svc.refresh_ipv6(state, net, 1000 + seconds)
                if seconds <= 4:
                    restart.assert_not_called()
                    self.assertTrue(svc.node6)
                else:
                    self.assertEqual(svc.node6, ok)
                    self.assertEqual(restart.call_args.args[-1], ok)
                    svc.dual = ok
            self.assertEqual(restart.call_count, 2)

    def test_switch_does_not_serve_unverified_aaaa(self):
        from qforpi import config, service, store, system

        net = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', 'x', 'fe80::1', ['2001:db8::5'], True)
        for passes in (True, False):
            svc, state = service.Service(Mock(), 8866), store.State()
            state.settings.update(mode='global', dnsTCP=True)
            svc.net, svc.core, svc.rules, svc.dual = net, Mock(), ('live',), True
            svc.names, svc.write_rules, svc.set_status = Mock(), Mock(), Mock()
            policies = []

            def start(state, node, net, settings, mode, names, node6, *, lan6):
                svc.dual = config.proxy_aaaa(settings, mode, node6, lan6)
                policies.append(svc.dual)
                svc.core = Mock(dir='/test')

            with patch.object(svc, 'start_core', start), patch.object(system, 'widen'), \
                    patch.object(system, 'own_address', return_value=True), patch.object(system, 'policy_routes', return_value=True), \
                    patch.object(service.fetch, 'has_ipv6', return_value=passes):
                svc.launch(state, {}, net, 'new')
            self.assertEqual(policies, [False, True] if passes else [False])
            self.assertIs(svc.node6, passes)

    def test_dual_still_needs_lan_ipv6(self):
        from qforpi import config, service, store, system

        svc, state = service.Service(Mock(), 8866), store.State()
        state.settings['proxyAAAA'] = 'dual'
        net = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', 'x', 'fe80::1', ['2001:db8::5'], False)
        svc.settings, svc.mode6, svc.live = state.settings, 'proxy', {'id': 'node'}
        svc.last6 = svc.asked6 = 1000
        svc.node6, svc.dual, svc.looking6 = False, True, True

        def start(state, node, net, settings, mode, names, node6, *, lan6):
            svc.dual = config.proxy_aaaa(settings, mode, node6, lan6)

        with patch.object(svc, 'start_core', side_effect=start) as change, patch.object(svc, 'set_status'):
            svc.refresh_ipv6(state, net, 1010)
            change.assert_not_called()
            svc.refresh_ipv6(state, net, 1061)
            self.assertFalse(svc.dual)
            net.routed6 = True
            svc.refresh_ipv6(state, net, 1062)
            self.assertTrue(svc.dual)
            self.assertEqual(change.call_count, 2)

    def test_direct_only_rules_follow_forced_devices(self):
        from qforpi import service, store, system
        net = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', 'x', 'fe80::1', ['2001:db8::5'], True)
        svc = service.Service(Mock(), 8866)
        svc.mode6, svc.node6, svc.settings, svc.dns = 'proxy', False, store.State().settings, 'off'
        svc.settings.update(mode='custom', fallback='direct')
        mac = '02:00:00:00:00:01'
        with patch.object(system, 'replace', return_value='') as replace:
            for always in ([], [mac], []):
                svc.write_rules(net, set(), always, [])
                rules = replace.call_args.args[1]
                if always:
                    self.assertIn('ether saddr != ', rules)
                    self.assertIn('meta nfproto ipv6 meta l4proto tcp reject', rules)
                else:
                    self.assertEqual(svc.six, 'proxy')
                    self.assertNotIn('meta nfproto ipv6 meta l4proto tcp reject', rules)
