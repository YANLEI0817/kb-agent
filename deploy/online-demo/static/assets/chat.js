import {
  $, el, icon, toast, copyText, fmtMs, openModal, openChunkModal,
  checkFile, uploadDocument, loadDocs, newSessionId, streamChat, store
} from './core.js';

const examples = [
  ['calendar', '休假制度', ['未休完的年假可以结转吗？', '年假需要提前几天申请？', '年假天数是怎么计算的？']],
  ['wallet', '费用报销', ['差旅报销需要哪些材料？', '报销申请的时限是多久？', '逾期报销需要谁审批？']],
  ['briefcase', '入职指南', ['新员工入职需要哪些材料？', '试用期最长是多久？', '试用期考核由谁负责？']]
];

const chat = {
  id: newSessionId(),
  messages: [],
  draft: '',
  topK: 3,
  request: null,
  example: 0
};
let ui;

function showExamples() {
  ui.prompts.replaceChildren(...examples.map(([symbol, category, items]) => {
    const question = items[chat.example % items.length];
    return el('button', { class: 'prompt ' + symbol, onclick: () => fillQuestion(question) },
      el('span', { class: 'topic-icon' }, icon(symbol)),
      el('strong', {}, category), icon('diagonal'),
      el('span', { class: 'example' }, question));
  }));
}

function fitInput() {
  ui.input.style.height = 'auto';
  if (ui.input.value) ui.input.style.height = ui.input.scrollHeight + 'px';
}

export function fillQuestion(question) {
  chat.draft = question;
  if (!ui) return;
  ui.input.value = question;
  fitInput();
  ui.input.focus();
}

function cancelRequest() {
  if (!chat.request) return;
  chat.request.abort();
  chat.request = null;
  const answer = chat.messages.at(-1);
  answer.streaming = false;
  answer.error = '已停止生成';
}

function clearThread() {
  cancelRequest();
  chat.messages = [];
  if (ui) {
    renderThread();
    fillQuestion('');
  } else chat.draft = '';
}

export function newChat() {
  chat.id = newSessionId();
  clearThread();
}

function showSettings() {
  const select = el('select', { class: 'select', 'aria-label': '召回条数' },
    [1, 2, 3, 4, 5].map(n => el('option', { value: n, selected: n === chat.topK }, n + ' 条')));
  const modal = openModal({
    title: '检索设置',
    body: el('div', { class: 'stack' },
      el('strong', {}, '召回条数 (Top K)'), select,
      el('div', { class: 'muted' }, '每次提问最多检索多少条相关片段。默认 3 条，实际引用数量取决于检索结果。'),
      el('small', { class: 'muted' }, '当前会话 ID · ' + chat.id)),
    footer: el('button', { class: 'btn primary', onclick: () => {
      chat.topK = Number(select.value);
      $('#options span').textContent = chat.topK === 3 ? '检索设置' : '召回 ' + chat.topK + ' 条';
      modal.close();
    } }, '确定')
  });
}

async function showSource() {
  const list = el('div', { class: 'stack' }, '正在加载文档…');
  openModal({
    title: '企业知识库',
    body: list,
    footer: el('a', { class: 'btn primary', href: '#/docs' }, '管理知识库')
  });
  try {
    const docs = await loadDocs(true);
    list.replaceChildren(el('p', { class: 'muted' },
      docs.length ? '在以下文档中检索，点击回答中的引用可查看原文。' : '知识库中暂无文档，请先上传文件或录入文本。'));
    for (const doc of docs) {
      list.append(el('div', { class: 'source-item' }, icon('book'), doc.title || doc.source || doc.docId,
        el('small', { class: 'right muted nowrap' }, (doc.chunkCount ?? '—') + ' 个片段')));
    }
  } catch (error) { list.textContent = '无法读取知识库。' + error.message; }
}

