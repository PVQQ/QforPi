"""What the page can ask for. Every action takes and returns plain JSON."""
import os
import re
import threading
import time

from . import VERSION, Failure, config, core, devices, dhcp, fetch, health, journal, nodes, ra, service, store, system, updates
from .diagnostics import Diagnostics


class Api(Diagnostics):
    def __init__(self, svc):
        self.svc, self.store = svc, svc.store
        self.checking = threading.Lock()
        self.dhcp_change = threading.Lock()
        self.stops = 0
        self.next_solicitation = 0

    def call(self, request):
        action = request.get('action')
        method = getattr(self, 'do_' + action, None) if isinstance(action, str) and action.isalnum() else None
        if not method:
            raise Failure('settings')
        quiet = action in ('state', 'detail', 'subscription', 'report', 'test', 'checkUpgrade', 'backup', 'health', 'ipv6Check',
                           'clearErrors', 'routeTest', 'dnsAudit', 'exitCheck')
        try:
            trial = self.store.look().trial
            if trial:
                self.svc.expire_settings(trial)
                if self.store.trial and not quiet and action not in ('check', 'dnsCheck', 'stop', 'confirmSettings', 'revertSettings'):
                    raise Failure('rollbackPending')
            reply = method(request)
        except Failure as e:
            if not quiet:
                self.svc.record(action, e)
            raise
        if not quiet:
            self.svc.record(action)
        return reply

    # The whole picture

    def current_net(self):
        """The service retains the previous network while waiting for a gateway."""
        return None if self.svc.why else self.svc.net

    def current_status(self):
        svc = self.svc
        if svc.status == 'running' and svc.why:
            return 'ownGateway' if svc.why == 'ownGateway' else 'waiting'
        return svc.status

    def summary(self, state=None, **more):
        svc, state = self.svc, state or self.store.look()
        rows, groups, known = [], [], set()
        row = lambda n, group, **k: {'id': n['id'], 'name': n['name'], 'type': nodes.NAMES[n['type']], 'group': group, **k}
        for g in state.groups:
            groups.append({'id': g['id'], 'name': g['name'], 'count': len(g['nodes']), 'updated': g['updated']})
            rows += [row(n, g['id']) for n in g['nodes']]
        rows += [row(n, 'manual') for n in state.manual]
        known = {r['id'] for r in rows}
        net, status = self.current_net(), self.current_status()
        running = status == 'running'
        live = svc.live if running else None
        standby = live['id'] if live and live['id'] != state.node.get('id') else ''
        # What is in use may have left its subscription.
        for n in (state.node, live):
            if n and n['id'] not in known:
                rows.append(row(n, 'snapshot', snapshot=True))
                known.add(n['id'])
        six = self.active_ipv6(state)
        return {
            'version': VERSION, 'core': core.version(), 'status': status, 'detail': svc.detail,
            'blocked': svc.blocked, 'broken': self.store.broken, 'enabled': state.enabled, 'options': state.settings,
            'optionsRevision': state.revision(), 'rollback': state.trial.summary() if state.trial else None,
            'active': state.node.get('name', ''), 'standby': standby, 'groups': groups, 'nodes': rows,
            'geo': updates.rules_info(state), 'customGeo': bool(service.slot(state)), 'upgrade': updates.progress(),
            'dns': svc.dns if running else '', 'ipv6': six, 'ownDNS': bool(net and svc.own_dns),
            'node6': svc.node6 if six in ('proxy', 'node') else None, 'dual': svc.dual if running else None,
            'recheck6': six == 'proxy' and svc.missed6,
            'net': {'dev': net.dev, 'addr': net.addr, 'prefix': net.prefix, 'router': net.router,
                    'ipv6': bool(net.routed6 and net.global6 and net.link6)} if net else None,
            'devices': self.device_rows(state, six), 'dhcp': {**state.dhcp, 'running': svc.dhcp.running, 'error': svc.dhcp.error, 'other': svc.dhcp.other,
                                                         'range': self.dhcp_range(state)}, **more}

    def active_ipv6(self, state):
        """The core may keep its listeners during a network change or a restart."""
        svc, net = self.svc, self.current_net()
        return svc.six if svc.status == 'running' and net and svc.addressing(state, net) else ''

    def device_rows(self, state, six):
        """The devices that use the Pi now, then the others that have a name, a rule of their
        own, or some traffic today."""
        svc = self.svc
        online = {}
        for mac, ip in svc.clients if self.current_net() else ():
            online.setdefault(mac, ip)
        usage, leases = svc.traffic.usage(), svc.dhcp.leases
        here = svc.sends_ipv6() if six else set()
        rest = {mac for mac, u in usage.items() if any(u['today'])} | set(state.devices)
        rows = []
        for mac in [*online, *sorted(rest - set(online))]:
            d, u = state.devices.get(mac, {}), usage.get(mac, {})
            rows.append({'mac': mac, 'ip': online.get(mac) or leases.get(mac, {}).get('ip', ''), 'online': mac in online,
                         'name': d.get('name', ''), 'host': leases.get(mac, {}).get('host', ''), 'mode': d.get('mode', ''),
                         'ipv6': svc.ipv6_state(mac, here) if six and mac in online and d.get('mode') != 'direct' else '',
                         **{k: u.get(k, [0, 0]) for k in ('rate', 'today', 'days')}})
        return rows

    def dhcp_range(self, state):
        net = self.current_net()
        try:
            return [str(ip) for ip in dhcp.pool(net, state.dhcp['from'], state.dhcp['to'])] if net else []
        except Failure:
            return []

    def do_state(self, request):
        net = self.current_net()
        if request.get('watch') is True and net:
            self.svc.traffic.sample(net, self.svc.clients, service.clock_ready())
        return self.summary()

    # Settings

    def do_apply(self, request):
        stops = self.stops
        now = self.store.look()
        now.check_revision(request)
        s = config.check(request.get('options') or {})
        if not now.enabled or s['selected'] != now.node.get('id'):
            # Otherwise nothing gets worse, and what else has been changed may be the remedy.
            self.ask_xray(s['selected'], 'chooseFirst')
        with self.store.lock:
            state = self.store.read()
            state.check_revision(request)
            if stops != self.stops:
                raise Failure('conflict')
            n = state.find(s['selected'])[0]
            if not n:
                raise Failure('chooseFirst')
            config.check_categories(s, service.read_rules(state))
            # Boot and update schedules, source URLs and automatic failover do not
            # change the network in use. Keep the guard during reconnects, too.
            trial = (request.get('guard') is True and state.enabled and
                     any(s[k] != state.settings[k] for k in s if k not in config.PASSIVE or k in ('selected', 'strict')))
            if trial and self.dhcp_change.locked():
                raise Failure('busy')
            state.settings = s
            state.choose(n)
            state.enabled = state.enabled or request.get('start') is True
            if trial:
                self.store.stage(state)
                state = self.store.look()
            else:
                self.store.save(state)
            self.svc.changed(forget_standby=True)
        return self.summary(state)

    def do_confirmSettings(self, request):
        with self.store.lock:
            trial = self.store.trial
            if not trial or request.get('id') != trial.id:
                raise Failure('conflict')
            if self.current_status() != 'running' or self.svc.done < self.svc.asked:
                raise Failure('rollbackNotReady')
            self.store.resolve(request['id'], confirm=True)
        return self.summary()

    def do_revertSettings(self, request):
        with self.store.lock:
            self.store.resolve(request.get('id'))
            self.svc.changed(forget_standby=True)
        return self.summary()

    def ask_xray(self, nid, missing):
        """A node that Xray refuses would leave everybody without the proxy."""
        n = self.store.read().find(nid)[0]
        if not n:
            raise Failure(missing)
        if n['id'] != self.svc.live_id():
            complaint = core.refuses(n)
            if complaint:
                raise Failure('refusedNode', complaint)

    def do_start(self, request):
        return self.do_apply({**request, 'start': True})

    def do_stop(self, request):
        with self.store.lock:
            self.stops += 1
            # Restore the old options, but never undo an explicit stop later.
            if self.store.trial:
                self.store.resolve(self.store.trial.id)
            state = self.store.read()
            state.enabled = False
            self.store.save(state)
        self.svc.changed(forget_standby=True)
        for _ in range(100):
            if self.svc.status == 'off':
                break
            time.sleep(0.1)
        return self.summary(state)

    def do_use(self, request):
        """Change only the node, whatever else is being edited on the page."""
        self.ask_xray(request.get('id'), 'invalidNode')
        with self.store.lock:
            state = self.store.read()
            n = state.find(request.get('id'))[0]
            if not n:
                raise Failure('invalidNode')
            state.choose(n)
            self.store.save(state)
        self.svc.changed(forget_standby=True)
        return self.summary(state)

    # Devices

    def do_device(self, request):
        """Name a device, or give it a rule of its own."""
        mac = request.get('mac')
        with self.store.lock:
            state = self.store.read()
            old = state.devices.get(mac, {}) if isinstance(mac, str) else {}
            new = {k: request.get(k, old.get(k, '')) for k in ('name', 'mode')}
            state.devices = devices.check({**state.devices, mac: new})
            self.store.save(state)
        if new['mode'] != old.get('mode', ''):
            self.svc.changed()
            self.svc.settle()
        return self.summary(state)

    def do_forgetDevice(self, request):
        with self.store.lock:
            state = self.store.read()
            state.devices.pop(request.get('mac'), None)
            self.store.save(state)
        self.svc.traffic.forget(request.get('mac'))
        self.svc.changed()
        return self.summary(state)

    def do_dhcp(self, request):
        # DHCP may need a second write if the pool could not be started. Do
        # not stage a trial between those writes or hold the store while waiting.
        if not self.dhcp_change.acquire(blocking=False):
            raise Failure('busy')
        try:
            if self.store.trial:
                raise Failure('rollbackPending')
            return self._dhcp(request)
        finally:
            self.dhcp_change.release()

    def _dhcp(self, request):
        net = self.svc.net
        want = dhcp.check(request, net)
        if want['on'] and not self.svc.dhcp.running:
            dhcp.ready(net)
        with self.store.lock:
            state = self.store.read()
            if state.trial:
                raise Failure('rollbackPending')
            state.dhcp = want
            self.svc.dhcp.error = ''
            self.store.save(state)
        self.svc.changed()
        for _ in range(200):        # the loop may be in the middle of a start
            if self.svc.dhcp.running == want['on'] or self.svc.dhcp.error:
                break
            time.sleep(0.1)
        if want['on'] and self.svc.dhcp.error:
            error = self.svc.dhcp.error
            with self.store.lock:
                state = self.store.read()
                state.dhcp['on'] = False
                self.store.save(state)
            raise Failure(error)
        return self.summary(state)

    # Backups

    def do_backup(self, request):
        return {'name': time.strftime('qforpi-%Y%m%d.json'), 'data': {'qforpi': VERSION, **store.backup(self.store.read(committed=True))}}

    def do_restore(self, request):
        new = store.from_backup(request.get('data'))
        new.geo = self.store.read().geo
        notes = []
        if new.enabled:
            complaint = core.refuses(new.node)
            if complaint:
                new.enabled = False
                notes.append(['refusedNode', complaint])
        try:
            config.check_categories(new.settings, service.read_rules(new))
        except Failure as e:
            # The user may have had other rule files.
            new.enabled = False
            notes.append(['restoreRules', e.value])
        now = self.store.read().dhcp
        if now['on']:
            # The home network depends on it, whatever the file says.
            new.dhcp = now
        elif new.dhcp['on']:
            try:
                dhcp.check(new.dhcp, self.svc.net)
                dhcp.ready(self.svc.net)
            except Failure:
                new.dhcp['on'] = False
                notes.append(['restoreDHCP', ''])
        with self.store.lock:
            new.geo = self.store.read().geo
            self.store.put(new)
        self.svc.changed(forget_standby=True)
        return self.summary(new, notes=notes)

    # Nodes and subscriptions

    def do_detail(self, request):
        state = self.store.read()
        n, manual = state.find(request.get('id'))
        if not n and self.svc.live and self.svc.live['id'] == request.get('id'):
            n = self.svc.live
        if not n:
            raise Failure('invalidNode')
        return {'node': n, 'manual': manual, 'trusted': bool(state.pins.get(nodes.server_key(n)))}

    def do_test(self, request):
        state = self.store.read()
        n = state.find(request.get('id'))[0]
        if not n:
            raise Failure('invalidNode')
        if request.get('ipv6') is not True:
            return {'ms': self.svc.failover.probe([n], state)[0]}
        before, ipv6 = self._context(), set()
        ms = self.svc.failover.probe([n], state, ipv6=ipv6)[0]
        # A single-session node reuses the live core and its latest probe. In
        # IPv4-only networks that core may not have a probe result at all.
        live = self.svc.live_id().rpartition(':')[2]
        shared = live == n['id'].rpartition(':')[2] and nodes.shares_connection(n)
        unknown = not ms or before != self._context() or (shared and (
            self.svc.node6 is None or self.svc.mode6 != 'proxy' or self.svc.missed6))
        return {'ms': ms, 'ipv6': None if unknown else n['id'] in ipv6}

    def do_saveNode(self, request):
        try:
            n = nodes.normalize(request.get('node') or {})
        except (nodes.Skip, ValueError, TypeError, AttributeError) as e:
            raise Failure('invalidNode', str(e) if isinstance(e, nodes.Skip) else '') from None
        complaint = core.refuses(n)
        if complaint:
            raise Failure('refusedNode', complaint)
        with self.store.lock:
            state = self.store.read()
            state.save_node(request.get('id') or '', n, self.svc.live_id())
            self.store.save(state)
        return self.summary(state, focus=n['id'])

    def do_deleteNode(self, request):
        with self.store.lock:
            state = self.store.read()
            state.delete_node(request.get('id'), self.svc.live_id())
            self.store.save(state)
        return self.summary(state)

    def do_trust(self, request):
        """Remember the certificate that a server shows now, for nodes whose link asks to
        skip the check. Xray no longer does that."""
        state = self.store.read()
        n = state.find(request.get('id'))[0]
        if not n or not n.get('insecure'):
            raise Failure('invalidNode')
        if n['type'] == 'hysteria2' or n.get('net') == 'kcp' or n.get('alpn') == 'h3':
            raise Failure('noCert')
        found = fetch.certificate(n['host'], n['port'], n.get('sni', ''))
        with self.store.lock:
            state = self.store.read()
            state.pins[nodes.server_key(n)] = found
            self.store.save(state)
        self.svc.changed()
        return {'pin': found}

    def do_import(self, request):
        source, gid = str(request.get('source') or '').strip(), request.get('group') or ''
        name = str(request.get('name') or '').strip()
        if gid == 'manual' or not gid and not source.startswith(('https://', 'http://')):
            if source.startswith(('https://', 'http://')) or not source:
                raise Failure('url')
            found, skipped = nodes.parse_all(source, own=True)
            with self.store.lock:
                state = self.store.read()
                before = len(state.manual)
                added = state.add_manual(found)
                self.store.save(state)
            return self.summary(state, group='manual', added=added, skipped=skipped, focus=state.manual[before]['id'])
        # Check first, download without the lock, then look again.
        state = self.store.read()
        if gid:
            g = state.group(gid)
            source = source or g['url']
            state.check_url(source, gid)
        else:
            state.new_group(source, name)
        body = self.svc.route(state, updates.PAGE).get(source, nodes.MAX_BYTES)[0]
        with self.store.lock:
            state = self.store.read()
            if gid:
                g = state.group(gid)
                state.check_url(source, gid)
                if name and name != g['name']:
                    g['name'] = state.check_name(name, gid)
                g['url'] = source
            else:
                g = state.new_group(source, name)
            moved, skipped = state.store_group(g, body, core.accepts)
            self.store.save(state)
        if moved:
            self.svc.changed()
        return self.summary(state, group=g['id'], added=len(g['nodes']), skipped=skipped, moved=moved)

    def do_subscription(self, request):
        return {'source': self.store.read().group(request.get('group'))['url']}

    def do_renameGroup(self, request):
        with self.store.lock:
            state = self.store.read()
            g = state.group(request.get('group'))
            g['name'] = state.check_name(str(request.get('name') or '').strip(), g['id'])
            self.store.save(state)
        return self.summary(state)

    def do_deleteGroup(self, request):
        with self.store.lock:
            state = self.store.read()
            state.delete_group(request.get('group'), self.svc.live_id())
            self.store.save(state)
        return self.summary(state)

    # Rules

    def do_geo(self, request):
        state = self.store.read()
        state.check_revision(request)
        options = request.get('options') or {}
        s = config.check({**state.settings, **{k: options.get(k, '') for k in ('geositeURL', 'geoipURL')}})
        files = updates.fetch_rules(self.svc.route(state, updates.PAGE), s)
        with self.store.lock:
            state = self.store.read()
            state.check_revision(request)
            if state.trial:
                raise Failure('rollbackPending')
            # New addresses are only saved if they lead to rules.
            state.settings.update({k: s[k] for k in ('geositeURL', 'geoipURL')})
            new = updates.store_rules(state, files)
            self.store.save(state)
        if new:
            self.svc.changed()
        return self.summary(state)

    def do_resetGeo(self, request):
        with self.store.lock:
            state = self.store.read()
            state.check_revision(request)
            state.geo = state.settings['geositeURL'] = state.settings['geoipURL'] = ''
            try:
                config.check_categories(state.settings, service.read_rules(state))
            except Failure as e:
                raise Failure('geoEntry', e.value) from None
            self.store.save(state)
        self.svc.changed()
        return self.summary(state)

    # Checks

    def do_check(self, request):
        before = self._context()
        path = self.svc.socket('check')
        if self.current_status() != 'running' or not path:
            raise Failure('check')
        ms, status, tls = fetch.check(path, 12)
        if before != self._context():
            raise Failure('ipv6Changed')
        return {'ms': ms, 'http': status, 'tls': tls}

    def do_dnsCheck(self, request):
        before, net = self._context(), self.current_net()
        if self.svc.status != 'running' or not net:
            raise Failure('dnsFail')
        start = time.monotonic()
        found = fetch.addresses(fetch.udp_dns((net.addr, config.RESOLVER), 2, 4))
        if before != self._context():
            raise Failure('ipv6Changed')
        if not found:
            raise Failure('dnsFail')
        return {'ms': int((time.monotonic() - start) * 1000), 'address': found[0], 'count': len(found)}

    def do_ipv6Check(self, request):
        """A fresh echo result is independent of the last 15 minutes of traffic.
        The optional LAN check also works without any managed device."""
        svc, diagnose = self.svc, request.get('diagnose') is True

        def context():
            net = self.current_net()
            return (svc.asked, svc.status, svc.six, svc.live_id(), net and (net.key(), net.link6, tuple(net.global6)))

        with self.checking:
            before, state, net = context(), self.store.look(), self.current_net()
            six = self.active_ipv6(state)
            if not six and not diagnose:
                raise Failure('ipv6Off')
            macs = {m for m, _ in svc.clients if m in svc.advertiser.told and m not in svc.advertiser.failed}
            macs -= devices.chosen(state.devices, 'direct')
            found = ra.check(net, sorted(macs)) if six and net and macs else {}
            result = {m: 'taken' if way else 'unknown' if way is None else 'around' for m, way in found.items()}
            reply = {'devices': result, 'rival': system.eager_router(net) if net else None}
            if diagnose:
                # Repeated checks listen passively. No solicitation during regular polling.
                now = time.monotonic()
                solicit = bool(net and net.link6 and now >= self.next_solicitation)
                if solicit:
                    self.next_solicitation = now + 30
                reply['rdnss'] = ra.other_dns(net, solicit) if net else None
            if context() != before:
                raise Failure('ipv6Changed')
            return reply

    def do_health(self, request):
        c = self.svc.core
        return {**health.look(self.svc.load, c.process.pid if c and c.process else None), 'errors': self.svc.journal.list()}

    def do_clearErrors(self, request):
        self.svc.journal.clear()
        return self.do_health(request)

    def do_report(self, request):
        """For bug reports, so without addresses, names or keys."""
        svc, state = self.svc, self.store.look()
        s, net, status = state.settings, self.current_net(), self.current_status()
        h = self.do_health(request)
        board, flags, six = h['hardware'], h['throttled'], self.active_ipv6(state)
        known = lambda v: 'unknown' if v is None else v
        try:
            tables = ','.join(sorted(system.tables()))
        except OSError as e:
            tables = journal.describe(e)
        system_name = dict(line.split('=', 1) for line in system.read('/etc/os-release').splitlines() if '=' in line)
        lines = ['QforPi %s / Xray-core %s' % (VERSION, core.version()), time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                 'model=%s' % known(board['model']),
                 'system=%s kernel=%s machine=%s page_size=%s' % (system_name.get('PRETTY_NAME', '').strip('"'), os.uname().release,
                                                                  known(board['machine']), known(board['pageSize'])),
                 'aes=%s pmull=%s' % (known(board['aes']), known(board['pmull'])),
                 'state=%s mode=%s udp=%s quic=%s' % (status, s['mode'], s['udp'], config.allows_quic(s)),
                 'protocol=%s transport=%s security=%s' % ((svc.live or {}).get('type', 'none'), (svc.live or {}).get('net', '-'), (svc.live or {}).get('security', '-')),
                 'proxy_dns=%s own_dns=%s resniff=%s' % ((svc.dns or 'none') if status == 'running' else 'none', known(net and svc.own_dns), s['resniff']),
                 'ipv6=%s ipv6_rules=%s' % (s['ipv6'], six or 'none'),
                 'proxy_aaaa=%s proxy_aaaa_active=%s node_ipv6=%s recheck_ipv6=%s' % (
                     s['proxyAAAA'], known(svc.dual if status == 'running' else None),
                     known(svc.node6 if six in ('proxy', 'node') else None), six == 'proxy' and svc.missed6),
                 # The name of an adapter can hold its address.
                 'network=%s ipv6_router=%s ipv6_global=%s' % (re.sub('[0-9a-f]{12}', '*', net.dev) if net else 'none', bool(net and net.routed6), bool(net and net.global6)),
                 'devices=%d ipv6_told=%d ipv6_here=%d ipv6_failed=%d' % (
                     len(svc.clients) if net else 0, len(svc.advertiser.told) if net else 0,
                     len(svc.sends_ipv6()) if net else 0, len(svc.advertiser.failed) if net else 0),
                 'strict=%s blocked=%s node_names=%d looked_up=%d' % (s['strict'], svc.blocked, len(svc.names.due), len(svc.names.known)),
                 'device_rules=%d dhcp=%s leases=%d other_dhcp=%s' % (len(state.devices), svc.dhcp.running, len(svc.dhcp.leases), bool(svc.dhcp.other)),
                 'cn_bypass=%s' % bool(svc.rules and any(svc.cn)), 'tables=%s' % tables,
                 'failover=%s standby_in_use=%s failures=%d' % (s['failover'], bool(svc.failover.standby), svc.failover.failures),
                 'fetch=%s nodes_every=%d geo_every=%d hour=%d' % (s['fetch'], s['nodesEvery'], s['geoEvery'], s['hour'])]
        lines.append('cpu=%s temperature=%s throttled=%s uptime=%s threads=%d programs=%d' % (
            known(h['cpu']), known(h['temperature']), 'unknown' if flags is None else hex(flags), known(h['uptime']), threading.active_count(), system.started))
        lines.append('undervoltage=%s warnings_now=%s warnings_before=%s' % (
            known(h['undervoltage']), ','.join(h['trouble']) or '-', ','.join(h['before']) or '-'))
        lines.append('memory_free=%dM of %dM xray=%dM qforpi=%dM disk_free=%dM' % tuple(
            (n or 0) >> 20 for n in (h['memory'][1] - h['memory'][0], h['memory'][1], h['xray'], h['self'], h['disk'])))
        lines.append('udp_drops=%s' % ','.join('%s:%s' % (port, drops) for port, drops in udp_drops()))
        lines.append('Recent events (UTC)')
        lines += [' '.join(e) for e in list(svc.journal.events)]
        lines.append('Errors')
        stamp = lambda t: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))
        lines += ['%s %s: %s x%d since %s' % (stamp(e['last']), e['where'], e['what'], e['count'], stamp(e['first'])) for e in h['errors']] or ['none']
        return {'report': '\n'.join(lines) + '\n'}

    # Updates

    def do_checkUpgrade(self, request):
        return updates.check(self.svc, self.store.read())

    def do_upgrade(self, request):
        return updates.start(self.svc, request.get('what'))


def udp_drops():
    """Packets that our listeners lost because they were too slow."""
    for name in ('udp', 'udp6'):
        for line in system.read('/proc/net/' + name).splitlines()[1:]:
            f = line.split()
            port = int(f[1].rpartition(':')[2], 16)
            if port in (config.TPROXY, config.EVERYTHING, config.RESOLVER):
                yield port, f[-1]
