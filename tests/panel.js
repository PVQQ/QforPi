// Run with node tests/panel.js. Exercise the shipped page and its API calls without a browser dependency.
'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const read = file => readFileSync(__dirname + '/../web/' + file, 'utf8');
const html = read('index.html'), source = read('app.js');
const labels = Object.fromEntries(read('labels.tsv').trimEnd().split('\n').map(line => {
  const [key, ...words] = line.split('\t');
  assert.equal(words.length, 3);
  assert.ok(words.every(Boolean), key);
  return [key, words];
}));
for (const [, key] of html.matchAll(/data-t="([^"]+)"/g)) assert.ok(labels[key], key);

class Element {
  constructor() {
    this.value = this.textContent = '';
    this.dataset = {};
    this.classList = { toggle() {} };
    this.children = this.options = [];
  }
  append(n) { this.children.push(n); }
  add(n) { this.options.push(n); }
  insertBefore(n) { this.append(n); }
  setAttribute() {}
  scrollIntoView() {}
}
const tick = () => new Promise(resolve => setImmediate(resolve));
async function test(language, i) {
  const t = key => labels[key][i], ids = {}, timers = new Map();
  for (const [tag, id] of html.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)) {
    assert.ok(!ids[id], id);
    ids[id] = new Element();
    if (tag.includes('type="checkbox"')) ids[id].type = 'checkbox';
  }
  const d = { online: true, mac: '00:11:22:33:44:55', ip: '192.168.1.20', mode: '', ipv6: 'taken',
              today: [0, 0], days: [0, 0], rate: [0, 0] };
  const state = { status: 'off', groups: [], nodes: [], devices: [d], geo: {}, dhcp: { range: [] }, net: { addr: '192.168.1.2', prefix: 24, ipv6: true },
                  options: { direct: '', proxy: '', fallback: 'direct', strict: '', fetch: 'auto', nodesEvery: 0, geoEvery: 0, hour: 4,
                             geositeURL: '', geoipURL: '', mode: 'split', selected: 'one', ipv6: 'proxy', proxyAAAA: 'auto', udp: true, local: '223.5.5.5', remote: '1.1.1.1' },
                  dns: 'udp', ipv6: 'proxy', dual: true, node6: true };
  const reply = { devices: { [d.mac]: 'around' }, rival: null, rdnss: 1 };
  let sent;
  const page = {
    navigator: { language },
    document: { documentElement: new Element(), getElementById(id) { assert.ok(ids[id], id); return ids[id]; },
                querySelectorAll: () => [], createElement: () => new Element() },
    Option: class { constructor(label, value) { this.value = value; } },
    __LABELS__: labels,
    async fetch(url, req) {
      sent = JSON.parse(req.body);
      return { ok: true, json: () => structuredClone(sent.action === 'ipv6Check' ? reply : state) };
    },
    setTimeout(fn, ms) { timers.set(ms, fn); return ms; },
    clearTimeout(id) { timers.delete(id); },
  };
  vm.runInNewContext(source, page);
  await tick();
  assert.ok(ids.activeRules.hidden);
  assert.equal(ids.udpStatus.textContent, '');
  assert.equal(ids.ipv6Status.textContent, t('inactive'));
  assert.equal(ids.setup6.textContent, t('setupOff'));
  assert.equal(ids.proxyAAAA.value, 'auto');
  assert.equal(ids.aaaaHint.textContent, t('aaaaAutoHint'));
  ids.proxyAAAA.value = 'dual';
  ids.local.value = '2400:3200::1';
  ids.remote.value = '2606:4700:4700::1111';
  ids.local.oninput();
  assert.equal(ids.aaaaHint.textContent, t('aaaaDualHint'));
  assert.ok(!ids.dnsFallback.hidden);
  await ids.apply.onclick();
  for (const k of ['local', 'remote', 'proxyAAAA']) assert.equal(sent.options[k], k === 'local' ? '2400:3200::1' : k === 'remote' ? '2606:4700:4700::1111' : 'dual');

  state.status = 'running';
  ids.deviceCount.onclick();
  await tick();
  assert.ok(!ids.activeRules.hidden);
  assert.equal(ids.aaaaStatus.textContent, t('aaaaDual'));
  assert.equal(ids.lan6Status.textContent, t('ipv6Routing'));
  assert.equal(ids.node6Status.textContent, t('probePassed'));
  const [,, traffic, check] = ids.deviceRows.children[0].children;
  await ids.ipv6Check.onclick();
  assert.equal(sent.diagnose, true);
  assert.ok(ids.ipv6Result.textContent.includes(t('ipv6RouteUnknown')));
  assert.ok(ids.ipv6Result.textContent.includes(t('dnsOther').replace('%s', 1)));
  assert.equal(traffic.textContent, t('v6_taken'));
  assert.equal(check.textContent, t('check_around'));
  ids.deviceCount.onclick();
  assert.ok(check.hidden && !check.textContent && ids.ipv6Result.hidden);
  await tick();
  await ids.ipv6Check.onclick();
  const refresh = async () => { await timers.get(3000)(); await tick(); };
  d.ipv6 = 'told';
  await refresh();
  assert.equal(check.textContent, t('check_around'));
  timers.get(60000)();
  assert.ok(check.hidden && ids.ipv6Result.hidden);
  reply.devices[d.mac] = 'unknown';
  reply.rdnss = null;
  await ids.ipv6Check.onclick();
  assert.equal(check.textContent, t('check_unknown'));
  assert.ok(ids.ipv6Result.textContent.includes(t('dnsUnknown')));
  state.ipv6 = 'block'; state.node6 = null; state.dual = false;
  await refresh();
  assert.ok(check.hidden && ids.ipv6Result.hidden && ids.node6Row.hidden);
  assert.equal(ids.setup6.textContent, t('ipv6BlockHint'));
  assert.equal(ids.aaaaStatus.textContent, t('aaaaIPv4'));
  d.mode = 'direct';
  await refresh();
  assert.equal(traffic.textContent, t('v6_exempt'));
  state.ipv6 = ''; state.options.ipv6 = 'direct';
  await refresh();
  assert.equal(ids.setup6.textContent, t('ipv6DirectHint'));
  assert.ok(traffic.hidden);
  state.status = 'starting';
  await refresh();
  assert.ok(ids.activeRules.hidden && ids.dualRow.hidden);
}
Promise.all(['en', 'zh-CN', 'zh-TW'].map(test)).catch(e => { console.error(e); process.exitCode = 1; });