function confirmUpload(file) {
  if (!file) return;
  const error = checkFile(file);
  if (error) return toast(error, 'warn');
  const submit = el('button', { class: 'btn primary' }, '上传并入库');
  const modal = openModal({
    title: '上传文档到企业知识库',
    body: el('div', { class: 'stack' },
      el('strong', {}, file.name + ' · ' + (file.size / 1024).toFixed(1) + ' KB'),
      el('span', { class: 'muted' }, '上传后，文档将加入共享知识库，可供其他用户检索。')),
    footer: submit
  });
  submit.onclick = async () => {
    submit.disabled = true;
    submit.textContent = '正在入库…';
    try {
      const data = await uploadDocument(file);
      modal.close();
      toast(data.duplicate ? '文档已在库中' : '已入库 ' + data.chunkCount + ' 个片段', 'ok');
      ui?.input.focus();
    } catch (error) { toast('上传失败。' + error.message, 'err'); }
    finally {
      submit.disabled = false;
      submit.textContent = '上传并入库';
    }
  };
}

// memory 模式的固定模板按引用分段显示。保留原始回答用于复制，其他模型按纯文本展示。
function renderAnswer(msg) {
  if (!msg.done || !msg.citations.length) return msg.text;
  return msg.text.split('\n').map(line => {
    const ref = line.match(/^\[(\d+)\] 来源：(.+?)；引用ID：(.+?)；内容：(.*)$/u);
    if (!ref || msg.citations[Number(ref[1]) - 1]?.citationId !== ref[3]) {
      return el('p', {}, line || '\u00a0');
    }
    return el('p', { class: 'excerpt' },
      el('button', { title: ref[3], onclick: () => openChunkModal(ref[3]) }, '[' + ref[1] + '] ' + ref[2]),
      ref[4]);
  });
}

function messageNode(msg) {
  if (msg.role === 'user') return el('div', { class: 'msg user' }, el('div', { class: 'bubble' }, msg.text));
  const body = el('div', { class: 'answer' });
  if (msg.streaming || msg.text) body.append(el('div', { class: 'answer-text' }, renderAnswer(msg)));
  if (msg.error) {
    body.append(el('div', { class: 'message-error' }, msg.error,
      el('button', { class: 'btn xs', onclick: () => fillQuestion(msg.question) }, '重新编辑')));
  }
  if (msg.citations.length) {
    body.append(el('div', { class: 'citations' },
      msg.citations.map((c, i) => {
        const location = c.locator || {};
        const title = [c.citationId, '第 ' + (location.page ?? 1) + ' 页', c.text].filter(Boolean).join(' · ');
        return el('button', { class: 'cite-chip', title, onclick: () => openChunkModal(c.citationId) },
          icon('book'), '[' + (i + 1) + '] ' + (c.source || c.citationId));
      })));
  }
  if (msg.done) {
    const d = msg.done;
    const flags = [d.route, d.cacheHit ? '缓存命中' : '未命中缓存', d.degraded && '降级回答',
      d.truncated && '内容已截断', d.clamped && '召回条数已调整',
      '首字 ' + fmtMs(msg.firstTokenMs), '总耗时 ' + fmtMs(msg.totalMs)].filter(Boolean);
    body.append(el('div', { class: 'msg-meta' },
      el('span', {}, flags.join(' · ')),
      el('button', { class: 'btn xs', onclick: () => copyText(msg.text, '已复制回答') }, '复制回答')));
  }
  return el('article', { class: 'msg bot' + (msg.streaming ? ' streaming' : '') },
    el('img', { src: '/assets/assistant.webp', alt: 'KB Agent', width: 42, height: 42 }), body);
}

function scrollToEnd() {
  ui.scroll.scrollTop = ui.scroll.scrollHeight;
}

function renderThread() {
  ui.chat.classList.toggle('in-thread', !!chat.messages.length);
  ui.scroll.replaceChildren(...chat.messages.map(messageNode));
  updateSend();
  scrollToEnd();
}

function updateSend() {
  const busy = !!chat.request;
  ui.scroll.setAttribute('aria-busy', String(busy));
  ui.send.replaceChildren(icon(busy ? 'stop' : 'up'));
  ui.send.setAttribute('aria-label', busy ? '停止生成' : '发送问题');
  ui.send.title = busy ? '停止生成' : '发送问题 (Enter)';
}

