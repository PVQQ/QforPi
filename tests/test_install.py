"""Run the installer's checks and swap in a temporary tree without root or a network."""
import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class Installer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for name in ('opt/qforpi/new', 'run/qforpi', 'run/systemd/system', 'etc/qforpi', 'etc/systemd/system', 'usr/local/bin', 'var/tmp'):
            (root / name).mkdir(parents=True)
        self.app = root / 'opt/qforpi'
        self.status = root / 'run/qforpi/status'
        self.status.write_text('running')
        self.command = root / 'usr/local/bin/qforpi'
        self.command.write_text('old command')
        for path, version in ((self.app, 'old'), (self.app / 'new', 'new')):
            for part in ('qforpi', 'systemd', 'rules', 'bin', 'web'):
                (path / part).mkdir()
            for part in ('VERSION', 'install.sh', 'LICENSE', 'NOTICE', 'systemd/qforpi.service'):
                (path / part).write_text(version)
        (root / 'etc/qforpi/auth.json').write_text('existing')

    def install(self, *args, result='running'):
        text = (Path(__file__).resolve().parents[1] / 'install.sh').read_text()
        # The new files are already in place. Skip downloads and system preparation.
        checks = text[:text.index("ID=''")] + 'ID=debian\n'
        script = checks + text[text.index('missing=()'):text.index('get() { curl')] + 'new=$DIR/new\n' + text[text.index('if [ -f "$CONF/qforpi.conf" ]; then cp'):]
        for path in ('/opt/qforpi', '/etc/qforpi', '/run/', '/etc/systemd/', '/usr/local/bin/', '/var/tmp/'):
            script = script.replace(path, '$ROOT' + path)
        stubs = r'''
id() { echo 0; }
apt-get() { return 1; }
ip() { echo "default via 192.168.1.1 src 192.168.1.5"; }
nft() { echo "$*" >>"$ROOT/nft"; }
sync() { :; }
sleep() {
    if [ "$1" = 0.1 ] && [ "$RESULT" = writing ]; then echo running >"$ROOT/run/qforpi/status"; fi
}
journalctl() { :; }
curl() {
    if [ "$RESULT" = stale ] && [ "$(cat "$DIR/VERSION")" = new ]; then return 1; fi
    echo 'Server: QforPi'
}
systemctl() {
    case "$1" in
        is-active) return 3;;
        show)
            if [ "$RESULT" = query_failed ]; then return 1; fi
            if [ "$RESULT" = inactive ]; then echo inactive; else echo active; fi;;
        stop) [ "$RESULT" != stuck ];;
        restart)
            if [ "$(cat "$DIR/VERSION")" = old ]; then
                if [ "$RESULT" != stale ]; then echo running >"$ROOT/run/qforpi/status"; fi
            elif [ "$RESULT" = stale ]; then echo running >"$ROOT/run/qforpi/status"
            elif [ "$RESULT" = writing ] || [ "$RESULT" = query_failed ]; then echo firewall >"$ROOT/run/qforpi/status"
            elif [ "$RESULT" = inactive ]; then echo off >"$ROOT/run/qforpi/status"
            elif [ "$RESULT" != missing ]; then echo "$RESULT" >"$ROOT/run/qforpi/status"; fi;;
    esac
}
'''
        env = {**os.environ, 'ROOT': str(self.root), 'QFORPI_STATUS': str(self.root / 'result'), 'RESULT': result}
        return subprocess.run(['bash', '-s', '--', *args], input=stubs + script, env=env, text=True, capture_output=True, timeout=15)

    def test_check_during_upgrade(self):
        hold = self.root / 'run/qforpi/hold'
        hold.touch()
        with (self.root / 'run/qforpi-install.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            p = self.install('--check')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(hold.exists())
        self.assertTrue((self.app / 'new/VERSION').exists())
        self.assertFalse((self.root / 'result').exists())
        self.assertEqual((self.root / 'nft').read_text().splitlines(), ['-c -f -'])

    def check_rollback(self, result):
        p = self.install('--upgrade', result=result)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertEqual((self.root / 'result').read_text().strip(), 'upgradeFailed')
        self.assertEqual((self.app / 'VERSION').read_text(), 'old')
        self.assertEqual(self.command.read_text(), 'old command')
        self.assertEqual(self.status.read_text().strip(), 'running')

    def test_panel_alone_cannot_confirm_an_upgrade(self):
        self.check_rollback('firewall')

    def test_stale_status_cannot_confirm_an_upgrade(self):
        self.check_rollback('missing')

    def test_status_being_written(self):
        self.status.write_text('')
        self.check_rollback('writing')

    def test_failed_query_leaves_the_running_service_alone(self):
        p = self.install('--upgrade', result='query_failed')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('无法查询原来的服务状态', p.stderr)
        self.assertEqual((self.app / 'VERSION').read_text(), 'old')
        self.assertEqual(self.status.read_text().strip(), 'running')

    def test_inactive_service_may_have_an_old_status(self):
        p = self.install('--upgrade', result='inactive')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.app / 'VERSION').read_text(), 'new')

    def test_rollback_needs_its_own_status(self):
        p = self.install('--upgrade', result='stale')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('旧版本也没能恢复运行', p.stderr)
        self.assertNotIn('已换回原来的版本和设置', p.stderr)

    def test_stop_failure_does_not_restore_an_unrelated_backup(self):
        (self.app / 'old/qforpi').mkdir(parents=True)
        (self.app / 'old/VERSION').write_text('unrelated')
        p = self.install('--upgrade', result='stuck')
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual((self.app / 'VERSION').read_text(), 'old')
        self.assertEqual(self.command.read_text(), 'old command')

    def test_running_proxy(self):
        p = self.install('--upgrade')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.root / 'result').read_text().strip(), 'upgradeDone')
        self.assertEqual((self.app / 'VERSION').read_text(), 'new')

    def test_proxy_was_off(self):
        self.status.write_text('off')
        p = self.install('--upgrade', result='off')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.app / 'VERSION').read_text(), 'new')
