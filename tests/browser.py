"""Browser regression tests against the real panel, with a deterministic, offline gateway."""
import argparse
import contextlib
import http.server
import re
import sys
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qforpi import VERSION, config, web


class Example:
    def __init__(self, english):
        def local(en, cn):
            return en if english else cn

        nodes = [dict(id=str(i), group='g', name=name, type=protocol)
                 for i, (name, protocol) in enumerate([
                     (local('Tokyo 01', '东京 01'), 'VLESS'), (local('Singapore 02', '新加坡 02'), 'Trojan'),
                     (local('Osaka 01', '大阪 01'), 'Hysteria2'), (local('London 03', '伦敦 03'), 'VLESS'),
                     (local('San Jose 01', '圣何塞 01'), 'Shadowsocks'), (local('Seattle 02', '西雅图 02'), 'WireGuard'),
                     (local('Paris 01', '巴黎 01'), 'VLESS'), (local('Sydney 01', '悉尼 01'), 'VMess')])]
        devices = [dict(mac='02:00:00:00:00:%02d' % i, ip='192.168.1.%d' % (20 + i), name=name, online=True,
                        mode=['', '', 'proxy', 'direct'][i], rate=[230000 * i, 45000 * i],
                        today=[1860000000 // (i + 1), 98000000 // (i + 1)], days=[27000000000, 1250000000],
                        ipv6=['taken', 'taken', 'told', ''][i])
                   for i, name in enumerate(['iPhone', 'MacBook Pro', local('Living room TV', '客厅电视'), 'iPad'])]
        self.calls, self.step = [], 0
        self.state = dict(version=VERSION, core='26.3.27', status='running', enabled=True, nodes=nodes,
                          groups=[dict(id='g', name=local('Home', '家庭订阅'), count=len(nodes), updated=1767225600)],
                          devices=devices, geo=dict(site='20260101', ip='20260101', updated=1767225600),
                          dhcp=dict(on=False, running=False, range=['192.168.1.50', '192.168.1.100'], **{'from': '', 'to': ''}),
                          net=dict(dev='eth0', addr='192.168.1.5', prefix=24, ipv6=True, router='192.168.1.1'),
                          options={**config.DEFAULTS, 'selected': '0', 'failover': True}, active=nodes[0]['name'],
                          dns='udp', ipv6='proxy', dual=True, node6=True, rollback=None, optionsRevision='a')

    def call(self, r):
        action = r['action']
        self.calls.append(action)
        s = self.state
        if action == 'state':
            v = [13, 8, 9, 12, 6, 15, 13, 20, 14, 11, 12, 16, 13, 18, 21, 19, 17, 22, 11, 12]
            i = self.step % len(v)
            s['devices'][0]['rate'] = [v[i] * 760000, v[-1 - i] * 49000]
            self.step += 1
        elif action == 'health':
            return dict(hardware=dict(model='Raspberry Pi 5', machine='aarch64', pageSize=16384, aes=True, pmull=True),
                        cpu=12, memory=[750000000, 4000000000], xray=45000000, self=31000000, temperature=47.2,
                        undervoltage=False, throttled=0, trouble=[], before=[], uptime=120600, disk=23000000000, errors=[])
        elif action == 'subscription':
            return dict(source='https://example.org/nodes')
        elif action == 'test':
            i = int(r['id'])
            return dict(ms=[42, 65, 51, 167, 141, 152, 172, 110][i], ipv6=i not in (1, 4))
        elif action == 'check':
            return dict(ms=42, http=204, tls='TLS 1.3')
        elif action == 'dnsAudit':
            return dict(server='1.1.1.1', ok=True, ms=15, rdnss=1, rival=None, bypass=1, route='proxy')
        elif action == 'exitCheck' and r.get('consent'):
            return dict(direct4='192.0.2.7', proxy4='203.0.113.9', direct6='2001:db8::7', proxy6='2001:db8::8')
        elif action == 'routeTest':
            return dict(route='proxy', rule='domain:example.org')
        elif action == 'ipv6Check':
            return dict(devices={d['mac']: 'around' if i == 1 else 'taken' for i, d in enumerate(s['devices'])},
                        rival=False, rdnss=1)
        elif action == 'apply':
            if r.get('revision') != s['optionsRevision'] or not r.get('guard'):
                return dict(error='conflict')
            self.saved = s['options']
            s.update(options=config.check(r['options']), rollback={'id': 'trial', 'seconds': 90}, optionsRevision='b')
        elif action in ('confirmSettings', 'revertSettings') and r.get('id') == 'trial':
            if action == 'revertSettings':
                s.update(options=self.saved)
            s.update(rollback=None, optionsRevision='c')
        elif action in ('stop', 'start'):
            s.update(status='off' if action == 'stop' else 'running', enabled=action == 'start')
        else:
            return dict(error='settings')
        return s


@contextlib.contextmanager
def local_site(example):
    # No production files, credentials, external services or network settings are used.
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler) as server:
        server.api, server.pages = example, web.make_pages()
        server.auth = type('Session', (), {'valid': staticmethod(lambda token: token == 'demo')})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield 'http://127.0.0.1:%d/' % server.server_port
        finally:
            server.shutdown()
            thread.join()


