"""How the Pi itself is doing: load, memory, temperature and power."""
import functools
import glob
import os
import re
import shutil
import threading
import time

from . import DATA, system

# What the firmware tells about its supply and its temperature: the bit for now, and
# another one 16 places higher for any time since the start.
FLAGS = {'power': 1 << 0, 'slow': 1 << 1 | 1 << 2, 'hot': 1 << 3}
seen = 0        # The second kind is not reliable, as some drivers reset it.
seen_lock = threading.Lock()


@functools.lru_cache(maxsize=1)
def hardware():
    """Read once. Page size and CPU instructions depend on the running system."""
    model = ''
    for path in ('/proc/device-tree/model', '/sys/firmware/devicetree/base/model'):
        model = system.read(path).partition('\0')[0].partition('\n')[0].strip()
        if model:
            break
    features = None
    for line in system.read('/proc/cpuinfo').splitlines():
        key, _, value = line.partition(':')
        if key.strip() == 'Model' and not model:
            model = value.strip()
        if key.strip() == 'Features' and value.strip():
            # Only count features available on every core.
            words = set(value.lower().split())
            features = words if features is None else features & words
    try:
        page = os.sysconf('SC_PAGE_SIZE')
    except (OSError, ValueError):
        page = 0
    return {'model': model or None, 'machine': os.uname().machine or None, 'pageSize': page if page > 0 else None,
            'aes': None if features is None else 'aes' in features, 'pmull': None if features is None else 'pmull' in features}


def memory():
    """The bytes of memory: all of it, and what is still to be had."""
    found = {line.split(':')[0]: int(line.split()[1]) * 1024 for line in system.read('/proc/meminfo').splitlines() if line.endswith('kB')}
    return found.get('MemTotal', 0), found.get('MemAvailable', 0)


def resident(pid='self'):
    """The bytes of memory that a process takes."""
    for line in system.read('/proc/%s/status' % pid).splitlines():
        if line.startswith('VmRSS:'):
            return int(line.split()[1]) * 1024
    return 0


def temperature():
    """In degrees Celsius, or nothing."""
    zones = sorted(glob.glob('/sys/class/thermal/thermal_zone*'), key=lambda z: 'cpu' not in system.read(z + '/type'))
    for zone in zones:
        value = system.read(zone + '/temp')
        if value.lstrip('-').isdigit():
            return round(int(value) / 1000, 1)
    return None


def throttled():
    """The firmware flags, if available."""
    if shutil.which('vcgencmd'):
        ok, out = system.run('vcgencmd', 'get_throttled', timeout=2)
        if ok and re.fullmatch(r'throttled=0x[0-9a-fA-F]{1,8}', out.strip()):
            return int(out.partition('=')[2], 16)
    return None


def undervoltage():
    """The kernel's low voltage alarm for the most recent polling interval."""
    for path in glob.glob('/sys/class/hwmon/hwmon*'):
        if system.read(path + '/name') == 'rpi_volt':
            alarm = system.read(path + '/in0_lcrit_alarm')
            if alarm in ('0', '1'):
                return alarm == '1'
    return None


def sample():
    """Keep the raw reading, current warnings and history from one observation."""
    global seen
    raw = throttled()
    low = undervoltage() if raw is None else bool(raw & FLAGS['power'])
    # Zero boards lack a low voltage detector. A clear bit tells us nothing.
    if low is False and (hardware()['model'] or '').startswith('Raspberry Pi Zero'):
        low = None
    flags = raw if raw is not None else (FLAGS['power'] if low else 0)
    with seen_lock:
        seen |= flags | (flags >> 16)
        before = [k for k, bits in FLAGS.items() if seen & bits]
    return raw, low, [k for k, bits in FLAGS.items() if flags & bits], before


def trouble():
    """What is wrong now, and what was at some time since the start."""
    return sample()[2:]


class Load:
    """How busy the processor was since the last look."""

    def __init__(self):
        self.lock = threading.Lock()
        self.last, self.when, self.value = None, 0, None

    def percent(self):
        with self.lock:
            now = time.monotonic()
            if self.last and now - self.when < 1:
                return self.value
            numbers = [int(n) for n in system.read('/proc/stat').partition('\n')[0].split()[1:9]]
            if len(numbers) < 5:
                return None
            new = sum(numbers), numbers[3] + numbers[4]
            if self.last and now - self.when < 60 and new[0] > self.last[0]:
                self.value = round(100 - 100 * (new[1] - self.last[1]) / (new[0] - self.last[0]))
            else:
                self.value = None       # too long ago to say anything about now
            self.last, self.when = new, now
            return self.value


def look(load, xray=None):
    total, free = memory()
    raw, low, now, before = sample()
    uptime = system.read('/proc/uptime').partition(' ')[0]
    try:
        disk = shutil.disk_usage(DATA).free
    except OSError:
        disk = None
    return {'hardware': hardware(), 'throttled': raw, 'undervoltage': low,
            'cpu': load.percent(), 'memory': [total - free, total], 'xray': resident(xray) if xray else 0, 'self': resident(),
            'temperature': temperature(), 'disk': disk, 'trouble': now, 'before': [k for k in before if k not in now],
            'uptime': int(float(uptime)) if uptime else None}
