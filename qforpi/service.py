"""Keeps the gateway in the state that the user has saved.

A single thread compares that state with what runs, every few seconds and whenever it
is woken, and changes what differs. Nothing else touches Xray or the rules. The kernel
tells when the network or the firewall has changed, so most rounds find nothing to do
and start no program."""
import collections
import contextlib
import ipaddress
import itertools
import json
import os
import threading
import time

from . import DATA, RULES, RUN, Failure, config, core, devices, dhcp, fetch, health, netlink, nodes, ra, rules, system
from .failover import Failover
from .journal import Journal
from .names import Names

TICK = 5
# How often to look at the network and the firewall without having heard of a change
LOOK = 60
LONG_AGO = -1000


def differences(names, old, new):
    return '+'.join(name for name, a, b in itertools.zip_longest(names, old, new) if a != b)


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
        self.have = self.base = self.rules = self.held = None
        self.why = ''           # there is no network
        self.dns, self.six, self.mode6, self.node6 = '', '', '', False
        self.cn, self.targets, self.sent = ((), ()), set(), set()
        self.seen_state = self.seen_live = None
        self.hosts = []
        self.journal = Journal()
        failed = lambda where: lambda e: self.journal.error(where, e)
        self.failover = Failover(self)
        self.names = Names(self.wake_up, failed('names'))
        self.clients = []
        self.own_dns = False
        self.crashes = collections.deque(maxlen=4)
        # In the clock that starts with the Pi. LONG_AGO makes something due at once.
        self.retry = 0
        self.looked = self.asked6 = self.searched = LONG_AGO
        self.stale = True       # something may have changed since the last look
        self.blind = False      # the kernel does not tell about changes
        self.advertiser = ra.Advertiser(failed('ipv6'))
        self.dhcp = dhcp.Server(failed('dhcp'))
        self.traffic = devices.Traffic(failed('traffic'))
        self.load = health.Load()
        self.telling = threading.Lock()     # for the status and the next one
        self.writing = threading.Lock()     # for the rules and what is known about them
        self.asked = 0          # how often the state has changed
        self.done = 0           # what the loop has seen of that
        self.failed = False
        self.shut = False       # forwarding is off, the last resort of strict mode
        self.met = 0            # when it first had a network
        self.last6 = 0          # when the network last had IPv6
        self.looking6 = False   # a thread asks whether the node has IPv6
        self.dual = False       # actual AAAA policy of the running resolver
        self.results6 = collections.deque()
        self.missed6 = False
        self.found = None       # the network at the last look
        self.marked = None      # what strict_file has written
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

    @property
    def blocked(self):
        """Whether strict mode keeps devices offline because the proxy cannot run."""
        return self.failed and (self.held is not None or self.shut)

    def record(self, event, error=None):
        self.journal.event(event, error.key if error else 'ok')

    def wake_up(self):
        self.wake.set()

    def changed(self, forget_standby=False):
        """The saved state is new. Look at it now."""
        if forget_standby:
            self.failover.reset()
        with self.telling:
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
        self.set_status('starting' if state.enabled and state.node else 'off')
        if not state.enabled or not state.node:
            # What a service that was killed has left behind.
            system.clean_up()
        for work in (self.failover.watch, lambda: self.names.watch(self.closing), self.watch_kernel, self.watch_updates):
            threading.Thread(target=work, daemon=True).start()
        while not self.closing.is_set():
            self.wake.clear()
            asked = self.asked
            try:
                self.tick()
            except Failure as e:
                if self.closing.is_set():
                    break
                self.journal.error('proxy', e)
                self.fail(e, asked)
            except Exception as e:      # the gateway must outlive a mistake in here
                self.journal.error('service', e)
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
            self.journal.event(status, 'state')
        self.status, self.detail = status, detail
        with contextlib.suppress(OSError), open(RUN + '/status', 'w', encoding='ascii') as f:
            f.write(status)

    def fail(self, e, asked):
        """Give up for now. Without the rules, traffic goes out directly. Strict mode does
        not allow that."""
        self.failed, self.retry, self.stale = True, time.monotonic() + 60, True
        self.halt(hold=self.strict(self.store.look()))
        self.set_status(e.key, e.value)
        if asked != self.asked:
            # Something else has been chosen in the meantime. Try that at once.
            self.failed, self.retry = False, 0
            self.set_status('starting')

    def strict(self, state):
        return state.enabled and bool(state.node) and bool(state.settings['strict'])

    def announce(self, net, state, never, now):
        """Have the devices send their IPv6 here."""
        lifetime = ra.LONG if state.settings['strict'] == 'always' else ra.LIFETIME
        self.advertiser.update(net, {mac for mac, _ in self.clients} - never, now, lifetime)

    def halt(self, hold=False):
        """Stop the proxy and leave a plain gateway, or with hold one that lets nothing out.
        IPv6 has to keep coming here for that. A service that ends finds out by itself what
        is to come after it."""
        state = self.store.look()
        if self.closing.is_set():
            hold = bool(self.core or self.held) and system.staying(self.strict(state))
        if hold and self.net:
            self.hold(self.net, state)
        else:
            self.advertiser.stop()
            self.held = None
        system.clean_up(keep=hold)
        if not hold:
            self.shut = False
        self.rules = self.have = self.live = None
        self.six = self.dns = ''
        self.node6 = self.dual = self.missed6 = False
        c, self.core = self.core, None
        if c:
            c.stop()

    def hold(self, net, state):
        """Let nothing out that belongs to the proxy, until write_rules has its own."""
        want = self.holding(net, state, self.failed)
        with self.writing:
            if want == self.held:
                return
            error = system.replace('qforpi', rules.hold(net, *want[1:]))
            self.held, self.rules = None if error else want, None
        if error:
            self.journal.error('firewall', 'firewall')
            if self.strict(state):
                self.shut_off()

    def rescue(self):
        """Somebody has thrown away the rules. The loop writes them again, but in the middle
        of a start it takes a while to notice. Strict mode does not wait for that."""
        state, net = self.store.look(), self.net
        if not net or not self.strict(state):
            return
        with self.writing:
            if not (self.rules or self.held) or 'qforpi' in system.tables():
                return
            self.held = None
        self.hold(net, state)

    def shut_off(self):
        if not self.shut:
            system.stop_forwarding()
            self.shut = True

    def holding(self, net, state, longer):
        """What to hold back and what not. While the proxy starts, that is everything. If it
        takes longer, the mainland stays within reach, as that does not use the proxy."""
        never, always = (devices.chosen(state.devices, mode) for mode in ('direct', 'proxy'))
        return net.key(), never, always, self.cn if longer and state.settings['mode'] == 'split' else ((), ())

    def strict_file(self, net, state):
        """What applies if this service dies, for the one that cleans up after it."""
        limit = 0 if state.settings['strict'] == 'always' else 300
        want = (*self.holding(net, state, True), limit) if self.strict(state) else ()
        if want == self.marked:
            return
        try:
            if want:
                with open(system.STRICT + '.new', 'w', encoding='utf8') as f:
                    f.write(system.whole('qforpi', rules.hold(net, *want[1:])))
                os.replace(system.STRICT + '.new', system.STRICT)
            else:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(system.STRICT)
            self.marked = want
        except OSError as e:
            self.journal.error('service', e)

    def expire_settings(self, trial):
        """No browser, clock synchronization or further request is needed to undo a trial."""
        if not trial or trial.remaining():
            return
        with self.store.lock:
            if self.store.trial is trial:
                self.store.resolve(trial.id)
                self.record('rollback')
                self.changed(forget_standby=True)

    def tick(self):
        self.expire_settings(self.store.look().trial)
        asked, now, state = self.asked, time.monotonic(), self.store.look()
        fresh = self.stale or self.blind or now - self.looked >= LOOK
        if fresh:
            self.stale, self.looked = False, now
            self.found, self.why = system.find_net(self.dev)
            if not self.found:
                self.stale = True       # ip may only have failed
            try:
                tables = system.tables()
            except OSError as e:
                self.journal.error('firewall', e)
                self.stale, tables = True, ('qforpi_base', 'qforpi')
            # Another program may have cleared the firewall.
            if 'qforpi_base' not in tables:
                self.base = None
            if 'qforpi' not in tables:
                self.rules = self.held = None
        net, on, strict = self.found, state.enabled and bool(state.node), self.strict(state)
        if net:
            # The rules are for one network interface, and somebody may have thrown them away.
            # All that follows takes a moment, in which nothing should get out.
            lost = self.core and (self.rules is None or self.net.dev != net.dev)
            if on and (lost if self.core else strict or not self.failed):
                self.hold(net, state)
            self.net = net
            self.be_gateway(net, state, fresh, open=not strict or self.held is not None or self.rules is not None)
            self.strict_file(net, state)
            self.clients = self.devices(net)
            self.traffic.sample(net, self.clients, clock_ready(), 15)
            self.traffic.save(600)
        if not on:
            if self.have or self.held is not None or self.status != 'off' or fresh and 'qforpi' in tables:
                self.failed = False
                self.halt()
                self.failover.standby = None
                self.names.want([], '')
                if 'qforpi' in system.tables():
                    # Devices are still held. Do not say that they are not, and try again.
                    raise Failure('firewall')
                self.set_status('off')
            return
        if not net:
            # The rules and the listeners outlast a cable that is out for a while.
            self.set_status('ownGateway' if self.why == 'ownGateway' else 'waiting')
            if not self.core or self.why == 'ownGateway':
                if self.core or self.rules is not None:
                    self.halt(hold=strict)
            if strict:
                # The next one may come on another interface, for which there are no rules.
                self.shut_off()
            return
        self.met = self.met or now
        if not self.core and (not clock_ready() or now - self.met < 6 and self.expects_ipv6(state, net)):
            self.set_status('waiting')
            return
        node = self.failover.wanted(state)
        want = self.fingerprint(state, node, net)
        if self.core and not self.core.alive:
            error = self.core.error()
            self.journal.error('proxy', 'xrayEnded')
            self.crashes.append(now)
            self.have = None
            if len(self.crashes) == 4 and now - self.crashes[0] < 120:
                self.crashes.clear()
                raise Failure('core', error)
        if want != self.have:
            if now < self.retry or self.closing.is_set():
                if self.failed and self.held is not None and self.addressing(state, net):
                    # Or else IPv6 would go around the Pi.
                    self.announce(net, state, devices.chosen(state.devices, 'direct'), now)
                return
            self.journal.event('launch', self.reason(want))
            self.launch(state, node, net, want)
            self.strict_file(net, state)
        self.maintain(state, net, now, fresh)
        with self.telling:
            if asked == self.asked:
                self.set_status('running')

    def fingerprint(self, state, node, net):
        """Everything that needs a new start of Xray when it changes. For all else about the
        network, new rules are enough."""
        settings = {k: v for k, v in state.settings.items() if k not in config.PASSIVE}
        plain = {k: v for k, v in node.items() if k not in ('name', 'id')}
        pin = state.pins.get(nodes.server_key(node)) if node.get('insecure') else ''
        files = system.read(rules_dir(state) + '/geo.json')
        return json.dumps([settings, [plain, pin], [state.geo, files], [net.addr, net.router], self.keeps6(state, net)], sort_keys=True)

    def reason(self, want):
        """Why Xray has to start, for the report."""
        if not self.have:
            return 'new'
        old, new = json.loads(self.have), json.loads(want)
        found = differences(('settings', 'node', 'rules', 'network', 'ipv6'), old, new)
        return found + (':' + differences(('addr', 'router'), old[3], new[3]) if old[3] != new[3] else '')

    def addressing(self, state, net):
        """What to do with IPv6: nothing where the network has none."""
        mode = state.settings['ipv6']
        return mode if mode != 'direct' and net.routed6 and net.link6 and net.global6 else ''

    def expects_ipv6(self, state, net):
        """After a boot, IPv6 takes a few seconds longer. Without this pause, Xray would have
        to start twice, and cut the first connections."""
        return (state.settings['ipv6'] != 'direct' and bool(net.link6) and not self.addressing(state, net) and
                float(system.read('/proc/uptime').split()[0] or 0) < 180)

    def keeps6(self, state, net):
        """The same for a running Xray. If IPv6 is gone for a while, it can stay as it is."""
        return self.addressing(state, net) or (self.mode6 if self.core and self.mode6 == state.settings['ipv6'] else '')

    @staticmethod
    def within(net, pairs):
        lan = ipaddress.ip_network(net.lan)
        return [d for d in pairs if ipaddress.ip_address(d[1]) in lan]

    def devices(self, net):
        try:
            return self.within(net, system.devices())
        except OSError as e:
            self.journal.error('firewall', e)
            return self.within(net, self.clients)

    def be_gateway(self, net, state, fresh, open=True):
        """The part that works without the proxy, too. It only forwards if the way is open,
        because strict mode without any rules has nothing but this."""
        changed = self.dhcp.follow(net, state.dhcp)
        look = changed or fresh or not self.base or self.base[0] != net.key()
        if look:
            self.own_dns = system.answers_dns(net.addr)
        # While the proxy is off, a device that asks the Pi for names still needs answers.
        dns = '' if self.own_dns else state.settings['local']
        base = (net.key(), dns, net.near6)
        if base != self.base:
            # Those that this service, or the one before it, has seen. Nothing is left in the
            # kernel if another program has cleared the firewall.
            known = self.devices(net) or self.within(net, self.clients)
            self.traffic.sample(net, known, clock_ready(), 0)
            error = system.renew(rules.base(net, dns))
            if error:
                raise Failure('firewall', error.strip()[-300:])
            system.remember(known)
            self.base = base
        if open and (look or self.shut):
            system.be_router(net)
            self.shut = False
        elif not open:
            self.shut_off()
        if look:
            system.make_way(net, self.port, dhcp=self.dhcp.running)

    # Xray and its rules

    def launch(self, state, node, net, want):
        self.set_status('starting')
        s = dict(state.settings)
        read = read_rules(state)
        try:
            config.check_categories(s, read)
        except Failure as e:
            raise Failure('entry', e.value) if e.key == 'entry' else e
        self.cn = config.kernel_ranges(s, read('geoip.dat')) if s['mode'] == 'split' else ([], [])
        six = self.keeps6(state, net)
        if six and not system.own_address(True):
            raise Failure('firewall', 'ip -6 addr')
        names = self.follow_names(state, node, read)
        self.names.wait(node.get('host', ''), 2)
        # Only preconfigure AAAA when the holding firewall already blocks DNS.
        # While switching nodes existing clients could still reach this listener.
        ready = bool(self.addressing(state, net))
        initial = ready and self.held is not None
        start = lambda: self.start_core(state, node, net, s, six, names, initial, lan6=ready)
        start()
        self.dns = config.proxy_dns(s)
        # A node that drops UDP DNS would delay every lookup. Find out before taking over
        # any traffic, and start once more with TCP alone.
        if self.dns == 'udp' and not fetch.udp_dns(('127.0.0.1', config.PROBE_DNS)):
            s['dnsTCP'] = True
            start()
            self.dns = 'tcp-after-probe'
        if self.closing.is_set():
            raise Failure('service')
        self.settings, self.mode6 = s, six
        self.asked6 = time.monotonic()
        always, never = (devices.chosen(state.devices, mode) for mode in ('proxy', 'direct'))
        self.node6 = (fetch.has_ipv6(self.core.dir + '/check6')
                      if six == 'proxy' and (self.dns != 'off' or always) else None)
        self.missed6 = False
        if self.dual != config.proxy_aaaa(s, six, self.node6, ready):
            self.start_core(state, node, net, s, six, names, self.node6, lan6=ready)
        if not system.policy_routes(True, six):
            raise Failure('firewall', 'ip rule')
        self.rules, self.seen_state = None, state
        self.write_rules(net, self.names.servers(state, node, names), always, never)
        self.failed = False
        if self.shut:
            system.be_router(net)
            self.shut = False
        system.widen(True)
        self.live, self.have = node, want

    def follow_names(self, state, node, read):
        """Keep looking up the servers of all nodes. Return their names."""
        names = self.names.of(state, node, read, system.read(rules_dir(state) + '/geo.json') + rules_dir(state))
        self.names.want(names, state.settings['local'], node.get('host', ''))
        self.hosts = names
        return names

    def start_core(self, state, node, net, s, six, names, node6, *, lan6):
        old, self.core = self.core, None
        if old:
            old.stop()
        c = core.Core(lambda sockets: config.build(node, s, net.addr, sockets, names, net.router, six, state.pins, node6, lan6),
                      rules_dir(state), self.wake.set, self.closing)
        self.core = c
        ports = [(config.RESOLVER, 'tcp'), (config.RESOLVER, 'udp')] + ([(config.RESOLVER, 'udp6')] if six else [])
        for port in (config.TPROXY, config.EVERYTHING):
            ports += [(port, 'tcp')] + ([(port, 'udp')] if s['udp'] else []) + ([(port, 'tcp6')] if six == 'proxy' else [])
        listeners = ['check', 'relay', 'api']
        if six == 'proxy':
            listeners.extend(config.ipv6_names())
        if config.remote6(s):
            listeners.append('check-remote')
        c.wait(listeners, ports)
        self.dual = config.proxy_aaaa(s, six, node6, lan6)

    def look_for_ipv6(self, c, turn, node):
        """Do not block the firewall loop, or apply an old probe to a new node."""
        try:
            self.results6.append((c, turn, node, fetch.has_ipv6(c.dir + '/check6')))
        finally:
            self.looking6 = False
            self.wake.set()

    def ask_ipv6_again(self):
        self.asked6 = LONG_AGO
        self.missed6 = False

    def refresh_ipv6(self, state, net, now):
        while self.results6:
            c, turn, node, found = self.results6.popleft()
            if c is not self.core or turn != c.turn or node is not self.live:
                continue
            # Confirm a loss before resetting connections. A single timeout
            # during a short interruption should not reconfigure the gateway.
            if self.node6 and not found and not self.missed6:
                self.missed6 = True
            else:
                self.node6, self.missed6 = found, False
        interval = 15 if self.missed6 else 60 if not self.node6 else 300
        if not self.looking6 and now - self.asked6 >= interval:
            self.asked6, self.looking6 = now, True
            threading.Thread(target=self.look_for_ipv6, args=(self.core, self.core.turn, self.live), daemon=True).start()
        # Keep a short interruption (e.g. prefix renewal) from cutting sessions.
        ready = bool(self.addressing(state, net)) or self.dual and now - self.last6 < 60
        if self.dual != config.proxy_aaaa(self.settings, self.mode6, self.node6, ready):
            self.set_status('starting')
            self.start_core(state, self.live, net, self.settings, self.mode6, self.hosts, self.node6, lan6=ready)

    def write_rules(self, net, servers, always, never):
        needs_node = self.dns != 'off' or bool(always)
        self.six = 'node' if self.mode6 == 'proxy' and needs_node and not self.node6 else self.mode6
        want = (net.key(), self.six, self.own_dns and self.settings['keepDNS'], always, never)
        if want == self.rules and servers == self.sent:
            return
        if want == self.rules and not system.nft(rules.new_nodes(servers)):
            self.sent = servers
            return
        with self.writing:
            error = system.replace('qforpi', rules.proxy(net, self.settings, self.cn, servers, self.six, *want[2:]))
            if error:
                self.rules = None
                raise Failure('tproxy' if 'tproxy' in error else 'firewall', error.strip()[-300:])
            self.rules, self.sent, self.held = want, servers, None

    def maintain(self, state, net, now, fresh):
        if fresh and not system.routes_intact(self.mode6):
            if self.mode6 and not system.own_address(True):
                raise Failure('firewall', 'ip -6 addr')
            if not system.policy_routes(True, self.mode6):
                raise Failure('firewall', 'ip rule')
        always, never = (devices.chosen(state.devices, mode) for mode in ('proxy', 'direct'))
        if self.mode6 == 'proxy':
            if self.dns == 'off' and not always:
                # A direct-only network has no reason to contact a proxy.
                self.node6, self.missed6, self.asked6 = None, False, LONG_AGO
                self.results6.clear()
            else:
                self.refresh_ipv6(state, net, now)
        if state is not self.seen_state or self.seen_live is not self.live:
            # Subscriptions can bring new nodes, and those have names.
            self.follow_names(state, self.live, read_rules(state))
            self.seen_state, self.seen_live = state, self.live
        self.write_rules(net, self.names.servers(state, self.live, self.hosts), always, never)
        if self.six and self.addressing(state, net):
            self.announce(net, state, never, now)
            self.last6 = now
        elif self.advertiser.net and not (self.six and (self.strict(state) or now - self.last6 < 15)):
            # Not at once, because with a new prefix there is no address for a moment.
            self.advertiser.stop()

    def sends_ipv6(self):
        """The devices that have sent IPv6 through the Pi in the last minutes."""
        try:
            return set(system.learned('seen6'))
        except OSError as e:
            self.journal.error('firewall', e)
            return set()

    def ipv6_state(self, mac, here):
        """How far the Pi has got with the IPv6 of a device. here has those that were seen
        to send some through the Pi."""
        a = self.advertiser
        if mac in a.failed:
            return 'failed'
        return ('taken' if mac in here else 'told') if mac in a.told else ''

    # Updates that are due

    def watch_kernel(self):
        """Look again as soon as somebody else has changed the network or the firewall. What
        we change ourselves comes by here as well, and causes one more look."""
        try:
            watch, tables = netlink.Watch(), None
        except OSError as e:
            self.journal.error('service', e)
            self.blind = True
            return
        self.stale = True       # something may have changed before this
        while not self.closing.is_set():
            try:
                pause = 0.2 if self.strict(self.store.look()) else 1
                changed, now = watch.wait(pause), system.tables()
            except Exception as e:
                self.journal.error('service', e)
                self.stale = True
                self.closing.wait(TICK)
                continue
            # Look for ours even if nothing seems to be new. Somebody may have cleared the
            # firewall twice, with our repair in between.
            missing = self.base and 'qforpi_base' not in now or (self.rules or self.held) and 'qforpi' not in now
            if not changed and not missing and now == tables:
                continue
            tables, self.stale = now, True
            if missing:
                self.rescue()
            else:
                # Several changes come together. Looking all the time is of no use.
                self.closing.wait(max(0.1, self.looked + pause - time.monotonic()))
                self.stale = True
            self.wake.set()

    def watch_updates(self):
        from . import updates
        weak = False
        while not self.closing.wait(60):
            # Whatever a server sends, the next one gets its turn.
            try:
                if not self.store.look().trial:
                    updates.automatic(self)
            except Exception as e:
                self.journal.error('update', e)
            try:
                if self.dhcp.running and self.net and time.monotonic() - self.searched >= 600:
                    # The router may have been reset, or somebody has added another one.
                    self.searched = time.monotonic()
                    self.dhcp.other = dhcp.others(self.net)
                was, weak = weak, 'power' in health.trouble()[0]
                if weak and not was:
                    self.journal.error('pi', 't_power')
            except Exception as e:
                self.journal.error('service', e)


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
