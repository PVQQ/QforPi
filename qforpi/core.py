"""Runs Xray, as a user of its own that may do nothing but open the listeners."""
import collections
import contextlib
import json
import os
import pwd
import shutil
import subprocess
import tempfile
import threading
import time

from . import RUN, USER, XRAY, Failure, config, fetch
from .health import memory

CAPS = '-all,+net_admin,+net_bind_service'
# The transparent listeners need the first capability. The second lets replies to UDP
# carry the address and port that the client has asked.
GUARD = ['setpriv', '--reuid', USER, '--regid', USER, '--clear-groups', '--inh-caps', CAPS, '--ambient-caps', CAPS,
         '--bounding-set', CAPS]
SMALL_MEMORY = 1200 << 20  # Includes 1 GiB boards.


def owner():
    try:
        return pwd.getpwnam(USER).pw_uid
    except KeyError:
        raise Failure('core', 'user') from None


def thrift():
    """With little memory, have Xray collect its garbage earlier once it has taken a third
    of it. The limit is a soft one."""
    total = memory()[0]
    return {'GOMEMLIMIT': '%dMiB' % (total // 3 >> 20)} if 0 < total <= SMALL_MEMORY else {}


def environment(assets):
    # Config checks load the same rule files while the gateway may still be running.
    return {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'XRAY_LOCATION_ASSET': assets, **thrift()}


def listening(uid, port, name):
    """Whether a process of this user has the port open, in one of the tables."""
    for line in open('/proc/net/' + name, encoding='ascii').readlines()[1:]:
        f = line.split()
        if f[1].endswith(':%04X' % port) and int(f[7]) == uid and (name.startswith('udp') or f[3] == '0A'):
            return True
    return False


class Core:
    """One Xray process. build gets the folder for its sockets and returns the config."""

    def __init__(self, build, assets, ended=None, closing=None):
        self.ended, self.closing = ended, closing
        uid = owner()
        self.dir = tempfile.mkdtemp(prefix='x-', dir=RUN)
        os.chown(self.dir, uid, -1)
        self.output = collections.deque(maxlen=20)
        self.process = None
        self.turn, self.spare = 1, []
        try:
            self.config = build(self.dir)
            self.process = subprocess.Popen([*GUARD, XRAY, 'run', '-config', 'stdin:'], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment(assets), cwd='/')
            self.reader = threading.Thread(target=self.drain, daemon=True)
            self.reader.start()
            self.process.stdin.write(json.dumps(self.config).encode())
            self.process.stdin.close()
        except OSError:
            self.stop()
            raise Failure('core', self.error()) from None
        except BaseException:
            self.stop()
            raise

    def drain(self):
        for line in self.process.stdout:
            self.output.append(line.decode('utf8', 'replace').strip())
        # The output closes a moment before the process is gone.
        self.process.wait()
        if self.ended:
            self.ended()

    @property
    def alive(self):
        return self.process is not None and self.process.poll() is None

    def error(self):
        """The reason that Xray gave for ending, which is its last line."""
        if self.process and self.process.poll() is not None:
            self.reader.join(1)
        lines = [line for line in self.output if 'Failed' in line or 'failed' in line]
        return (lines or list(self.output) or [''])[-1][-300:]

    def wait(self, names, ports=(), limit=40):
        """Wait for the listeners. ports has pairs of a port and its table in /proc."""
        uid, end = owner(), time.monotonic() + limit
        while True:
            if not self.alive:
                raise Failure('core', self.error())
            if all(os.path.exists('%s/%s' % (self.dir, n)) for n in names) and all(listening(uid, p, t) for p, t in ports):
                # A file appears a moment before its socket listens.
                time.sleep(0.03)
                return
            if time.monotonic() > end:
                raise Failure('timeout')
            if self.closing and self.closing.is_set():
                raise Failure('service')
            time.sleep(0.05)

    def stop(self):
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process.stdout.close() if not self.reader.is_alive() else None
        shutil.rmtree(self.dir, ignore_errors=True)

    def ask(self, command, *args, data=None):
        try:
            p = subprocess.run([XRAY, 'api', command, '--server=unix:%s/api' % self.dir, *args], input=data,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return p.returncode == 0

    def switch(self, make):
        """Send new connections to another node. Those that exist stay with the old one
        until they end, or until the next switch. make returns the outbounds for a turn."""
        turn, new = self.turn + 1, make(self.turn + 1)
        tags = [o['tag'] for o in new]
        now = [t for t in (o['tag'] for o in self.config['outbounds']) if config.group(t)]
        if [config.group(t) for t in tags] != [config.group(t) for t in now]:
            return False
        if self.spare and not self.ask('rmo', *self.spare):
            return False
        # Xray closes the connections of an outbound that it removes.
        self.spare = ['%s.%d' % (config.group(t), self.turn) for t in now]
        self.turn = turn
        return self.ask('ado', 'stdin:', data=json.dumps({'outbounds': new})) and all(self.ask('bo', '-b', config.group(t), t) for t in tags)


def accepts(n):
    return not refuses(n)


def refuses(n):
    """Whether Xray takes a node. Return its complaint, or nothing."""
    return test(config.build_probe([n], '/tmp'))


def test(conf, assets='', xray=XRAY):
    """Whether Xray accepts a config. Return its complaint, or nothing."""
    try:
        p = subprocess.run([*GUARD, xray, 'run', '-test', '-config', 'stdin:'], input=json.dumps(conf), text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment(assets), timeout=60, cwd='/')
    except (OSError, subprocess.TimeoutExpired):
        return 'xray'
    return '' if p.returncode == 0 else (p.stdout.strip().splitlines() or ['xray'])[-1][-300:]


# One more core takes the memory of the first, so never run two of them.
probing = threading.Lock()


def probe_width():
    """Each node adds listeners, an outbound and a thread. Allow two per available
    CPU as the threads also wait on the network. Halve the usual cap on small boards."""
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    return min(2 * max(1, cpus), 4 if 0 < memory()[0] <= SMALL_MEMORY else 8)


def probe(items, pins, dns, limit=6, ipv6=None, remote=''):
    """Open a page through each node at the same time. Return the milliseconds that
    took, or 0 if the page or a required remote resolver was unreachable. If given
    a set, add the IDs that also pass the general IPv6 test."""
    if not probing.acquire(timeout=20):
        raise Failure('busy')
    try:
        try:
            return run_probe(items, pins, dns, limit, ipv6, remote)
        except Failure:
            # One node that Xray refuses must not hide the others.
            if len(items) == 1:
                raise
        out = []
        for n in items:
            try:
                out += run_probe([n], pins, dns, limit, ipv6, remote)
            except Failure:
                out.append(0)
        return out
    finally:
        probing.release()


def run_probe(items, pins, dns, limit, ipv6=None, remote=''):
    # An answer from one of our usual targets also settles the general IPv6 test.
    check6 = ipv6 is not None and remote not in config.V6_PROBES
    core = Core(lambda sockets: config.build_probe(items, sockets, pins, dns, check6, remote), '')
    out = [0] * len(items)
    six = [False] * len(items)
    try:
        core.wait([c['tag'] for c in core.config['inbounds']], limit=15)

        def one(i):
            path = '%s/%d' % (core.dir, i)
            with contextlib.suppress(Failure):
                ms = fetch.check(path, limit)[0]
                if remote and not fetch.tcp_dns(path + '-remote'):
                    return
                out[i] = ms
                if ipv6 is not None:
                    six[i] = not check6 or fetch.has_ipv6(path + '-6')

        threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(len(items))]
        end = time.monotonic() + limit + (bool(remote) + check6) * fetch.V6_WAIT + 2
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0, end - time.monotonic()))
        if ipv6 is not None:
            ipv6.update(n['id'] for n, ok in zip(items, six) if ok)
        return list(out)
    finally:
        core.stop()


known = {}


def version():
    """The version of Xray, which only changes with its file."""
    try:
        mark = os.stat(XRAY).st_mtime_ns
    except OSError:
        return ''
    if mark not in known:
        known.clear()
        known[mark] = ask_version()
    return known[mark]


def ask_version():
    try:
        p = subprocess.run([XRAY, 'version'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=20)
        return p.stdout.split()[1]
    except (OSError, subprocess.TimeoutExpired, IndexError):
        return ''
