/* ---------------- 基础工具 ---------------- */
const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

function el(tag, props) {
  const node = document.createElement(tag);
  if (props) {
    for (const k of Object.keys(props)) {
      const v = props[k];
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'selected') node[k] = v;
      else if (k === 'text') node.textContent = v;
      else node.setAttribute(k, v);
    }
  }
  for (let i = 2; i < arguments.length; i++) appendKid(node, arguments[i]);
  return node;
}

function appendKid(node, kid) {
  if (kid === null || kid === undefined || kid === false) return;
  if (Array.isArray(kid)) { kid.forEach(function (k) { appendKid(node, k); }); return; }
  node.appendChild(kid instanceof Node ? kid : document.createTextNode(String(kid)));
}

function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

function toast(message, type) {
  const box = document.querySelector('dialog[open]') || $('#toasts');
  const node = el('div', { class: 'toast ' + (type || '') }, message);
  box.appendChild(node);
  setTimeout(function () {
    node.style.transition = 'opacity .25s';
    node.style.opacity = '0';
    setTimeout(function () { node.remove(); }, 260);
  }, 3600);
}

function copyText(text, okMsg) {
  const done = function () { toast(okMsg || '已复制', 'ok'); };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done).catch(function () { fallbackCopy(text); done(); });
  } else { fallbackCopy(text); done(); }
}
function fallbackCopy(text) {
  const ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
  (document.querySelector('dialog[open]') || document.body).appendChild(ta); ta.select();
  try { document.execCommand('copy'); } catch (e) { /* ignore */ }
  ta.remove();
}

const fmtMs = function (v) { return v === null || v === undefined ? '—' : Math.round(v) + ' ms'; };
function timeAgo(ts) {
  const s = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (s < 60) return s + ' 秒前';
  if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
  if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
  return Math.floor(s / 86400) + ' 天前';
}
const pct = function (v) { return Math.round((Number(v) || 0) * 100) + '%'; };

/* ---------------- 持久化状态 ---------------- */
const DEFAULT_CREDS = { appId: 'demo-app', secret: 'demo-secret-change-me' };

function loadCreds() {
  try { return Object.assign({}, DEFAULT_CREDS, JSON.parse(localStorage.getItem('kba_creds') || 'null') || {}); }
  catch (e) { return Object.assign({}, DEFAULT_CREDS); }
}
function loadHistory() {
  try { const arr = JSON.parse(localStorage.getItem('kba_history') || '[]'); return Array.isArray(arr) ? arr.filter(item => typeof item?.q === 'string') : []; }
  catch (e) { return []; }
}

const store = {
  token: localStorage.getItem('kba_token') || '',
  tokenExp: Number(localStorage.getItem('kba_token_exp') || 0),
  creds: loadCreds(),
  history: loadHistory()
};

function newSessionId() {
  const bytes = new Uint8Array(8);
  if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(bytes);
  else for (let i = 0; i < 8; i++) bytes[i] = Math.floor(Math.random() * 256);
  return 'sess_' + Array.from(bytes).map(function (b) { return b.toString(16).padStart(2, '0'); }).join('');
}

const app = {
  health: null, healthError: '', healthAt: 0, healthLatency: 0,
  docs: null,
  tools: null,
  timers: []
};

/* ---------------- 鉴权与请求 ---------------- */
function tokenValid() { return !!store.token && Date.now() < store.tokenExp - 15000; }

function updateTokenPill() {
  const pill = $('#tokenPill');
  if (!pill) return;
  if (tokenValid()) {
    pill.className = 'pill ok';
    pill.textContent = 'Token 有效 · ' + Math.max(1, Math.round((store.tokenExp - Date.now()) / 60000)) + ' 分钟';
  } else if (store.token) {
    pill.className = 'pill warn';
    pill.textContent = 'Token 已过期';
  } else {
    pill.className = 'pill';
    pill.textContent = '未获取 Token';
  }
}

async function auth(force) {
  if (!force && tokenValid()) return store.token;
  const resp = await fetch('/api/v1/auth/token', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ appId: store.creds.appId, secret: store.creds.secret })
  });
  let body = null;
  try { body = await resp.json(); } catch (e) { body = null; }
  if (!resp.ok || !body || body.code !== 'OK' || !body.data) {
    throw new Error(body?.message || '无法获取 Token，请检查服务和凭据设置。');
  }
  store.token = body.data.accessToken;
  store.tokenExp = Date.now() + (Number(body.data.expiresIn) || 3600) * 1000;
  localStorage.setItem('kba_token', store.token);
  localStorage.setItem('kba_token_exp', String(store.tokenExp));
  updateTokenPill();
  return store.token;
}

