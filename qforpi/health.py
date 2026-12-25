"""How the Pi itself is doing: load, memory, temperature and power."""
import glob
import shutil
import threading
import time

from . import DATA, system

# What the firmware tells about its supply and its temperature: the bit for now, and
# another one 16 places higher for any time since the start.
FLAGS = {'power': 1 << 0, 'slow': 1 << 1 | 1 << 2, 'hot': 1 << 3}
seen = 0        # The second kind is not reliable, as some drivers reset it.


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
    """The flags of the firmware, or nothing where there is no such thing. Ubuntu comes
    without vcgencmd, but its kernel has an alarm for the supply."""
    if shutil.which('vcgencmd'):
        ok, out = system.run('vcgencmd', 'get_throttled')
        try:
            return int(out.partition('=')[2], 16) if ok else None
        except ValueError:
            return None
    for path in glob.glob('/sys/class/hwmon/hwmon*'):
        if system.read(path + '/name') == 'rpi_volt':
            return FLAGS['power'] if system.read(path + '/in0_lcrit_alarm') == '1' else 0
    return None


def trouble():
    """What is wrong now, and what was at some time since the start."""
    global seen
    flags = throttled() or 0
    seen |= flags << 16 | flags
    return [k for k, bits in FLAGS.items() if flags & bits], [k for k, bits in FLAGS.items() if seen >> 16 & bits]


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
    now, before = trouble()
    try:
        disk = shutil.disk_usage(DATA).free
    except OSError:
        disk = None
    return {'cpu': load.percent(), 'memory': [total - free, total], 'xray': resident(xray) if xray else 0, 'self': resident(),
            'temperature': temperature(), 'disk': disk, 'trouble': now, 'before': [k for k in before if k not in now],
            'uptime': int(float(system.read('/proc/uptime').split()[0] or 0))}
