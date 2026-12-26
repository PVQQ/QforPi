(() => {
'use strict';
const messages = __LABELS__;
// Preferences stay with this browser. Node IDs, never the links or credentials.
function pref(key, fallback) {
  try { return JSON.parse(localStorage.getItem('qforpi.' + key)) ?? fallback; } catch { return fallback; }
}
function remember(key, value) {
  try { localStorage.setItem('qforpi.' + key, JSON.stringify(value)); return true; } catch { return false; }
}
const language = pref('language', 'auto');
const lang = (language === 'auto' ? navigator.language || 'zh-CN' : language).toLowerCase();
const index = /^zh-(tw|hk|mo|hant)/.test(lang) ? 2 : lang.startsWith('en') ? 0 : 1;
document.documentElement.lang = ['en', 'zh-CN', 'zh-TW'][index];

const has = key => Object.prototype.hasOwnProperty.call(messages, key);
const t = key => (has(key) ? messages[key] : messages.service)[index];
const el = id => document.getElementById(id);
const all = (q, fn) => document.querySelectorAll(q).forEach(fn);
const show = (id, yes) => { el(id).hidden = !yes; };
const text = (id, value) => { el(id).textContent = value; };
const when = sec => sec ? new Date(sec * 1000).toLocaleString() : '—';
const make = (tag, content, parent) => {
  const n = document.createElement(tag);
  if (content !== undefined) n.textContent = content;
  if (parent) parent.append(n);
  return n;
};
all('[data-t]', n => { n.textContent = t(n.dataset.t); });

const icons = {
  home: 'M3 10 12 3 21 10V20H15V14H9V20H3Z',
  globe: 'M22 12A10 10 0 1 1 2 12 10 10 0 0 1 22 12 M2 12H22 M12 2Q4 12 12 22Q20 12 12 2',
  route: 'M6 3A3 3 0 1 1 6 9A3 3 0 1 1 6 3 M18 15A3 3 0 1 1 18 21A3 3 0 1 1 18 15 M9 6H17A3 3 0 0 1 17 12H7A3 3 0 0 0 7 18H15',
  screen: 'M2 4H18V8M2 4V16H9M7 20H11M9 16V20M14 10H22V21H14ZM18 18.5H18.1',
  sliders: 'M3 7H6M11 7H21M6 7A2.5 2.5 0 1 1 11 7 2.5 2.5 0 0 1 6 7M3 17H13M18 17H21M13 17A2.5 2.5 0 1 1 18 17 2.5 2.5 0 0 1 13 17',
  moon: 'M20 14A9 9 0 0 1 10 3 9 9 0 1 0 20 14Z',
  language: 'M2 5H14M8 2V5M11 5Q10 12 3 16M5 8Q6 12 11 14M13 21L17 10 22 21M15 17H20',
  logout: 'M9 4H4V20H9M10 12H21M16 7L21 12 16 17',
  arrows: 'M4 7H20L16 3M20 17H4L8 21', down: 'M12 4V20M5 13L12 20 19 13', up: 'M12 20V4M5 11L12 4 19 11',
  pulse: 'M2 12H7L10 4 14 20 17 12H22',
  layers: 'M2 7L12 2 22 7 12 12ZM2 12L12 17 22 12M2 17L12 22 22 17',
  clock: 'M22 12A10 10 0 1 1 2 12 10 10 0 0 1 22 12 M12 6V12L16 14',
  star: 'M12 2L15 8.5 22 9.5 17 14.5 18 22 12 18.5 5.5 22 7 14.5 2 9.5 9 8.5Z',
  phone: 'M6 2H18V22H6ZM11 19H13', desktop: 'M2 4H22V17H2ZM12 17V21M7 21H17',
  tv: 'M2 5H22V19H2ZM6 22L8 19M18 22L16 19',
};
function svg(parent, tag, attrs) {
  const part = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attrs)) part.setAttribute(key, value);
  parent.append(part);
  return part;
}
function icon(parent, name) {
  if (!document.createElementNS) return;
  const art = svg(parent, 'svg', { class: 'ico', viewBox: '0 0 24 24', 'aria-hidden': 'true' });
  svg(art, 'path', { d: icons[name] });
}
all('[data-icon]', n => icon(n, n.dataset.icon));
if (document.createElementNS) {
  for (let i = 0; i < 30; i++) {
    const d = 'M0 ' + (142 + i * 2) + ' C220 ' + (274 - i * 7) + ' 330 ' + (-130 + i * 15) + ' 635 ' + (158 - i * 5);
    svg(el('waves'), 'path', { d });
  }
}
el('language').value = language;
el('language').onchange = () => {
  if (edits().length || !el('editor').hidden || adding || el('source').value !== sourceURL) {
    el('language').value = language;
    return message(t('languageWait'), true);
  }
  if (remember('language', el('language').value)) location.reload();
  else { el('language').value = language; message(t('storageOff'), true); }
};
el('theme').value = pref('theme', 'auto');
el('theme').setAttribute('aria-label', t('appearance'));
el('logout').setAttribute('aria-label', t('logout'));
const dark = window.matchMedia?.('(prefers-color-scheme: dark)');
function setTheme() {
  const mode = el('theme').value;
  document.documentElement.dataset.theme = mode === 'auto' ? dark?.matches ? 'dark' : 'light' : mode;
}
setTheme();
dark?.addEventListener?.('change', setTheme);
el('theme').onchange = () => { remember('theme', el('theme').value); setTheme(); };

// ------------------------------------------------------------------ the node form

// [key, options] for a list to choose from, [key, 'text'] for long text.
const SELECT = {
  flow: ['', 'xtls-rprx-vision'], cipher: ['auto', 'aes-128-gcm', 'chacha20-poly1305'],
  method: ['2022-blake3-aes-128-gcm', '2022-blake3-aes-256-gcm', '2022-blake3-chacha20-poly1305', 'aes-128-gcm', 'aes-256-gcm',
    'chacha20-ietf-poly1305', 'xchacha20-ietf-poly1305'],
  net: ['raw', 'ws', 'grpc', 'xhttp', 'httpupgrade', 'kcp'], security: ['', 'tls', 'reality'],
  fp: ['', 'chrome', 'firefox', 'safari', 'ios', 'edge', 'android', 'qq', '360', 'random', 'randomized'],
  alpn: ['', 'h2', 'http/1.1', 'h2,http/1.1', 'h3', 'h3,h2'],
};
const LONG = ['json', 'extra', 'fm', 'encryption', 'pqv', 'ech'];
const PROTOCOLS = { vless: 'VLESS', vmess: 'VMess', trojan: 'Trojan', shadowsocks: 'Shadowsocks', hysteria2: 'Hysteria2',
  wireguard: 'WireGuard', socks: 'SOCKS5', http: 'HTTP', json: 'Xray JSON' };

// The fields that matter for these values, in the order of the form.
function nodeFields(v) {
  const server = ['name', 'host', 'port'];
  const tls = ['sni', 'fp', 'alpn', 'pcs', 'vcn', 'ech'];
  const transport = () => ({
    raw: v.header === 'http' ? ['header', 'path', 'hostname'] : ['header'], ws: ['path', 'hostname'], httpupgrade: ['path', 'hostname'],
    grpc: ['service', 'mode', 'authority'], xhttp: ['path', 'hostname', 'mode', 'extra'], kcp: ['header', 'seed'] })[v.net || 'raw'] || [];
  const security = () => v.security === 'tls' ? tls : v.security === 'reality' ? ['sni', 'pbk', 'sid', 'fp', 'spx', 'pqv'] : [];
  const stream = () => ['net', ...transport(), 'security', ...security(), 'fm'];
  switch (v.type) {
    case 'vless': return [...server, 'uuid', 'flow', 'encryption', ...stream()];
    case 'vmess': return [...server, 'uuid', 'cipher', ...stream()];
    case 'trojan': return [...server, 'password', ...stream()];
    case 'shadowsocks': return [...server, 'method', 'password', ...stream()];
    case 'hysteria2': return [...server, 'password', 'obfs', 'ports', 'up', 'down', 'sni', 'pcs', 'vcn', 'ech', 'fm'];
    case 'wireguard': return [...server, 'secret', 'pubkey', 'psk', 'address', 'reserved', 'mtu'];
    case 'socks': return [...server, 'user', 'password'];
    case 'http': return [...server, 'user', 'password', 'security', ...(v.security === 'tls' ? tls : [])];
    default: return ['name', 'json'];
  }
}
function choices(key, v) {
  if (key === 'mode') return v.net === 'grpc' ? ['', 'multi'] : ['', 'auto', 'packet-up', 'stream-up', 'stream-one'];
  if (key === 'header') return v.net === 'kcp' ? ['', 'srtp', 'utp', 'wechat', 'dtls', 'wireguard', 'dns'] : ['', 'http'];
  if (key === 'security' && v.type === 'http') return ['', 'tls'];
  if (key === 'security' && !['raw', 'xhttp', 'grpc'].includes(v.net || 'raw')) return ['', 'tls'];
  return SELECT[key];
}