async function api(path, opts, _retried) {
  opts = opts || {};
  let token;
  try { token = await auth(); } catch (e) { throw new Error(e.message); }
  const headers = Object.assign({}, opts.headers || {}, {
    Authorization: 'Bearer ' + token,
    // 在线演示版发布后，网关会把 Authorization 替换成平台自己的 Bearer；
    // 额外发一个自定义头，演示版后端从它读 token，Java 网关忽略该头。
    'X-KB-Token': token
  });
  let body = opts.body;
  if (opts.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(opts.json);
  }
  const resp = await fetch(path, { method: opts.method || 'GET', headers: headers, body: body, signal: opts.signal });
  const ct = resp.headers.get('content-type') || '';
  let payload = null;
  if (ct.indexOf('json') >= 0) { try { payload = await resp.json(); } catch (e) { payload = null; } }
  if (resp.status === 401 && !_retried && !opts.noRetry) {
    store.token = ''; store.tokenExp = 0;
    return api(path, opts, true);
  }
  if (!resp.ok || (payload && payload.code && payload.code !== 'OK')) {
    const err = new Error((payload && payload.message) || ('HTTP ' + resp.status));
    err.code = (payload && payload.code) || ('HTTP_' + resp.status);
    err.status = resp.status;
    throw err;
  }
  return payload ? payload.data : null;
}

/* ---------------- 健康检查 ---------------- */
function setHealth(stateClass, text) {
  const dot = $('#sbDot'), t = $('#sbText');
  if (dot) dot.className = 'dot ' + stateClass;
  if (t) t.textContent = text;
}

async function refreshHealth() {
  const t0 = performance.now();
  try {
    const resp = await fetch('/actuator/health', { cache: 'no-store' });
    const data = await resp.json();
    app.health = data; app.healthError = ''; app.healthAt = Date.now();
    app.healthLatency = Math.round(performance.now() - t0);
    const kb = data && data.components && data.components.kbAgent;
    const reachable = kb && kb.details ? kb.details.reachable : null;
    if (!resp.ok || data.status !== 'UP') setHealth('err', '网关异常');
    else if (reachable === false) setHealth('warn', '服务降级');
    else if (reachable === true) setHealth('ok', '服务正常');
    else setHealth('ok', '网关在线');
  } catch (e) {
    app.health = null; app.healthError = e.message || '请求失败'; app.healthAt = Date.now();
    setHealth('err', '网关不可达');
  }
  return app.health;
}

/* ---------------- 文档 / 工具 数据 ---------------- */
async function loadDocs(force) {
  if (app.docs && !force) return app.docs;
  const data = await api('/api/v1/docs');
  app.docs = (data && data.docs) || [];
  return app.docs;
}
async function loadTools(force) {
  if (app.tools && !force) return app.tools;
  const data = await api('/api/v1/tools');
  app.tools = (data && data.tools) || [];
  return app.tools;
}

/* ---------------- Modal ---------------- */

function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', '/assets/icons.svg#' + name);
  svg.append(use);
  return svg;
}

// 原生对话框负责焦点限制、Esc 关闭和焦点归还。
function openModal({ title, body, footer, wide = false }) {
  const modal = el('dialog', { class: 'modal' + (wide ? ' wide' : ''), 'aria-label': title });
  const close = () => modal.close();
  const header = el('div', { class: 'modal-head' }, el('h3', {}, title),
    el('button', { class: 'icon-btn right', 'aria-label': '关闭', onclick: close }, icon('x')));
  modal.append(header, el('div', { class: 'modal-body' }, body));
  if (footer) modal.append(el('div', { class: 'modal-foot' }, footer));
  modal.addEventListener('close', () => modal.remove());
  modal.addEventListener('click', e => {
    if (e.target === modal) {
      const r = modal.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close();
    }
  });
  $('#modalRoot').append(modal);
  modal.showModal();
  return { close, body, modal };
}

