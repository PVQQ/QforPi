"""What the page can ask for. Every action takes and returns plain JSON."""
import json
import os
import time

from . import VERSION, Failure, config, core, fetch, nodes, service, system, updates


class Api:
    def __init__(self, svc):
        self.svc, self.store = svc, svc.store

    def call(self, request):
        action = request.get('action')
        method = getattr(self, 'do_' + action, None) if isinstance(action, str) and action.isalpha() else None
        if not method:
            raise Failure('settings')
        quiet = action in ('state', 'detail', 'subscription', 'report', 'test', 'checkUpgrade')
        try:
            reply = method(request)
        except Failure as e:
            if not quiet:
                self.svc.record(action, e)
            raise
        if not quiet:
            self.svc.record(action)
        return reply

    # The whole picture

    def summary(self, state=None, **more):
        svc, state = self.svc, state or self.store.read()
        rows, groups, known = [], [], set()
        row = lambda n, group, **k: {'id': n['id'], 'name': n['name'], 'type': nodes.NAMES[n['type']], 'group': group, **k}
        for g in state.groups:
            groups.append({'id': g['id'], 'name': g['name'], 'count': len(g['nodes']), 'updated': g['updated']})
            rows += [row(n, g['id']) for n in g['nodes']]
        rows += [row(n, 'manual') for n in state.manual]
        known = {r['id'] for r in rows}
        live = svc.live if svc.status == 'running' else None
        standby = live['id'] if live and live['id'] != state.node.get('id') else ''
        # What is in use may have left its subscription.
        for n in (state.node, live):
            if n and n['id'] not in known:
                rows.append(row(n, 'snapshot', snapshot=True))
                known.add(n['id'])
        net = svc.net
        return {
            'version': VERSION, 'core': core.version(), 'status': svc.status, 'detail': svc.detail,
            'broken': self.store.broken, 'enabled': state.enabled, 'options': state.settings,
            'active': state.node.get('name', ''), 'standby': standby, 'groups': groups, 'nodes': rows,
            'geo': updates.rules_info(state), 'customGeo': bool(service.slot(state)), 'upgrade': updates.progress(),
            'dns': svc.dns, 'ipv6': svc.six if svc.status == 'running' else '', 'ownDNS': svc.own_dns,
            'net': {'dev': net.dev, 'addr': net.addr, 'prefix': net.prefix, 'router': net.router, 'ipv6': bool(net.routed6 and net.global6)} if net else None,
            'devices': [{'mac': mac, 'ip': ip} for mac, ip in svc.clients], **more}

    def do_state(self, request):
        return self.summary()

    # Settings

    def do_apply(self, request):
        s = config.check(request.get('options') or {})
        self.ask_xray(s['selected'], 'chooseFirst')
        with self.store.lock:
            state = self.store.read()
            n = state.find(s['selected'])[0]
            if not n:
                raise Failure('chooseFirst')
            config.check_categories(s, service.read_rules(state))
            state.settings = s
            state.choose(n)
            state.enabled = state.enabled or request.get('start') is True
            self.store.save(state)
        self.svc.changed(forget_standby=True)
        return self.summary(state)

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
        return {'ms': self.svc.probe([n], state)[0]}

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
        options = request.get('options') or {}
        s = config.check({**state.settings, **{k: options.get(k, '') for k in ('geositeURL', 'geoipURL')}})
        files = updates.fetch_rules(self.svc.route(state, updates.PAGE), s)
        with self.store.lock:
            state = self.store.read()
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
        path = self.svc.socket('check')
        if not path:
            raise Failure('check')
        ms, status, tls = fetch.check(path, 12)
        return {'ms': ms, 'http': status, 'tls': tls}

    def do_dnsCheck(self, request):
        if self.svc.status != 'running' or not self.svc.net:
            raise Failure('dnsFail')
        start = time.monotonic()
        found = fetch.addresses(fetch.udp_dns((self.svc.net.addr, config.RESOLVER), 2, 4))
        if not found:
            raise Failure('dnsFail')
        return {'ms': int((time.monotonic() - start) * 1000), 'address': found[0], 'count': len(found)}

    def do_report(self, request):
        """For bug reports, so without addresses, names or keys."""
        svc, state = self.svc, self.store.read()
        s, net = state.settings, svc.net
        o = os.uname()
        system_name = dict(line.split('=', 1) for line in system.read('/etc/os-release').splitlines() if '=' in line)
        lines = ['QforPi %s / Xray-core %s' % (VERSION, core.version()), time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                 'model=%s' % (system.read('/proc/device-tree/model').strip('\0') or 'unknown'),
                 'system=%s kernel=%s machine=%s' % (system_name.get('PRETTY_NAME', '').strip('"'), o.release, o.machine),
                 'state=%s mode=%s udp=%s quic=%s' % (svc.status, s['mode'], s['udp'], config.allows_quic(s)),
                 'protocol=%s transport=%s security=%s' % ((svc.live or {}).get('type', 'none'), (svc.live or {}).get('net', '-'), (svc.live or {}).get('security', '-')),
                 'proxy_dns=%s own_dns=%s resniff=%s' % (svc.dns or 'none', svc.own_dns, s['resniff']),
                 'ipv6=%s ipv6_rules=%s' % (s['ipv6'], svc.six or 'none'),
                 'network=%s ipv6_router=%s ipv6_global=%s' % (net.dev if net else 'none', bool(net and net.routed6), bool(net and net.global6)),
                 'devices=%d ipv6_told=%d' % (len(svc.clients), len(svc.advertiser.told)),
                 'cn_bypass=%s' % bool(svc.rules and any(svc.cn)), 'tables=%s' % ','.join(sorted(system.tables())),
                 'failover=%s standby_in_use=%s failures=%d' % (s['failover'], bool(svc.standby), svc.failures),
                 'fetch=%s nodes_every=%d geo_every=%d hour=%d' % (s['fetch'], s['nodesEvery'], s['geoEvery'], s['hour'])]
        lines += [line for line in system.read('/proc/meminfo').splitlines() if line.startswith(('MemTotal', 'MemAvailable'))]
        ok, out = system.run('vcgencmd', 'get_throttled')
        lines += [out.strip()] if ok else []
        lines.append('udp_drops=%s' % ','.join('%s:%s' % (port, drops) for port, drops in udp_drops()))
        lines.append('Recent events (UTC)')
        lines += [' '.join(e) for e in list(svc.events)]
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
            if port in (config.TPROXY, config.RESOLVER):
                yield port, f[-1]
