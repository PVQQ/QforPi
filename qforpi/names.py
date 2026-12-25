"""Where the servers of the nodes are.

Devices may run a proxy app of their own that leads to one of our nodes. Their traffic
to it goes out directly, so the rules need the addresses of all nodes. A subscription
can bring hundreds of names. They are looked up in the background, a few at a time, by
a single thread, and the proxy does not wait for them."""
import ipaddress
import random
import threading
import time

from . import Failure, fetch, geo, nodes

# Subscriptions often carry nodes that only show a text, and give them the address of
# something well known. That must not take a resolver or a site off the proxy.
RESOLVERS = set('1.1.1.1 1.0.0.1 8.8.8.8 8.8.4.4 9.9.9.9 149.112.112.112 208.67.222.222 208.67.220.220 '
                '223.5.5.5 223.6.6.6 119.29.29.29 114.114.114.114'.split())
ABROAD = set('geolocation-!cn gfw proxy google youtube github cloudflare telegram twitter netflix openai microsoft apple'.split())
# Seconds until a name is looked up again: as its record says within these limits, after
# an answer without an address, and after none at all. The last one doubles each time.
LEAST, MOST, EMPTY, SILENT = 300, 1800, 600, 120
# Servers behind a CDN change their address with every answer, so those from before stay
# for this long. After that they may belong to somebody else.
KEEP = 3900     # longer than the last try before that takes
PER_NAME = 16
BATCH = 64


class Names:
    def __init__(self, changed=lambda: None, failed=lambda e: None):
        self.changed, self.failed = changed, failed
        self.lock = threading.Lock()
        self.known = {}         # name: {address: when it was last in an answer}
        self.due = {}           # name: when to look it up
        self.silent = {}        # name: how often in a row there was no answer
        self.server = self.first = ''
        self.version = 0        # goes up with every change of the addresses
        self.memo = self.pairs = (None, None)
        self.wake = threading.Event()
        self.news = threading.Condition(self.lock)
        self.asked = set()      # had their turn, whatever came of it

    def of(self, state, node, read, mark=''):
        """The names that lead to nodes. The one in use always belongs to them, because its
        address must never be asked through itself. mark stands for the rule files, which
        take a while to search."""
        hosts = frozenset(n['host'] for n in state.all() + [node] if n.get('host') and not nodes.is_ip(n['host']))
        if not hosts:
            return []
        key = hosts, mark
        if self.memo[0] != key:
            self.memo = key, geo.listed(read('geosite.dat'), hosts, ABROAD)
        return sorted(hosts - (self.memo[1] - {node.get('host')}))

    def want(self, names, server, first=''):
        """Keep the addresses of these names from now on, and look up the one in first
        before all others. The server is the one that Xray asks for them as well."""
        with self.lock:
            if server != self.server:
                self.server, self.due, self.asked = server, {}, set()
            self.first = first
            self.due = {n: self.due.get(n, 0) for n in names}
            if first in self.due and first not in self.known:
                self.due[first] = 0
                self.asked.discard(first)
            self.known = {n: v for n, v in self.known.items() if n in self.due}
            self.silent = {n: v for n, v in self.silent.items() if n in self.due}
            self.asked &= set(self.due)
        self.wake.set()

    def wait(self, name, limit):
        """Give the lookup of one name a moment."""
        with self.news:
            self.news.wait_for(lambda: name not in self.due or name in self.asked, limit)

    def servers(self, state, node, names):
        """The (address, port) pairs that devices with a proxy of their own may reach directly."""
        # Holding on to the state makes sure that another one is never taken for it.
        key = state, node.get('id'), self.version, tuple(names)
        if self.pairs[0] == key:
            return self.pairs[1]
        skip = RESOLVERS | {state.settings['local'], state.settings['remote']}
        with self.lock:
            found = {n: list(self.known.get(n, ())) for n in names}
        out = set()
        for n in state.all() + [node]:
            host = n.get('host')
            if not host:
                continue
            for ip in [host] if nodes.is_ip(host) else found.get(host, ()):
                a = ipaddress.ip_address(ip.partition('%')[0])
                if a.is_global and str(a) not in skip:
                    out.add((str(a), n['port']))
        self.pairs = key, out
        return out

    # The thread

    def watch(self, closing):
        while not closing.is_set():
            self.wake.clear()
            self.expire()
            now = time.monotonic()
            with self.lock:
                # In any order, or else many dead names in a row would keep the others waiting.
                due = sorted((n for n, when in self.due.items() if when <= now), key=lambda n: (n != self.first, random.random()))[:BATCH]
                next_one = min(self.due.values(), default=now + 60)
            if not due:
                self.wake.wait(min(60, max(0.1, next_one - now)))
                continue
            try:
                self.refresh(due)
            except Exception as e:      # the next names get their turn
                self.failed(e)
                self.wake.wait(5)

    def expire(self):
        """Drop the addresses that were in no answer for too long. This does not wait for the
        next answer, because there may never be one."""
        now = time.monotonic()
        with self.lock:
            left = {n: {ip: when for ip, when in found.items() if now - when < KEEP} for n, found in self.known.items()}
            left = {n: found for n, found in left.items() if found}
            if left == self.known:
                return
            self.known = left
            self.version += 1
        self.changed()

    def refresh(self, names):
        """Look up some names."""
        server, before, answered = self.server, self.version, 0
        for name, found, seconds in fetch.lookups(names, server):
            now = time.monotonic()
            with self.news:
                if server != self.server:
                    return
                if name not in self.due:
                    continue
                self.asked.add(name)
                self.news.notify_all()
                if found is None:
                    self.due[name] = now + min(SILENT << self.silent.get(name, 0), MOST)
                    self.silent[name] = min(self.silent.get(name, 0) + 1, 9)
                    continue
                answered += 1
                self.silent.pop(name, None)
                self.due[name] = now + (min(max(seconds, LEAST), MOST) if found else EMPTY)
                if not found:
                    continue
                old = self.known.get(name, {})
                new = {**old, **dict.fromkeys(found, now)}
                # The latest ones, and among those of one answer the first.
                new = dict(sorted(new.items(), key=lambda pair: -pair[1])[:PER_NAME])
                self.version += set(new) != set(old)
                self.known[name] = new
        if not answered and not fetch.udp_dns((server, 53)):
            # The server is the problem, not the names. No use in asking for others now.
            with self.lock:
                if server != self.server:
                    return
                later = time.monotonic() + SILENT
                self.due = {n: max(when, later) for n, when in self.due.items()}
                self.silent = {}
            self.failed(Failure('noAnswer'))
        if self.version != before:
            self.changed()
