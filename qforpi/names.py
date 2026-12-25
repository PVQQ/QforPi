"""Where the servers of the nodes are.

Devices may run a proxy app of their own that leads to one of our nodes. Their traffic
to it goes out directly, so the rules need the addresses of all nodes."""
import ipaddress
import threading
import time

from . import fetch, geo, nodes

# Subscriptions often carry nodes that only show a text, and give them the address of
# something well known. That must not take a resolver or a site off the proxy.
RESOLVERS = set('1.1.1.1 1.0.0.1 8.8.8.8 8.8.4.4 9.9.9.9 149.112.112.112 208.67.222.222 208.67.220.220 '
                '223.5.5.5 223.6.6.6 119.29.29.29 114.114.114.114'.split())
ABROAD = set('geolocation-!cn gfw proxy google youtube github cloudflare telegram twitter netflix openai microsoft apple'.split())
LONG_AGO = -1000


class Names:
    def __init__(self):
        self.found = {}         # server name: (addresses, when)

    @staticmethod
    def of(state, node, read):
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
