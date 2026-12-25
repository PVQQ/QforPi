"""What the user has set for single devices, and how much each of them uses.

A device is known by its MAC address. Phones make one up for each Wi-Fi network, and
usually keep it."""
import json
import os
import re
import threading
import time

from . import DATA, RUN, Failure, system
from .files import write_file

MAC = re.compile(r'([0-9a-f]{2}:){5}[0-9a-f]{2}')
MODES = ('', 'proxy', 'direct')
MOST = 256
DAYS = 30
# More are kept, because a wrong clock can add a few.
KEEP = 45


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


def day(ago=0):
    t = time.localtime()
    # Noon, because a day can have 23 hours.
    return time.strftime('%Y-%m-%d', time.localtime(time.mktime((t.tm_year, t.tm_mon, t.tm_mday - ago, 12, 0, 0, 0, 0, -1))))


def read_days(found):
    return {str(d): {mac: [int(n) for n in pair] for mac, pair in macs.items()} for d, macs in found.items()}


class Traffic:
    """Adds up the counters of the kernel, which start again with every new base table.

    The sums go to the card from time to time. What was counted since then is in RUN,
    together with the table and the counters that it was read from. With that, a service
    that has crashed goes on where it was, and counts nothing twice."""

    def __init__(self, failed=lambda e: None):
        self.path, self.quick = DATA + '/traffic.json', RUN + '/traffic.json'
        self.failed = failed
        self.lock = threading.Lock()
        self.last, self.rates, self.when, self.saved = {}, {}, 0, 0
        self.table = None       # whose counters are in last, None if that is not known
        self.undated = {}       # what was counted before the clock was right
        self.known = set()      # leaves out the router, which sends us the replies
        self.days = {}
        self.fresh = False
        self.load()
        for macs in self.days.values():
            self.known.update(macs)

    def load(self):
        try:
            with open(self.path, encoding='utf8') as f:
                self.days = read_days(json.load(f))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as e:
            self.failed(e)
        try:
            with open(self.quick, encoding='utf8') as f:
                data = json.load(f)
            # Another version may have counted on by itself.
            if data['saved'] == self.stamp():
                self.days = read_days(data['days'])
                self.last = {(name, key): int(n) for name, key, n in data['last']}
                self.table = int(data['table'])
                self.undated = read_days({'': data['undated']})['']
                self.fresh = True
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass

    def stamp(self):
        try:
            return os.stat(self.path).st_mtime_ns
        except OSError:
            return 0

    def sample(self, net, clients, dated=True, least=1.5):
        """Look at the counters, unless that was less than so many seconds ago. dated tells
        whether the clock can be trusted."""
        with self.lock:
            now = time.monotonic()
            passed = now - self.when
            if not net or passed < least:
                return
            try:
                table = system.base_table()
                counters = {name: system.learned(name) for name in ('up', 'down4', 'down6')} if table else {}
            except OSError as e:
                self.failed(e)
                return
            if not table:
                # What comes next is new.
                self.table, self.last = self.table or 0, {}
                return
            if self.table is None:
                # The version before this one has counted these already.
                self.last = {(name, key): n for name, found in counters.items() for key, n in found.items()}
            elif table != self.table:
                self.last = {}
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
            first, self.last, self.when, self.table = not self.when, last, now, table
            if first:
                self.rates = {}
            elif passed >= 1:
                self.rates = {mac: [int(n / passed) for n in pair] for mac, pair in moved.items()}
            for mac, pair in moved.items():
                if any(pair):
                    add(self.undated, mac, pair)
            if dated and self.undated:
                today = self.days.setdefault(day(), {})
                for mac, pair in self.undated.items():
                    add(today, mac, pair)
                self.undated, self.fresh = {}, True
                # Do not ask the clock what is old. It may be wrong for a moment after a start.
                for old in sorted(self.days)[:-KEEP]:
                    del self.days[old]
            if first or any(map(any, moved.values())):
                self.keep()

    def keep(self):
        """Note how far the counters have been read. This is not on the card."""
        try:
            with open(self.quick + '.new', 'w', encoding='utf8') as f:
                json.dump({'saved': self.stamp(), 'table': self.table or 0, 'days': self.days, 'undated': self.undated, 'last': [[*k, n] for k, n in self.last.items()]}, f)
            os.replace(self.quick + '.new', self.quick)
        except OSError as e:
            self.failed(e)

    def usage(self):
        """{MAC: [down, up] each for now, today and the last 30 days}"""
        with self.lock:
            # A clock that was wrong for a while can have left days from the future.
            out, oldest, newest = {}, day(DAYS - 1), day()
            today, stale = self.days.get(day(), {}), time.monotonic() - self.when > 40
            for d, macs in self.days.items():
                for mac, pair in macs.items() if oldest <= d <= newest else ():
                    add(out.setdefault(mac, {'rate': [0, 0], 'today': today.get(mac, [0, 0]), 'days': [0, 0]}), 'days', pair)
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
            self.saved = now
            try:
                write_file(self.path, json.dumps(self.days))
                self.fresh = False
                self.keep()
            except Failure as e:
                self.failed(e)


def add(sums, key, pair):
    total = sums.setdefault(key, [0, 0])
    total[0] += pair[0]
    total[1] += pair[1]
