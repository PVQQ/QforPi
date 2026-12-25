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

from . import DATA, RULES, RUN, Failure, config, core, devices, dhcp, fetch, nodes, ra, rules, system
from .failover import Failover
from .names import Names

TICK = 5
LONG_AGO = -1000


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
        self.failover = Failover(self)
        self.names = Names(lambda: self.wake.set())
        self.clients = []
        self.own_dns = False
        self.events = collections.deque(maxlen=40)
        self.crashes = collections.deque(maxlen=4)
        # In the clock that starts with the Pi. LONG_AGO makes something due at once.
        self.retry = 0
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
            self.failover.reset()
        self.asked += 1
        self.retry, self.failed = 0, False
        self.crashes.clear()
        state = self.store.read()
        if state.enabled and state.node and (not self.active or self.net and self.have and
                                             self.fingerprint(state, self.failover.wanted(state), self.net) != self.have):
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
        threading.Thread(target=self.failover.watch, daemon=True).start()
        threading.Thread(target=self.watch_updates, daemon=True).start()
        threading.Thread(target=self.names.watch, args=(self.closing,), daemon=True).start()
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
            system.replace('qforpi', rules.hold(self.net, devices.chosen(self.store.read().devices, 'direct')))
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
            self.holding = not system.replace('qforpi', rules.hold(net, devices.chosen(state.devices, 'direct')))
        if net:
            self.net = net
            self.be_gateway(net, now, state)
            self.clients = self.devices(net)
            self.traffic.sample(net, self.clients, clock_ready(), 15)
            self.traffic.save(600)
        if not state.enabled or not state.node:
            if self.have or self.status != 'off':
                self.halt()
                self.failover.standby = None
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
        node = self.failover.wanted(state)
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

    def fingerprint(self, state, node, net):
        """Everything that needs a new start of Xray when it changes."""
        settings = {k: v for k, v in state.settings.items() if k not in config.PASSIVE}
        plain = {k: v for k, v in node.items() if k not in ('name', 'id')}
        pin = state.pins.get(nodes.server_key(node)) if node.get('insecure') else ''
        files = system.read(rules_dir(state) + '/geo.json')
        return json.dumps([settings, plain, pin, state.geo, files, net.key(), self.addressing(state, net)], sort_keys=True)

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
            error = system.renew(rules.base(net, dns))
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
        names = self.follow_names(state, node, read)
        self.names.wait(node.get('host', ''), 2)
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
        self.targets = self.names.servers(state, node, names)
        self.write_rules(net, self.targets, self.always, never)
        system.widen(True)
        self.live, self.have = node, want

    def follow_names(self, state, node, read):
        """Keep looking up the servers of all nodes. Return their names."""
        names = self.names.of(state, node, read, system.read(rules_dir(state) + '/geo.json') + rules_dir(state))
        self.names.want(names, state.settings['local'], node.get('host', ''))
        return names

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

    def ask_ipv6_again(self):
        self.asked6 = LONG_AGO

    def write_rules(self, net, servers, always, never):
        self.six = {'proxy': 'proxy' if self.node6 else 'node'}.get(self.mode6, self.mode6)
        want = (net.key(), self.six, frozenset(servers), self.own_dns and self.settings['keepDNS'], always, never)
        if want != self.rules:
            error = system.replace('qforpi', rules.proxy(net, self.settings, self.cn, servers, self.six, *want[3:]))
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
        self.targets = self.names.servers(state, self.live, self.follow_names(state, self.live, read))
        self.write_rules(net, self.targets, always, never)
        if self.six:
            self.advertiser.update(net, {mac for mac, _ in self.clients} - never, now)
        elif self.advertiser.told:
            self.advertiser.stop()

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
