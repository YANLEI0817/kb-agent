import {
  $, $$, el, icon, toast, app, store, DEFAULT_CREDS, auth, refreshHealth, timeAgo,
  openModal, updateTokenPill
} from './core.js';
import { views } from './console.js';
import { chatView, newChat, fillQuestion } from './chat.js';

const routes = { ...views, chat: chatView };
const mobile = matchMedia('(max-width: 860px)');
const sidebar = $('#sidebar');
const toggle = $('#toggleNav');
let expanded = true;
let current;

function setNav(open) {
  if (!mobile.matches) expanded = open;
  const overlay = mobile.matches && open;
  $('#app').classList.toggle('nav-hidden', !open);
  $('.scrim').hidden = !overlay;
  $('.main').inert = overlay;
  sidebar.inert = !open;
  toggle.setAttribute('aria-expanded', String(open));
  if (overlay) $('#closeNav').focus();
  else if (sidebar.contains(document.activeElement) && !open) toggle.focus();
}

function closeNav() {
  if (mobile.matches) setNav(false);
}

function route() {
  const key = location.hash.replace(/^#\/?/, '');
  const name = Object.hasOwn(routes, key) ? key : 'chat';
  current?.unmount?.();
  app.timers.forEach(clearInterval);
  app.timers.length = 0;
  current = routes[name];
  closeNav();
  document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
  document.title = current.title + ' · KB Agent';
  document.body.dataset.view = name;
  $('#pageTitle').textContent = current.title;
  $('#pageSub').textContent = current.sub || '';
  for (const link of $$('.nav-item')) {
    const active = link.dataset.view === name;
    link.classList.toggle('active', active);
    if (active) {
      link.setAttribute('aria-current', 'page');
      const section = link.closest('details');
      if (section) section.open = true;
    } else link.removeAttribute('aria-current');
  }
  const root = $('#view');
  root.replaceChildren();
  current.mount(root);
  window.scrollTo(0, 0);
}

function goChat(question) {
  closeNav();
  if (question) fillQuestion(question);
  else newChat();
  if (current !== chatView) location.hash = '#/chat';
}

function renderRecent() {
  $('.recent').hidden = !store.history.length;
  const list = [...new Set(store.history.map(item => item.q))].slice(0, 4);
  $('#recentList').replaceChildren(...list.map(q =>
    el('button', { title: q, onclick: () => goChat(q) }, q)
  ));
}

function openHistory() {
  const input = el('input', { class: 'input', type: 'search', placeholder: '搜索历史问题', 'aria-label': '搜索历史问题' });
  const list = el('div', { class: 'question-list' });
  const note = el('div', { class: 'small muted' }, '保留此浏览器最近 50 条提问，点击问题可再次编辑。');
  const modal = openModal({ title: '历史记录', body: el('div', { class: 'stack' }, input, note, list) });
  function render() {
    const keyword = input.value.trim().toLowerCase();
    const items = store.history.filter(item => item.q.toLowerCase().includes(keyword));
    list.replaceChildren(...items.map(item => {
      const use = () => { modal.close(); goChat(item.q); };
      const remove = () => {
        store.history.splice(store.history.indexOf(item), 1);
        localStorage.setItem('kba_history', JSON.stringify(store.history));
        renderRecent();
        if (current === views.overview) current.render($('#view .stack'));
        render();
      };
      return el('div', { class: 'history-item' },
        el('button', { onclick: use }, el('span', {}, item.q), el('small', {}, timeAgo(item.ts))),
        el('button', { class: 'icon-btn', 'aria-label': '删除这条记录', onclick: remove }, icon('trash')));
    }));
    if (!items.length) list.append(el('div', { class: 'empty' }, keyword ? '没有匹配的问题' : '还没有提问记录'));
  }
  input.addEventListener('input', render);
  render();
  input.focus();
}

function renderAccount() {
  $('#appId').textContent = store.creds.appId;
  $('#accountName').textContent = store.creds.appId === DEFAULT_CREDS.appId ? '演示用户' : '应用账户';
}

function openSettings() {
  const appId = el('input', { class: 'input', value: store.creds.appId, required: true });
  const secret = el('input', { class: 'input', type: 'password', value: store.creds.secret, required: true });
  const refresh = el('button', { type: 'button', class: 'btn sm', id: 'btnTokenTop' }, '刷新 Token');
  const save = el('button', { class: 'btn primary', type: 'submit' }, '保存并连接');
  const body = el('form', { class: 'stack' },
    el('div', { class: 'row' }, el('span', { id: 'tokenPill' }), refresh),
    el('label', {}, '应用 ID', appId),
    el('label', {}, '应用密钥', secret),
    el('div', { class: 'small muted' }, '凭据保存在当前浏览器的本地存储中。请勿在共享设备上保存个人密钥。'),
    save);
  const modal = openModal({ title: '凭据设置', body });
  updateTokenPill();
  refresh.onclick = async () => {
    refresh.disabled = true;
    try {
      await auth(true);
      toast('Token 已刷新', 'ok');
    } catch (error) { toast(error.message, 'err'); }
    finally { refresh.disabled = false; }
  };
  body.onsubmit = async e => {
    e.preventDefault();
    if (!appId.value.trim()) return toast('请填写应用 ID', 'warn');
    const previous = store.creds;
    store.creds = { appId: appId.value.trim(), secret: secret.value };
    save.disabled = refresh.disabled = true;
    try {
      await auth(true);
      localStorage.setItem('kba_creds', JSON.stringify(store.creds));
      app.docs = app.tools = null;
      renderAccount();
      modal.close();
      toast('连接成功，凭据已保存', 'ok');
    } catch (error) {
      store.creds = previous;
      toast(error.message, 'err');
    } finally { save.disabled = refresh.disabled = false; }
  };
}

function help() {
  const tips = [
    ['开始提问', '选择推荐问题或输入自己的问题。按 Enter 发送，Shift + Enter 换行。生成过程中可以随时停止。'],
    ['添加资料', '点击回形针，将 PDF、DOCX、TXT 或 MD 文件上传至企业知识库。也可以在「知识库」中录入纯文本。'],
    ['核对答案', '点击回答下方的引用可查看原文和所在位置。在「检索设置」中调整检索的片段数量。'],
    ['查看历史', '本机只保存最近 50 条问题和耗时等运行信息。新建对话会清空当前显示。'],
    ['连接服务', '在侧栏底部的凭据设置中切换应用或刷新 Token。点击顶部的服务状态查看诊断信息。']
  ];
  openModal({ title: '使用帮助', body: el('div', { class: 'tips' },
    tips.map(([title, text]) => el('section', {}, el('strong', {}, title), el('p', {}, text)))) });
}

setNav(!mobile.matches);
mobile.addEventListener('change', () => setNav(!mobile.matches && expanded));
toggle.onclick = () => setNav(sidebar.inert);
$('#closeNav').onclick = $('.scrim').onclick = closeNav;
for (const link of $$('.sidebar a')) link.addEventListener('click', closeNav);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('dialog[open]') && !$('.scrim').hidden) closeNav();
});
$('#newChat').onclick = () => goChat();
$('#btnSettings').onclick = openSettings;
$('#showHistory').onclick = $('#recentHead').onclick = openHistory;
$('#help').onclick = help;
window.addEventListener('hashchange', route);
window.addEventListener('history-updated', renderRecent);
renderAccount();
renderRecent();
route();
if (!app.timers.length) refreshHealth();
setInterval(() => { if (!document.hidden && !app.timers.length) refreshHealth(); }, 15000);
setInterval(updateTokenPill, 20000);
