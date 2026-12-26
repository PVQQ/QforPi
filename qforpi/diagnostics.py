"""On-demand diagnostics. No background tracking or stored public addresses."""
import contextlib
import http.client
import ipaddress
import threading
import time

from . import Failure, config, fetch, preview

# Literal destinations also keep a broken DNS service from spoiling the comparison.
_TRACE = {4: '1.1.1.1', 6: '2606:4700:4700::1111'}
_slots = threading.BoundedSemaphore(4)


def exit_address(family, relay, deadline):
    """One verified HTTPS connection, no redirects or fallback to another path."""
    try:
        with contextlib.closing(fetch.Connection(_TRACE[family], 443, relay, deadline)) as c:
            c.request('GET', '/cdn-cgi/trace', headers={'Connection': 'close'})
            c.sock.settimeout(max(.1, deadline - time.monotonic()))
            with c.getresponse() as response:
                if response.status != 200:
                    return ''
                body = response.read(2049)
                if len(body) > 2048 or response.length or time.monotonic() > deadline:
                    return ''
        values = [line[3:] for line in body.decode('ascii').splitlines() if line.startswith('ip=')]
        if len(values) == 1 and '%' not in values[0]:
            ip = ipaddress.ip_address(values[0])
            if (ip.version == family and ip.is_global and not ip.is_multicast and not ip.is_reserved and
                    not getattr(ip, 'ipv4_mapped', None) and not getattr(ip, 'is_site_local', False)):
                return str(ip)
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return ''


def exits(relay):
    """Four short-lived probes at most across all pages, with one deadline."""
    deadline = time.monotonic() + 6
    found = dict.fromkeys(('direct4', 'direct6', 'proxy4', 'proxy6'), '')

    def check(name, via):
        try:
            found[name] = exit_address(int(name[-1]), via, deadline)
        finally:
            _slots.release()

    jobs = []
    for name in found:
        through = name.startswith('proxy')
        if through and not relay:
            continue
        if not _slots.acquire(blocking=False):
            raise Failure('busy')
        job = threading.Thread(target=check, args=(name, relay if through else ''), daemon=True)
        try:
            job.start()
        except RuntimeError:
            _slots.release()
            raise Failure('busy') from None
        jobs.append(job)
    for job in jobs:
        job.join(max(0, deadline - time.monotonic()))
    return dict(found)


class Diagnostics:
    def _context(self):
        """Do not attach old observations to a new network, configuration or node."""
        svc, net = self.svc, self.current_net()
        return (svc.asked, svc.status, svc.live_id(), svc.core, getattr(svc.core, 'turn', None),
                svc.six, svc.dual, svc.dns, svc.own_dns, net and (net.key(), net.link6, tuple(net.global6)))

    def do_exitCheck(self, request):
        if request.get('consent') is not True:
            raise Failure('settings')
        before = self._context()
        relay = self.svc.socket('relay') if self.current_status() == 'running' else ''
        found = exits(relay)
        if self._context() != before:
            raise Failure('ipv6Changed')
        return found

    def do_routeTest(self, request):
        return preview.predict(self.store.look(), preview.target(request.get('target')))

    def do_dnsAudit(self, request):
        """Check the gateway's resolver. Client settings and encrypted DNS are not visible here."""
        before, net, state = self._context(), self.current_net(), self.store.look()
        if self.current_status() != 'running' or not net:
            raise Failure('dnsFail')
        s, name = state.settings, 'www.google.com'
        direct_only = config.proxy_dns(s) == 'off'
        if direct_only or name in self.svc.hosts:
            route = 'direct'
        else:
            prediction = preview.predict(state, name)
            route = 'unknown' if prediction.get('approximate') else prediction['route']
        server = {'direct': s['local'], 'proxy': s['remote']}.get(route, '')
        start = time.monotonic()
        try:
            ok = any(answers for _, answers, _ in fetch.lookups([name], net.addr, port=config.RESOLVER, wait=2, tries=2))
        except OSError:
            ok = False
        ms = int((time.monotonic() - start) * 1000)
        lan = self.do_ipv6Check({'diagnose': True})
        if self._context() != before:
            raise Failure('ipv6Changed')
        return {'ok': ok, 'ms': ms, 'route': route, 'server': server, 'directOnly': direct_only,
                'ownDNS': self.svc.own_dns and s['keepDNS'], 'rdnss': lan['rdnss'], 'rival': lan['rival'],
                'bypass': sum(path == 'around' for path in lan['devices'].values())}
