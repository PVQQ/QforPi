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

    def probe(self, items, state):
        """Test nodes. The one in use goes through the running core if its server keeps a
        single session per key, which a second core would take away."""
        svc = self.svc
        if len(items) == 1 and items[0]['id'] == svc.live_id() and nodes.shares_connection(items[0]) and svc.socket('check'):
            try:
                return [fetch.check(svc.socket('check'), 6)[0]]
            except Failure:
                return [0]
        return core.probe(items, state.pins, state.settings['local'])

    def look_after(self, state, have):
        svc, chosen, standby = self.svc, state.node, self.standby
        # The page can change everything while the tests run.
        same = lambda: svc.have == have and self.standby is standby and svc.store.read().node.get('id') == chosen['id']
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
        for i in range(0, len(order), width):
            if not same():
                return
            batch = order[i:i + width]
            for n, ms in zip(batch, self.probe(batch, state)):
                if not ms:
                    continue
                if not same():
                    return
                if n is order[0]:
                    if not self.reachable():
                        # The node is fine, but the running core cannot reach it.
                        svc.have = None
                        svc.record('recover')
                        svc.wake.set()
                    return
                self.failures += not standby
                self.steady = 0
                self.standby = None if n['id'] == chosen['id'] else {'node': n, 'for': chosen['id']}
                svc.record('failover')
                svc.wake.set()
                return

    def come_back(self, state, same):
        svc = self.svc
        ms = core.probe([state.node], state.pins, state.settings['local'])[0]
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