let draft = {}, editing = '';

function drawFields() {
  const box = el('attrs');
  box.textContent = '';
  for (const key of nodeFields(draft)) {
    // Rare options only show up when a link has brought them along.
    if (['fm', 'vcn', 'ech', 'pqv', 'spx', 'authority'].includes(key) && !draft[key]) continue;
    const label = make('label', undefined, box);
    label.className = 'row';
    make('span', t('f_' + key), label);
    const list = choices(key, draft);
    const n = make(list ? 'select' : LONG.includes(key) ? 'textarea' : 'input', undefined, label);
    n.id = 'n_' + key;
    if (list) {
      const value = draft[key] || (list.includes('') ? '' : list[0]);
      for (const o of new Set([...list, value])) n.add(new Option(o || t(key === 'security' || key === 'header' ? 'none' : 'usual'), o));
      n.value = value;
      draft[key] = value;
      n.onchange = () => {
        draft[key] = n.value;
        if (['net', 'security', 'header'].includes(key)) {
          if (key === 'net') { draft.mode = ''; draft.header = ''; }
          if (!choices('security', draft).includes(draft.security || '')) draft.security = '';
          drawFields();
        }
      };
    } else {
      n.autocomplete = 'off'; n.spellcheck = false; n.setAttribute('autocapitalize', 'none');
      if (n.tagName === 'TEXTAREA') n.rows = key === 'json' ? 12 : 2;
      if (key === 'port') { n.inputMode = 'numeric'; n.maxLength = 5; }
      if (has('p_' + key)) n.placeholder = t('p_' + key);
      n.value = draft[key] === undefined ? '' : draft[key];
      n.oninput = () => { draft[key] = n.value.trim(); };
    }
  }
}

function editor(node, manual, trusted) {
  switchTo('nodes');
  editing = node.id || '';
  draft = { ...node };
  if (node.type === 'json' && node.json) draft.json = JSON.stringify(JSON.parse(node.json), null, 2);
  text('origin', t(manual ? 'manual' : 'subscription'));
  show('library', false); show('editor', true);
  show('copyHint', !manual);
  show('delete', !!editing && manual);
  el('nodeType').value = node.type;
  const blind = node.type === 'hysteria2' || node.net === 'kcp' || node.alpn === 'h3';
  show('insecure', !!node.insecure);
  text('insecureText', t(trusted ? 'trusted' : blind ? 'insecureManual' : 'insecure'));
  show('trust', !!node.insecure && !blind && !!editing);
  text('trust', t(trusted ? 'trustAgain' : 'trust'));
  text('saveNode', t(manual ? 'saveNode' : 'copyNode'));
  drawFields();
  lock(busy);
}
function closeEditor() {
  editing = ''; draft = {};
  el('attrs').textContent = '';
  show('editor', false); show('library', true);
}

// --------------------------------------------------------------------- the page

const fields = ['selected', 'mode', 'local', 'remote', 'proxyAAAA', 'direct', 'proxy', 'fallback', 'ipv6', 'udp', 'dnsTCP', 'resniff', 'keepDNS', 'quic',
  'failover', 'strict', 'boot', 'fetch', 'nodesEvery', 'geoEvery', 'hour', 'geositeURL', 'geoipURL'];
const inputs = fields.slice(1);
let state = null, busy = false, tab = 'general', timer, attempts = 0;
let pending = false, sourceURL = '', adding = false, testing = false, switchTarget = '', missed = 0, latest = null;
const results = new Map();

const on = () => ['running', 'starting', 'waiting'].includes(state.status);
const groupID = () => el('group').value;
const currentGroup = () => state.groups.find(g => g.id === groupID());
const groupOf = id => state.nodes.find(n => n.id === id)?.group;
const nodeOf = id => state.nodes.find(n => n.id === id);
const groups = () => {
  const rows = [...state.groups, { id: 'manual', name: t('manual') }];
  if (state.nodes.some(n => n.snapshot)) rows.push({ id: 'snapshot', name: t('snapshot') });
  return rows;
};
const hasLists = () => el('mode').value !== 'global';
const getOpts = () => Object.fromEntries(fields.map(k => {
  if (k === 'selected') return [k, state.options.selected];
  const n = el(k);
  return [k, n.type === 'checkbox' ? n.checked : typeof state.options[k] === 'number' ? Number(n.value) : n.value.trim()];
}));
const edits = () => { const o = getOpts(); return inputs.filter(k => o[k] !== state.options[k]); };
const conflicts = new Set();
let pollNumber = 0, session = 0, lastSeen = 0, disconnected = false;
let rollbackTimer, deadline = 0;

function writeInput(k, value) {
  const n = el(k);
  n[n.type === 'checkbox' ? 'checked' : 'value'] = value;
}

// The last server snapshot, this tab's draft and the newly received settings
// can all differ. Never treat another tab's change as an edit made here.
function mergeOptions(next, action) {
  const reset = ['init', 'apply', 'start', 'restore'].includes(action);
  const savedGeo = ['geo', 'resetGeo'].includes(action);
  const local = reset ? null : getOpts();
  for (const k of inputs) {
    const value = next.options[k];
    if (reset || (savedGeo && ['geositeURL', 'geoipURL'].includes(k))) {
      conflicts.delete(k);
      writeInput(k, value);
    } else if (local[k] === value) {
      conflicts.delete(k);
    } else if (state.options[k] !== value) {
      if (local[k] === state.options[k]) writeInput(k, value);
      else conflicts.add(k);
    }
  }
}

function showEdits() {
  const changed = edits();
  for (const k of conflicts) if (!changed.includes(k)) conflicts.delete(k);
  const names = { mode: 'route', direct: 'myDirect', proxy: 'myProxy', fetch: 'fetchBy' };
  const label = k => k === 'geositeURL' ? 'Geosite' : k === 'geoipURL' ? 'GeoIP' : t(names[k] || k);
  text('conflictText', t('fieldConflict').replace('%s', [...conflicts].map(label).join(t('comma'))));
  show('conflictNote', !!conflicts.size);
  text('pendingCount', t('unsavedChanges').replace('%s', changed.length));
  show('pendingCount', changed.length > 0);
  show('undo', changed.length > 0);
  el('actions').dataset.dirty = String(changed.length > 0);
  return changed.length;
}

function countdown() {
  clearTimeout(rollbackTimer);
  if (!state?.rollback) return;
  const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
  text('rollbackText', left ? t('trialSettings').replace('%s', left) : t('trialExpired'));
  if (left) rollbackTimer = setTimeout(countdown, 1000);
  else el('confirmSettings').disabled = true;
}

function clearProbes() {
  notify('ms'); notify('dnsMs'); clearCheck(); invalidateExtras();
}
const probeContext = s => s && JSON.stringify([s.status, s.active, s.standby, s.options, s.net, s.ipv6, s.node6, s.dual, s.dns, s.ownDNS, s.geo]);
const nodeContext = s => s && JSON.stringify([s.groups, s.nodes, s.options.selected, s.standby]);
function lostConnection() {
  if (!state) return;
  disconnected = true;
  clearProbes();
  feedback();
  notify('connection', t('offlineSince').replace('%s', when(lastSeen)), 'warn');
  text('status', t('disconnected'));
  el('status').dataset.state = 'disconnected';
  show('activeRules', false);
  lock(false);
}

async function send(path, body) {
  const started = session, controller = new AbortController();
  // Leave enough time for imports and rule downloads on a slow connection.
  const timeout = setTimeout(() => controller.abort(), ['state', 'health', 'subscription'].includes(body?.action) ? 8000 : 180000);
  try {
    const r = await fetch('/api/' + path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-QforPi': '1' },
      body: JSON.stringify(body || {}), signal: controller.signal });
    if (started !== session) throw Error('login');
    if (r.status === 401) { locked(); throw Error('login'); }
    if (!r.ok) throw Error('service');
    const data = await r.json();
    if (started !== session) throw Error('login');
    return data;
  } catch (e) {
    if (started !== session) throw Error('login');
    throw e;
  } finally {
    clearTimeout(timeout);
  }
}
const call = (action, extra = {}) => send('action', { action, ...extra });

function notify(id, value = '', kind = '') {
  text(id, value); show(id, !!value);
  el(id).className = (id === 'ms' || id === 'dnsMs' ? 'result ' : '') + kind;
}
const message = (value = '', warn = false) => notify('message', value, warn ? 'warn' : '');
function feedback(value = '', kind = '') {
  notify('feedback', value, kind);
  if (value && !el('actions').hidden) el('feedback').scrollIntoView({ block: 'nearest' });
}
// Hand a file to the browser.
function keep(name, content, type) {
  const a = make('a');
  a.href = URL.createObjectURL(new Blob([content], { type: type + ';charset=utf-8' }));
  a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}
