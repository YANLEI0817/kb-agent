import {
  $, el, clear, toast, copyText, openChunkModal, timeAgo, pct, app, store,
  api, loadDocs, loadTools, refreshHealth, newSessionId, checkFile, uploadDocument
} from './core.js';

export const views = {};

/* ============================================================
   视图 1：总览
   ============================================================ */
views.overview = {
  title: '数据总览',
  sub: '服务状态、运行资源与最近动态',
  mount: function (root) {
    const self = this;
    const wrap = el('div', { class: 'stack' }, el('div', { class: 'empty' }, '正在读取服务状态…'));
    root.appendChild(wrap);
    Promise.all([refreshHealth(), loadDocs().catch(() => null)])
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
        h?.status === 'UP' ? 'ok' : 'err'),
      kpiCard('AI 服务', reachable === false ? '不可达' : (reachable === true ? '可达' : '—'),
        kb ? ('组件状态 ' + (kb.status || '—') + (reachable === false ? ' · 问答走降级' : '')) : '无数据',
        reachable === false ? 'warn' : 'ok'),
      kpiCard('知识库', app.docs ? String(docs.length) : '—', app.docs ? '共 ' + totalChunks + ' 个片段' : '文档列表不可用', ''),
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
              : el('span', { class: h ? 'pill ok' : 'pill' }, h ? '主链路正常' : '无健康数据'))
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
        }) : el('div', { class: 'empty' }, el('strong', {}, '还没有问答记录'), '在「智能问答」中提出第一个问题。')
      )
    );
    wrap.appendChild(el('div', { class: 'grid grid-2' }, resCard, recent));

    /* 快速入口 */
    const quick = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', {}, '快速开始')),
      el('div', { class: 'card-body' },
        el('div', { class: 'quick-grid' },
          el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/chat'; } },
            el('strong', {}, '发起一次提问'), el('span', {}, '查看回答并追溯引用原文')),
          el('button', { class: 'quick-btn', type: 'button', onclick: function () { location.hash = '#/docs'; } },
            el('strong', {}, '入库一份文档'), el('span', {}, '上传文件或提交文本')),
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
   视图 3：知识库
   ============================================================ */
const SAMPLE_DOC = '员工年假制度\n\n第一条 入职满一年不满十年的员工，每年享受带薪年假五天。\n第二条 入职满十年不满二十年的员工，每年享受带薪年假十天。\n第三条 年假需提前三个工作日申请，由直属主管审批后生效。\n第四条 当年未休完的年假可结转至次年第一季度，逾期作废。\n\n报销制度\n\n差旅费报销需在出差结束后十个工作日内提交，附发票原件与行程单。\n单笔超过五千元的支出需部门总监二次审核。';

views.docs = {
  title: '知识库',
  sub: '文档入库、解析信息与已入库清单',
  mount: function (root) {
    const self = this;
    this.state = { file: null };

    /* 左侧：入库表单 */
    const resultBox = el('div');
    const textPane = el('div', {},
      el('div', { class: 'field' },
        el('label', { class: 'label', for: 'docDocId' }, '文档 ID'),
        el('input', { class: 'input mono', id: 'docDocId', value: 'demo-policy', placeholder: '文档唯一 ID，留空自动生成' })),
      el('div', { class: 'field' },
        el('label', { class: 'label', for: 'docText' }, '文档内容（纯文本）'),
        el('textarea', { class: 'textarea', id: 'docText', rows: '8' }, SAMPLE_DOC)),
      el('button', { class: 'btn primary block', type: 'button', id: 'btnIngestText' }, '提交入库')
    );

    const fileInput = el('input', { type: 'file', accept: '.txt,.md,.pdf,.docx', style: { display: 'none' } });
    const fileInfo = el('div', { class: 'small muted', style: { marginTop: '8px' } }, '支持 txt / md / pdf / docx，单文件不超过 20MB');
    const drop = el('button', { type: 'button', class: 'dropzone' },
      el('strong', {}, '点击选择文件，或把文件拖到这里'),
      el('span', {}, '上传的文档将加入企业知识库')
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
        el('label', { class: 'label', for: 'docFileId' }, '文档 ID（可选）'),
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
      tabText.classList.add('active'); tabFile.classList.remove('active');
      textPane.style.display = ''; filePane.style.display = 'none';
    });
    tabFile.addEventListener('click', function () {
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

    $('#btnIngestText').addEventListener('click', function () { self.ingestText(resultBox, listBody, listCount); });
    $('#btnIngestFile').addEventListener('click', function () { self.ingestFile(resultBox, listBody, listCount); });
    $('#btnDocsRefresh').addEventListener('click', function () { self.loadList(listBody, listCount); });

    self.loadList(listBody, listCount);
  },
  showResult: function (box, ok, node) {
    clear(box);
    box.appendChild(el('div', { class: 'result-box' + (ok ? '' : ' err') }, node));
  },
  ingestText: function (resultBox, listBody, listCount) {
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
      self.loadList(listBody, listCount);
    }).catch(function (e) {
      self.showResult(resultBox, false, '入库失败：' + e.message);
      toast('入库失败：' + e.message, 'err');
    }).finally(function () {
      btn.disabled = false; btn.textContent = '提交入库';
    });
  },
  ingestFile: function (resultBox, listBody, listCount) {
    const self = this;
    const f = this.state.file;
    if (!f) { toast('先选择一个文件', 'warn'); return; }
    const error = checkFile(f);
    if (error) { toast(error, 'warn'); return; }
    const docId = ($('#docFileId').value || '').trim();
    const btn = $('#btnIngestFile'); btn.disabled = true; btn.textContent = '上传中…';
    uploadDocument(f, docId).then(function (data) {
      self.showResult(resultBox, true, resultNode(data));
      toast('入库成功：' + data.docId + '（' + data.chunkCount + ' 个片段）', 'ok');
      self.loadList(listBody, listCount);
    }).catch(function (e) {
      self.showResult(resultBox, false, '入库失败：' + e.message);
      toast('入库失败：' + e.message, 'err');
    }).finally(function () {
      btn.disabled = false; btn.textContent = '上传并入库';
    });
  },
  loadList: function (listBody, listCount) {
    clear(listBody);
    listBody.appendChild(el('div', { class: 'empty' }, '加载中…'));
    loadDocs(true).then(function (docs) {
      clear(listBody);
      if (listCount) listCount.textContent = docs.length + ' 份';
      if (!docs.length) {
        listBody.appendChild(el('div', { class: 'empty' },
          el('strong', {}, '知识库还是空的'), '提交示例文本或上传文件后，就可以开始提问。'));
        return;
      }
      const labels = ['文档 ID', '标题', '来源', '片段数', '入库时间'];
      const thead = el('thead', {}, el('tr', {}, labels.map(label => el('th', { scope: 'col' }, label))));
      const tbody = el('tbody');
      docs.forEach(function (d) {
        const time = d.createdAt ? String(d.createdAt).slice(0, 19).replace('T', ' ') : '—';
        const fields = [d.docId, d.title || '—', d.source || '—', d.chunkCount ?? '—', time];
        const classes = ['mono', '', 'small muted', '', 'small muted nowrap'];
        tbody.append(el('tr', {}, fields.map((value, index) =>
          el('td', { class: classes[index], 'data-label': labels[index] }, value))));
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
  sub: '查看知识片段的召回结果与重排得分',
  mount: function (root) {
    const queryInput = el('textarea', { class: 'textarea', id: 'query', rows: '3', placeholder: '输入检索查询' }, '年假');
    const topkInput = el('input', { class: 'input', id: 'queryK', type: 'number', min: '1', max: '20', value: '5' });
    const btn = el('button', { class: 'btn primary block', type: 'button' }, '执行检索');
    const metaBox = el('div');
    const resultBox = el('div');

    const left = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', {}, '检索参数')),
      el('div', { class: 'card-body' },
        el('div', { class: 'field' }, el('label', { class: 'label', for: 'query' }, '查询'), queryInput),
        el('div', { class: 'field' }, el('label', { class: 'label', for: 'queryK' }, '召回条数（1–20）'), topkInput),
        btn,
        el('div', { class: 'small muted', style: { marginTop: '10px' } }, '按得分从高到低展示片段及原文位置。')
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
              el('span', { class: 'pill mono' }, '页码 ' + (loc.page === undefined ? 1 : loc.page)),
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
  sub: '查看意图判定、工具调用和重试信息',
  mount: function (root) {
    const self = this;
    const qInput = el('textarea', { class: 'textarea', id: 'agentQuestion', rows: '4' }, '帮我创建一个工单，打印机坏了');
    const samples = [
      ['工单创建', '帮我创建一个工单，打印机坏了'],
      ['数据库查询', '研发部有哪些员工？'],
      ['知识检索', '年假有几天？']
    ];
    const chips = el('div', { class: 'chips' }, samples.map(function (s) {
      return el('button', { class: 'chip', title: s[0], onclick: function () { qInput.value = s[1]; } }, s[0] + '：' + s[1]);
    }));
    const btn = el('button', { class: 'btn primary block', type: 'button' }, '调用 Agent');
    const out = el('div', { class: 'stack' });

    const left = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', {}, '输入问题')),
      el('div', { class: 'card-body' },
        el('div', { class: 'field' }, el('label', { class: 'label', for: 'agentQuestion' }, '问题'), qInput),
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
    out.appendChild(el('div', { class: 'empty' }, el('strong', {}, '等待调用'), '输入问题或点一个示例，然后点击「调用 Agent」。'));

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
            return el('button', { class: 'cite-chip', onclick: function () { openChunkModal(id); } }, id);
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
  sub: '浏览可用工具、输入参数与配置',
  mount: function (root) {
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
  sub: '查看服务健康、资源占用与并发情况',
  mount: function (root) {
    const self = this;
    const wrap = el('div', { class: 'stack' });
    root.appendChild(wrap);
    refreshHealth().then(function () { self.render(wrap); });
    app.timers.push(setInterval(function () { refreshHealth().then(function () { self.render(wrap); }); }, 10000));
  },
  render: function (wrap) {
    const expanded = $('details.raw', wrap)?.open;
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
      el('div', { class: 'card-head' }, el('h2', {}, 'kbAgent（Python 服务）'), el('span', { class: 'sub' }, '服务详情')),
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
        el('details', { class: 'raw', open: expanded },
          el('summary', {}, '完整健康响应（/actuator/health · JSON）'),
          el('pre', { class: 'code light' }, JSON.stringify(h, null, 2))))));
  }
};
