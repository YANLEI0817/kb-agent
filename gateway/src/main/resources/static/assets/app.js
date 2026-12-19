/* ============================================================
   KB Agent 控制台 · 单页应用（无构建、无外部依赖）
   ============================================================ */
(function () {
  'use strict';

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
        else if (k === 'html') node.innerHTML = v;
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
    const box = $('#toasts');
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
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (e) { /* ignore */ }
    ta.remove();
  }

  const fmtMs = function (v) { return v === null || v === undefined ? '—' : Math.round(v) + ' ms'; };
  function fmtTime(ts) {
    const d = new Date(ts);
    const p = function (n) { return String(n).padStart(2, '0'); };
    return (d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }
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
    try { const arr = JSON.parse(localStorage.getItem('kba_history') || '[]'); return Array.isArray(arr) ? arr : []; }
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
      throw new Error((body && body.message) || ('获取 Token 失败：HTTP ' + resp.status));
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
  function setSidebar(stateClass, text) {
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
      if (reachable === false) setSidebar('warn', 'AI 服务不可达 · 降级可用');
      else if (reachable === true) setSidebar('ok', '服务正常');
      else setSidebar('ok', '网关 UP');
    } catch (e) {
      app.health = null; app.healthError = e.message || '请求失败'; app.healthAt = Date.now();
      setSidebar('err', '网关不可达');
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
  const modalStack = [];
  function openModal(opts) {
    const mask = el('div', { class: 'modal-mask' });
    const modal = el('div', { class: 'modal' + (opts.wide ? ' wide' : '') });
    const body = el('div', { class: 'modal-body' });
    if (opts.body) body.appendChild(opts.body);
    const close = function () { mask.remove(); const i = modalStack.indexOf(close); if (i >= 0) modalStack.splice(i, 1); };
    const head = el('div', { class: 'modal-head' },
      el('h3', {}, opts.title || ''),
      el('span', { class: 'right' }),
      el('button', { class: 'btn ghost sm', type: 'button', onclick: close }, '关闭'));
    modal.appendChild(head);
    modal.appendChild(body);
    if (opts.footer) modal.appendChild(el('div', { class: 'modal-foot' }, opts.footer));
    mask.appendChild(modal);
    mask.addEventListener('mousedown', function (e) { if (e.target === mask) close(); });
    $('#modalRoot').appendChild(mask);
    modalStack.push(close);
    return { close: close, body: body, modal: modal };
  }
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && modalStack.length) modalStack[modalStack.length - 1]();
  });

  async function openChunkModal(citationId) {
    const hash = citationId.lastIndexOf('#');
    const docId = hash > 0 ? citationId.slice(0, hash) : citationId;
    const body = el('div', { class: 'stack' }, el('div', { class: 'muted small' }, '加载中…'));
    openModal({ title: '原文片段 · ' + citationId, body: body, wide: true });
    try {
      const data = await api('/api/v1/docs/' + encodeURIComponent(docId) + '/chunks/' + encodeURIComponent(citationId));
      const loc = data.locator || {};
      clear(body);
      body.appendChild(el('div', { class: 'row' },
        el('span', { class: 'pill mono' }, data.docId || docId),
        el('span', { class: 'pill' }, 'page ' + (loc.page === undefined ? 1 : loc.page)),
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

  /* ---------------- 路由 ---------------- */
  const views = {};
  let currentView = null;

  function route() {
    const raw = location.hash.replace(/^#\/?/, '');
    const name = Object.prototype.hasOwnProperty.call(views, raw) ? raw : 'overview';
    const view = views[name];
    if (currentView && currentView.unmount) { try { currentView.unmount(); } catch (e) { /* ignore */ } }
    app.timers.forEach(function (t) { clearInterval(t); });
    app.timers = [];
    currentView = view;
    document.title = view.title + ' · KB Agent 控制台';
    $('#pageTitle').textContent = view.title;
    $('#pageSub').textContent = view.sub;
    $$('#nav .nav-item').forEach(function (a) { a.classList.toggle('active', a.dataset.view === name); });
    const root = $('#view');
    clear(root);
    view.mount(root);
  }

  /* ============================================================
     视图 1：总览
     ============================================================ */
  views.overview = {
    title: '总览',
    sub: '服务状态、运行资源与最近动态',
    mount: function (root) {
      const self = this;
      const wrap = el('div', { class: 'stack' });
      root.appendChild(wrap);
      refreshHealth().then(function () { return loadDocs().catch(function () { return []; }); })
        .then(function () { self.render(wrap); });
      app.timers.push(setInterval(function () {
        refreshHealth().then(function () { self.render(wrap); });
      }, 10000));
    },
    render: function (wrap) {
      clear(wrap);
      const h = app.health;
      const kb = h && h.components && h.components.kbAgent;
      const det = (kb && kb.details) || {};
      const reachable = det.reachable;
      const docs = app.docs || [];
      const totalChunks = docs.reduce(function (n, d) { return n + (Number(d.chunkCount) || 0); }, 0);
      const hist = store.history || [];
      const hits = hist.filter(function (x) { return x.cacheHit; }).length;
      const avgFirst = hist.length ? Math.round(hist.reduce(function (n, x) { return n + (Number(x.firstTokenMs) || 0); }, 0) / hist.length) : 0;

      /* KPI 行 */
      const kpis = el('div', { class: 'stat-grid' },
        kpiCard('网关状态', h ? (h.status || 'UNKNOWN') : '不可达',
          h ? ('响应 ' + app.healthLatency + ' ms') : (app.healthError || '无法连接 /actuator/health'),
          h ? 'ok' : 'err'),
        kpiCard('AI 服务', reachable === false ? '不可达' : (reachable === true ? '可达' : '—'),
          kb ? ('组件状态 ' + (kb.status || '—') + (reachable === false ? ' · 问答走降级' : '')) : '无数据',
          reachable === false ? 'warn' : 'ok'),
        kpiCard('知识库', docs.length ? String(docs.length) : '0', '共 ' + totalChunks + ' 个片段', ''),
        kpiCard('问答次数', String(hist.length),
          hist.length ? ('缓存命中 ' + pct(hits / hist.length) + ' · 平均首字 ' + avgFirst + ' ms') : '暂无本地记录', '')
      );
      wrap.appendChild(kpis);

      /* 运行资源 + 最近问答 */
      const mem = det.memory || {};
      const embed = det.embed || {};
      const parser = det.parser || {};

      const resCard = el('div', { class: 'card' },
        el('div', { class: 'card-head' },
          el('h2', {}, '运行资源'),
          el('span', { class: 'sub' }, h ? '每 10 秒自动刷新' : '等待健康数据')
        ),
        el('div', { class: 'card-body' },
          el('div', { style: { marginBottom: '14px' } },
            el('div', { class: 'meter-row' },
              el('span', {}, 'AI 服务内存'),
              el('span', { class: 'mono' }, (mem.mB === undefined ? '—' : mem.mB + ' MB') + ' / ' + (mem.limitMb || '—') + ' MB' + (mem.percent !== undefined ? '（' + mem.percent + '%）' : ''))),
            el('div', { class: 'bar' },
              el('div', { class: 'bar-fill ' + (Number(mem.percent) > 85 ? 'err' : Number(mem.percent) > 65 ? 'warn' : 'ok'), style: { width: Math.min(100, Number(mem.percent) || 0) + '%' } })),
            el('div', { class: 'small muted', style: { marginTop: '5px' } },
              '监控方式：' + (mem.monitor || '—') + ' · 状态：' + (mem.status || '—'))
          ),
          el('dl', { class: 'kv' },
            el('dt', {}, '并发闸'), el('dd', { class: 'mono' }, (embed.current === undefined ? '—' : embed.current) + ' / ' + (embed.maxConcurrent || '—') + '  · 峰值 ' + (embed.peak === undefined ? '—' : embed.peak) + ' · 队列超时 ' + (embed.queueTimeouts === undefined ? '—' : embed.queueTimeouts)),
            el('dt', {}, '解析能力'), el('dd', {},
              el('span', { class: 'cap-list' },
                el('span', { class: 'pill mono' }, 'pdf: ' + (parser.pdfEngine || '—')),
                el('span', { class: 'pill mono' }, 'ocr: ' + (parser.ocr || '—')),
                el('span', { class: 'pill mono' }, '表格提取: ' + String(!!parser.tableExtract)),
                el('span', { class: 'pill mono' }, '每批 ' + (parser.batchPages || '—') + ' 页'))),
            el('dt', {}, '降级状态'), el('dd', {},
              reachable === false ? el('span', { class: 'pill warn' }, 'AI 服务不可达，问答走本地兜底')
                : el('span', { class: 'pill ok' }, '主链路正常'))
          )
        )
      );

      const recent = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '最近问答'), el('span', { class: 'sub' }, '来自本浏览器记录')),
        el('div', { class: 'card-body' },
          hist.length ? hist.slice(0, 6).map(function (x) {
            return el('div', { class: 'recent-item' },
              el('span', { class: 'q', title: x.q }, x.q),
              x.route ? el('span', { class: 'pill mono' }, x.route) : null,
              el('span', { class: 'pill ' + (x.cacheHit ? 'ok' : '') }, x.cacheHit ? '缓存命中' : '未命中'),
              el('span', { class: 'small muted nowrap' }, timeAgo(x.ts)));
          }) : el('div', { class: 'empty' }, el('strong', {}, '还没有问答记录'), '去「智能问答」问一个试试。')
        )
      );
      wrap.appendChild(el('div', { class: 'grid grid-2' }, resCard, recent));

      /* 快速入口 */
      const quick = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '快速开始')),
        el('div', { class: 'card-body' },
          el('div', { class: 'quick-grid' },
            el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/chat'; } },
              el('strong', {}, '发起一次提问'), el('span', {}, '流式回答 + 引用可跳转原文')),
            el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/docs'; } },
              el('strong', {}, '入库一份文档'), el('span', {}, '文本或文件，看 chunk 与解析信息')),
            el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/retrieve'; } },
              el('strong', {}, '调试检索召回'), el('span', {}, '直接看向量召回与重排得分')),
            el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/agent'; } },
              el('strong', {}, '调用 Agent 路由'), el('span', {}, '知识检索 / 数据库 / 工单三类工具')),
            el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/tools'; } },
              el('strong', {}, '查看 MCP 工具'), el('span', {}, '声明式工具清单与热加载')),
            el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/status'; } },
              el('strong', {}, '查看系统状态'), el('span', {}, '完整的健康详情与原始 JSON'))
          )
        )
      );
      wrap.appendChild(quick);
    }
  };

  function kpiCard(label, value, foot, tone) {
    const color = tone === 'err' ? 'var(--err)' : tone === 'warn' ? 'var(--warn)' : tone === 'ok' ? 'var(--ok)' : 'var(--text)';
    return el('div', { class: 'card kpi' },
      el('div', { class: 'kpi-label' }, label),
      el('div', { class: 'kpi-value', style: { color: color } }, value),
      el('div', { class: 'kpi-foot' }, foot)
    );
  }

  /* ============================================================
     视图 2：智能问答
     ============================================================ */
  const chat = {
    sessionId: newSessionId(),
    messages: [],
    selectedCid: null,
    topK: 3,
    busy: false,
    abort: null,
    refs: {}
  };

  views.chat = {
    title: '智能问答',
    sub: 'SSE 流式回答，答案附带可跳转原文的引用',
    unmount: function () { if (chat.abort) { try { chat.abort.abort(); } catch (e) { /* ignore */ } } chat.busy = false; },
    mount: function (root) {
      const self = this;
      const scroll = el('div', { class: 'chat-scroll' });
      const bar = el('div', { class: 'chat-bar' });

      const sidSpan = el('span', { class: 'sid' });
      const topkSel = el('select', { class: 'select sm', style: { width: '84px' }, onchange: function () { chat.topK = Number(topkSel.value); } });
      [1, 2, 3, 4, 5].forEach(function (v) {
        topkSel.appendChild(el('option', { value: String(v), selected: v === chat.topK }, 'topK ' + v));
      });

      bar.appendChild(el('span', { class: 'pill mono' }, '会话 ' + chat.sessionId.slice(0, 13) + '…'));
      bar.appendChild(el('span', { class: 'label', style: { margin: 0 } }, '召回条数'));
      bar.appendChild(topkSel);
      bar.appendChild(el('span', { class: 'right' }));
      bar.appendChild(el('button', { class: 'btn sm', type: 'button', onclick: function () { self.reset(); } }, '新会话'));
      bar.appendChild(el('button', { class: 'btn sm ghost', type: 'button', onclick: function () { chat.messages = []; chat.selectedCid = null; self.renderAll(); } }, '清空显示'));

      const input = el('textarea', { class: 'textarea', placeholder: '输入问题，Enter 发送，Shift+Enter 换行', rows: '1' });
      const sendBtn = el('button', { class: 'btn primary', type: 'button' }, '发送');
      sendBtn.addEventListener('click', function () { self.send(); });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); self.send(); }
      });
      input.addEventListener('input', function () {
        input.style.height = 'auto';
        input.style.height = Math.min(140, input.scrollHeight) + 'px';
      });
      const composer = el('div', { class: 'composer' },
        el('div', { class: 'composer-box' }, input, sendBtn),
        el('div', { class: 'composer-hint' },
          el('span', {}, 'Enter 发送 · Shift+Enter 换行'),
          el('span', {}, '引用 ID 可点开原文')
        )
      );

      const main = el('div', { class: 'card chat-main' }, bar, scroll, composer);

      const citeHead = el('div', { class: 'card-head' }, el('h2', {}, '引用与原文'), el('span', { class: 'sub', id: 'citeCount' }, '0 条'));
      const citeScroll = el('div', { class: 'cite-panel-scroll' });
      const side = el('div', { class: 'card cite-panel' }, citeHead, citeScroll);

      root.appendChild(el('div', { class: 'chat-layout' }, main, side));

      self.refs = { scroll: scroll, citeScroll: citeScroll, citeCount: citeHead.querySelector('.sub'), input: input, sendBtn: sendBtn, topkSel: topkSel };
      self.renderAll();
    },
    reset: function () {
      if (chat.abort) { try { chat.abort.abort(); } catch (e) { /* ignore */ } }
      chat.sessionId = newSessionId();
      chat.messages = [];
      chat.selectedCid = null;
      chat.busy = false;
      this.renderAll();
    },
    renderAll: function () {
      const refs = this.refs;
      if (!refs.scroll) return;
      const scroll = refs.scroll;
      clear(scroll);
      if (!chat.messages.length) {
        const examples = ['年假有几天？', '报销要附什么材料？', '员工年假制度的第一条是什么？', '未休完的年假怎么结转？'];
        scroll.appendChild(el('div', { class: 'chat-empty' },
          el('h3', {}, '问一个知识库里的问题'),
          el('p', {}, '回答会逐字流式返回，每条引用都能点回原文片段。'),
          el('div', { class: 'chips' }, examples.map(function (q) {
            return el('span', { class: 'chip', onclick: function () { refs.input.value = q; refs.input.focus(); } }, q);
          }))
        ));
      } else {
        const map = {};
        chat.messages.forEach(function (msg) {
          const node = buildMessage(msg);
          map[msg.id] = node;
          scroll.appendChild(node);
        });
        chat.messages.forEach(function (msg) { msg._el = map[msg.id]; });
      }
      this.renderCitations();
      this.scrollToBottom();
      this.updateSendState();
    },
    scrollToBottom: function () {
      const s = this.refs.scroll;
      if (s) s.scrollTop = s.scrollHeight;
    },
    updateSendState: function () {
      const btn = this.refs.sendBtn;
      if (!btn) return;
      btn.textContent = chat.busy ? '停止' : '发送';
      btn.className = 'btn ' + (chat.busy ? 'danger' : 'primary');
    },
    renderCitations: function () {
      const scroll = this.refs.citeScroll;
      if (!scroll) return;
      clear(scroll);
      const msg = chat.messages.filter(function (m) { return m.role === 'bot' && m.citations && m.citations.length; }).pop();
      const cits = msg ? msg.citations : [];
      if (this.refs.citeCount) this.refs.citeCount.textContent = cits.length + ' 条';
      if (!cits.length) {
        scroll.appendChild(el('div', { class: 'empty' }, el('strong', {}, '暂无引用'), '提问后，引用的片段会出现在这里。'));
        return;
      }
      const self = this;
      cits.forEach(function (c, i) {
        const loc = c.locator || {};
        const card = el('div', { class: 'cite-card' + (chat.selectedCid === c.citationId ? ' active' : ''), onclick: function () { chat.selectedCid = c.citationId; self.renderCitations(); } },
          el('div', { class: 'row' },
            el('span', { class: 'pill' }, '[' + (i + 1) + ']'),
            el('span', { class: 'cid' }, c.citationId)),
          el('div', { class: 'loc' }, 'page ' + (loc.page === undefined ? 1 : loc.page) + ' · 段落 ' + (loc.paragraph === undefined ? 0 : loc.paragraph) + (c.source ? ' · ' + c.source : '')),
          el('div', { class: 'txt' }, c.text || ''),
          el('div', { class: 'cite-actions' },
            el('button', { class: 'btn xs', type: 'button', onclick: function (e) { e.stopPropagation(); openChunkModal(c.citationId); } }, '查看原文'),
            el('button', { class: 'btn xs ghost', type: 'button', onclick: function (e) { e.stopPropagation(); copyText(c.citationId, '已复制引用 ID'); } }, '复制 ID')
          )
        );
        scroll.appendChild(card);
      });
    },
    send: function () {
      const self = this;
      if (chat.busy) { if (chat.abort) { try { chat.abort.abort(); } catch (e) { /* ignore */ } } return; }
      const input = this.refs.input;
      const q = (input.value || '').trim();
      if (!q) { input.focus(); return; }

      const userMsg = { id: 'u' + Date.now(), role: 'user', text: q, ts: Date.now() };
      const botMsg = { id: 'b' + (Date.now() + 1), role: 'bot', text: '', citations: [], done: null, error: '', streaming: true, meta: {}, ts: Date.now() };
      chat.messages.push(userMsg, botMsg);
      chat.selectedCid = null;
      chat.busy = true;
      input.value = '';
      input.style.height = 'auto';
      this.renderAll();

      const ctrl = new AbortController();
      chat.abort = ctrl;
      const startedAt = performance.now();
      let firstAt = 0;

      streamChat({ question: q, sessionId: chat.sessionId, topK: chat.topK }, {
        onToken: function (p) {
          if (!firstAt) firstAt = performance.now();
          botMsg.meta.firstTokenMs = firstAt - startedAt;
          botMsg.text += (p.delta || '');
          if (botMsg._textNode) botMsg._textNode.textContent = botMsg.text;
          self.scrollToBottom();
        },
        onCitation: function (p) {
          botMsg.citations.push(p);
          chat.selectedCid = p.citationId;
          self.refreshMessage(botMsg);
          self.renderCitations();
        },
        onDone: function (p) {
          botMsg.done = p;
          if (p && p.answer) botMsg.text = p.answer;
          botMsg.streaming = false;
          botMsg.meta.totalMs = performance.now() - startedAt;
          if (botMsg._textNode) botMsg._textNode.textContent = botMsg.text;
          self.refreshMessage(botMsg, true);
        },
        onError: function (p) {
          botMsg.error = ((p && p.code) || 'ERROR') + ' ' + ((p && p.message) || '');
          botMsg.streaming = false;
          self.refreshMessage(botMsg);
        }
      }, ctrl.signal).then(function () {
        botMsg.streaming = false;
        self.refreshMessage(botMsg, true);
      }).catch(function (e) {
        botMsg.streaming = false;
        if (e && e.name === 'AbortError') {
          botMsg.text = botMsg.text || '（已停止）';
          botMsg.error = '已手动停止';
        } else {
          botMsg.error = e.message || String(e);
        }
        self.refreshMessage(botMsg, true);
      }).finally(function () {
        chat.busy = false;
        chat.abort = null;
        self.updateSendState();
        if (botMsg.done || botMsg.text) {
          store.history.unshift({
            q: q,
            route: (botMsg.done && botMsg.done.route) || '',
            cacheHit: !!(botMsg.done && botMsg.done.cacheHit),
            degraded: !!(botMsg.done && botMsg.done.degraded),
            firstTokenMs: Math.round(botMsg.meta.firstTokenMs || 0),
            totalMs: Math.round(botMsg.meta.totalMs || 0),
            ts: Date.now()
          });
          store.history = store.history.slice(0, 50);
          try { localStorage.setItem('kba_history', JSON.stringify(store.history)); } catch (e) { /* ignore */ }
        }
        const cits = botMsg.citations;
        if (cits.length && !chat.selectedCid) chat.selectedCid = cits[0].citationId;
        self.renderCitations();
      });
    },
    refreshMessage: function (msg, replace) {
      if (!msg._el || !msg._el.parentNode) return;
      const fresh = buildMessage(msg);
      msg._el.replaceWith(fresh);
      msg._el = fresh;
      if (replace) { /* keep references already updated by buildMessage */ }
      this.scrollToBottom();
    }
  };

  function buildMessage(msg) {
    const isUser = msg.role === 'user';
    const body = el('div', { class: 'msg-body' });
    if (isUser) {
      body.appendChild(el('div', { class: 'bubble' }, msg.text));
    } else {
      const bubble = el('div', { class: 'bubble' + (msg.streaming ? ' streaming' : '') });
      const textNode = document.createTextNode(msg.text || '');
      bubble.appendChild(textNode);
      msg._textNode = textNode;
      body.appendChild(bubble);
      if (msg.error) {
        body.appendChild(el('div', { class: 'msg-meta' }, el('span', { class: 'pill ' + (msg.error === '已手动停止' ? 'warn' : 'err') }, msg.error)));
      }
      if (msg.citations && msg.citations.length) {
        const chips = el('div', { class: 'msg-cites' });
        msg.citations.forEach(function (c, i) {
          chips.appendChild(el('span', {
            class: 'cite-chip' + (chat.selectedCid === c.citationId ? ' active' : ''),
            title: c.citationId,
            onclick: function () { chat.selectedCid = c.citationId; views.chat.renderCitations(); }
          }, '[' + (i + 1) + '] ' + c.citationId));
        });
        body.appendChild(chips);
      }
      if (msg.done) {
        const d = msg.done;
        const meta = el('div', { class: 'msg-meta' },
          d.route ? el('span', { class: 'pill mono' }, '路由 ' + d.route) : null,
          el('span', { class: 'pill ' + (d.cacheHit ? 'ok' : '') }, d.cacheHit ? '缓存命中' : '未命中缓存'),
          d.degraded ? el('span', { class: 'pill warn' }, '降级回答') : null,
          d.truncated ? el('span', { class: 'pill warn' }, '回答已截断') : null,
          d.clamped ? el('span', { class: 'pill warn' }, 'topK 已钳制') : null,
          el('span', { class: 'pill' }, '首字 ' + fmtMs(msg.meta.firstTokenMs)),
          el('span', { class: 'pill' }, '总耗时 ' + fmtMs(msg.meta.totalMs)),
          msg.text && msg.text.length ? el('button', { class: 'btn xs ghost', type: 'button', onclick: function () { copyText(msg.text, '已复制回答'); } }, '复制') : null
        );
        body.appendChild(meta);
      } else if (msg.meta && msg.meta.totalMs) {
        body.appendChild(el('div', { class: 'msg-meta' }, el('span', { class: 'pill' }, '总耗时 ' + fmtMs(msg.meta.totalMs))));
      }
    }
    return el('div', { class: 'msg ' + (isUser ? 'user' : 'bot') },
      el('div', { class: 'avatar' }, isUser ? '我' : 'AI'),
      body);
  }

  async function streamChat(payload, handlers, signal) {
    const token = await auth();
    const resp = await fetch('/api/v1/chat/stream', {
      method: 'POST',
      signal: signal,
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token, 'X-KB-Token': token },
      body: JSON.stringify(payload)
    });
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
    if (buffer.trim()) dispatch(buffer);
  }

  /* ============================================================
     视图 3：知识库
     ============================================================ */
  const SAMPLE_DOC = '员工年假制度\n\n第一条 入职满一年不满十年的员工，每年享受带薪年假五天。\n第二条 入职满十年不满二十年的员工，每年享受带薪年假十天。\n第三条 年假需提前三个工作日申请，由直属主管审批后生效。\n第四条 当年未休完的年假可结转至次年第一季度，逾期作废。\n\n报销制度\n\n差旅费报销需在出差结束后十个工作日内提交，附发票原件与行程单。\n单笔超过五千元的支出需部门总监二次审核。';

  views.docs = {
    title: '知识库',
    sub: '文档入库、解析信息与已入库清单',
    mount: function (root) {
      const self = this;
      this.state = { mode: 'text', file: null };

      /* 左侧：入库表单 */
      const resultBox = el('div');
      const textPane = el('div', {},
        el('div', { class: 'field' },
          el('label', { class: 'label' }, 'docId'),
          el('input', { class: 'input mono', id: 'docDocId', value: 'demo-policy', placeholder: '文档唯一 ID，留空自动生成' })),
        el('div', { class: 'field' },
          el('label', { class: 'label' }, '文档内容（纯文本）'),
          el('textarea', { class: 'textarea', id: 'docText', rows: '8' }, SAMPLE_DOC)),
        el('button', { class: 'btn primary block', type: 'button', id: 'btnIngestText' }, '提交入库')
      );

      const fileInput = el('input', { type: 'file', accept: '.txt,.md,.pdf,.docx', style: { display: 'none' } });
      const fileInfo = el('div', { class: 'small muted', style: { marginTop: '8px' } }, '支持 txt / md / pdf / docx，单文件不超过 20MB');
      const drop = el('div', { class: 'dropzone' },
        el('strong', {}, '点击选择文件，或把文件拖到这里'),
        el('span', {}, 'PDF 走 pdfplumber 优先、pypdf 回退的双引擎解析')
      );
      drop.addEventListener('click', function () { fileInput.click(); });
      drop.addEventListener('dragover', function (e) { e.preventDefault(); drop.classList.add('over'); });
      drop.addEventListener('dragleave', function () { drop.classList.remove('over'); });
      drop.addEventListener('drop', function (e) {
        e.preventDefault(); drop.classList.remove('over');
        if (e.dataTransfer.files && e.dataTransfer.files[0]) setFile(e.dataTransfer.files[0]);
      });
      fileInput.addEventListener('change', function () { if (fileInput.files[0]) setFile(fileInput.files[0]); });

      function setFile(f) {
        self.state.file = f;
        fileInfo.textContent = f.name + ' · ' + (f.size / 1024).toFixed(1) + ' KB';
        fileInfo.className = 'small';
        fileInfo.style.color = 'var(--text)';
      }

      const filePane = el('div', { style: { display: 'none' } },
        el('div', { class: 'field' },
          el('label', { class: 'label' }, 'docId（可选，留空使用文件名）'),
          el('input', { class: 'input mono', id: 'docFileId', placeholder: '例如 handbook-v1' })),
        drop,
        fileInput,
        fileInfo,
        el('div', { style: { height: '12px' } }),
        el('button', { class: 'btn primary block', type: 'button', id: 'btnIngestFile' }, '上传并入库')
      );

      const tabText = el('button', { class: 'tab active', type: 'button' }, '文本入库');
      const tabFile = el('button', { class: 'tab', type: 'button' }, '文件上传');
      tabText.addEventListener('click', function () {
        self.state.mode = 'text';
        tabText.classList.add('active'); tabFile.classList.remove('active');
        textPane.style.display = ''; filePane.style.display = 'none';
      });
      tabFile.addEventListener('click', function () {
        self.state.mode = 'file';
        tabFile.classList.add('active'); tabText.classList.remove('active');
        textPane.style.display = 'none'; filePane.style.display = '';
      });

      const formCard = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '入库文档'), el('span', { class: 'right' }), el('div', { class: 'tabs' }, tabText, tabFile)),
        el('div', { class: 'card-body' }, textPane, filePane, resultBox)
      );

      /* 右侧：文档清单 */
      const listBody = el('div', { class: 'card-body tight' });
      const listCount = el('span', { class: 'sub' }, '加载中…');
      const listCard = el('div', { class: 'card' },
        el('div', { class: 'card-head' },
          el('h2', {}, '已入库文档'), listCount, el('span', { class: 'right' }),
          el('button', { class: 'btn sm', type: 'button', id: 'btnDocsRefresh' }, '刷新')),
        listBody
      );

      root.appendChild(el('div', { class: 'grid grid-sidebar' }, formCard, listCard));

      $('#btnIngestText').addEventListener('click', function () { self.ingestText(resultBox, listBody); });
      $('#btnIngestFile').addEventListener('click', function () { self.ingestFile(resultBox, listBody); });
      $('#btnDocsRefresh').addEventListener('click', function () { self.loadList(listBody, listCount); });

      self.loadList(listBody, listCount);
    },
    showResult: function (box, ok, node) {
      clear(box);
      box.appendChild(el('div', { class: 'result-box' + (ok ? '' : ' err') }, node));
    },
    ingestText: function (resultBox, listBody) {
      const self = this;
      const docId = ($('#docDocId').value || '').trim();
      const text = $('#docText').value || '';
      if (!text.trim()) { toast('文档内容不能为空', 'warn'); return; }
      const btn = $('#btnIngestText'); btn.disabled = true; btn.textContent = '入库中…';
      const payload = { text: text };
      if (docId) payload.docId = docId;
      api('/api/v1/docs/ingest', { method: 'POST', json: payload }).then(function (data) {
        self.showResult(resultBox, true, resultNode(data));
        toast('入库成功：' + data.docId + '（' + data.chunkCount + ' 个片段）', 'ok');
        self.loadList(listBody);
      }).catch(function (e) {
        self.showResult(resultBox, false, '入库失败：' + e.message);
        toast('入库失败：' + e.message, 'err');
      }).finally(function () {
        btn.disabled = false; btn.textContent = '提交入库';
      });
    },
    ingestFile: function (resultBox, listBody) {
      const self = this;
      const f = this.state.file;
      if (!f) { toast('先选择一个文件', 'warn'); return; }
      const ext = (f.name.split('.').pop() || '').toLowerCase();
      if (['txt', 'md', 'pdf', 'docx'].indexOf(ext) < 0) { toast('不支持的文件格式：.' + ext, 'err'); return; }
      if (f.size > 20 * 1024 * 1024) { toast('文件超过 20MB 上限', 'err'); return; }
      const docId = ($('#docFileId').value || '').trim();
      const btn = $('#btnIngestFile'); btn.disabled = true; btn.textContent = '上传中…';
      const fd = new FormData();
      fd.append('file', f);
      if (docId) fd.append('docId', docId);
      fd.append('meta', JSON.stringify({ title: f.name, source: f.name }));
      api('/api/v1/docs/ingest', { method: 'POST', body: fd }).then(function (data) {
        self.showResult(resultBox, true, resultNode(data));
        toast('入库成功：' + data.docId + '（' + data.chunkCount + ' 个片段）', 'ok');
        self.loadList(listBody);
      }).catch(function (e) {
        self.showResult(resultBox, false, '入库失败：' + e.message);
        toast('入库失败：' + e.message, 'err');
      }).finally(function () {
        btn.disabled = false; btn.textContent = '上传并入库';
      });
    },
    loadList: function (listBody, listCount) {
      const self = this;
      clear(listBody);
      listBody.appendChild(el('div', { class: 'empty' }, '加载中…'));
      loadDocs(true).then(function (docs) {
        clear(listBody);
        if (listCount) listCount.textContent = docs.length + ' 份';
        if (!docs.length) {
          listBody.appendChild(el('div', { class: 'empty' },
            el('strong', {}, '知识库还是空的'), '在左侧提交一份文档，或点上方「快速开始」里的示例。'));
          return;
        }
        const thead = el('thead', {}, el('tr', {},
          el('th', {}, '文档 ID'), el('th', {}, '标题'), el('th', {}, '来源'), el('th', {}, '片段数'), el('th', {}, '入库时间')));
        const tbody = el('tbody');
        docs.forEach(function (d) {
          tbody.appendChild(el('tr', {},
            el('td', { class: 'mono' }, d.docId),
            el('td', {}, d.title || '—'),
            el('td', { class: 'small muted' }, d.source || '—'),
            el('td', {}, String(d.chunkCount === undefined ? '—' : d.chunkCount)),
            el('td', { class: 'small muted nowrap' }, d.createdAt ? String(d.createdAt).slice(0, 19).replace('T', ' ') : '—')
          ));
        });
        listBody.appendChild(el('div', { class: 'tbl-wrap' }, el('table', { class: 'tbl' }, thead, tbody)));
      }).catch(function (e) {
        clear(listBody);
        if (listCount) listCount.textContent = '加载失败';
        listBody.appendChild(el('div', { class: 'empty' }, el('strong', {}, '无法加载文档列表'), e.message));
      });
    }
  };

  function resultNode(data) {
    const p = data.parserInfo || {};
    const badges = [];
    if (p.format) badges.push('格式 ' + p.format);
    if (p.engine) badges.push('引擎 ' + p.engine);
    if (p.pagesProcessed !== undefined) badges.push('处理页数 ' + p.pagesProcessed);
    if (p.batches !== undefined) badges.push('批次 ' + p.batches + (p.failedBatches ? '（失败 ' + p.failedBatches + '）' : ''));
    if (p.tableCount !== undefined) badges.push('表格 ' + p.tableCount);
    if (p.skippedPages) badges.push('跳过 ' + p.skippedPages + ' 页');
    if (p.ocr) badges.push('OCR');
    if (p.partial) badges.push('部分成功');
    return el('div', {},
      el('div', { class: 'row' },
        el('strong', {}, '入库完成 · ' + data.docId),
        el('span', { class: 'badge' }, data.chunkCount + ' 个片段'),
        data.duplicate ? el('span', { class: 'badge' }, '重复提交，未新增') : null),
      badges.length ? el('div', { class: 'badges' }, badges.map(function (b) { return el('span', { class: 'badge' }, b); })) : null
    );
  }

  /* ============================================================
     视图 4：检索调试
     ============================================================ */
  views.retrieve = {
    title: '检索调试',
    sub: '只看召回与重排，不走生成',
    mount: function (root) {
      const self = this;
      const queryInput = el('textarea', { class: 'textarea', rows: '3', placeholder: '输入检索查询' }, '年假');
      const topkInput = el('input', { class: 'input', type: 'number', min: '1', max: '20', value: '5' });
      const btn = el('button', { class: 'btn primary block', type: 'button' }, '执行检索');
      const metaBox = el('div');
      const resultBox = el('div');

      const left = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '检索参数')),
        el('div', { class: 'card-body' },
          el('div', { class: 'field' }, el('label', { class: 'label' }, '查询'), queryInput),
          el('div', { class: 'field' }, el('label', { class: 'label' }, 'topK（1–20）'), topkInput),
          btn,
          el('div', { class: 'small muted', style: { marginTop: '10px' } }, '返回按重排得分降序的片段，附 page / 段落 / 字符区间。')
        )
      );
      const right = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '召回结果'), metaBox),
        el('div', { class: 'card-body' }, resultBox)
      );

      root.appendChild(el('div', { class: 'grid grid-retrieve' }, left, right));
      resultBox.appendChild(el('div', { class: 'empty' }, el('strong', {}, '还没有检索结果'), '输入查询后点击「执行检索」。'));

      btn.addEventListener('click', function () {
        const q = queryInput.value.trim();
        if (!q) { toast('查询不能为空', 'warn'); return; }
        let k = parseInt(topkInput.value, 10);
        if (isNaN(k)) k = 5;
        k = Math.max(1, Math.min(20, k));
        topkInput.value = String(k);
        btn.disabled = true; btn.textContent = '检索中…';
        clear(metaBox); clear(resultBox);
        resultBox.appendChild(el('div', { class: 'empty' }, '检索中…'));
        const t0 = performance.now();
        api('/api/v1/retrieve', { method: 'POST', json: { query: q, topK: k } }).then(function (data) {
          const cost = Math.round(performance.now() - t0);
          const chunks = data.chunks || [];
          clear(metaBox);
          metaBox.appendChild(el('span', { class: 'pill' }, '返回 ' + (data.count === undefined ? chunks.length : data.count) + ' 条'));
          metaBox.appendChild(el('span', { class: 'pill' }, '耗时 ' + cost + ' ms'));
          if (data.clamped) metaBox.appendChild(el('span', { class: 'pill warn' }, 'topK 已钳制'));
          clear(resultBox);
          if (!chunks.length) {
            resultBox.appendChild(el('div', { class: 'empty' }, el('strong', {}, '没有召回到片段'), '换个说法，或先往知识库入库一些文档。'));
            return;
          }
          const maxScore = Math.max.apply(null, chunks.map(function (c) { return Number(c.score) || 0; })) || 1;
          chunks.forEach(function (c, i) {
            const loc = c.locator || {};
            const score = Number(c.score) || 0;
            const card = el('div', { class: 'ret-card' },
              el('div', { class: 'ret-head' },
                el('span', { class: 'pill' }, '#' + (i + 1)),
                el('span', { class: 'pill mono' }, c.chunkId || '—'),
                el('span', { class: 'pill mono' }, 'score ' + score.toFixed(4)),
                el('span', { class: 'pill' }, c.docId || ''),
                el('span', { class: 'right' })),
              el('div', { class: 'score-row', style: { marginBottom: '8px' } },
                el('span', { class: 'small muted nowrap' }, '相对得分'),
                el('div', { class: 'score-track' }, el('div', { class: 'score-fill', style: { width: Math.max(4, Math.round(score / maxScore * 100)) + '%' } }))),
              el('div', { class: 'ret-text clamp' }, c.text || ''),
              el('div', { class: 'ret-foot' },
                el('span', { class: 'pill mono' }, 'page ' + (loc.page === undefined ? 1 : loc.page)),
                el('span', { class: 'pill mono' }, '段落 ' + (loc.paragraph === undefined ? 0 : loc.paragraph)),
                el('span', { class: 'pill mono' }, '字符 ' + (loc.start === undefined ? 0 : loc.start) + '–' + (loc.end === undefined ? 0 : loc.end)),
                c.source ? el('span', { class: 'pill' }, '来源 ' + c.source) : null,
                el('span', { class: 'right' }),
                el('button', { class: 'btn xs', type: 'button', onclick: function () {
                  const t = this.closest('.ret-card').querySelector('.ret-text');
                  const clamped = t.classList.toggle('clamp');
                  this.textContent = clamped ? '展开全文' : '收起';
                } }, '展开全文'),
                el('button', { class: 'btn xs', type: 'button', onclick: function () { openChunkModal(c.chunkId); } }, '查看原文'),
                el('button', { class: 'btn xs ghost', type: 'button', onclick: function () { copyText(c.chunkId, '已复制 chunkId'); } }, '复制 ID')
              )
            );
            resultBox.appendChild(card);
          });
        }).catch(function (e) {
          clear(metaBox); clear(resultBox);
          resultBox.appendChild(el('div', { class: 'empty' }, el('strong', {}, '检索失败'), e.message));
        }).finally(function () {
          btn.disabled = false; btn.textContent = '执行检索';
        });
      });
    }
  };

  /* ============================================================
     视图 5：Agent 路由
     ============================================================ */
  views.agent = {
    title: 'Agent 路由',
    sub: '意图判定、工具调用与重试/降级信息',
    mount: function (root) {
      const self = this;
      const qInput = el('textarea', { class: 'textarea', rows: '4' }, '帮我创建一个工单，打印机坏了');
      const samples = [
        ['工单创建', '帮我创建一个工单，打印机坏了'],
        ['数据库查询', '研发部有哪些员工？'],
        ['知识检索', '年假有几天？']
      ];
      const chips = el('div', { class: 'chips' }, samples.map(function (s) {
        return el('span', { class: 'chip', title: s[0], onclick: function () { qInput.value = s[1]; } }, s[0] + '：' + s[1]);
      }));
      const btn = el('button', { class: 'btn primary block', type: 'button' }, '调用 Agent');
      const out = el('div', { class: 'stack' });

      const left = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '输入问题')),
        el('div', { class: 'card-body' },
          el('div', { class: 'field' }, el('label', { class: 'label' }, '问题'), qInput),
          el('div', { class: 'field' }, el('label', { class: 'label' }, '示例'), chips),
          btn,
          el('div', { class: 'small muted', style: { marginTop: '10px' } }, '路由为 retrieve / db_query / ticket_create。失败重试一次后降级，重路由总尝试上限 4 次。')
        )
      );
      const right = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '路由与结果')),
        el('div', { class: 'card-body' }, out)
      );
      root.appendChild(el('div', { class: 'grid grid-sidebar' }, left, right));
      out.appendChild(el('div', { class: 'empty' }, el('strong', {}, '还没有调用'), '输入问题或点一个示例，然后点击「调用 Agent」。'));

      btn.addEventListener('click', function () {
        const q = qInput.value.trim();
        if (!q) { toast('问题不能为空', 'warn'); return; }
        btn.disabled = true; btn.textContent = '调用中…';
        clear(out);
        out.appendChild(el('div', { class: 'empty' }, 'Agent 处理中…'));
        api('/api/v1/agent/invoke', { method: 'POST', json: { question: q, sessionId: newSessionId() } }).then(function (data) {
          clear(out);
          const conf = Number(data.intentConfidence);
          const confPct = isNaN(conf) ? 0 : Math.round(conf * 100);
          out.appendChild(el('div', { class: 'route-card' },
            el('div', { class: 'row' },
              el('span', { class: 'pill info' }, '路由 ' + (data.route || '—')),
              data.toolName ? el('span', { class: 'pill purple' }, '工具 ' + data.toolName) : null,
              data.routingDecision ? el('span', { class: 'pill' }, '决策 ' + data.routingDecision) : null,
              data.degraded ? el('span', { class: 'pill warn' }, '已降级') : el('span', { class: 'pill ok' }, '正常'),
              data.errorCode ? el('span', { class: 'pill err' }, '错误码 ' + data.errorCode) : null
            ),
            el('div', { class: 'meter-row', style: { marginTop: '12px' } },
              el('span', {}, '意图置信度'),
              el('span', { class: 'mono' }, isNaN(conf) ? '—' : conf.toFixed(4))),
            el('div', { class: 'bar' },
              el('div', { class: 'bar-fill ' + (confPct >= 60 ? 'ok' : confPct >= 35 ? 'warn' : 'err'), style: { width: Math.min(100, confPct) + '%' } })),
            el('div', { class: 'row', style: { marginTop: '10px' } },
              el('span', { class: 'pill' }, '重试次数 ' + (data.retryCount === undefined ? '0' : data.retryCount)),
              el('span', { class: 'pill' }, '重路由 ' + (data.rerouteCount === undefined ? '0' : data.rerouteCount)),
              el('span', { class: 'pill' }, '总尝试 ' + (data.totalAttempts === undefined ? '1' : data.totalAttempts)),
              data.agentCallId ? el('span', { class: 'pill mono', title: data.agentCallId }, 'callId ' + String(data.agentCallId).slice(0, 16) + '…') : null)
          ));
          out.appendChild(el('div', { class: 'agent-answer' }, data.answer || '（无 answer）'));
          if (data.citationIds && data.citationIds.length) {
            out.appendChild(el('div', { class: 'chips' }, data.citationIds.map(function (id) {
              return el('span', { class: 'cite-chip', onclick: function () { openChunkModal(id); } }, id);
            })));
          }
          if (data.result) {
            out.appendChild(el('details', { class: 'raw' },
              el('summary', {}, '工具返回 result（JSON）'),
              el('pre', { class: 'code light' }, JSON.stringify(data.result, null, 2))));
          }
          out.appendChild(el('details', { class: 'raw' },
            el('summary', {}, '完整响应数据（JSON）'),
            el('pre', { class: 'code light' }, JSON.stringify(data, null, 2))));
        }).catch(function (e) {
          clear(out);
          out.appendChild(el('div', { class: 'empty' }, el('strong', {}, '调用失败'), e.message));
        }).finally(function () {
          btn.disabled = false; btn.textContent = '调用 Agent';
        });
      });
    }
  };

  /* ============================================================
     视图 6：MCP 工具
     ============================================================ */
  views.tools = {
    title: 'MCP 工具',
    sub: '声明式工具清单：新增工具只需写一个 YAML 再热加载',
    mount: function (root) {
      const self = this;
      const grid = el('div', { class: 'grid grid-2' });
      const countEl = el('span', { class: 'sub' }, '加载中…');
      const head = el('div', { class: 'card-head' },
        el('h2', {}, '已声明工具'), countEl, el('span', { class: 'right' }),
        el('button', { class: 'btn sm', type: 'button', id: 'btnToolsReload' }, '热加载'),
        el('button', { class: 'btn sm ghost', type: 'button', id: 'btnToolsRefresh' }, '刷新'));
      const card = el('div', { class: 'card' }, head, el('div', { class: 'card-body' }, grid));
      root.appendChild(el('div', { class: 'stack' },
        el('div', { class: 'card' }, el('div', { class: 'card-body tight small muted' },
          '工具来自 agent/app/mcp/tools/*.yaml，exec.type 支持 internal / http / sql / mcp 四种分发。新增或修改声明后点「热加载」即可生效，无需重启服务。')),
        card));

      function render() {
        clear(grid);
        const tools = app.tools || [];
        countEl.textContent = tools.length + ' 个';
        if (!tools.length) {
          grid.appendChild(el('div', { class: 'empty' }, el('strong', {}, '没有声明任何工具'), '检查 agent/app/mcp/tools 目录。'));
          return;
        }
        tools.forEach(function (t) {
          const schema = t.inputSchema || {};
          const props = schema.properties || {};
          const required = schema.required || [];
          const paramNodes = Object.keys(props).map(function (name) {
            const p = props[name] || {};
            return el('div', { class: 'param-item' },
              el('span', { class: 'param-name' }, name),
              el('span', { class: 'param-type' }, p.type || 'any'),
              required.indexOf(name) >= 0 ? el('span', { class: 'pill err' }, '必填') : null,
              p.default !== undefined ? el('span', { class: 'pill mono' }, '默认 ' + JSON.stringify(p.default)) : null,
              p.description ? el('span', { class: 'muted' }, p.description) : null);
          });
          grid.appendChild(el('div', { class: 'tool-card' },
            el('div', { class: 'row' }, el('h4', {}, t.name || '—'), el('span', { class: 'right' }), el('span', { class: 'pill mono' }, 'MCP tool')),
            el('p', {}, t.description || '（无描述）'),
            paramNodes.length ? el('div', {}, paramNodes) : el('div', { class: 'small muted' }, '无输入参数'),
            el('details', { class: 'raw' },
              el('summary', {}, 'inputSchema（JSON）'),
              el('pre', { class: 'code light' }, JSON.stringify(schema, null, 2)))));
        });
      }

      function refresh() {
        clear(grid);
        grid.appendChild(el('div', { class: 'empty' }, '加载中…'));
        loadTools(true).then(render).catch(function (e) {
          clear(grid); countEl.textContent = '加载失败';
          grid.appendChild(el('div', { class: 'empty' }, el('strong', {}, '无法获取工具列表'), e.message));
        });
      }

      $('#btnToolsRefresh').addEventListener('click', refresh);
      $('#btnToolsReload').addEventListener('click', function () {
        const b = $('#btnToolsReload'); b.disabled = true; b.textContent = '加载中…';
        api('/api/v1/tools/reload', { method: 'POST' }).then(function (data) {
          toast('已热加载 ' + (data.count === undefined ? '' : data.count + ' 个') + '工具', 'ok');
          app.tools = null;
          refresh();
        }).catch(function (e) { toast('热加载失败：' + e.message, 'err'); })
          .finally(function () { b.disabled = false; b.textContent = '热加载'; });
      });

      refresh();
    }
  };

  /* ============================================================
     视图 7：系统状态
     ============================================================ */
  views.status = {
    title: '系统状态',
    sub: '依赖健康、资源与并发视角的原始数据',
    mount: function (root) {
      const self = this;
      const wrap = el('div', { class: 'stack' });
      root.appendChild(wrap);
      refreshHealth().then(function () { self.render(wrap); });
      app.timers.push(setInterval(function () { refreshHealth().then(function () { self.render(wrap); }); }, 10000));
    },
    render: function (wrap) {
      clear(wrap);
      const h = app.health;
      if (!h) {
        wrap.appendChild(el('div', { class: 'card' }, el('div', { class: 'card-body' },
          el('div', { class: 'empty' }, el('strong', {}, '网关不可达'), app.healthError || '请确认网关服务已启动：http://127.0.0.1:8080'),
          el('div', { class: 'row', style: { justifyContent: 'center' } },
            el('button', { class: 'btn', type: 'button', onclick: function () { refreshHealth().then(function () { views.status.render(wrap); }); } }, '重试')))));
        return;
      }
      const comps = h.components || {};
      const kb = comps.kbAgent || {};
      const det = kb.details || {};
      wrap.appendChild(el('div', { class: 'card' },
        el('div', { class: 'card-body tight' },
          el('div', { class: 'row' },
            el('span', { class: 'pill ' + (h.status === 'UP' ? 'ok' : 'err') }, '总体状态 ' + h.status),
            el('span', { class: 'pill ' + (det.reachable === false ? 'warn' : 'ok') }, 'AI 服务 ' + (det.reachable === false ? '不可达（降级可用）' : '可达')),
            el('span', { class: 'pill' }, '采样耗时 ' + app.healthLatency + ' ms'),
            el('span', { class: 'pill' }, '更新于 ' + new Date(app.healthAt).toLocaleTimeString('zh-CN', { hour12: false })),
            el('span', { class: 'right' }),
            el('button', { class: 'btn sm', type: 'button', onclick: function () { refreshHealth().then(function () { views.status.render(wrap); }); } }, '立即刷新')))));

      const mem = det.memory || {};
      const embed = det.embed || {};
      const parser = det.parser || {};

      const kbCard = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, 'kbAgent（Python 服务）'), el('span', { class: 'sub' }, '通过网关内网通道探测')),
        el('div', { class: 'card-body' },
          el('div', { class: 'meter-row' },
            el('span', {}, '内存'),
            el('span', { class: 'mono' }, (mem.mB === undefined ? '—' : mem.mB + ' MB') + ' / ' + (mem.limitMb || '—') + ' MB')),
          el('div', { class: 'bar', style: { marginBottom: '12px' } },
            el('div', { class: 'bar-fill ' + (Number(mem.percent) > 85 ? 'err' : Number(mem.percent) > 65 ? 'warn' : 'ok'), style: { width: Math.min(100, Number(mem.percent) || 0) + '%' } })),
          el('dl', { class: 'kv' },
            el('dt', {}, '内存监控'), el('dd', { class: 'mono' }, (mem.monitor || '—') + ' · ' + (mem.status || '—')),
            el('dt', {}, '并发闸'), el('dd', { class: 'mono' }, '当前 ' + (embed.current === undefined ? '—' : embed.current) + ' / 上限 ' + (embed.maxConcurrent || '—') + ' · 峰值 ' + (embed.peak === undefined ? '—' : embed.peak) + ' · 排队超时 ' + (embed.queueTimeouts === undefined ? '—' : embed.queueTimeouts)),
            el('dt', {}, 'PDF 引擎'), el('dd', { class: 'mono' }, (parser.pdfEngine || '—')),
            el('dt', {}, 'OCR'), el('dd', { class: 'mono' }, (parser.ocr || '—')),
            el('dt', {}, '表格提取'), el('dd', { class: 'mono' }, String(!!parser.tableExtract) + ' · 每批 ' + (parser.batchPages || '—') + ' 页'),
            el('dt', {}, '可达性'), el('dd', {}, det.reachable === false ? el('span', { class: 'pill warn' }, '不可达') : el('span', { class: 'pill ok' }, '可达'))
          )));

      const others = Object.keys(comps).filter(function (k) { return k !== 'kbAgent'; });
      const otherCard = el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', {}, '其他组件')),
        el('div', { class: 'card-body' },
          others.length ? others.map(function (k) {
            return el('div', { class: 'comp-row' },
              el('span', { class: 'mono' }, k),
              el('span', { class: 'right' }),
              el('span', { class: 'pill ' + (comps[k] && comps[k].status === 'UP' ? 'ok' : 'warn') }, (comps[k] && comps[k].status) || '—'));
          }) : el('div', { class: 'small muted' }, '无其他组件')));
      wrap.appendChild(el('div', { class: 'health-grid' }, kbCard, otherCard));

      wrap.appendChild(el('div', { class: 'card' },
        el('div', { class: 'card-body' },
          el('details', { class: 'raw' },
            el('summary', {}, '完整健康响应（/actuator/health · JSON）'),
            el('pre', { class: 'code light' }, JSON.stringify(h, null, 2))))));
    }
  };

  /* ---------------- 顶栏与启动 ---------------- */
  function bindTopbar() {
    $('#btnTokenTop').addEventListener('click', function () {
      const btn = this;
      btn.disabled = true; btn.textContent = '获取中…';
      auth(true).then(function () { toast('Token 已刷新', 'ok'); })
        .catch(function (e) { toast('获取 Token 失败：' + e.message, 'err'); })
        .finally(function () { btn.disabled = false; btn.textContent = '刷新 Token'; });
    });

    $('#btnSettings').addEventListener('click', function () {
      const appIdInput = el('input', { class: 'input mono', value: store.creds.appId });
      const secretInput = el('input', { class: 'input mono', value: store.creds.secret, type: 'text' });
      const body = el('div', {},
        el('div', { class: 'field' }, el('label', { class: 'label' }, 'appId'), appIdInput),
        el('div', { class: 'field' }, el('label', { class: 'label' }, 'secret'), secretInput),
        el('div', { class: 'small muted' }, '默认值为 .env.example 里的演示凭据，生产部署请替换。凭据只保存在本机 localStorage。'));
      const close = function () { m.close(); };
      const save = function () {
        store.creds = { appId: appIdInput.value.trim() || DEFAULT_CREDS.appId, secret: secretInput.value };
        localStorage.setItem('kba_creds', JSON.stringify(store.creds));
        store.token = ''; store.tokenExp = 0;
        localStorage.removeItem('kba_token'); localStorage.removeItem('kba_token_exp');
        close();
        auth(true).then(function () { toast('凭据已保存，Token 已更新', 'ok'); })
          .catch(function (e) { toast('凭据已保存，但获取 Token 失败：' + e.message, 'err'); });
      };
      const m = openModal({
        title: '凭据设置',
        body: body,
        footer: el('div', { class: 'row' },
          el('button', { class: 'btn ghost', type: 'button', onclick: close }, '取消'),
          el('button', { class: 'btn primary', type: 'button', onclick: save }, '保存并重新获取 Token'))
      });
    });
  }

  function start() {
    $('#sbMeta').textContent = 'gateway :8080 → agent :8001';
    bindTopbar();
    updateTokenPill();
    refreshHealth();
    route();
    window.addEventListener('hashchange', route);
    setInterval(updateTokenPill, 20000);
    setInterval(refreshHealth, 15000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