const complaint = (key, value) => {
  const reasons = { nodes: 'why_' + value, invalidNode: 'why_' + value };
  if (reasons[key] && has(reasons[key])) return t(key) + ' ' + t(reasons[key]);
  return t(has(key) ? key : 'service') + (value && !reasons[key] ? ' ' + value : '');
};

// Keep the panel mounted while the selection and the status change.
function nodePanel() {
  const panel = el('nodeNotice');
  panel.hidden = tab !== 'nodes';
  if (panel.hidden) return;
  const saved = state.options.selected, standby = state.status === 'running' && state.standby;
  const id = switchTarget || standby || saved, node = nodeOf(id);
  const phase = switchTarget ? 'switching' : !id ? 'noNode' : standby ? 'inStandby' : state.status === 'running' ? 'active'
    : on() ? state.status : state.status === 'off' ? 'chosenOnly' : 'savedNode';
  const group = groups().find(g => g.id === node?.group);
  panel.dataset.phase = phase;
  text('nodePhase', t(phase));
  text('nodeTarget', node ? (group ? group.name + ' / ' : '') + node.name : (id && state.active) || '—');
}

function lock(value) {
  busy = value;
  if (busy) ++pollNumber;
  const blocked = busy || state.broken || disconnected, trial = !!state.rollback;
  const count = showEdits();
  el('app').dataset.stale = String(disconnected);
  all('#app button,#app input,#app textarea,#app select', n => { n.disabled = blocked; });
  all('nav button,#logout', n => { n.disabled = false; });
  const empty = !state.options.selected;
  el('enabled').disabled = busy || disconnected || state.status === 'stopping' || (!on() && !state.enabled && (state.broken || empty || !!conflicts.size || trial));
  el('dnsCheck').disabled = el('test').disabled = blocked || state.status !== 'running';
  el('apply').disabled = blocked || empty || !count || !!conflicts.size || trial;
  el('confirmSettings').disabled = blocked || !trial || state.status !== 'running' || Date.now() >= deadline;
  el('revertSettings').disabled = blocked || !trial;
  el('update').disabled = blocked || trial || conflicts.has('geoipURL') || conflicts.has('geositeURL');
  el('reset').disabled = el('update').disabled;
  if (trial) for (const k of inputs) el(k).disabled = true;
  el('rename').disabled = blocked || !currentGroup() || el('groupName').value.trim() === currentGroup()?.name;
  el('refresh').disabled = blocked || !sourceURL;
  el('group').disabled = blocked || adding;
  el('nodeType').disabled = blocked || !!editing;
  nodePanel();
  if (disconnected) {
    el('nodeNotice').dataset.phase = 'disconnected';
    text('nodePhase', t('disconnected'));
  }
  show('test', !disconnected && state.status === 'running');
  show('reset', state.customGeo);
  show('udpHint', !el('udp').checked);
  show('dnsTCPRow', el('udp').checked); show('dnsTCPHint', el('udp').checked);
  show('custom', hasLists()); show('fallbackRow', el('mode').value === 'custom');
  // In bypass mode the lists are exceptions that few people need.
  show('exceptions', el('mode').value !== 'custom');
  if (el('mode').value === 'custom') el('custom').open = true;
  show('failoverHint', el('failover').checked);
  text('strictHint', t({ block: 'strictBlockHint', always: 'strictAlwaysHint' }[el('strict').value] || 'strictOffHint'));
  show('keepDNSRow', state.ownDNS || state.options.keepDNS); show('keepDNSHint', state.ownDNS || state.options.keepDNS);
  const timed = el('nodesEvery').value > 0 || el('geoEvery').value > 0;
  show('hourRow', timed); show('autoHint', timed);
  text('hint', t(el('mode').value + 'Hint'));
  text('ipv6Hint', t({ block: 'ipv6BlockHint', proxy: 'ipv6ProxyHint', direct: 'ipv6DirectHint' }[el('ipv6').value]));
  show('dnsFallback', el('local').value.includes(':'));
  const policy = el('proxyAAAA').value;
  text('aaaaHint', t(el('ipv6').value !== 'proxy' ? 'aaaaDisabled'
    : { auto: 'aaaaAutoHint', ipv4: 'aaaaIPv4Hint', dual: 'aaaaDualHint' }[policy]));
  if (testing) el('testAll').disabled = false;
}

function switchTo(name, initial = false) {
  text('pageName', t(name === 'nodes' ? 'node' : name));
  window.scrollTo?.(0, 0);
  tab = name; clearCheck(); message(); clearSource(); closeEditor();
  adding = false;
  all('nav button', n => n.setAttribute('aria-pressed', String(n.dataset.tab === tab)));
  all('section', n => { n.hidden = n.id !== tab; });
  show('actions', tab === 'general' || tab === 'network');
  lock(busy);
  if (!initial && !busy) {
    clearTimeout(timer);
    if (['general', 'devices', 'system'].includes(tab)) refresh();
    else schedule();
  }
}
function clearSource() { sourceURL = ''; el('source').value = ''; el('groupName').value = ''; }

function library(create = false) {
  adding = create;
  clearSource();
  const g = currentGroup(), manual = !adding && groupID() === 'manual', saved = !adding && !!g;
  show('groupEditor', adding || manual || saved);
  show('cancelGroup', adding); show('addGroup', !adding); show('nameRow', !manual);
  for (const k of ['rename', 'deleteGroup', 'refresh']) show(k, saved);
  show('import', !saved);
  text('groupTitle', t(adding ? 'addGroup' : manual ? 'importLink' : 'subscription'));
  text('sourceLabel', t(manual ? 'link' : 'source'));
  text('sourceHint', t(manual ? 'linkHint' : 'privacy'));
  el('source').placeholder = manual ? 'vless://…\nhysteria2://…\nss://…' : 'https://…';
  el('source').rows = manual ? 4 : 2;
  el('groupName').placeholder = t('autoName');
  text('subSummary', saved ? t('nodeCount') + ' ' + g.count + ' · ' + t('updated') + ' ' + when(g.updated) : t('noSub'));
  show('subRow', saved || adding); show('quick', saved);
  show('list', !adding && !!state.nodes.length);
  rows();
  if (saved) el('groupName').value = g.name;
  lock(busy);
  if (adding) el('source').focus();
  return saved && !state.broken ? g.id : '';
}
async function loadSource(id) {
  if (!id) return;
  const result = await call('subscription', { group: id });
  if (tab !== 'nodes' || adding || groupID() !== id) return;
  if (!result.source) { message(t('restoreURL'), true); return; }
  sourceURL = result.source; el('source').value = sourceURL;
}
function openGroup(create = false) {
  message();
  const id = library(create);
  if (id) run('subscription', { group: id });
}

