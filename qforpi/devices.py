"""What the user has set for single devices, and how much each of them uses.

A device is known by its MAC address. Phones make one up for each Wi-Fi network, and
usually keep it."""
import json
import re
import threading
import time

from . import DATA, Failure, system
from .files import write_file

MAC = re.compile(r'([0-9a-f]{2}:){5}[0-9a-f]{2}')
MODES = ('', 'proxy', 'direct')
MOST = 256
DAYS = 30


def check(values):
    """Return clean settings of all devices, or raise."""
    out = {}
    if not isinstance(values, dict) or len(values) > MOST:
        raise Failure('settings')
    for mac, d in values.items():
        name, mode = (d.get('name') or '', d.get('mode') or '') if isinstance(d, dict) else (None, None)
        if not isinstance(mac, str) or not MAC.fullmatch(mac) or mode not in MODES or not isinstance(name, str):
            raise Failure('settings')
        name = ' '.join(name.split())[:32]
        if not name.isprintable():
            raise Failure('settings')
        if name or mode:
            out[mac] = {'name': name, 'mode': mode}
    return out


def chosen(devices, mode):
    return frozenset(mac for mac, d in devices.items() if d['mode'] == mode)


class Traffic:
    """Adds up the counters of the kernel, which start again with every new base table."""

    def __init__(self):
        self.path = DATA + '/traffic.json'
        self.lock = threading.Lock()
        self.last, self.rates, self.when, self.saved = {}, {}, 0, 0
        self.known = set()      # leaves out the router, which sends us the replies
        try:
            with open(self.path, encoding='utf8') as f:
                self.days = {day: {mac: [int(n) for n in pair] for mac, pair in macs.items()} for day, macs in json.load(f).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            self.days = {}
        for macs in self.days.values():
            self.known.update(macs)
        self.fresh = False

    def sample(self, net, clients, dated=True, least=1.5):
        """Look at the counters, unless that was less than so many seconds ago. dated tells
        whether the clock can be trusted."""
        with self.lock:
            now = time.monotonic()
            passed = now - self.when
            if not net or passed < least:
                return
            counters = {name: system.learned(name) for name in ('up', 'down4', 'down6')[:3 if net.global6 else 2]}
            counters.setdefault('down6', {})
            owners = {**(system.neighbours(net) if counters['down6'] else {}), **{ip: mac for mac, ip in clients}}
            self.known.update(mac for mac, _ in clients)
            moved, last = {}, {}
            for way, name in ((1, 'up'), (0, 'down4'), (0, 'down6')):
                for key, count in counters[name].items():
                    mac = key if way else owners.get(key)
                    before = self.last.get((name, key), 0)
                    if mac not in self.known:
                        # It may turn out later whose traffic this is.
                        last[name, key] = min(before, count)
                        continue
                    last[name, key] = count
                    moved.setdefault(mac, [0, 0])[way] += count - before if count >= before else count
            first, self.last, self.when = not self.when, last, now
            self.rates = {} if first else {mac: [int(n / passed) for n in pair] for mac, pair in moved.items()}
            if not dated or not any(map(any, moved.values())):
                return
            day = self.days.setdefault(time.strftime('%Y-%m-%d'), {})
            for mac, pair in moved.items():
                if any(pair):
                    total = day.setdefault(mac, [0, 0])
                    total[0] += pair[0]
                    total[1] += pair[1]
            self.fresh = True
            for old in sorted(self.days)[:-DAYS]:
                del self.days[old]

    def usage(self):
        """{MAC: [down, up] each for now, today and all days that are kept}"""
        with self.lock:
            out, today = {}, self.days.get(time.strftime('%Y-%m-%d'), {})
            stale = time.monotonic() - self.when > 40
            for macs in self.days.values():
                for mac, pair in macs.items():
                    total = out.setdefault(mac, {'rate': [0, 0], 'today': today.get(mac, [0, 0]), 'days': [0, 0]})['days']
                    total[0] += pair[0]
                    total[1] += pair[1]
            for mac, pair in self.rates.items() if not stale else ():
                if mac in out:
                    out[mac]['rate'] = pair
            return out

    def forget(self, mac):
        with self.lock:
            for macs in self.days.values():
                macs.pop(mac, None)
            self.fresh = True

    def save(self, every=0):
        """Save at most once in this many seconds, to spare the card."""
        with self.lock:
            now = time.monotonic()
            if not self.fresh or self.saved and now - self.saved < every:
                self.saved = self.saved or now
                return
            data, self.fresh, self.saved = json.dumps(self.days), False, now
        try:
            write_file(self.path, data)
        except Failure:
            pass
