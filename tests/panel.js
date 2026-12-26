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
    this.dataset = {}; this.style = {};
    this.classList = { toggle() {}, add() {}, remove() {} };
    this.children = this.options = [];
  }
  append(n) { this.children.push(n); }
  add(n) { this.options.push(n); }
  insertBefore(n) { this.append(n); }
  setAttribute() {}
  scrollIntoView() {}
  focus() {}
}
const tick = () => new Promise(resolve => setImmediate(resolve));

// Drive ordinary controls with scheduled replies, including ones that arrive
// after a newer command has completed. No dependencies or wall-clock sleeps.
async function syncTests({ ids, page, state, timers, t }) {
  const service = page.fetch;
  const poll = async (ms = 3000) => { await timers.get(ms)(); await tick(); };
  const edit = (k, v) => { ids[k].value = v; ids[k].oninput(); };
  const json = data => ({ ok: true, json: async () => data });
  edit('local', '9.9.9.9');
  ids.enabled.checked = true;
  page.confirm = question => { assert.equal(question, t('applyOnStart')); return false; };
  await ids.enabled.onchange();
  assert.ok(!ids.enabled.checked && !ids.apply.disabled);
  assert.equal(ids.local.value, '9.9.9.9');
  ids.undo.onclick();
  state.status = 'running'; state.enabled = true;
  await poll();
  assert.equal(ids.actions.dataset.dirty, 'false');

  // Preserve our draft but adopt a DNS change made on another screen.
  edit('mode', 'global');
  state.options.local = '8.8.8.8'; state.optionsRevision = 'second';
  await poll();
  assert.equal(ids.local.value, state.options.local);
  assert.equal(ids.mode.value, 'global');
  assert.equal(ids.pendingCount.textContent, t('unsavedChanges').replace('%s', '1'));
  let submitted;
  page.fetch = async (_, req) => { submitted = JSON.parse(req.body); return json(structuredClone(state)); };
  await ids.apply.onclick();
  assert.equal(submitted.revision, 'second');
  assert.equal(submitted.guard, true);
  assert.equal(submitted.options.local, '8.8.8.8');
  page.fetch = service;
  edit('local', '9.9.9.9');
  state.options.local = '1.0.0.1'; state.optionsRevision = 'third';
  await poll(); await poll();
  assert.ok(!ids.conflictNote.hidden && ids.apply.disabled);
  assert.equal(ids.local.value, '9.9.9.9');
  ids.keepChanges.onclick();
  assert.ok(ids.conflictNote.hidden && !ids.apply.disabled);
  assert.equal(ids.local.value, '9.9.9.9');
  ids.undo.onclick();
  assert.equal(ids.local.value, state.options.local);

  // The other client may also win after the last poll, just before Apply.
  edit('local', '1.1.1.1');
  state.options.local = '8.8.4.4'; state.optionsRevision = 'fourth';
  page.fetch = (url, req) => JSON.parse(req.body).action === 'apply' ? json({ error: 'conflict' }) : service(url, req);
  await ids.apply.onclick();
  assert.ok(!ids.conflictNote.hidden && ids.apply.disabled);
  ids.reloadSettings.onclick();
  assert.equal(ids.local.value, '8.8.4.4');
  assert.equal(ids.actions.dataset.dirty, 'false');
  page.fetch = service;

  edit('geositeURL', 'https://example.org/local');
  state.options.geositeURL = 'https://example.org/other';
  await poll();
  assert.ok(ids.apply.disabled && ids.reset.disabled && ids.update.disabled);
  ids.reloadSettings.onclick();
  assert.equal(ids.geositeURL.value, state.options.geositeURL);

  // A trial must be confirmed on a running gateway, or reverted using its id.
  for (const key of ['revertSettings', 'confirmSettings']) {
    state.status = 'starting'; state.rollback = { id: key + '-trial', seconds: 45 };
    await poll();
    assert.ok(!ids.rollbackBar.hidden && ids.confirmSettings.disabled && ids.apply.disabled);
    state.status = 'running';
    await poll(1500);
    assert.ok(!ids.confirmSettings.disabled && !ids.revertSettings.disabled);
    state.rollback = null;
    page.fetch = async (_, req) => { submitted = JSON.parse(req.body); return json(structuredClone(state)); };
    await ids[key].onclick();
    assert.deepEqual(submitted, { action: key, id: key + '-trial' });
    assert.ok(ids.rollbackBar.hidden);
    page.fetch = service;
  }

  // Previously successful tests must not survive a changed route or stop.
  for (const change of [{ standby: 'backup' }, { status: 'off', enabled: false }]) {
    page.fetch = async () => json({ ms: 15, http: 204, tls: 'TLS', address: '192.0.2.1', count: 1 });
    await ids.test.onclick(); await ids.dnsCheck.onclick();
    assert.ok(!ids.ms.hidden && !ids.dnsMs.hidden);
    Object.assign(state, change); page.fetch = service;
    await poll();
    assert.ok(ids.ms.hidden && ids.dnsMs.hidden);
  }
  state.standby = ''; state.status = 'running'; state.enabled = true;
  await poll();
  page.fetch = async () => json({ ms: 15, http: 204, tls: 'TLS' });
  await ids.test.onclick();
  page.fetch = service;
  state.enabled = false;
  ids.enabled.checked = false; await ids.enabled.onchange();
  assert.equal(ids.status.textContent, t('stopping'));
  assert.ok(!ids.enabled.checked && ids.enabled.disabled && ids.activeRules.hidden && ids.ms.hidden);
  state.status = 'off';
  await poll(1500);
  assert.equal(ids.status.textContent, t('off'));
  state.status = 'running'; state.enabled = true;
  await poll();
  let release;
  page.fetch = async () => new Promise(resolve => {
    const old = json(structuredClone(state));
    release = () => resolve(old);
  });
  const late = poll(); await tick();
  page.fetch = service;
  state.status = 'off'; state.enabled = false;
  ids.enabled.checked = false; await ids.enabled.onchange();
  release(); await late;
  assert.equal(ids.status.textContent, t('off'));
  assert.equal(ids.enabled.checked, false);

  state.status = 'running'; state.enabled = true;
  await poll();
  page.fetch = (_, req) => new Promise((_, reject) => req.signal.addEventListener('abort', () => reject(Error('timeout'))));
  const timeout = poll();
  timers.get(8000)(); await timeout;
  assert.equal(ids.status.textContent, t('disconnected'));
  assert.ok(!ids.connection.hidden && ids.activeRules.hidden);
  page.fetch = service;
  await poll();
  assert.equal(ids.status.textContent, t('running'));
  assert.ok(ids.connection.hidden && !ids.activeRules.hidden);
  state.status = 'off'; state.enabled = false;
  await poll();
}

