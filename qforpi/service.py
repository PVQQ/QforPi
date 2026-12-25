"""Keeps the gateway in the state that the user has saved.

A single thread compares that state with what runs, every few seconds and whenever it
is woken, and changes what differs. Nothing else touches Xray or the rules."""
import collections
import contextlib
import ipaddress
import json
import os
import threading
import time

from . import DATA, RULES, RUN, Failure, config, core, devices, dhcp, fetch, geo, nodes, ra, system

TICK = 5
LONG_AGO = -1000
# A node counts as down after three failed tests in a row. The node in use gets more
# time than one that is only being considered.
TRIES, PATIENCE = 3, 10
# The chosen node comes back after it has passed this many tests in a row. The number
# doubles each time it fails again, so an unstable node does not move the traffic back
# and forth.
STEADY, MAX_STEADY = 6, 120
# Subscriptions often carry nodes that only show a text, and give them the address of
# something well known. That must not take a resolver or a site off the proxy.
RESOLVERS = set('1.1.1.1 1.0.0.1 8.8.8.8 8.8.4.4 9.9.9.9 149.112.112.112 208.67.222.222 208.67.220.220 '
                '223.5.5.5 223.6.6.6 119.29.29.29 114.114.114.114'.split())
ABROAD = set('geolocation-!cn gfw proxy google youtube github cloudflare telegram twitter netflix openai microsoft apple'.split())


def slot(state):
    """Where the downloaded rules are. An uninstall removes them but keeps the settings."""
    return state.geo if state.geo in ('a', 'b') and os.path.exists(DATA + '/geo-%s/geosite.dat' % state.geo) else ''


def rules_dir(state):
    return DATA + '/geo-' + slot(state) if slot(state) else RULES


def read_rules(state):
    def read(name):
        try:
            with open(rules_dir(state) + '/' + name, 'rb') as f:
                return f.read()
        except OSError:
            raise Failure('rules') from None
    return read


