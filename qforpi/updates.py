"""Updates of subscriptions, rules, Xray and QforPi itself."""
import contextlib
import json
import os
import platform
import re
import shutil
import tarfile
import tempfile
import threading
import time
import zipfile

from . import DATA, REPO, RUN, VERSION, XRAY, Failure, config, core, geo, nodes, service, system
from .files import write_file

RULES_URL = 'https://github.com/MetaCubeX/meta-rules-dat/releases/download/latest/'
FILES = {'geoip.dat': 'geoip-lite.dat', 'geosite.dat': 'geosite.dat'}
NEEDED = {'geoip.dat': ('cn', 'private'), 'geosite.dat': ('cn',)}
XRAY_URL = 'https://github.com/XTLS/Xray-core/releases/'
MACHINES = {'aarch64': 'arm64-v8a', 'armv7l': 'arm32-v7a', 'armv6l': 'arm32-v6', 'x86_64': '64'}
STATUS = RUN + '/upgrade'
UNIT, UNDER_WAY = 'qforpi-upgrade', ('upgradeDownload', 'upgradeInstall')
PAGE = 25   # seconds that the page waits for a download


# Rules

def fetch_rules(route, s):
    """Download both files. The usual source publishes checksums. Files from elsewhere
    only have to contain what the service itself needs."""
    files, errors = {}, []

    def get(name, url, limit):
        try:
            files[name] = route.get(url, limit)[0]
        except Failure as e:
            errors.append(e)
        except Exception:
            errors.append(Failure('fetch'))

    jobs = []
    for name, own in (('geoip.dat', s['geoipURL']), ('geosite.dat', s['geositeURL'])):
        if own:
            jobs.append((name, own, 32 << 20))
        else:
            jobs += [(name, RULES_URL + FILES[name], 32 << 20), (name + '.sum', RULES_URL + FILES[name] + '.sha256sum', 512)]
    threads = [threading.Thread(target=get, args=job, daemon=True) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
    for name, need in NEEDED.items():
        total = files.pop(name + '.sum', None)
        if total is not None and total.decode('ascii', 'replace').split()[:1] != [geo.digest(files[name])]:
            raise Failure('geoError')
        if not set(need) <= geo.categories(files[name]):
            raise Failure('geoError')
    return files


def describe(files, origin=''):
    return {'ip': geo.digest(files['geoip.dat'])[:12], 'site': geo.digest(files['geosite.dat'])[:12],
            'ips': len(geo.categories(files['geoip.dat'])), 'sites': len(geo.categories(files['geosite.dat'])),
            'updated': int(time.time()), 'from': origin}


def store_rules(state, files):
    """Put the files in the slot that is not in use, and point the state there."""
    try:
        config.check_categories(state.settings, files.__getitem__)
    except Failure as e:
        raise Failure('geoEntry', e.value) if e.key == 'entry' else e
    s = state.settings
    hosts = sorted({u.split('/')[2] for u in (s['geositeURL'], s['geoipURL']) if u})
    meta = describe(files, ', '.join(hosts))
    old = rules_info(state)
    if service.slot(state) and (old.get('ip'), old.get('site')) == (meta['ip'], meta['site']):
        # Nothing new, so nothing to load again. Only the time changes.
        write_file(DATA + '/geo-%s.time' % state.geo, str(meta['updated']))
        return False
    slot = 'b' if state.geo == 'a' else 'a'
    folder = DATA + '/geo-' + slot
    os.makedirs(folder, exist_ok=True)
    # Xray reads the files as a user of its own.
    os.chmod(folder, 0o755)
    for name, data in files.items():
        write_file(folder + '/' + name, data, 0o644)
    if core.test(config.build_rules_test(s), folder):
        raise Failure('geoError')
    with contextlib.suppress(OSError):
        os.unlink(folder + '.time')
    write_file(folder + '/geo.json', json.dumps(meta), 0o644)
    state.geo = slot
    return True


def rules_info(state):
    folder = service.rules_dir(state)
    try:
        info = json.loads(system.read(folder + '/geo.json') or '{}')
    except ValueError:
        info = {}
    later = system.read(folder + '.time') if service.slot(state) else ''
    if later.isdigit():
        info['updated'] = int(later)
    return info


# What is due

def due(updated, days, hour, now):
    """Whether the time for an update has passed since the last one, in local time."""
    if days <= 0:
        return False
    t = time.localtime(now)
    slot = time.mktime((t.tm_year, t.tm_mon, t.tm_mday - (t.tm_hour < hour) - (days - 1), hour, 0, 0, 0, 0, -1))
    return updated < slot


tried = {}


def automatic(svc):
    """Update what is due while the proxy runs. After a failure wait for an hour, because
    sources limit how often they answer, and for a day if the rules are of no use."""
    now = time.time()
    state = svc.store.read()
    s = state.settings
    if state.trial or svc.status != 'running':
        return
    ready = lambda key: time.monotonic() - tried.get(key, -1e9) >= 0
    for g in state.groups:
        if due(g['updated'], s['nodesEvery'], s['hour'], now) and ready(g['id']):
            tried[g['id']] = time.monotonic() + 3600
            try:
                body = svc.route(state, 60).get(g['url'], nodes.MAX_BYTES)[0]
                with svc.store.lock:
                    fresh = svc.store.read()
                    if fresh.trial:
                        return
                    target = next((x for x in fresh.groups if x['id'] == g['id'] and x['url'] == g['url']), None)
                    if not target:
                        continue
                    moved, _ = fresh.store_group(target, body, core.accepts)
                    svc.store.save(fresh)
                svc.record('autoNodes')
                if moved:
                    svc.changed()
            except Failure as e:
                svc.record('autoNodes', e)
                svc.journal.error('update', e)
    if due(rules_info(state).get('updated', 0), s['geoEvery'], s['hour'], now) and ready('rules'):
        tried['rules'] = time.monotonic() + 3600
        try:
            files = fetch_rules(svc.route(state, 180), s)
            with svc.store.lock:
                fresh = svc.store.read()
                if fresh.trial or fresh.geo != state.geo or any(fresh.settings[k] != s[k] for k in ('geositeURL', 'geoipURL')):
                    return
                try:
                    new = store_rules(fresh, files)
                except Failure:
                    tried['rules'] = time.monotonic() + 86400
                    raise
                svc.store.save(fresh)
            svc.record('autoGeo')
            if new:
                svc.changed()
        except Failure as e:
            svc.record('autoGeo', e)
            svc.journal.error('update', e)


# Programs

def newer(a, b):
    numbers = lambda v: tuple(int(p) for p in re.findall(r'\d+', v)[:3])
    return bool(re.fullmatch(r'\d+\.\d+\.\d+', a)) and numbers(a) > numbers(b)


def asset():
    try:
        return 'Xray-linux-%s.zip' % MACHINES[platform.machine()]
    except KeyError:
        raise Failure('machine', platform.machine()) from None


def latest_xray(route):
    """The version and the checksum of the latest release for this machine."""
    data, hops = route.get(XRAY_URL + 'latest/download/' + asset() + '.dgst', 4096)
    tag = next((m[1] for m in (re.search(r'/releases/download/v([\d.]+)/', h) for h in hops) if m), '')
    total = re.search(r'^SHA2-256= *([0-9a-f]{64})\s*$', data.decode('ascii', 'replace'), re.M)
    if not re.fullmatch(r'\d+\.\d+\.\d+', tag) or not total:
        raise Failure('fetch')
    return tag, total[1]


def check(svc, state):
    """The latest versions of QforPi and Xray. Either may be out of reach."""
    route, out = svc.route(state, PAGE / 2), {}
    with contextlib.suppress(Failure):
        tag = route.get('https://raw.githubusercontent.com/%s/main/VERSION' % REPO, 64)[0].decode('ascii', 'replace').strip()
        if re.fullmatch(r'\d+\.\d+\.\d+', tag):
            out['app'] = tag
            out['appNew'] = newer(tag, VERSION)
    with contextlib.suppress(Failure):
        out['core'] = latest_xray(route)[0]
        out['coreNew'] = newer(out['core'], core.version())
    if not out:
        raise Failure('upgradeCheckFailed')
    return out


upgrading = threading.Lock()


def progress(key=None):
    if key is not None:
        with contextlib.suppress(OSError), open(STATUS, 'w', encoding='ascii') as f:
            f.write(key)
    found = system.read(STATUS)
    if found in UNDER_WAY and not upgrading.locked() and not installing():
        # It may have finished just now.
        found = system.read(STATUS)
        return 'upgradeFailed' if found in UNDER_WAY else found
    return found


def installing():
    """Whether the installer that an upgrade has started is still at work."""
    ok, out = system.run('systemctl', 'show', '--property=ActiveState', '--value', UNIT + '.service')
    return not ok or out.strip() not in ('inactive', 'failed')


def start(svc, what):
    if what not in ('app', 'core'):
        raise Failure('settings')
    if system.read(STATUS) in UNDER_WAY and installing() or not upgrading.acquire(blocking=False):
        raise Failure('busy')
    progress('upgradeDownload')

    def work():
        result = 'upgradeFailed'
        try:
            state = svc.store.read()
            result = (upgrade_core if what == 'core' else upgrade_app)(svc, svc.route(state, 600), state)
        except Failure as e:
            result = 'upgradeSpace' if e.key == 'disk' else 'upgradeFailed'
        except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile):
            pass
        finally:
            # The installer reports by itself once it has taken over.
            if result:
                progress(result)
            upgrading.release()

    threading.Thread(target=work, daemon=True).start()
    return {'upgrade': 'upgradeDownload'}