function saveHistory(msg) {
  store.history.unshift({
    q: msg.question, route: msg.done.route || '', cacheHit: !!msg.done.cacheHit,
    degraded: !!msg.done.degraded, firstTokenMs: Math.round(msg.firstTokenMs || 0),
    totalMs: Math.round(msg.totalMs), ts: Date.now()
  });
  store.history.length = Math.min(50, store.history.length);
  try { localStorage.setItem('kba_history', JSON.stringify(store.history)); }
  catch { toast('无法保存本地提问记录', 'warn'); }
  window.dispatchEvent(new Event('history-updated'));
}

function nearEnd() {
  return ui.scroll.scrollHeight - ui.scroll.clientHeight - ui.scroll.scrollTop < 55;
}

function finishReply() {
  const follow = nearEnd();
  ui.scroll.lastElementChild.replaceWith(messageNode(chat.messages.at(-1)));
  updateSend();
  if (follow) scrollToEnd();
}

async function send() {
  if (chat.request) {
    cancelRequest();
    finishReply();
    return;
  }
  const question = ui.input.value.trim();
  if (!question) return ui.input.focus();
  const controller = new AbortController();
  chat.request = controller;
  const user = { role: 'user', text: question };
  const msg = { role: 'bot', question, text: '', citations: [], streaming: true };
  chat.messages.push(user, msg);
  chat.draft = ui.input.value = '';
  ui.chat.classList.add('in-thread');
  ui.scroll.append(messageNode(user), messageNode(msg));
  updateSend();
  fitInput();
  scrollToEnd();
  const text = $('.answer-text', ui.scroll.lastElementChild);
  const start = performance.now();
  try {
    await streamChat({ question, sessionId: chat.id, topK: chat.topK }, {
      onToken({ delta }) {
        if (controller.signal.aborted) return;
        const follow = nearEnd();
        msg.firstTokenMs ??= performance.now() - start;
        msg.text += delta || '';
        text.textContent = msg.text;
        if (follow) scrollToEnd();
      },
      onCitation(data) { if (!controller.signal.aborted) msg.citations.push(data); },
      onDone(data) {
        if (controller.signal.aborted) return;
        msg.done = data;
        msg.totalMs = performance.now() - start;
        msg.text = data.answer || msg.text;
      },
      onError(data) { if (!controller.signal.aborted) msg.error = data.message || '生成失败，请稍后重试。'; }
    }, controller.signal);
    if (!controller.signal.aborted && !msg.done && !msg.error) msg.error = '连接中断，请重新提问。';
  } catch (error) {
    if (!controller.signal.aborted) msg.error = '请求失败。' + error.message;
  } finally {
    // 旧会话的流即使延迟结束，也不能覆盖新会话。
    if (chat.request === controller) {
      chat.request = null;
      msg.streaming = false;
      if (msg.done) saveHistory(msg);
      finishReply();
    }
  }
}

export const chatView = {
  title: '智能问答',
  mount(root) {
    root.append($('#chatTemplate').content.cloneNode(true));
    ui = {
      chat: $('.chat', root), scroll: $('.chat-scroll', root),
      input: $('#question'), send: $('#send'), prompts: $('.prompt-list', root)
    };
    $('#resetThread').onclick = newChat;
    $('#clearThread').onclick = clearThread;
    $('#shuffle').onclick = () => { chat.example++; showExamples(); };
    $('#source').onclick = showSource;
    $('#options').onclick = showSettings;
    if (chat.topK !== 3) $('#options span').textContent = '召回 ' + chat.topK + ' 条';
    const attachment = $('#attachment');
    $('#attach').onclick = () => attachment.click();
    attachment.onchange = () => {
      confirmUpload(attachment.files[0]);
      attachment.value = '';
    };
    ui.send.onclick = send;
    ui.input.oninput = () => {
      chat.draft = ui.input.value;
      fitInput();
    };
    ui.input.onkeydown = e => {
      if (e.key === 'Enter' && !e.isComposing && !e.shiftKey && !e.repeat) {
        e.preventDefault();
        if (!chat.request) send();
      }
    };
    ui.input.value = chat.draft;
    window.addEventListener('resize', fitInput);
    showExamples();
    renderThread();
    fitInput();
  },
  unmount() {
    window.removeEventListener('resize', fitInput);
    cancelRequest();
    ui = null;
  }
};