def layout(page):
    result = page.evaluate("""() => {
      const bad = [...document.querySelectorAll('button,select,input,textarea,.card,.device,.node,.metric')]
        .filter(n => n.offsetWidth && (n.getBoundingClientRect().right > innerWidth + 1 || n.getBoundingClientRect().left < -1));
      return [document.documentElement.scrollWidth - innerWidth, bad.map(n => n.id || n.className)];
    }""")
    if result[0] > 1:
        print(page.evaluate("""() => [...document.querySelectorAll('body *')].filter(n =>
              n.offsetWidth && (n.getBoundingClientRect().right > innerWidth || n.scrollWidth > n.clientWidth + 1))
              .map(n => [n.tagName, n.id || n.className, n.getBoundingClientRect().right, n.clientWidth, n.scrollWidth])"""))
    assert result[0] <= 1 and not result[1], (page.viewport_size, result)


def exercise(page, example, url, language, color, output):
    find = page.locator
    click = lambda name: find('#' + name).click()

    def tab(name):
        find('[data-tab="%s"]' % name).click()
        expect(find('#' + name)).to_be_visible()
        layout(page)

    def shot(name):
        if output:
            suffix = '.en' if language == 'en' else ''
            page.screenshot(path=output / (name + suffix + '.png'), animations='disabled')

    page.goto(url)
    expect(find('#login')).to_be_visible()
    page.context.add_cookies([{'name': 'qforpi', 'value': 'demo', 'url': url}])
    page.reload()
    expect(find('#app')).to_be_visible()
    expect(find('html')).to_have_attribute('lang', language)
    expect(find('html')).to_have_attribute('data-theme', color)
    expect(find('#status')).to_have_attribute('data-state', 'running')
    expect(find('#proxyAAAA')).to_have_value('auto')
    expect(find('#clientTotal')).to_have_text('4')
    assert 'exitCheck' not in example.calls
    layout(page)
    if output:
        # Take real samples from the test service using the normal refresh path.
        expect(find('#rxGraph path').first).to_have_attribute('d', re.compile(r'( L[^L]+){11}'), timeout=50000)
    click('test')
    expect(find('#delay')).to_have_text('42 ms')
    if output:
        page.set_viewport_size(dict(width=1360, height=950))
        layout(page)
        shot('desktop')
        page.set_viewport_size(dict(width=390, height=844))
        shot('general')
    tab('nodes')
    expect(find('.node')).to_have_count(8)
    find('.star').first.click()
    click('testAll')
    expect(find('#testProgress')).to_contain_text('8 / 8')
    expect(find('.node small.pass')).to_have_count(6)
    layout(page)
    shot('nodes')
    click('stars')
    expect(find('.node')).to_have_count(1)
    click('stars')
    find('#nodeProtocol').select_option('vless')
    expect(find('.node')).to_have_count(3)
    find('#nodeProtocol').select_option('')
    find('#nodeSort').select_option('latency')
    expect(find('[data-try]').nth(1)).to_have_text('51 ms')
    tab('devices')
    shot('devices')
    find('#deviceFind').fill('iphone')
    expect(find('.device:visible')).to_have_count(1)
    find('#deviceFind').fill('')
    find('#deviceSort').select_option('today')
    click('ipv6Check')
    expect(find('#ipv6Result')).to_have_class('warn')
    find('#deviceFilter').select_option('alert')
    expect(find('#deviceRows .device:visible')).to_have_count(1)
    tab('network')
    find('#routeTarget').fill('example.org')
    find('#routeForm button').click()
    expect(find('#routeResult')).to_contain_text('domain:example.org')
    find('#local').fill('2606:4700:4700::1111')
    expect(find('#pendingCount')).to_be_visible()
    click('undo')
    expect(find('#local')).to_have_value(config.DEFAULTS['local'])
    for choice in ['revertSettings', 'confirmSettings']:
        find('#proxyAAAA').select_option('ipv4')
        expect(find('#apply')).to_be_in_viewport()
        click('apply')
        expect(find('#rollbackBar')).to_be_visible()
        click(choice)
        expect(find('#rollbackBar')).to_be_hidden()
        expect(find('#proxyAAAA')).to_have_value('auto' if choice == 'revertSettings' else 'ipv4')
    tab('system')
    expect(find('#board')).to_contain_text('Pi 5')
    click('dnsAudit')
    expect(find('#auditResult')).to_contain_text('1.1.1.1')
    page.once('dialog', lambda dialog: dialog.dismiss())
    click('exitCheck')
    assert 'exitCheck' not in example.calls
    page.once('dialog', lambda dialog: dialog.accept())
    click('exitCheck')
    expect(find('#exitResult')).to_contain_text('2001:db8::8')
    tab('general')
    click('enabled')
    expect(find('#status')).to_have_attribute('data-state', 'off')
    expect(find('#activeRules')).to_be_hidden()
    expect(find('#delay')).to_have_text('—')
    find('#theme').select_option('light' if color == 'dark' else 'dark')
    expect(find('html')).to_have_attribute('data-theme', 'light' if color == 'dark' else 'dark')
    click('showGuide')
    expect(find('#wizard')).to_be_visible()
    click('firstDevice')
    expect(find('#gatewayIP')).to_have_text('192.168.1.5')
    find('#language').select_option('zh-TW' if language != 'zh-TW' else 'en')
    expect(find('html')).to_have_attribute('lang', 'zh-TW' if language != 'zh-TW' else 'en')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', choices=['chromium', 'webkit'])
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = getattr(pw, args.engine).launch()
        for language, width, height, color in [('zh-CN', 390, 844, 'light'), ('en', 390, 844, 'light'),
                                               ('zh-TW', 768, 1024, 'dark'), ('en', 1360, 960, 'dark'),
                                               ('zh-CN', 320, 640, 'dark')]:
            print(args.engine, language, width, color, flush=True)
            example, errors = Example(language == 'en'), []
            with local_site(example) as url:
                page = browser.new_page(viewport=dict(width=width, height=height), locale=language, color_scheme=color,
                                        has_touch=width <= 768, device_scale_factor=1)
                page.set_default_timeout(7000)
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('request', lambda req: None if req.url.startswith(url) else errors.append('Unexpected request'))
                try:
                    exercise(page, example, url, language, color, args.screenshots if width == 390 else None)
                    assert not errors, errors
                except Exception:
                    print('page errors', errors, 'actions', example.calls[-10:])
                    if args.screenshots:
                        page.screenshot(path=args.screenshots / 'failure.png')
                    raise
                finally:
                    page.context.close()
        browser.close()


if __name__ == '__main__':
    main()
