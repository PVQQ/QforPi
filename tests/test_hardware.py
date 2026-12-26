"""Simulated board readings, including systems without the firmware tools."""
import unittest
from unittest.mock import Mock, patch


class Hardware(unittest.TestCase):
    def setUp(self):
        # Let test_units set its directories during discovery before importing QforPi.
        from qforpi import health
        self.health = health
        health.hardware.cache_clear()
        self.addCleanup(health.hardware.cache_clear)
        self.addCleanup(setattr, health, 'seen', health.seen)
        health.seen = 0

    def test_boards(self):
        h = self.health
        for model, path, page, features, aes, pmull in (
                ('Raspberry Pi 5 Model B Rev 1.0', '/proc/device-tree/model', 16384, 'fp asimd aes pmull', True, True),
                ('Raspberry Pi 4 Model B Rev 1.4', '/sys/firmware/devicetree/base/model', 4096, 'fp asimd crc32', False, False),
                ('Raspberry Pi Zero 2 W Rev 1.0', None, 4096, 'fp asimd', False, False)):
            with self.subTest(model=model):
                h.hardware.cache_clear()
                files = {'/proc/cpuinfo': 'Features\t: %s\nSerial : private\nModel : %s' % (features, 'other' if path else model)}
                if path:
                    files[path] = model + '\0'
                with patch.object(h.system, 'read', side_effect=lambda p: files.get(p, '')) as read, \
                        patch.object(h.os, 'uname', return_value=Mock(machine='aarch64')), patch.object(h.os, 'sysconf', return_value=page):
                    self.assertEqual(h.hardware(), {'model': model, 'machine': 'aarch64', 'pageSize': page, 'aes': aes, 'pmull': pmull})
                    read.reset_mock()
                    h.hardware()
                    read.assert_not_called()

    def test_do_not_guess_from_model_or_partial_feature_names(self):
        h = self.health
        files = {'/proc/device-tree/model': 'Raspberry Pi 5 Model B', '/proc/cpuinfo': 'Serial : private'}
        with patch.object(h.system, 'read', side_effect=lambda p: files.get(p, '')), patch.object(h.os, 'sysconf', side_effect=ValueError):
            board = h.hardware()
            self.assertIsNone(board['pageSize'])
            self.assertIsNone(board['aes'])
            self.assertIsNone(board['pmull'])
            files['/proc/cpuinfo'] = 'Features : aes pmull\nFeatures : aes pmull2'
            h.hardware.cache_clear()
            self.assertEqual((h.hardware()['aes'], h.hardware()['pmull']), (True, False))

    def test_current_and_past(self):
        h = self.health
        with patch.object(h, 'hardware', return_value={'model': 'Raspberry Pi 4 Model B'}), patch.object(h.shutil, 'which', return_value='vcgencmd'), \
                patch.object(h.system, 'run', side_effect=[(True, 'throttled=0x80003\n'), (True, 'throttled=0x0')]):
            first = h.look(h.Load())
            self.assertEqual((first['throttled'], first['undervoltage'], first['trouble'], first['before']),
                             (0x80003, True, ['power', 'slow'], ['hot']))
            second = h.look(h.Load())
            self.assertEqual((second['throttled'], second['undervoltage'], second['trouble'], second['before']),
                             (0, False, [], ['power', 'slow', 'hot']))

    def test_zero_has_no_low_voltage_detector(self):
        h = self.health
        with patch.object(h, 'hardware', return_value={'model': 'Raspberry Pi Zero 2 W Rev 1.0'}), patch.object(h, 'throttled', return_value=4):
            self.assertEqual(h.sample(), (4, None, ['slow'], ['slow']))

    def test_missing_sensors(self):
        h = self.health
        with patch.object(h.system, 'read', return_value=''), patch.object(h.shutil, 'which', return_value=None):
            status = h.look(h.Load())
            for key in ('throttled', 'undervoltage', 'temperature', 'uptime'):
                self.assertIsNone(status[key])
            self.assertIsNone(status['hardware']['model'])

    def test_voltage_only(self):
        h = self.health
        files = {'chip/name': 'rpi_volt'}
        with patch.object(h.glob, 'glob', return_value=['chip']), patch.object(h.system, 'read', side_effect=lambda p: files.get(p, '')), \
                patch.object(h.shutil, 'which', return_value='vcgencmd') as which, patch.object(h.system, 'run') as run:
            run.return_value = False, 'not permitted'
            files['chip/in0_lcrit_alarm'] = '1'
            self.assertEqual(h.sample(), (None, True, ['power'], ['power']))
            run.return_value = True, 'throttled=invalid'
            files['chip/in0_lcrit_alarm'] = '0'
            self.assertEqual(h.sample(), (None, False, [], ['power']))
            which.return_value = None
            for alarm in ('', 'invalid'):
                files['chip/in0_lcrit_alarm'] = alarm
                self.assertEqual(h.sample(), (None, None, [], ['power']))

    def test_report_uses_one_reading_and_no_cpu_identifiers(self):
        from qforpi import api, service, store
        h = self.health
        svc = service.Service(Mock(look=store.State), 8866)
        files = {'/proc/cpuinfo': 'Model : Raspberry Pi 5 Model B\nSerial : private\nFeatures : aes pmull private',
                 '/proc/uptime': '100.20 10.00'}
        with patch.object(h.system, 'read', side_effect=lambda p: files.get(p, '')), patch.object(h.os, 'sysconf', return_value=4096), \
                patch.object(h, 'throttled', return_value=0x40001) as sample, patch.object(h.system, 'tables', return_value=[]), \
                patch.object(h.system, 'learned', return_value={}):
            report = api.Api(svc).call({'action': 'report'})['report']
            sample.assert_called_once_with()
            self.assertNotIn('private', report)
            for part in ('model=Raspberry Pi 5 Model B', 'page_size=4096', 'aes=True pmull=True', 'throttled=0x40001',
                         'undervoltage=True warnings_now=power warnings_before=slow'):
                self.assertIn(part, report)