async function test(language, i) {
  const t = key => labels[key][i], ids = {}, timers = new Map();
  for (const [tag, id] of html.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)) {
    assert.ok(!ids[id], id);
    ids[id] = new Element();
    if (tag.includes('type="checkbox"')) ids[id].type = 'checkbox';
  }
  const d = { online: true, mac: '00:11:22:33:44:55', ip: '192.168.1.20', mode: '', ipv6: 'taken',
              today: [0, 0], days: [0, 0], rate: [0, 0] };
  const state = { status: 'off', optionsRevision: 'first', rollback: null, groups: [], nodes: [], devices: [d], geo: {}, dhcp: { range: [] }, net: { addr: '192.168.1.2', prefix: 24, ipv6: true },
                  options: { direct: '', proxy: '', fallback: 'direct', strict: '', fetch: 'auto', nodesEvery: 0, geoEvery: 0, hour: 4,
                             quic: false, dnsTCP: false, resniff: false, keepDNS: false, boot: true, failover: false,
                             geositeURL: '', geoipURL: '', mode: 'split', selected: 'one', ipv6: 'proxy', proxyAAAA: 'auto', udp: true, local: '223.5.5.5', remote: '1.1.1.1' },
                  dns: 'udp', ipv6: 'proxy', dual: true, node6: true };
  const reply = { devices: { [d.mac]: 'around' }, rival: null, rdnss: 1 };
  let sent;
  const page = {
    navigator: { language }, AbortController, window: { addEventListener() {} },
    document: { documentElement: new Element(), getElementById(id) { assert.ok(ids[id], id); return ids[id]; },
                addEventListener() {}, querySelectorAll: () => [], createElement: () => new Element() },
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
  await syncTests({ ids, page, state, timers, t });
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

  state.status = 'running'; state.enabled = true;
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
const timeout = setTimeout(() => { throw Error('Panel tests did not complete'); }, 10000);
Promise.all(['en', 'zh-CN', 'zh-TW'].map(test))
  .catch(e => { console.error(e); process.exitCode = 1; })
  .finally(() => clearTimeout(timeout));