// A test goes through the node to a real page. An open port alone proves little.
function verdict(id) {
  const ms = results.get(id);
  return ms === undefined ? t('try') : ms < 0 ? '…' : ms ? ms + ' ms' : t('down');
}
function paintResult(id) {
  const cell = document.querySelector('[data-try="' + CSS.escape(id) + '"]');
  if (!cell) return;
  cell.textContent = verdict(id);
  cell.classList.toggle('danger', results.get(id) === 0);
}
const favoriteIDs = pref('favorites', []);
const favorites = new Set(Array.isArray(favoriteIDs) ? favoriteIDs : []);
const probes6 = new Map();
let onlyStars = false, batch = 0;
function rows() {
  const query = el('find').value.trim().toLowerCase(), box = el('rows');
  box.textContent = '';
  const protocol = el('nodeProtocol').value;
  const priority = n => results.get(n.id) > 0 ? results.get(n.id) : Infinity;
  for (const g of groups()) {
    const nodes = state.nodes.filter(n => n.group === g.id && (!onlyStars || favorites.has(n.id)) &&
      (!protocol || n.type.toLowerCase() === protocol) && (!query || (n.name + ' ' + n.type).toLowerCase().includes(query)));
    if (el('nodeSort').value === 'latency') nodes.sort((a, b) => priority(a) - priority(b));
    if (!nodes.length) continue;
    const title = make('h3', g.name + ' · ' + nodes.length, box);
    if ('updated' in g) {
      const b = make('button', t('quick'), title);
      b.disabled = busy || state.broken;
      b.onclick = () => run('import', { group: g.id });
    }
    for (const n of nodes) {
      const row = make('div', undefined, box), star = make('button', undefined, row);
      star.className = 'star';
      icon(star, 'star');
      star.setAttribute('aria-label', t('favorite') + ' · ' + n.name);
      star.setAttribute('aria-pressed', String(favorites.has(n.id)));
      star.onclick = () => {
        if (favorites.has(n.id)) favorites.delete(n.id); else favorites.add(n.id);
        const ids = new Set(state.nodes.map(item => item.id));
        if (!remember('favorites', [...favorites].filter(id => ids.has(id)))) message(t('storageOff'), true);
        if (onlyStars) rows(); else star.setAttribute('aria-pressed', String(favorites.has(n.id)));
      };
      const name = make('span', undefined, row);
      row.className = 'node';
      make('span', n.name, name).className = 'name';
      make('small', n.type, name);
      const v6 = probes6.get(n.id);
      if (v6 != null) {
        const badge = make('small', v6 ? 'IPv6' : 'IPv6 ?', name);
        badge.title = t(v6 ? 'v6OK' : 'v6Bad'); badge.className = v6 ? 'pass' : 'danger';
      }
      const button = (label, action, data) => {
        const b = make('button', label, row);
        b.onclick = action; b.disabled = busy || state.broken;
        if (data) b.dataset.try = data;
        return b;
      };
      const chosen = n.id === state.options.selected;
      button(verdict(n.id), () => testOne(n.id), n.id);
      if (chosen || n.id === state.standby) {
        const tag = make('em', state.standby ? t(n.id === state.standby ? 'inStandby' : 'chosen') : '✓');
        if (!state.standby) tag.setAttribute('aria-label', t('savedNode'));
        row.classList.add('on');
        // Keep the mark in the place of the button, even next to long names.
        if (!state.standby) { tag.className = 'nodeAction'; row.append(tag); } else name.append(tag);
      }
      // A standby node may have left the list. It cannot be chosen then.
      if ((!chosen || state.standby) && !(n.snapshot && n.id === state.standby)) {
        const use = button(t('switch'), () => run('use', { id: n.id }));
        if (!state.standby) use.className = 'nodeAction';
      }
      button(t('details'), () => run('detail', { id: n.id }));
      paintResult(n.id);
    }
  }
  show('empty', !box.childElementCount && !!state.nodes.length);
  text('testAll', t(testing ? 'stopTest' : 'testAll'));
}
// One at a time, however many are pressed. Each test takes a second Xray.
let queue = Promise.resolve();
function testOne(id) {
  if (results.get(id) === -1) return queue;
  const started = session;
  results.set(id, -1); paintResult(id);
  return (queue = queue.then(() => started === session && state && testNow(id, started)));
}
async function testNow(id, started) {
  let ms = 0, error = '', v6;
  try {
    const r = await call('test', { id, ipv6: true });
    ms = r.ms || 0; error = r.error || ''; v6 = r.ipv6;
  } catch { error = 'service'; }
  if (!state || started !== session) return true;
  if (error && error !== 'core') results.delete(id); else results.set(id, ms);
  probes6.set(id, v6);
  if (tab === 'nodes') {
    if (testing) paintResult(id); else rows();
  }
  if (error && error !== 'core') message(complaint(error), true);
  return error && error !== 'core';
}
async function testAll() {
  const ticket = ++batch;
  if (testing) { testing = false; rows(); show('testProgress', false); return; }
  message();
  const list = [...document.querySelectorAll('[data-try]')].map(cell => cell.dataset.try);
  if (!list.length) return;
  testing = true; rows();
  let done = 0;
  const progress = () => notify('testProgress', t('progress') + '  ' + done + ' / ' + list.length);
  progress();
  for (const id of list) {
    const stop = await testOne(id);
    if (!testing || ticket !== batch || !state) return;
    done++; progress();
    if (stop) break;
  }
  testing = false;
  rows();
}

