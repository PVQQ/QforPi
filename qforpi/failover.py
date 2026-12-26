"""Moves to another node while the chosen one is down, and back when it is steady."""
import contextlib

from . import Failure, config, core, fetch, nodes

# A node counts as down after three failed tests in a row. The node in use gets more
# time than one that is only being considered.
TRIES, PATIENCE = 3, 10
# The chosen node comes back after it has passed this many tests in a row. The number
# doubles each time it fails again, so an unstable node does not move the traffic back
# and forth.
STEADY, MAX_STEADY = 6, 120


class Failover:
    def __init__(self, service):
        self.svc = service
        self.reset()

    def reset(self):
        self.standby, self.steady, self.failures = None, 0, 0

    def wanted(self, state):
        """The chosen node, or the one that stands in for it."""
        b = self.standby
        if b and state.settings['failover'] and b['for'] == state.node['id']:
            return b['node']
        return state.node

    def watch(self):
        while not self.svc.closing.wait(30):
            state = self.svc.store.read()
            if state.settings['failover'] and self.svc.status == 'running':
                try:
                    self.look_after(state, self.svc.have)
                except Exception as e:      # try again next time
                    self.svc.journal.error('failover', e)

    def reachable(self):
        for i in range(TRIES):
            if i:
                self.svc.closing.wait(3)
            path = self.svc.socket('check')
            with contextlib.suppress(Failure):
                if path:
                    fetch.check(path, PATIENCE)
                    return True
        return False

    def probe(self, items, state, ipv6=None):
        """Test nodes. The one in use goes through the running core if its server keeps a
        single session per key, which a second core would take away."""
        svc = self.svc
        # Subscriptions can carry the same node with different group prefixes.
        live = svc.live_id().rpartition(':')[2]
        shared = {i for i, n in enumerate(items) if n['id'].rpartition(':')[2] == live and nodes.shares_connection(n)}
        if not shared:
            return core.probe(items, state.pins, state.settings['local'], ipv6=ipv6)
        path, ms = svc.socket('check'), 0
        if path:
            with contextlib.suppress(Failure):
                ms = fetch.check(path, 6)[0]
        rest = [n for i, n in enumerate(items) if i not in shared]
        times = iter(core.probe(rest, state.pins, state.settings['local'], ipv6=ipv6) if rest else [])
        return [ms if i in shared else next(times) for i in range(len(items))]

    def look_after(self, state, have):
        svc, chosen, standby = self.svc, state.node, self.standby
        # The page can change everything while the tests run.
        asked = svc.asked
        same = lambda: (svc.have == have and self.standby is standby and svc.asked == asked and
                        svc.store.read().node.get('id') == chosen['id'])
        if self.reachable():
            if standby:
                self.come_back(state, same)
            return
        # The node in use comes first. If it passes now, or if nothing does, the uplink was
        # the problem. Then the chosen node, then all others in the order of the page.
        order, seen = [svc.live or chosen], set()
        order += [chosen] if standby else []
        order += state.all()
        order = [n for n in order if not (n['id'] in seen or seen.add(n['id']))]
        width = core.probe_width()
        prefer6 = svc.mode6 == 'proxy' and state.settings['proxyAAAA'] != 'ipv4'
        for i in range(0, len(order), width):
            if not same():
                return
            batch = order[i:i + width]
            ipv6 = set() if prefer6 else None
            passed = [n for n, ms in zip(batch, self.probe(batch, state, ipv6)) if ms]
            if not passed:
                continue
            if not same():
                return
            if passed[0] is order[0]:
                if not self.reachable() and same():
                    # The node is fine, but the running core cannot reach it.
                    svc.have = None
                    svc.record('recover')
                    svc.wake.set()
                return
            # Keep page order within each group. Never delay recovery for another batch.
            n = next((n for n in passed if n['id'] in ipv6), passed[0]) if ipv6 else passed[0]
            self.failures += not standby
            self.steady = 0
            self.standby = None if n['id'] == chosen['id'] else {'node': n, 'for': chosen['id']}
            svc.record('failover')
            svc.wake.set()
            return

    def come_back(self, state, same):
        svc = self.svc
        ms = self.probe([state.node], state)[0]
        if not same():
            return
        self.steady = self.steady + 1 if ms else 0
        if self.steady < min(STEADY << min(max(self.failures, 1) - 1, 8), MAX_STEADY):
            return
        c, net = svc.core, svc.net
        want = svc.fingerprint(state, state.node, net)
        settings = {**state.settings, 'dnsTCP': svc.settings['dnsTCP']}
        # A switch keeps connections alive. A node that drops UDP DNS needs a new start, which
        # finds that out.
        if (c and c.switch(lambda turn: config.node_outbounds(state.node, settings, state.pins, svc.mode6, turn)) and
                (svc.dns != 'udp' or fetch.udp_dns(('127.0.0.1', config.PROBE_DNS))) and same()):
            svc.live, svc.have = state.node, want
            svc.ask_ipv6_again()
        else:
            # The core may be halfway. What it does has to match what the page shows.
            svc.have = None
        self.standby, self.steady = None, 0
        svc.record('failback')
        svc.wake.set()