def self_test(xray, rules):
    """Whether a version of Xray takes what this version of QforPi writes. Return its
    complaint, or nothing."""
    uid, key = '5783a3e7-e373-51cd-8642-c83782b807c5', 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8'
    for link in ('vless://%s@example.com:443?security=reality&pbk=%s&sni=example.org&flow=xtls-rprx-vision' % (uid, key),
                 'vless://%s@example.com:443?security=tls&type=xhttp&path=%%2F' % uid, 'trojan://x@example.com:443?type=ws',
                 'vmess://%s@example.com:443?type=grpc&security=tls' % uid, 'hysteria2://x@example.com:443?obfs=salamander&obfs-password=x'):
        node = nodes.parse(link)
        complaint = core.test(config.build(node, dict(config.DEFAULTS), '127.0.0.1', '/tmp', ['example.com'], '127.0.0.1', 'proxy'), rules, xray)
        if complaint:
            return complaint
    return ''


def upgrade_core(svc, route, state):
    """Replace Xray. Go back if the new one does not take the current settings."""
    tag, total = latest_xray(route)
    if tag == core.version():
        return 'upgradeDone'
    folder = os.path.dirname(XRAY)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        with open(tmp + '/x.zip', 'w+b') as f:
            route.get(XRAY_URL + 'download/v%s/%s' % (tag, asset()), 64 << 20, f)
            f.seek(0)
            if geo.digest(f.read()) != total:
                return 'upgradeVerify'
        progress('upgradeInstall')
        with zipfile.ZipFile(tmp + '/x.zip') as z, z.open('xray') as src, open(tmp + '/xray', 'wb') as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        os.chmod(tmp + '/xray', 0o755)
        os.chmod(tmp, 0o755)
        current = svc.core and svc.core.config
        if self_test(tmp + '/xray', service.rules_dir(state)) or current and core.test(current, service.rules_dir(state), tmp + '/xray'):
            return 'upgradeRefused'
        shutil.copy2(XRAY, folder + '/xray.old')
        os.replace(tmp + '/xray', XRAY)
    if not current:
        return 'upgradeDone'
    svc.have = None
    svc.changed()
    for _ in range(90):
        time.sleep(1)
        if svc.status == 'running' and svc.have:
            return 'upgradeDone'
        if svc.status not in ('running', 'starting'):
            break
    os.replace(folder + '/xray.old', XRAY)
    svc.have = None
    svc.changed()
    return 'upgradeRefused'