// Rolling charts use only samples from this open page.
const charts = new Map();
function chart(id, value, max) {
  if (!document.createElementNS) return;
  const graph = el(id);
  const last = charts.get(id), now = Date.now();
  if (last && now - last.at < 1250 && value != null) return;
  const points = !last || now - last.at > 12000 || value == null ? [] : last.points;
  graph.textContent = '';
  if (value == null) { charts.delete(id); return; }
  points.push(value);
  if (points.length > 60) points.shift();
  charts.set(id, { points, at: now });
  const scale = max || Math.max(...points, 1);
  const line = points.map((v, i) => (220 * i / Math.max(points.length - 1, 1)).toFixed(1) + ' ' +
    (28 - 24 * Math.min(v, scale) / scale).toFixed(1));
  if (points.length === 1) line.push('220 ' + line[0].split(' ')[1]);
  const d = 'M' + line.join(' L');
  svg(graph, 'path', { d: d + ' V32 H0Z', fill: 'currentColor', opacity: '.10' });
  svg(graph, 'path', { d, fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke' });
}
let guide = !pref('guided', false), latency = null, latencyTimer;
function steps() {
  const ok = [state.nodes.length > 0, !!state.options.selected, latency != null, state.devices.some(d => d.online)];
  show('wizard', guide && (!ok[3] || !ok[1]) || forceGuide);
  all('#steps li', (li, i) => li.classList.toggle('done', ok[i]));
  text('stepHint', t(!ok[0] ? 'guideAdd' : !ok[1] ? 'guidePick' : state.status !== 'running' ? 'guideEnable' :
    !ok[2] ? 'guideTest' : 'guideClient'));
}
let forceGuide = false;
function recordLatency(ms) {
  clearTimeout(latencyTimer);
  latency = ms || null;
  text('delay', latency ? latency + ' ms' : '—');
  if (latency) latencyTimer = setTimeout(() => { notify('ms'); recordLatency(null); }, 60000);
  if (state) steps();
}
function invalidateExtras() {
  recordLatency(null);
  for (const name of ['routeResult', 'exitResult', 'auditResult']) notify(name);
  charts.clear();
}
function metrics() {
  text('host', state.net ? [state.net.dev, state.net.addr].filter(Boolean).join('  ·  ') : '');
  const clients = state.devices.filter(d => d.online);
  text('clientTotal', clients.length);
  for (const [i, id] of ['rx', 'tx'].entries()) {
    const rate = clients.reduce((sum, d) => sum + d.rate[i], 0);
    const [amount, unit] = size(rate).split(' ');
    text(id, amount);
    make('small', unit + '/s', el(id));
    if (tab === 'general') chart(id + 'Graph', rate);
  }
  steps();
}
function lan6Status() {
  if (state.status !== 'running') return t(state.blocked ? 'ipv6Held' : 'inactive');
  if (state.options.ipv6 === 'direct') return t('ipv6Direct');
  return t({ node: 'ipv6Node', block: 'ipv6Blocking', proxy: 'ipv6Routing' }[state.ipv6] || 'ipv6None');
}
function aaaaStatus() {
  if (state.status !== 'running') return t('inactive');
  if (state.dns === 'off') return t('aaaaUnused');
  return t(state.dual == null ? 'unknown' : state.dual ? 'aaaaDual' : 'aaaaIPv4');
}
function overview() {
  const o = state.options, running = state.status === 'running';
  const g = groups().find(g => g.id === groupOf(o.selected));
  const known = has(state.status) ? state.status : 'service';
  text('status', t(known)); el('status').dataset.state = state.status;
  text('statusDetail', state.detail); show('statusDetail', !!state.detail && !running);
  const failed = state.enabled && !['running', 'starting', 'waiting', 'off', 'ownGateway'].includes(state.status);
  text('failNote', failed ? t(state.blocked ? 'blockedNow' : 'directNow') : ''); show('failNote', failed);
  metrics();
  show('welcome', !o.selected);
  show('inactiveRules', !running);
  text('inactiveRules', running ? '' : t(state.blocked ? 'setupHeld' : 'setupOff'));
  show('statusInfo', !!o.selected);
  text('nodeLabel', t(running ? 'active' : 'savedNode'));
  const standby = nodeOf(state.standby);
  text('active', standby ? standby.name + ' · ' + t('inStandby') : (g ? g.name + ' / ' : '') + state.active);
  text('standbyNote', standby ? t('standbyNote').replace('%s', state.active) : ''); show('standbyNote', !!standby);
  const pick = nodeOf(o.selected);
  show('nodeRow', !!pick); show('addLinks', !pick);
  text('nodeName', pick ? pick.name : '');
  show('activeRules', running);
  text('routeStatus', running ? t(o.mode) + (o.mode === 'custom' ? ' · ' + t('fallback') + ' → ' + t(o.fallback) : '') : '');
  const dns = [], proxied = o.mode !== 'custom' || o.proxy.trim() || o.fallback === 'proxy';
  if (o.mode === 'split' || (o.mode === 'custom' && (o.direct.trim() || o.fallback === 'direct'))) dns.push(t('direct') + ' ' + o.local);
  if (proxied) dns.push(t('proxy') + ' ' + o.remote);
  text('dnsStatus', running ? dns.join(' · ') : '');
  text('aaaaStatus', aaaaStatus());
  const quic = o.quic && (o.udp || !proxied) ? 'allowed' : o.mode === 'split' ? 'proxyBlocked' : 'blocked';
  text('udpStatus', running ? t(o.udp ? 'taken' : 'direct') + ' / ' + t(quic) : '');
  text('ipv6Status', lan6Status());
  text('deviceCount', t('deviceCount').replace('%s', state.devices.filter(d => d.online).length));
  el('enabled').checked = on() || state.enabled;
}
const size = n => {
  let i = 0;
  while (n >= 1000 && i < 4) { n /= 1000; i++; }
  return (i && n < 100 ? n.toFixed(1) : Math.round(n)) + ' ' + ['B', 'KB', 'MB', 'GB', 'TB'][i];
};
const both = (pair, per = '') => '↓ ' + size(pair[0]) + per + ' ↑ ' + size(pair[1]) + per;
// Rows stay in place, so that a list that is open does not close with every look.
const deviceRows = new Map();
let checked = null, checkTimer, audited;
function clearCheck() {
  clearTimeout(checkTimer);
  checked = null;
  for (const p of deviceRows.values()) {
    p.check.textContent = '';
    p.check.hidden = true;
  }
  notify('ipv6Result');
}

// Recent IPv6 traffic may change while the result of the last check is still useful.
function checkContext() {
  const clients = state.devices.filter(d => d.online).map(d => [d.mac, d.ip, d.mode, !!d.ipv6, d.ipv6 === 'failed']);
  return JSON.stringify([state.net, state.status, state.ipv6, state.node6, state.dual, state.options, state.standby, clients]);
}
function showCheck(r) {
  checked = { devices: r.devices, context: checkContext(), until: Date.now() + 60000 };
  checkTimer = setTimeout(() => { clearCheck(); if (state) deviceList(); }, 60000);
  const paths = Object.values(r.devices), around = paths.includes('around');
  const details = [
    t(paths.length ? 'ipv6Checked' : 'ipv6Nobody'),
    around ? t('ipv6Around') : '',
    t(r.rival == null ? 'ipv6RouteUnknown' : r.rival ? 'ipv6Rival' : 'ipv6NoRival'),
    t(r.rdnss == null ? 'dnsUnknown' : r.rdnss ? 'dnsOther' : 'dnsNotSeen').replace('%s', r.rdnss),
    t('dnsScope'),
  ];
  notify('ipv6Result', details.filter(Boolean).join('\n'), around || r.rival || r.rdnss ? 'warn' : '');
}
function deviceRow(mac) {
  const row = make('div'), parts = { row };
  row.className = 'device';
  const head = make('div', undefined, row);
  parts.icon = make('i', undefined, head);
  parts.name = make('strong', undefined, head);
  parts.rename = make('button', t('deviceRename'), head);
  parts.forget = make('button', t('deviceForget'), head);
  parts.mode = make('select', undefined, head);
  for (const [value, key] of [['', 'deviceRules'], ['proxy', 'deviceProxy'], ['direct', 'deviceDirect']]) parts.mode.add(new Option(t(key), value));
  parts.where = make('small', undefined, row);
  parts.six = make('small', undefined, row);
  parts.check = make('small', undefined, row);
  const use = make('small', undefined, row);
  for (const k of ['now', 'today', 'days']) parts[k] = make('span', undefined, use);
  parts.mode.onchange = () => run('device', { mac, mode: parts.mode.value });
  parts.rename.onclick = () => {
    const d = state.devices.find(d => d.mac === mac), name = prompt(t('deviceName'), d.name || d.host);
    if (name !== null) run('device', { mac, name });
  };
  parts.forget.onclick = () => { if (confirm(t('deviceForgetConfirm'))) run('forgetDevice', { mac }); };
  return parts;
}
function deviceList() {
  const box = el('deviceRows');
  for (const [mac, parts] of deviceRows) if (!state.devices.some(d => d.mac === mac)) { parts.row.remove(); deviceRows.delete(mac); }
  const sort = el('deviceSort').value, filter = el('deviceFilter').value;
  const needle = el('deviceFind').value.trim().toLowerCase();
  let visible = 0;
  const list = [...state.devices];
  if (sort) {
    const amount = d => d[sort][0] + d[sort][1];
    list.sort((a, b) => amount(b) - amount(a));
  }
  list.forEach((d, i) => {
    if (!deviceRows.has(d.mac)) deviceRows.set(d.mac, deviceRow(d.mac));
    const p = deviceRows.get(d.mac);
    if (box.children[i] !== p.row && !box.contains?.(document.activeElement)) box.insertBefore(p.row, box.children[i] || null);
    const description = [d.name, d.host, d.ip, d.mac].join(' ').toLowerCase();
    const issue = d.ipv6 === 'failed' || checked?.devices[d.mac] === 'around';
    p.row.hidden = !description.includes(needle) || (filter === 'online' && !d.online) || (filter === 'alert' && !issue);
    if (!p.row.hidden) visible++;
    const kind = /phone|android|pixel|手机|手機|ipad|平板/.test(description) ? 'phone'
      : /tv|电视|電視/.test(description) ? 'tv' : /desktop|laptop|book|电脑|電腦/.test(description) ? 'desktop' : 'screen';
    if (kind !== p.icon.dataset.kind) {
      p.icon.textContent = ''; p.icon.dataset.kind = kind; icon(p.icon, kind);
    }
    p.name.textContent = d.name || d.host || d.ip || d.mac;
    p.where.textContent = [d.online ? '' : t('deviceAway'), d.ip, d.mac].filter(Boolean).join(' · ');
    // Arrival at the Pi does not mean a packet was allowed through or proxied.
    const six = d.online && state.status === 'running' && state.ipv6 && (d.mode === 'direct' ? 'exempt' : d.ipv6);
    p.six.textContent = six ? t('v6_' + six) : ''; p.six.hidden = !six;
    p.six.className = six === 'failed' ? 'danger' : '';
    const path = ['taken', 'told'].includes(six) && checked?.devices[d.mac];
    p.check.textContent = path ? t('check_' + path) : ''; p.check.hidden = !path;
    p.check.className = path === 'around' ? 'danger' : '';
    p.now.textContent = d.online ? both(d.rate, '/s') : ''; p.now.hidden = !d.online;
    p.today.textContent = t('deviceToday') + ' ' + both(d.today);
    p.days.textContent = t('deviceDays') + ' ' + both(d.days);
    p.row.classList.toggle('away', !d.online);
    p.forget.hidden = d.online;
    p.mode.setAttribute('aria-label', p.name.textContent);
    if (document.activeElement !== p.mode) p.mode.value = d.mode;
  });
  show('noDevices', !visible && !!state.devices.length);
}
function dhcp(sync) {
  const d = state.dhcp;
  if (sync || document.activeElement !== el('dhcpOn')) el('dhcpOn').checked = d.on;
  for (const [id, key, i] of [['dhcpFrom', 'from', 0], ['dhcpTo', 'to', 1]]) {
    el(id).placeholder = d.range[i] || '';
    if (sync) el(id).value = d[key];
  }
  const words = d.on && d.error ? complaint(d.error) : d.on && d.other ? t('dhcpAlso').replace('%s', d.other) : '';
  text('dhcpWarn', words); show('dhcpWarn', !!words);
}
function devices() {
  const net = state.net;
  const mask = net ? [0, 8, 16, 24].map(i => 256 - 2 ** (8 - Math.max(0, Math.min(8, net.prefix - i)))).join('.') : '—';
  text('exampleIP', net ? t('exampleIP').replace('%s', net.addr.split('.').slice(0, 3).join('.')) : '—');
  text('mask', mask + (net ? ' (/' + net.prefix + ')' : ''));
  text('gatewayIP', net ? net.addr : '—'); text('dnsIP', net ? net.addr : '—');
  if (audited && audited !== checkContext()) { audited = null; notify('auditResult'); }
  if (checked && (checked.until <= Date.now() || checked.context !== checkContext())) clearCheck();
  const running = state.status === 'running';
  text('lan6Status', lan6Status());
  show('node6Row', running && state.node6 != null);
  text('node6Status', t(state.recheck6 ? 'probeRetry' : state.node6 == null ? 'unknown' : state.node6 ? 'probePassed' : 'probeFailed'));
  show('dualRow', running); text('dualStatus', aaaaStatus());
  text('setup6', t(!running ? state.blocked ? 'setupHeld' : 'setupOff'
    : state.options.ipv6 === 'direct' ? 'ipv6DirectHint' : !state.ipv6 ? 'setupNo6'
      : state.ipv6 === 'block' ? 'ipv6BlockHint' : 'setup6'));
  text('setupHint', t(state.dhcp.on ? 'setupAuto' : 'setupHint')); show('manual', !state.dhcp.on);
  text('deviceHint', t(state.devices.length ? 'deviceHint' : 'deviceNone'));
  deviceList();
}
function health(h) {
  const mb = n => Math.round(n / 1048576) + ' MB', names = list => list.map(k => t('t_' + k)).join(t('comma'));
  const board = h.hardware || {}, yesNo = value => t(value == null ? 'unknown' : value ? 'yes' : 'no');
  text('board', board.model || t('unknown'));
  text('architecture', (board.machine || t('unknown')) + ' · ' + (board.pageSize ? board.pageSize / 1024 + ' KiB' : t('unknown')));
  text('instructions', 'AES ' + yesNo(board.aes) + ' · PMULL ' + yesNo(board.pmull));
  const ram = h.memory[1] ? Math.round(100 * h.memory[0] / h.memory[1]) : null;
  text('ram', ram == null ? '—' : ram + '%');
  text('uptime', h.uptime == null ? '—' : Math.floor(h.uptime / 86400) + 'd ' + Math.floor(h.uptime / 3600 % 24) + 'h ' + Math.floor(h.uptime / 60 % 60) + 'm');
  chart('cpuGraph', h.cpu, 100); chart('ramGraph', ram, 100); chart('heatGraph', h.temperature, 100);
  text('cpu', h.cpu === null ? '…' : h.cpu + '%');
  text('memory', mb(h.memory[0]) + ' / ' + mb(h.memory[1]) + (h.xray ? '\nXray ' + mb(h.xray) + ' · QforPi ' + mb(h.self) : ''));
  text('heat', h.temperature === null ? t('unknown') : h.temperature + ' °C');
  text('undervoltage', yesNo(h.undervoltage));
  text('throttling', yesNo(h.throttled == null ? null : h.trouble.includes('slow')));
  text('diskFree', h.disk === null ? '—' : (h.disk / 1073741824).toFixed(1) + ' GB');
  const words = [h.trouble.length ? t('troubleNow') + names(h.trouble) : '', h.before.length ? t('troubleBefore') + names(h.before) : ''].filter(Boolean);
  text('trouble', words.length ? words.join('\n') + '\n' + t('troubleHint') : ''); show('trouble', words.length > 0);
  const box = el('errorRows');
  box.textContent = '';
  for (const e of h.errors) {
    const row = make('div', undefined, box);
    row.className = 'device';
    make('span', t(has('e_' + e.where) ? 'e_' + e.where : 'e_service') + (index ? '：' : ': ') + (has(e.what) ? t(e.what) : e.what), row);
    make('small', when(e.last) + (e.count > 1 ? ' · ' + t('times').replace('%s', e.count) : ''), row);
  }
  show('noErrors', !h.errors.length); show('clearErrors', !!h.errors.length);
}
function versions() {
  text('version', 'v' + state.version);
  text('appVersion', 'v' + state.version + (latest?.appNew ? ' → v' + latest.app : ''));
  text('coreVersion', (state.core ? 'v' + state.core : '—') + (latest?.coreNew ? ' → v' + latest.core : ''));
  show('upgradeApp', !!latest?.appNew); show('upgradeCore', !!latest?.coreNew);
}

function paint(next, action) {
  if (!next.options || !Array.isArray(next.groups) || !Array.isArray(next.nodes)) throw Error('service');
  // An accepted stop may return before the forwarding loop has drained.
  if (next.enabled === false && ['running', 'starting', 'waiting'].includes(next.status)) {
    next = { ...next, status: 'stopping', standby: '', detail: '' };
  }
  const nodesChanged = action !== 'refresh' || nodeContext(state) !== nodeContext(next);
  const ended = state?.rollback && !next.rollback;
  const changed = probeContext(state) !== probeContext(next);
  if (action === 'init' || changed) { clearProbes(); feedback(); }
  disconnected = false;
  lastSeen = Date.now() / 1000;
  notify('connection');
  if (next.status !== 'starting' || next.options.selected !== switchTarget) switchTarget = '';
  mergeOptions(next, action);
  state = next;
  show('rollbackBar', !!next.rollback);
  deadline = Date.now() + (next.rollback?.seconds || 0) * 1000;
  countdown();
  if (action === 'init') {
    el('custom').open = !!(next.options.direct || next.options.proxy);
    el('ownRules').open = !!(next.options.geositeURL || next.options.geoipURL);
    el('setup').open = !next.devices.length;
  }
  if (nodesChanged) {
    const picker = el('group'), keep = next.group || picker.value || groupOf(next.options.selected) || 'manual';
    picker.textContent = '';
    for (const g of groups()) if (g.id !== 'snapshot') picker.add(new Option(g.name, g.id));
    picker.value = [...picker.options].some(o => o.value === keep) ? keep : 'manual';
  }
  overview(); devices(); dhcp(['init', 'dhcp', 'restore'].includes(action)); versions();
  if (tab === 'nodes' && !adding && nodesChanged && action === 'refresh') {
    show('list', !!next.nodes.length); rows();
  }
  text('geoState', next.geo.from ? t('ownFiles') + ' · ' + next.geo.from : 'MetaCubeX · ' + t(next.customGeo ? 'downloaded' : 'builtin'));
  for (const [count, id] of [['sites', 'site'], ['ips', 'ip']]) text(id + 'Ver', (next.geo[count] ? next.geo[count] + ' ' + t('categories') + ' · ' : '') + (next.geo[id] || '—'));
  text('geoTime', when(next.geo.updated));
  text('keepDNSHint', t('keepDNSHint').replace('%s', next.net ? next.net.addr + ':19532' : ''));
  if (action === 'import') {
    const why = Object.entries(next.skipped || {}).map(([k, n]) => n + t('unit') + t('why_' + k)).join(t('comma'));
    message(t('added') + ' ' + next.added + (why ? ' · ' + t('skipped') + ' ' + why : '') + ' · ' + t(next.moved ? 'moved' : 'pickNode'));
  }
  if (action === 'renameGroup') message(t('renamed'));
  if (action === 'deleteGroup') message(t('deleted'));
  if (action === 'saveNode') { switchTo('nodes'); message(t('pickNode')); el('group').value = groupOf(next.focus) || 'manual'; }
  if (action === 'deleteNode') closeEditor();
  if (['geo', 'resetGeo'].includes(action)) message(t('rulesReady'));
  if (action === 'device') message(t('deviceSaved'));
  if (action === 'dhcp') message(t(next.dhcp.running !== next.dhcp.on ? 'dhcpSoon' : next.dhcp.on ? 'dhcpRuns' : 'dhcpStopped'));
  if (action === 'restore') message([t('restored'), ...next.notes.map(([key, value]) => complaint(key, value))].join('\n'), next.notes.length > 0);
  if (['apply', 'start', 'stop', 'use'].includes(action)) {
    notify('ms'); notify('dnsMs'); pending = false;
    if (action === 'stop' || next.rollback) feedback();
    else if (action !== 'use') {
      pending = ['starting', 'waiting'].includes(next.status);
      const failed = !on() && next.enabled;
      feedback(t(pending ? 'reloading' : failed ? 'notApplied' : on() ? 'applied' : 'savedOnly'), pending ? 'pending' : failed ? 'warn' : '');
    }
  }
  if (ended) {
    pending = false;
    const key = action === 'confirmSettings' ? 'settingsKept' : ['revertSettings', 'stop'].includes(action) ? 'settingsReverted' : 'trialEnded';
    message(t(key));
  }
  if (pending && !['waiting', 'starting'].includes(next.status)) {
    pending = false;
    feedback(t(next.status === 'running' ? 'applied' : has(next.status) ? next.status : 'service'), next.status === 'running' ? '' : 'warn');
  }
  if (next.broken) message(t('broken'), true);
}
function schedule() {
  clearTimeout(timer);
  if (!state) return;
  const soon = !disconnected && ['waiting', 'starting', 'stopping'].includes(state.status) && attempts++ < 65;
  const live = disconnected || state.rollback || ['general', 'devices', 'system'].includes(tab);
  timer = setTimeout(refresh, soon ? 1500 : live ? 3000 : 10000);
}
// A poll issued before a click must not change the page after that click, even
// when the operation has already completed and the controls are active again.
async function refresh() {
  if (!state || busy) return;
  if (document.hidden) return schedule();
  const ticket = ++pollNumber;
  try {
    const next = await call('state', { watch: tab === 'general' || tab === 'devices' });
    if (ticket !== pollNumber) return;
    if (!['starting', 'waiting'].includes(next.status)) attempts = 0;
    paint(next, 'refresh'); lock(false);
    if (tab === 'system') {
      const h = await call('health');
      if (ticket === pollNumber && tab === 'system') health(h);
    }
  } catch (e) {
    if (e.message !== 'login' && ticket === pollNumber) lostConnection();
  }
  if (ticket === pollNumber) schedule();
}

async function run(action, extra = {}) {
  if (busy) return;
  clearTimeout(timer);
  attempts = 0; message();
  const result = action === 'check' ? 'ms' : action === 'dnsCheck' ? 'dnsMs' : '';
  const applying = action === 'apply' || action === 'start';
  if (applying || ['geo', 'resetGeo'].includes(action)) extra.revision = state.optionsRevision;
  if (applying) extra.guard = true;
  if (action === 'use') switchTarget = extra.id;
  const failed = (key, value) => {
    if (action === 'use') switchTarget = '';
    if (action === 'check') recordLatency(null);
    const words = complaint(key, value);
    if (result) notify(result, words, 'warn'); else if (applying) feedback(words, 'warn'); else message(words, true);
  };
  if (result) notify(result, t('testing'), 'pending');
  if (action === 'dhcp' && extra.on) message(t('dhcpChecking'));
  if (applying) { pending = false; feedback(t('saving'), 'pending'); }
  if (state) lock(true);
  let out = false;
  try {
    if (action === 'subscription') { await loadSource(extra.group); return; }
    const next = await call(action, extra);
    if (next.error) {
      if (['conflict', 'rollbackPending', 'rollbackNotReady'].includes(next.error)) paint(await call('state'), 'refresh');
      failed(next.error, next.value);
      return;
    }
    if (action === 'dnsCheck') { notify('dnsMs', t('dnsOK') + ' · ' + next.ms + ' ms\nwww.google.com → ' + next.address + ' · ' + t('answers') + ' ' + next.count); return; }
    if (action === 'check') { recordLatency(next.ms); notify('ms', t('googleOK') + ' · HTTP ' + next.http + ' · ' + next.tls + '\n' + t('elapsed') + ' ' + next.ms + ' ms · ' + t('googleHelp')); return; }
    if (action === 'detail') { editor(next.node, next.manual, next.trusted); return; }
    if (action === 'trust') { await call('detail', extra).then(r => editor(r.node, r.manual, r.trusted)); message(t('trusted')); return; }
    if (action === 'report') {
      text('output', next.report); show('output', true);
      if (extra.download) keep('qforpi-' + Date.now() + '.txt', next.report, 'text/plain');
      return;
    }
    paint(next, action);
    if (tab === 'nodes' && !['confirmSettings', 'revertSettings'].includes(action)) await loadSource(library());
  } catch (e) {
    if (e.message === 'login') { out = true; return; }
    if (!state) { out = true; return; }
    lostConnection();
    failed('service');
  } finally {
    if (!out && state) {
      el('enabled').checked = on() || state.enabled;
      devices(); el('dhcpOn').checked = state.dhcp.on;
      lock(false); schedule();
    }
  }
}

// -------------------------------------------------------------- programs, password

const upgrading = key => key === 'upgradeDownload' || key === 'upgradeInstall';
function followUpgrade(key) {
  clearTimeout(timer);
  lock(true);
  notify('upgradeInfo', t(key), 'pending');
  setTimeout(async () => {
    try {
      const next = await call('state');
      missed = 0;
      if (upgrading(next.upgrade)) return followUpgrade(next.upgrade);
      latest = null;
      paint(next, 'poll');
      notify('upgradeInfo', t(has(next.upgrade) ? next.upgrade : 'upgradeFailed'), next.upgrade === 'upgradeDone' ? '' : 'warn');
      // The page itself may be of the old version.
      if (next.upgrade === 'upgradeDone' && document.documentElement.dataset.version !== next.version) setTimeout(() => location.reload(), 2500);
    } catch (e) {
      if (e.message === 'login') return;
      if (++missed < 40) return followUpgrade(key);
      notify('upgradeInfo', t('upgradeLost'), 'warn');
    }
    lock(false); schedule();
  }, 2000);
}
function upgrade(what) {
  if (busy || testing || !confirm(t('upgradeConfirm').replace('%s', what === 'app' ? 'QforPi v' + latest.app : 'Xray-core v' + latest.core))) return;
  lock(true);
  call('upgrade', { what }).then(r => {
    if (r.error) { notify('upgradeInfo', complaint(r.error, r.value), 'warn'); lock(false); schedule(); } else followUpgrade('upgradeDownload');
  }).catch(() => followUpgrade('upgradeDownload'));
}
el('upgradeApp').onclick = () => upgrade('app');
el('upgradeCore').onclick = () => upgrade('core');
el('checkUpgrade').onclick = async () => {
  if (busy) return;
  clearTimeout(timer); lock(true);
  notify('upgradeInfo', t('upgradeChecking'), 'pending');
  try {
    const r = await call('checkUpgrade');
    if (r.error) notify('upgradeInfo', complaint(r.error), 'warn');
    else { latest = r; versions(); notify('upgradeInfo', t(r.appNew || r.coreNew ? 'upgradeFound' : 'upgradeCurrent')); }
  } catch (e) { if (e.message === 'login') return; notify('upgradeInfo', t('upgradeCheckFailed'), 'warn'); }
  lock(false); schedule();
};
el('passwordForm').onsubmit = async e => {
  e.preventDefault();
  if (busy) return;
  try {
    const r = await send('password', { old: el('oldPassword').value, new: el('newPassword').value });
    message(r.error ? t(r.error) : t('passwordSaved'), !!r.error);
    if (!r.error) e.target.reset();
  } catch (x) { if (x.message !== 'login') message(t('service'), true); }
  el('message').scrollIntoView({ block: 'nearest' });
};
function locked() {
  ++session; ++pollNumber;
  clearProbes();
  clearTimeout(timer); clearTimeout(rollbackTimer);
  conflicts.clear(); results.clear(); probes6.clear(); ++batch;
  state = null; busy = pending = disconnected = testing = false;
  switchTarget = '';
  clearSource(); closeEditor();
  show('app', false); show('login', true);
  el('password').focus();
}
el('login').onsubmit = async e => {
  e.preventDefault();
  try {
    const r = await send('login', { password: el('password').value });
    if (r.error) { text('loginError', t(r.error)); show('loginError', true); el('password').select(); return; }
    show('loginError', false); el('password').value = '';
    begin();
  } catch (x) { text('loginError', t('service')); show('loginError', true); }
};
el('logout').onclick = async () => { try { await send('logout'); } catch (e) { /* the page locks anyway */ } locked(); };

// ----------------------------------------------------------------------- wiring

for (const k of ['nodesEvery', 'geoEvery']) for (const [days, key] of [[0, 'never'], [1, 'daily'], [3, 'threeDays'], [7, 'weekly']]) el(k).add(new Option(t(key), days));
for (let h = 0; h < 24; h++) el('hour').add(new Option(String(h).padStart(2, '0') + ':00', h));
for (const [id, name] of Object.entries(PROTOCOLS)) el('nodeType').add(new Option(name, id));
for (const k of inputs) el(k).oninput = () => { message(); feedback(); lock(false); };
el('undo').onclick = () => {
  for (const k of inputs) writeInput(k, state.options[k]);
  feedback(); lock(false);
};
el('reloadSettings').onclick = () => {
  for (const k of conflicts) writeInput(k, state.options[k]);
  feedback(); lock(false);
};
el('keepChanges').onclick = () => { conflicts.clear(); feedback(); lock(false); };
for (const key of ['confirmSettings', 'revertSettings']) el(key).onclick = () => {
  if (state?.rollback) return run(key, { id: state.rollback.id });
};
window.addEventListener('beforeunload', e => {
  if (state && edits().length) { e.preventDefault(); e.returnValue = true; }
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state && !busy) { clearTimeout(timer); refresh(); }
});
el('direct').placeholder = 'example.cn\ngeosite:apple-cn\ngeoip:cn';
el('proxy').placeholder = 'example.org\ngeosite:netflix\ngeoip:telegram';
el('find').placeholder = t('find'); el('find').setAttribute('aria-label', t('find'));

all('nav button', n => {
  n.onclick = () => {
    if (busy && n.dataset.tab === 'nodes') return;
    switchTo(n.dataset.tab);
    if (tab === 'nodes') { el('group').value = groupOf(state.options.selected) || groupID() || 'manual'; if (!groupID()) el('group').value = 'manual'; openGroup(); }
  };
});
const newNode = () => editor({ type: 'vless', port: 443, net: 'raw', security: 'reality', flow: 'xtls-rprx-vision', fp: 'chrome' }, true, false);
el('nodeType').onchange = () => {
  const keep = { name: draft.name, host: draft.host, port: draft.port };
  const type = el('nodeType').value;
  draft = { ...keep, type, ...({ vless: { net: 'raw', security: 'reality', flow: 'xtls-rprx-vision', fp: 'chrome' }, trojan: { security: 'tls' } }[type] || {}) };
  drawFields();
};
el('goAdd').onclick = el('listAdd').onclick = newNode;
el('goImport').onclick = () => { switchTo('nodes'); openGroup(true); };
el('back').onclick = () => { closeEditor(); openGroup(); };
el('change').onclick = () => document.querySelector('[data-tab=nodes]').click();
el('deviceCount').onclick = () => switchTo('devices');
el('find').oninput = () => rows();
for (const name of Object.values(PROTOCOLS)) el('nodeProtocol').add(new Option(name, name === 'SOCKS5' ? 'socks' : name.toLowerCase()));
el('nodeProtocol').onchange = el('nodeSort').onchange = rows;
el('stars').onclick = () => {
  onlyStars = !onlyStars;
  el('stars').setAttribute('aria-pressed', String(onlyStars));
  rows();
};
el('deviceFind').placeholder = t('deviceSearch');
el('deviceFind').oninput = el('deviceSort').onchange = el('deviceFilter').onchange = deviceList;
for (const [id, key] of Object.entries({ nodeProtocol: 'protocol', nodeSort: 'byPing', deviceFind: 'deviceSearch',
  deviceSort: 'byRate', deviceFilter: 'deviceAll', routeTarget: 'routeTest' })) el(id).setAttribute('aria-label', t(key));
el('dismiss').onclick = () => { guide = forceGuide = false; remember('guided', true); steps(); };
el('showGuide').onclick = () => { forceGuide = true; steps(); el('wizard').scrollIntoView({ block: 'nearest' }); };
el('firstAdd').onclick = () => el('goImport').click();
el('firstPick').onclick = el('nodeName').onclick = () => el('change').click();
el('firstTest').onclick = () => {
  if (state.status === 'running') return run('check');
  if (!state.options.selected) return el('change').click();
  el('enabled').focus();
  message(t('guideEnable'));
};
el('firstDevice').onclick = () => {
  switchTo('devices');
  el('setup').open = true;
  el('setup').scrollIntoView({ block: 'center' });
};
el('checkPaths').onclick = () => { switchTo('devices'); el('ipv6Check').focus(); };
el('testAll').onclick = () => testAll();
el('saveNode').onclick = () => {
  const keys = nodeFields(draft), node = { type: draft.type };
  for (const k of [...keys, 'insecure']) if (draft[k]) node[k] = draft[k];
  run('saveNode', { id: editing, node });
};
el('delete').onclick = () => { if (confirm(t('confirmDelete'))) run('deleteNode', { id: editing }); };
el('trust').onclick = () => { if (confirm(t('trustConfirm'))) run('trust', { id: editing }); };
el('group').onchange = () => openGroup();
el('addGroup').onclick = () => openGroup(true);
el('cancelGroup').onclick = () => openGroup();
el('groupName').oninput = () => lock(false);
el('rename').onclick = () => run('renameGroup', { group: groupID(), name: el('groupName').value.trim() });
el('deleteGroup').onclick = () => { if (confirm(t('confirmGroup'))) run('deleteGroup', { group: groupID() }); };
el('import').onclick = () => {
  const source = el('source').value.trim();
  if (!source || (adding && !source.startsWith('https://'))) return message(t('url'), true);
  run('import', { source, group: adding ? '' : 'manual', name: el('groupName').value.trim() });
};
el('refresh').onclick = () => {
  const source = el('source').value.trim();
  if (!source.startsWith('https://')) return message(t('url'), true);
  if (source === sourceURL || confirm(t('replaceGroup'))) run('import', { group: groupID(), source, name: el('groupName').value.trim() });
};
el('quick').onclick = () => run('import', { group: groupID() });
el('update').onclick = () => run('geo', { options: { geositeURL: el('geositeURL').value.trim(), geoipURL: el('geoipURL').value.trim() } });
el('reset').onclick = () => run('resetGeo');
el('test').onclick = () => run('check');
el('enabled').onchange = () => {
  if (!el('enabled').checked) return run('stop');
  if (edits().length && !confirm(t('applyOnStart'))) {
    el('enabled').checked = false;
    return;
  }
  return run('start', { options: getOpts() });
};
el('apply').onclick = () => run('apply', { options: getOpts() });
el('dnsCheck').onclick = () => run('dnsCheck');
el('report').onclick = () => run('report');
el('download').onclick = () => run('report', { download: true });
el('clearErrors').onclick = async () => { try { health(await call('clearErrors')); } catch (e) { /* the next look shows them again */ } };
el('ipv6Check').onclick = async () => {
  if (busy) return;
  clearTimeout(timer); lock(true); message(); clearCheck(); deviceList();
  notify('ipv6Result', t('ipv6Checking'));
  try {
    const r = await call('ipv6Check', { diagnose: true });
    if (tab === 'devices' && state) {
      if (r.error) notify('ipv6Result', complaint(r.error), 'warn');
      else { showCheck(r); deviceList(); }
    }
  } catch (e) { if (e.message === 'login') return; notify('ipv6Result', t('service'), 'warn'); }
  if (!state) return;
  lock(false); schedule();
};

const dhcpWish = on => ({ on, from: el('dhcpFrom').value.trim(), to: el('dhcpTo').value.trim() });
el('dhcpOn').onchange = () => {
  const wish = el('dhcpOn').checked;
  if (confirm(t(wish ? 'dhcpOnConfirm' : 'dhcpOffConfirm'))) run('dhcp', dhcpWish(wish)); else el('dhcpOn').checked = !wish;
};
el('dhcpSave').onclick = () => run('dhcp', dhcpWish(state.dhcp.on));
el('backup').onclick = async () => {
  message();
  try {
    const r = await call('backup');
    if (r.error) message(complaint(r.error, r.value), true); else keep(r.name, JSON.stringify(r.data), 'application/json');
  } catch (e) { if (e.message !== 'login') message(t('service'), true); }
};
el('restore').onclick = () => { el('backupFile').value = ''; el('backupFile').click(); };
el('backupFile').onchange = async () => {
  const file = el('backupFile').files[0];
  if (!file) return;
  let data = null;
  try { if (file.size < 4e6) data = JSON.parse(await file.text()); } catch (e) { /* not a backup */ }
  if (!data || !data.qforpi) message(t('badBackup'), true);
  else if (confirm(t('restoreConfirm'))) run('restore', { data });
};

// Keep observations separate from predictions. Never test public exits on load.
async function diagnose(action, id, extra, describe) {
  if (busy || disconnected) return;
  const started = session;
  clearTimeout(timer); lock(true);
  notify(id, t('testing'), 'pending');
  try {
    const r = await call(action, extra);
    if (r.error) notify(id, complaint(r.error, r.value), 'warn');
    else {
      if (action === 'dnsAudit') audited = checkContext();
      const [lines, warn] = describe(r);
      lines.push(t('sampleTime') + ' · ' + new Date().toLocaleTimeString());
      notify(id, lines.filter(Boolean).join('\n'), warn ? 'warn' : '');
    }
  } catch (err) {
    if (err.message !== 'login') notify(id, t('service'), 'warn');
  } finally {
    if (state && session === started) { lock(false); schedule(); }
  }
}
el('routeTarget').oninput = () => notify('routeResult');
el('routeForm').onsubmit = e => {
  e.preventDefault();
  const target = el('routeTarget').value.trim();
  return diagnose('routeTest', 'routeResult', { target }, r => [
    [target + ' → ' + t(r.route), r.rule || (r.route === 'unknown' ? '' : t('defaultRule')), r.approximate && t('partialRule')],
    r.route === 'unknown' || r.approximate,
  ]);
};
el('exitCheck').onclick = () => {
  if (!confirm(t('ipConsent'))) return;
  return diagnose('exitCheck', 'exitResult', { consent: true }, r => [
    ['direct4', 'direct6', 'proxy4', 'proxy6'].map(k => t(k.slice(0, -1)) + ' IPv' + k.slice(-1) + ' · ' + (r[k] || t('ipUnavailable'))),
    !Object.values(r).some(Boolean),
  ]);
};
el('dnsAudit').onclick = () => diagnose('dnsAudit', 'auditResult', {}, r => [[
  'www.google.com · ' + (r.ok ? t('dnsOK') + ' · ' + r.ms + ' ms' : t('dnsFail')),
  t('expectedDNS') + ' · ' + t(r.route) + ' ' + r.server,
  r.ownDNS && t('ownFilter'), r.bypass && t('bypassCount').replace('%s', r.bypass),
  r.rival && t('ipv6Rival'),
  t(r.rdnss == null ? 'dnsUnknown' : r.rdnss ? 'dnsOther' : 'dnsNotSeen').replace('%s', r.rdnss),
], !r.ok || r.rival || r.rdnss || r.bypass]);

async function begin() {
  const ticket = ++pollNumber;
  try {
    const first = await call('state', { watch: true });
    if (ticket !== pollNumber) return;
    document.documentElement.dataset.version = first.version;
    show('login', false); show('app', true);
    state = first;
    paint(first, 'init');
    switchTo('general', true);
    if (upgrading(first.upgrade)) followUpgrade(first.upgrade); else { lock(false); schedule(); }
  } catch (e) {
    if (e.message !== 'login' && ticket === pollNumber) {
      show('login', true); show('app', false);
      text('loginError', t('service')); show('loginError', true);
      clearTimeout(timer); timer = setTimeout(begin, 3000);
    }
  }
}
begin();
})();