async function openChunkModal(citationId) {
  const hash = citationId.lastIndexOf('#');
  const docId = hash > 0 ? citationId.slice(0, hash) : citationId;
  const body = el('div', { class: 'stack' }, el('div', { class: 'muted small' }, '加载中…'));
  openModal({
    title: '原文片段 · ' + citationId, body, wide: true,
    footer: el('button', { class: 'btn sm', onclick: () => copyText(citationId, '已复制引用 ID') }, '复制引用 ID')
  });
  try {
    const data = await api('/api/v1/docs/' + encodeURIComponent(docId) + '/chunks/' + encodeURIComponent(citationId));
    const loc = data.locator || {};
    clear(body);
    body.appendChild(el('div', { class: 'row' },
      el('span', { class: 'pill mono' }, data.docId || docId),
      el('span', { class: 'pill' }, '页码 ' + (loc.page === undefined ? 1 : loc.page)),
      el('span', { class: 'pill' }, '段落 ' + (loc.paragraph === undefined ? 0 : loc.paragraph)),
      el('span', { class: 'pill mono' }, '字符 ' + (loc.start === undefined ? 0 : loc.start) + '–' + (loc.end === undefined ? 0 : loc.end)),
      loc.ocr ? el('span', { class: 'pill warn' }, 'OCR') : null,
      el('button', { class: 'btn xs right', type: 'button', onclick: function () { copyText(data.text); } }, '复制原文')
    ));
    body.appendChild(el('pre', { class: 'code light' }, data.text || ''));
  } catch (e) {
    clear(body);
    body.appendChild(el('div', { class: 'pill err' }, '读取失败：' + e.message));
  }
}


function checkFile(file) {
  if (!/\.(txt|md|pdf|docx)$/i.test(file.name)) return '请选择 TXT、MD、PDF 或 DOCX 文件';
  if (!file.size) return '文件内容为空';
  if (file.size > 20 * 1024 * 1024) return '文件超过 20 MB 上限';
}

async function uploadDocument(file, docId) {
  const form = new FormData();
  form.append('file', file);
  if (docId) form.append('docId', docId);
  form.append('meta', JSON.stringify({ title: file.name, source: file.name }));
  const data = await api('/api/v1/docs/ingest', { method: 'POST', body: form });
  app.docs = null;
  return data;
}

async function streamChat(payload, handlers, signal, retry = true) {
  const token = await auth();
  const resp = await fetch('/api/v1/chat/stream', {
    method: 'POST',
    signal: signal,
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token, 'X-KB-Token': token },
    body: JSON.stringify(payload)
  });
  if (resp.status === 401 && retry) {
    await auth(true);
    return streamChat(payload, handlers, signal, false);
  }
  if (!resp.ok || !resp.body) {
    let message = 'HTTP ' + resp.status;
    try { const j = await resp.json(); if (j && j.message) message = j.message; } catch (e) { /* ignore */ }
    throw new Error(message);
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  function dispatch(raw) {
    let name = 'message';
    let data = '';
    raw.split(/\r?\n/).forEach(function (line) {
      if (line.indexOf('event:') === 0) name = line.slice(6).trim();
      else if (line.indexOf('data:') === 0) data += line.slice(5).trim();
    });
    if (!data) return;
    let p;
    try { p = JSON.parse(data); } catch (e) { return; }
    if (name === 'token' && handlers.onToken) handlers.onToken(p);
    else if (name === 'citation' && handlers.onCitation) handlers.onCitation(p);
    else if (name === 'done' && handlers.onDone) handlers.onDone(p);
    else if (name === 'error' && handlers.onError) handlers.onError(p);
  }

  while (true) {
    const chunk = await reader.read();
    if (chunk.done) break;
    buffer += decoder.decode(chunk.value, { stream: true });
    let match;
    while ((match = buffer.match(/\r?\n\r?\n/))) {
      const idx = match.index;
      const raw = buffer.slice(0, idx);
      buffer = buffer.slice(idx + match[0].length);
      dispatch(raw);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) dispatch(buffer);
}


export {
  $, $$, el, clear, icon, toast, copyText, openModal, openChunkModal,
  fmtMs, pct, timeAgo, store, app, DEFAULT_CREDS, auth, api, updateTokenPill,
  refreshHealth, loadDocs, loadTools, newSessionId, checkFile, uploadDocument, streamChat
};