def upgrade_app(svc, route, state):
    """Hand over to the installer of the new version, which outlives this service."""
    tag = route.get('https://raw.githubusercontent.com/%s/main/VERSION' % REPO, 64)[0].decode('ascii', 'replace').strip()
    if not newer(tag, VERSION):
        return 'upgradeDone'
    folder = tempfile.mkdtemp(prefix='qforpi-upgrade-', dir='/var/tmp')
    handed = False
    try:
        problem = unpack_app(route, folder, tag)
        if problem:
            return problem
        progress('upgradeInstall')
        handed = system.run('systemd-run', '--quiet', '--collect', '--unit=' + UNIT, '--setenv=QFORPI_STATUS=' + STATUS,
                            'bash', folder + '/qforpi/install.sh', '--upgrade', '--clean', folder)[0]
        return '' if handed else 'upgradeFailed'
    finally:
        if not handed:
            shutil.rmtree(folder, ignore_errors=True)


def unpack_app(route, folder, tag):
    with open(folder + '/source.tar.gz', 'w+b') as f:
        route.get('https://codeload.github.com/%s/tar.gz/refs/heads/main' % REPO, 32 << 20, f)
    with tarfile.open(folder + '/source.tar.gz') as t:
        members = [m for m in t.getmembers() if (m.isfile() or m.isdir()) and not m.name.startswith('/') and '..' not in m.name.split('/')]
        t.extractall(folder, members)
    os.rename(next(folder + '/' + d for d in os.listdir(folder) if os.path.isdir(folder + '/' + d)), folder + '/qforpi')
    return '' if system.read(folder + '/qforpi/VERSION') == tag else 'upgradeVerify'