class Service:
    def __init__(self, store, port, dev=''):
        self.store, self.port, self.dev = store, port, dev
        self.status, self.detail = 'off', ''
        self.net = self.core = self.live = None
        self.have = self.base = self.rules = None
        self.dns, self.six, self.node6 = '', '', False
        self.always = frozenset()
        self.standby, self.steady, self.failures = None, 0, 0
        self.clients = []
        self.own_dns = False
        self.events = collections.deque(maxlen=40)
        self.found = {}         # server name: (addresses, when)
        self.crashes = collections.deque(maxlen=4)
        # In the clock that starts with the Pi. LONG_AGO makes something due at once.
        self.retry = self.resolved = 0
        self.checked = self.asked6 = LONG_AGO
        self.advertiser = ra.Advertiser()
        self.dhcp = dhcp.Server()
        self.traffic = devices.Traffic()
        self.asked = 0          # how often the state has changed
        self.done = 0           # what the loop has seen of that
        self.looked = LONG_AGO  # for another DHCP server
        self.failed = self.holding = False
        self.wake = threading.Event()
        self.closing = threading.Event()

    # What others need to know

    @property
    def active(self):
        return self.status in ('running', 'starting', 'waiting')

    def live_id(self):
        """The ID of the node in use."""
        return self.live['id'] if self.live and self.active else ''

    def socket(self, name):
        c = self.core
        path = c and '%s/%s' % (c.dir, name)
        return path if self.status == 'running' and path and os.path.exists(path) else ''

    def route(self, state, limit):
        return fetch.Route(state.settings['fetch'], self.socket('relay'), limit)

    def record(self, event, error=None):
        """For the report. Never keep addresses or names here."""
        self.events.append((time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), event, error.key if error else 'ok'))

    def changed(self, forget_standby=False):
        """The saved state is new. Look at it now."""
        if forget_standby:
            self.standby, self.steady, self.failures = None, 0, 0
        self.asked += 1
        self.retry, self.failed = 0, False
        self.crashes.clear()
        state = self.store.read()
        if state.enabled and state.node and (not self.active or self.net and self.have and
                                             self.fingerprint(state, self.wanted_node(state), self.net) != self.have):
            # The page should not show the old state until the loop gets to it.
            self.set_status('starting')
        self.wake.set()

    def settle(self, limit=8):
        """Wait until the loop has seen the last change."""
        want, end = self.asked, time.monotonic() + limit
        while self.done < want and time.monotonic() < end:
            time.sleep(0.05)

    # The loop

    def run(self):
        state = self.store.read()
        if not state.enabled or not state.node:
            # What a service that was killed has left behind.
            system.clean_up()
        threading.Thread(target=self.watch_nodes, daemon=True).start()
        threading.Thread(target=self.watch_updates, daemon=True).start()
        while not self.closing.is_set():
            self.wake.clear()
            asked = self.asked
            try:
                self.tick()
            except Failure as e:
                self.fail(e, asked)
            except Exception as e:      # the gateway must outlive a mistake in here
                self.fail(Failure('service', type(e).__name__), asked)
                if os.environ.get('QFORPI_DEBUG'):
                    raise
            self.done = asked
            self.wake.wait(TICK)
        self.dhcp.stop()
        self.traffic.sample(self.net, self.clients, clock_ready())
        self.traffic.save()
        self.halt()

    def close(self):
        self.closing.set()
        self.wake.set()

    def set_status(self, status, detail=''):
        if status != self.status:
            self.events.append((time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), status, 'state'))
        self.status, self.detail = status, detail
        with contextlib.suppress(OSError), open(RUN + '/status', 'w', encoding='ascii') as f:
            f.write(status)

    def fail(self, e, asked):
        """Give up for now. Without the rules, traffic goes out directly."""
        self.halt()
        self.failed, self.retry = True, time.monotonic() + 60
        self.set_status(e.key, e.value)
        if asked != self.asked:
            # Something else has been chosen in the meantime. Try that at once.
            self.failed, self.retry = False, 0
            self.set_status('starting')

    def halt(self):
        """Stop the proxy and leave a plain gateway."""
        leaving = self.closing.is_set() and system.restarting()
        if not leaving:
            self.advertiser.stop()
        elif self.net and (self.core or self.holding):
            # The next version starts in a moment. IPv6 has to keep coming here until then.
            system.replace('qforpi', system.hold_rules(self.net, devices.chosen(self.store.read().devices, 'direct')))
        if self.rules is not None or self.core or self.holding:
            system.clean_up(leaving=leaving)
        self.rules = self.have = self.live = None
        self.holding = False
        self.six = self.dns = ''
        c, self.core = self.core, None
        if c:
            c.stop()

    def tick(self):
        asked, now, state = self.asked, time.monotonic(), self.store.read()
        net, why = system.find_net(self.dev)
        if net and state.enabled and state.node and not self.core and not self.failed and not self.holding:
            self.holding = not system.replace('qforpi', system.hold_rules(net, devices.chosen(state.devices, 'direct')))
        if net:
            self.net = net
            self.be_gateway(net, now, state)
            self.clients = self.devices(net)
            self.traffic.sample(net, self.clients, clock_ready(), 15)
            self.traffic.save(600)
        if not state.enabled or not state.node:
            if self.have or self.status != 'off':
                self.halt()
                self.standby = None
                self.set_status('off')
            return
        if not net:
            # The rules and the listeners outlast a cable that is out for a while.
            if not self.core or why == 'ownGateway':
                self.halt()
                self.set_status('ownGateway' if why == 'ownGateway' else 'waiting')
            return
        if not self.core and not clock_ready():
            self.set_status('waiting')
            return
        node = self.wanted_node(state)
        want = self.fingerprint(state, node, net)
        if self.core and not self.core.alive:
            error = self.core.error()
            self.crashes.append(now)
            self.have = None
            if len(self.crashes) == 4 and now - self.crashes[0] < 120:
                self.crashes.clear()
                raise Failure('core', error)
        if want != self.have:
            if now < self.retry or self.closing.is_set():
                return
            self.launch(state, node, net, want)
        self.maintain(state, net, now)
        if asked == self.asked:
            self.set_status('running')

    def wanted_node(self, state):
        """The chosen node, or the one that stands in for it."""
        b = self.standby
        if b and state.settings['failover'] and b['for'] == state.node['id']:
            return b['node']
        return state.node

    def fingerprint(self, state, node, net):
        """Everything that needs a new start of Xray when it changes."""
        settings = {k: v for k, v in state.settings.items() if k not in config.PASSIVE}
        plain = {k: v for k, v in node.items() if k not in ('name', 'id')}
        pin = state.pins.get(nodes.server_key(node)) if node.get('insecure') else ''
        rules = system.read(rules_dir(state) + '/geo.json')
        return json.dumps([settings, plain, pin, state.geo, rules, net.key(), self.addressing(state, net)], sort_keys=True)

    def addressing(self, state, net):
        """What to do with IPv6: nothing where the network has none."""
        mode = state.settings['ipv6']
        return mode if mode != 'direct' and net.routed6 and net.link6 and net.global6 else ''

    @staticmethod
    def within(net, pairs):
        lan = ipaddress.ip_network(net.lan)
        return [d for d in pairs if ipaddress.ip_address(d[1]) in lan]

    def devices(self, net):
        return self.within(net, system.devices())

    def be_gateway(self, net, now, state):
        """The part that works without the proxy, too."""
        changed = self.dhcp.follow(net, state.dhcp)
        if changed or now - self.checked >= 60 or not self.base or self.base[0] != net.key():
            self.checked = now
            self.own_dns = system.answers_dns(net.addr)
            system.be_router(net)
            system.make_way(net, self.port, dhcp=self.dhcp.running)
        # While the proxy is off, a device that asks the Pi for names still needs answers.
        dns = '' if self.own_dns else state.settings['local']
        base = (net.key(), dns, net.near6)
        if base != self.base or 'qforpi_base' not in system.tables():
            # Those that this service, or the one before it, has seen. Nothing is left in the
            # kernel if another program has cleared the firewall.
            known = self.devices(net) or self.within(net, self.clients)
            if self.base:
                self.traffic.sample(net, self.clients, clock_ready(), 0.1)
            error = system.renew(system.base_rules(net, dns))
            if error:
                raise Failure('firewall', error.strip()[-300:])
            system.remember(known)
            self.base = base

    # Xray and its rules

    def launch(self, state, node, net, want):
        self.set_status('starting')
        s = dict(state.settings)
        read = read_rules(state)
        try:
            config.check_categories(s, read)
        except Failure as e:
            raise Failure('entry', e.value) if e.key == 'entry' else e
        cn = config.kernel_ranges(s, read('geoip.dat')) if s['mode'] == 'split' else ([], [])
        six = self.addressing(state, net)
        if six and not system.own_address(True):
            six = ''
        names = self.server_names(state, node, read)
        start = lambda: self.start_core(state, node, net, s, six, names)
        start()
        self.dns = config.proxy_dns(s)
        # A node that drops UDP DNS would delay every lookup. Find out before taking over
        # any traffic, and start once more with TCP alone.
        if self.dns == 'udp' and not fetch.udp_dns(('127.0.0.1', config.PROBE_DNS)):
            s['dnsTCP'] = True
            start()
            self.dns = 'tcp-after-probe'
        self.cn, self.settings, self.mode6 = cn, s, six
        self.asked6 = time.monotonic()
        self.always, never = (devices.chosen(state.devices, mode) for mode in ('proxy', 'direct'))
        self.node6 = six == 'proxy' and self.has_ipv6()
        if not system.policy_routes(True):
            raise Failure('firewall', 'ip rule')
        self.rules, self.failed, self.holding = None, False, False
        self.resolved, self.targets = time.monotonic(), self.servers(state, node, names)
        self.write_rules(net, self.targets, self.always, never)
        system.widen(True)
        self.live, self.have = node, want

    def start_core(self, state, node, net, s, six, names):
        old, self.core = self.core, None
        if old:
            old.stop()
        c = core.Core(lambda sockets: config.build(node, s, net.addr, sockets, names, net.router, six, state.pins),
                      rules_dir(state), self.wake.set)
        self.core = c
        ports = [(config.RESOLVER, 'tcp'), (config.RESOLVER, 'udp')] + ([(config.RESOLVER, 'udp6')] if six else [])
        for port in (config.TPROXY, config.EVERYTHING):
            ports += [(port, 'tcp')] + ([(port, 'udp')] if s['udp'] else []) + ([(port, 'tcp6')] if six == 'proxy' else [])
        c.wait(['check', 'relay', 'api'], ports)

    def has_ipv6(self):
        """Whether the server of the node has IPv6. It does not matter when nothing is proxied."""
        return self.dns == 'off' and not self.always or fetch.tcp_dns(self.core.dir + '/check6')

    def write_rules(self, net, servers, always, never):
        self.six = {'proxy': 'proxy' if self.node6 else 'node'}.get(self.mode6, self.mode6)
        want = (net.key(), self.six, frozenset(servers), self.own_dns and self.settings['keepDNS'], always, never)
        if want != self.rules:
            error = system.replace('qforpi', system.proxy_rules(net, self.settings, self.cn, servers, self.six, *want[3:]))
            if error:
                raise Failure('tproxy' if 'tproxy' in error else 'firewall', error.strip()[-300:])
            self.rules = want

    def maintain(self, state, net, now):
        if 'qforpi' not in system.tables():
            # Another program has cleared the firewall.
            self.rules = None
            self.checked = LONG_AGO
        if not system.routes_intact(self.mode6):
            system.policy_routes(True)
            if self.mode6:
                system.own_address(True)
        always, never = (devices.chosen(state.devices, mode) for mode in ('proxy', 'direct'))
        if self.mode6 == 'proxy' and (now - self.asked6 >= (60 if not self.node6 else 600) or always != self.always):
            # The node may only have been down for a moment, or it is another one by now.
            self.asked6, self.always = now, always
            self.node6 = self.has_ipv6()
        read = read_rules(state)
        if now - self.resolved >= 600:
            self.resolved = now
            self.targets = self.servers(state, self.live, self.server_names(state, self.live, read))
        self.write_rules(net, self.targets, always, never)
        if self.six:
            self.advertiser.update(net, {mac for mac, _ in self.clients} - never, now)
        elif self.advertiser.told:
            self.advertiser.stop()

    # Where the nodes are

    def server_names(self, state, node, read):
        """The names that lead to nodes. The one in use always belongs to them, because its
        address must never be asked through itself."""
        hosts = {n['host'] for n in state.all() + [node] if n.get('host') and not nodes.is_ip(n['host'])}
        if not hosts:
            return []
        return sorted(hosts - (geo.listed(read('geosite.dat'), hosts, ABROAD) - {node.get('host')}))

    def lookup(self, names, server):
        """Find the addresses of all names at once, within a few seconds, where Xray will
        look for them as well."""
        now = time.monotonic()

        def one(name):
            found = fetch.lookup(name, server)
            if found:
                self.found[name] = (found[:16], now)

        due = [n for n in names if now - self.found.get(n, ((), LONG_AGO))[1] >= 540]
        threads = [threading.Thread(target=one, args=(n,), daemon=True) for n in due]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0, now + 4 - time.monotonic()))

    def servers(self, state, node, names):
        """The (address, port) pairs that devices with a proxy of their own may reach directly."""
        self.lookup(names, state.settings['local'])
        skip = RESOLVERS | {state.settings['local'], state.settings['remote']}
        out = set()
        for n in state.all() + [node]:
            host = n.get('host')
            if not host:
                continue
            for ip in [host] if nodes.is_ip(host) else self.found.get(host, ((),))[0] if host in names else ():
                a = ipaddress.ip_address(ip.partition('%')[0])
                if a.is_global and str(a) not in skip:
                    out.add((str(a), n['port']))
        return out

    # Failover

    def reachable(self):
        for i in range(TRIES):
            if i:
                self.closing.wait(3)
            path = self.socket('check')
            with contextlib.suppress(Failure):
                if path:
                    fetch.check(path, PATIENCE)
                    return True
        return False

    def probe(self, items, state):
        """Test nodes. The one in use goes through the running core if its server keeps a
        single session per key, which a second core would take away."""
        if len(items) == 1 and items[0]['id'] == self.live_id() and nodes.shares_connection(items[0]) and self.socket('check'):
            try:
                return [fetch.check(self.socket('check'), 6)[0]]
            except Failure:
                return [0]
        return core.probe(items, state.pins, state.settings['local'])

    def watch_nodes(self):
        while not self.closing.wait(30):
            state = self.store.read()
            if state.settings['failover'] and self.status == 'running':
                try:
                    self.look_after(state, self.have)
                except Failure:
                    continue
                except Exception:       # try again next time
                    continue

    def look_after(self, state, have):
        chosen, standby = state.node, self.standby
        # The page can change everything while the tests run.
        same = lambda: self.have == have and self.standby is standby and self.store.read().node.get('id') == chosen['id']
        if self.reachable():
            if standby:
                self.come_back(state, standby, same)
            return
        # The node in use comes first. If it passes now, or if nothing does, the uplink was
        # the problem. Then the chosen node, then all others in the order of the page.
        order, seen = [self.live or chosen], set()
        order += [chosen] if standby else []
        order += state.all()
        order = [n for n in order if not (n['id'] in seen or seen.add(n['id']))]
        for i in range(0, len(order), 8):
            if not same():
                return
            batch = order[i:i + 8]
            for n, ms in zip(batch, self.probe(batch, state)):
                if not ms:
                    continue
                if not same():
                    return
                if n is order[0]:
                    if not self.reachable():
                        # The node is fine, but the running core cannot reach it.
                        self.have = None
                        self.record('recover')
                        self.wake.set()
                    return
                self.failures += not standby
                self.steady = 0
                self.standby = None if n['id'] == chosen['id'] else {'node': n, 'for': chosen['id']}
                self.record('failover')
                self.wake.set()
                return

    def come_back(self, state, standby, same):
        ms = core.probe([state.node], state.pins, state.settings['local'])[0]
        if not same():
            return
        self.steady = self.steady + 1 if ms else 0
        if self.steady < min(STEADY << min(max(self.failures, 1) - 1, 8), MAX_STEADY):
            return
        c, net = self.core, self.net
        want = self.fingerprint(state, state.node, net)
        settings = {**state.settings, 'dnsTCP': self.settings['dnsTCP']}
        # A switch keeps connections alive. A node that drops UDP DNS needs a new start, which
        # finds that out.
        if (c and c.switch(lambda turn: config.node_outbounds(state.node, settings, state.pins, self.mode6, turn)) and
                (self.dns != 'udp' or fetch.udp_dns(('127.0.0.1', config.PROBE_DNS))) and same()):
            self.live, self.have = state.node, want
            self.asked6 = LONG_AGO
        else:
            # The core may be halfway. What it does has to match what the page shows.
            self.have = None
        self.standby, self.steady = None, 0
        self.record('failback')
        self.wake.set()

    # Updates that are due

    def watch_updates(self):
        from . import updates
        while not self.closing.wait(60):
            # Whatever a server sends, the next one gets its turn.
            with contextlib.suppress(Exception):
                updates.automatic(self)
            with contextlib.suppress(Exception):
                if self.dhcp.running and self.net and time.monotonic() - self.looked >= 600:
                    # The router may have been reset, or somebody has added another one.
                    self.looked = time.monotonic()
                    self.dhcp.other = dhcp.others(self.net)


def clock_ready():
    """A Pi has no clock that runs without power. Some protocols refuse a wrong time, so
    give the first synchronization after a boot a moment."""
    if not os.path.isdir('/run/systemd/timesync') or os.path.exists('/run/systemd/timesync/synchronized'):
        return True
    return float(system.read('/proc/uptime').split()[0] or 0) > 60


def first_start_since_boot():
    path = RUN + '/started'
    if os.path.exists(path):
        return False
    with open(path, 'w', encoding='utf8'):
        return True
