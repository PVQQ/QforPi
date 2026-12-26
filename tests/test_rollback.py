"""Panel settings under concurrent edits, loss of contact and service restarts."""
import json
import tempfile
import time
import unittest
from unittest.mock import Mock, patch


class NetworkChanges(unittest.TestCase):
    def setUp(self):
        from qforpi import Failure, api, nodes, service, store
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for target, name in ((store, 'HOME'), (service, 'RUN')):
            change = patch.object(target, name, temp.name)
            change.start()
            self.addCleanup(change.stop)
        self.error, self.disk = Failure, store.Store
        self.store = store.Store()
        s = self.store.read()
        s.manual = [nodes.parse('trojan://x@example.org:443'), nodes.parse('trojan://y@example.org:8443')]
        s.choose(s.manual[0])
        s.enabled = True
        self.store.save(s)
        self.svc = service.Service(self.store, 8866)
        self.svc.status, self.svc.live = 'running', s.node
        self.api = api.Api(self.svc)
        self.old = self.ask('state')

    def ask(self, action, **data):
        return self.api.call(dict(action=action, **data))

    def change(self, **opts):
        return self.ask('apply', options={**self.old['options'], **opts},
                        revision=self.old['optionsRevision'], guard=True)

    def test_stale_writes(self):
        self.assertIsNone(self.old['rollback'])
        options = {**self.old['options'], 'remote': '8.8.8.8'}
        # Legacy calls still save directly, and the version survives restarts.
        now = self.ask('apply', options=options)
        self.assertIsNone(now['rollback'])
        self.assertEqual(now['optionsRevision'], self.disk().read().revision())
        self.assertNotEqual(now['optionsRevision'], self.old['optionsRevision'])
        for action in ('start', 'apply', 'geo', 'resetGeo'):
            with self.assertRaisesRegex(self.error, 'conflict'):
                self.ask(action, revision=self.old['optionsRevision'], options=self.old['options'])
        self.assertEqual(self.ask('state')['options'], options)

    def test_rechecks_inside_lock(self):
        def other_write(*_):
            with self.store.lock:
                s = self.store.read()
                s.settings['local'] = '8.8.8.8'
                self.store.save(s)
        with patch.object(self.api, 'ask_xray', side_effect=other_write):
            with self.assertRaisesRegex(self.error, 'conflict'):
                self.change(selected=self.store.read().manual[1]['id'])
        self.assertEqual(self.store.read().settings['local'], '8.8.8.8')
        self.assertIsNone(self.store.trial)

    def test_late_geo_download(self):
        def update(*_):
            self.ask('apply', options={**self.old['options'], 'geositeURL': 'https://example.org/rules'})
        with patch('qforpi.updates.fetch_rules', side_effect=update), patch('qforpi.updates.store_rules') as save:
            with self.assertRaisesRegex(self.error, 'conflict'):
                self.ask('geo', options={}, revision=self.old['optionsRevision'])
            save.assert_not_called()
        self.assertEqual(self.store.read().settings['geositeURL'], 'https://example.org/rules')

    def test_selective_guard(self):
        self.assertIsNone(self.change()['rollback'])
        self.assertIsNone(self.change(boot=False, nodesEvery=1, geoEvery=3, hour=8, fetch='proxy')['rollback'])
        self.svc.status = 'off'
        self.old = self.ask('stop')
        with patch('qforpi.core.refuses', return_value=''):
            self.assertIsNone(self.change(udp=False)['rollback'])
        self.assertFalse(self.disk().read().settings['udp'])

    def test_confirm(self):
        result = self.change(mode='global')
        trial = result['rollback']
        self.assertTrue(0 < trial['seconds'] <= 90)
        self.assertEqual(result['options']['mode'], 'global')
        self.assertEqual(self.store.look().trial.id, trial['id'])
        with self.assertRaisesRegex(self.error, 'conflict'):
            self.ask('confirmSettings', id='other')
        with self.assertRaisesRegex(self.error, 'rollbackNotReady'):
            self.ask('confirmSettings', id=trial['id'])
        self.svc.done = self.svc.asked
        self.svc.status = 'waiting'
        with self.assertRaisesRegex(self.error, 'rollbackNotReady'):
            self.ask('confirmSettings', id=trial['id'])
        self.svc.status = 'running'
        now = self.ask('confirmSettings', id=trial['id'])
        self.assertIsNone(now['rollback'])
        self.assertEqual(now['optionsRevision'], result['optionsRevision'])
        self.assertEqual(self.disk().read().settings, result['options'])
        with self.assertRaisesRegex(self.error, 'conflict'):
            self.ask('revertSettings', id=trial['id'])

    def test_restart_and_backup_use_confirmed_options(self):
        self.change(proxyAAAA='ipv4')
        self.assertEqual(self.disk().look().settings, self.old['options'])
        backup = self.ask('backup')['data']
        self.assertEqual(backup['settings'], self.old['options'])
        self.assertNotIn('trial', backup)
        self.assertNotIn(self.store.trial.id, json.dumps(backup))
        from qforpi import store
        self.assertIsNone(store.from_backup({**backup, 'trial': {'id': 'fake'}}).trial)

    def test_revert_and_reapply(self):
        trial = self.change(ipv6='block')['rollback']
        pending = self.store.read()
        with self.assertRaisesRegex(self.error, 'conflict'):
            self.ask('revertSettings', id='')
        with self.assertRaisesRegex(self.error, 'rollbackPending'):
            self.ask('use', id=self.store.read().manual[1]['id'])
        with self.assertRaisesRegex(self.error, 'rollbackPending'):
            self.store.put(self.store.read(committed=True))
        reverted = self.ask('revertSettings', id=trial['id'])
        self.assertEqual(reverted['optionsRevision'], self.old['optionsRevision'])
        self.assertIsNone(reverted['rollback'])
        with self.assertRaisesRegex(self.error, 'rollbackPending'):
            self.store.save(pending)
        second = self.change(quic=True)['rollback']
        pending.trial.until = 0
        self.svc.expire_settings(pending.trial)
        self.assertEqual(self.ask('state')['rollback']['id'], second['id'])

    def test_expiration_without_a_browser(self):
        self.change(local='8.8.8.8')
        self.store.trial.until = 0
        # Run a service tick with the cable out, no API or clock synchronization.
        self.svc.stale, self.svc.looked = False, time.monotonic()
        self.svc.tick()
        self.assertIsNone(self.store.trial)
        self.assertEqual(self.store.look().settings, self.old['options'])
        self.assertTrue(self.store.look().enabled)

    def test_expired_cannot_be_confirmed(self):
        trial = self.change(strict='always')['rollback']
        self.svc.done = self.svc.asked
        self.store.trial.until = time.monotonic() - 1
        with self.assertRaisesRegex(self.error, 'conflict'):
            self.ask('confirmSettings', id=trial['id'])
        self.assertEqual(self.store.look().settings, self.old['options'])

    def test_stop_also_reverts(self):
        trial = self.change(remote='2001:db8::53')['rollback']
        self.svc.status = 'off'
        now = self.ask('stop')
        self.assertFalse(now['enabled'])
        self.assertIsNone(now['rollback'])
        self.assertFalse(self.disk().read().enabled)
        self.assertEqual(self.disk().read().settings, self.old['options'])
        with self.assertRaisesRegex(self.error, 'conflict'):
            self.ask('revertSettings', id=trial['id'])
        self.assertFalse(self.store.read().enabled)

    def test_failed_confirmation_still_reverts(self):
        trial = self.change(keepDNS=True)['rollback']
        self.svc.done = self.svc.asked
        with patch('qforpi.store.write_file', side_effect=self.error('disk')):
            with self.assertRaisesRegex(self.error, 'disk'):
                self.ask('confirmSettings', id=trial['id'])
            self.assertIsNotNone(self.store.trial)
            self.ask('revertSettings', id=trial['id'])
        self.assertEqual(self.disk().read().settings, self.old['options'])

    def test_optional_ipv6(self):
        node = self.store.read().node
        probe = self.svc.failover.probe = Mock(return_value=[20])
        self.assertEqual(self.ask('test', id=node['id']), {'ms': 20})
        self.assertFalse(probe.call_args.kwargs)
        test = lambda: self.ask('test', id=node['id'], ipv6=True)
        self.assertEqual(test(), {'ms': 20, 'ipv6': False})
        probe.return_value = [0]
        self.assertEqual(test(), {'ms': 0, 'ipv6': None})

        def pass_both(items, state, ipv6):
            ipv6.add(items[0]['id'])
            return [19]
        probe.side_effect = pass_both
        self.assertEqual(test(), {'ms': 19, 'ipv6': True})
        with patch('qforpi.nodes.shares_connection', return_value=True):
            self.assertIsNone(test()['ipv6'])

    def test_checks_discard_late_success(self):
        from qforpi import system
        self.svc.net = system.Net('eth0', '192.168.1.5', 24, '192.168.1.1', '00:11:22:33:44:55', '', [], False)
        self.svc.socket = Mock(return_value='/example/socket')
        with patch('qforpi.fetch.check', side_effect=lambda *_: setattr(self.svc, 'status', 'off') or (12, 204, 'TLS')):
            with self.assertRaisesRegex(self.error, 'ipv6Changed'):
                self.ask('check')
        self.svc.status = 'running'
        with patch('qforpi.fetch.udp_dns', return_value=b''), patch('qforpi.fetch.addresses',
                side_effect=lambda *_: setattr(self.svc, 'live', None) or ['192.0.2.5']):
            with self.assertRaisesRegex(self.error, 'ipv6Changed'):
                self.ask('dnsCheck')

    def test_stop_changes_revision(self):
        self.svc.status = 'off'
        self.ask('stop')
        with self.assertRaisesRegex(self.error, 'conflict'):
            self.change(mode='global')
        self.assertEqual(self.disk().read().settings['mode'], 'split')

    def test_guard_on_reconnect(self):
        self.svc.status = 'waiting'
        self.assertTrue(self.change(mode='global')['rollback'])
        self.assertEqual(self.disk().read().settings['mode'], 'split')

    def test_dhcp_failure_must_be_able_to_undo(self):
        def during_start():
            with self.assertRaisesRegex(self.error, 'busy'):
                self.change(mode='global')
            self.svc.dhcp.error = 'dhcpOther'
        with patch('qforpi.dhcp.check', return_value={'on': True, 'from': '', 'to': ''}), patch('qforpi.dhcp.ready'), \
                patch.object(self.svc, 'changed', side_effect=during_start):
            with self.assertRaisesRegex(self.error, 'dhcpOther'):
                self.ask('dhcp', on=True)
        self.assertFalse(self.disk().read().dhcp['on'])
        self.assertFalse(self.api.dhcp_change.locked())
        self.assertIsNone(self.store.trial)

    def test_automatic_updates_cannot_install_during_trial(self):
        from qforpi import updates
        def stage(*_):
            self.change(mode='global')
            return {}
        with patch.object(updates, 'tried', {}), patch.object(updates, 'due', return_value=True), \
                patch.object(updates, 'fetch_rules', side_effect=stage) as download, patch.object(updates, 'store_rules') as save:
            updates.automatic(self.svc)
            updates.automatic(self.svc)
            self.assertEqual(download.call_count, 1)
            save.assert_not_called()

    def test_builtin_geo_reset_wins_over_download(self):
        from qforpi import updates
        for manual in (True, False):
            state = self.store.read()
            state.geo = 'a'
            self.store.save(state)
            def reset(*_):
                self.ask('resetGeo', revision=state.revision())
                return {}
            with patch.object(updates, 'tried', {}), patch.object(updates, 'due', return_value=True), \
                    patch.object(updates, 'fetch_rules', side_effect=reset), patch.object(updates, 'store_rules') as install:
                if manual:
                    with self.assertRaisesRegex(self.error, 'conflict'):
                        self.ask('geo', options={}, revision=state.revision())
                else:
                    updates.automatic(self.svc)
                install.assert_not_called()
                self.assertFalse(self.store.read().geo)
