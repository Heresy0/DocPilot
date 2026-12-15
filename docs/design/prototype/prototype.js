// File-friendly prototype shell. All state is discarded on reload.
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
const btn = (action, label, cls = '', value = '', attrs = '') =>
  `<button type="button" class="${cls}" data-do="${action}" data-v="${esc(value)}" ${attrs}>${label}</button>`;
const tool = (action, name, label, value = '', cls = '') =>
  btn(action, icon(name), 'icon-button ' + cls, value, `title="${label}" aria-label="${label}"`);
const brand = '<img src="./assets/ribbon.svg" alt="" class="mark">';
const money = value => value == null ? '未填写' : '¥' + value.toLocaleString('zh-CN', {minimumFractionDigits:2});
const tiny = (title, detail) => `<strong>${title}</strong><small>${detail}</small>`;
const empty = (title, hint, action = '') => `<div class="empty">${icon('search',26)}<h3>${title}</h3><p>${hint}</p>${action}</div>`;
const select = (id, title, list, selected, cls = '') => `<select id="${id}" class="${cls}" name="${id}" aria-label="${title}">${
  list.map(([v, label]) => `<option value="${esc(v)}" ${v === selected ? 'selected' : ''}>${esc(label)}</option>`).join('')
}</select>`;
const libOptions = [['','全部合同库'], ...libraries.map(l => [l.id, l.name])];
const kindOptions = [['','全部类型'], ...kinds.map(t => [t,t])];
const titles = { home:['chat','智能分析'], result:['chat','智能分析'], archive:['folder','合同档案'],
  detail:['folder','合同档案'], tasks:['tasks','任务中心'], history:['history','最近分析'], admin:['settings','系统管理'] };
const S = {
  page:'home', lib:'', mode:'analysis', query:'', ids:[], pin:0, filters:{}, allow:{},
  result:null, historyScope:null, cite:0, evidence:true, collapsed:false, nav:false,
  archiveFilter:{}, pageNo:0, picked:new Set(), detailId:1, detailTab:'概览', taskStatus:'', taskLib:'',
  openJob:0, adminTab:'用户授权', folded:new Set()
};
const narrow = matchMedia('(max-width: 960px)');
const evidenceOverlay = matchMedia('(max-width: 1180px)');
let popupTrigger, messageTimer;

function toast(text) {
  clearTimeout(messageTimer);
  $('message').textContent = text;
  messageTimer = setTimeout(() => { $('message').textContent = ''; }, 3400);
}
function closePopup(restore = false) {
  $('popup').hidden = true;
  $('popup').replaceChildren();
  if (popupTrigger) {
    popupTrigger.setAttribute('aria-expanded', 'false');
    if (restore) popupTrigger.focus();
  }
  popupTrigger = null;
}
function menu(trigger, html) {
  if (trigger === popupTrigger) return closePopup(true);
  closePopup();
  popupTrigger = trigger;
  trigger.setAttribute('aria-expanded', 'true');
  const box = $('popup');
  box.innerHTML = html;
  box.hidden = false;
  const r = trigger.getBoundingClientRect();
  const x = Math.max(8, Math.min(r.left, innerWidth - box.offsetWidth - 8));
  const y = r.bottom + box.offsetHeight + 14 > innerHeight ? r.top - box.offsetHeight - 6 : r.bottom + 6;
  box.style.left = x + 'px';
  box.style.top = Math.max(8, y) + 'px';
  box.querySelector('button')?.focus({preventScroll:true});
}
function dialog(title, html, cls = '', second = false) {
  const d = $(second ? 'overlay' : 'layer');
  closePopup();
  d.className = cls;
  d.innerHTML = `<header class="dialog-header"><h2 id="${d.id}-title" tabindex="-1">${title}</h2>${cls.includes('detail')?'<span class="demo-tag">合成数据</span>':''}${tool('dismiss','close','关闭')}</header>${html}`;
  if (!d.open) d.showModal();
  d.scrollTop = 0;
  d.querySelector('.dialog-header h2').focus({preventScroll:true});
}
function dismiss() {
  const d = $('overlay').open ? $('overlay') : $('layer');
  if (d.open) d.close();
}
function controls(label, action, value = '') {
  return `<footer class="actions">${btn('dismiss','取消','button')}${btn(action,label,'button primary',value)}</footer>`;
}
function toggleNav(open) {
  S.nav = narrow.matches && open;
  $('app').classList.toggle('show-nav', S.nav);
  $('nav-shade').hidden = !S.nav;
  $('workspace').inert = S.nav;
  $('sidebar').inert = narrow.matches && !S.nav;
  $('sidebar').querySelector('.mobile-only')?.setAttribute('aria-expanded', String(S.nav));
  if (S.nav) $('sidebar').querySelector('button')?.focus();
}
function sidebar() {
  const item = (slug, extra='') => {
    const [name, label] = titles[slug];
    const active = slug === ({result:'home',detail:'archive'}[S.page] || S.page);
    return btn('page',icon(name,19)+`<span>${label}</span>`,'nav-item '+(active?'active ':'')+extra,
      slug,`title="${label}" aria-label="${label}" ${active?'aria-current="page"':''}`);
  };
  const sub = (name, rows, more='') => `<section class="nav-section">
    <div class="nav-heading">${btn('fold', name+icon(S.folded.has(name)?'chevron':'down',13),'',name,
      `aria-expanded="${!S.folded.has(name)}"`)}${more}</div>${S.folded.has(name)?'':rows}</section>`;
  $('sidebar').innerHTML = `
    <div class="brand-row">
      ${btn('new',brand+'<span>DocPilot</span>','brand','','aria-label="DocPilot 首页"')}
      ${tool('collapse','panel',S.collapsed?'展开侧栏':'收起侧栏','','desktop-only')}
      ${tool('nav','close','关闭菜单','','mobile-only')}
    </div>
    ${btn('new',icon('plus',19)+'<span>新建分析</span>','new-analysis','','title="新建分析" aria-label="新建分析"')}
    <div class="nav-scroll">
      <nav aria-label="主导航">${item('home')}${item('archive')}${item('tasks')}</nav>
      ${sub('我的合同库', libraries.map(l => btn('library',icon('book',17)+`<span>${l.name}</span>`,
        'nav-sub '+(S.lib === l.id?'selected':''), l.id, `title="${l.name} · ${l.role}"`)).join(''))}
      ${sub('最近分析', traces.slice(0,3).map((t,i) => btn('trace',`<span>${t.label}</span>`,'nav-sub recent',i)).join(''),
        tool('page','history','全部分析记录','history'))}
    </div>
    <div class="sidebar-foot">${item('admin')}
      ${btn('account',`<span class="avatar">林</span><span>${myName}</span>${icon('dots',17)}`,'account','','aria-label="当前账号"')}
    </div>`;
  $('app').classList.toggle('rail', S.collapsed && !narrow.matches);
}
function topbar() {
  const [name, title] = titles[S.page];
  $('bar').innerHTML = `<div class="bar-title">${tool('nav','menu','打开菜单','','mobile-only')}
    <span class="page-icon">${icon(name,20)}</span><h1>${title}</h1>
    ${S.page==='result'?'<span class="crumb">'+icon('chevron',14)+'分析结果</span>':''}</div>
    <div class="bar-end">${btn('about','<i></i>合成数据','demo-tag','','aria-label="合成数据说明"')}
    ${tool('about','help','使用帮助')}</div>`;
  document.title = 'DocPilot · '+title+' · 合成数据预览';
}
function render() {
  closePopup();
  toggleNav(false);
  sidebar();
  topbar();
  const page = S.page;
  $('main').className = page;
  $('main').innerHTML = ({home:homeView, result:resultView, archive:archiveView, tasks:taskView,
    history:historyView, admin:adminView})[page]();
  if (page==='archive') syncPicked();
  $('main').scrollTop = 0;
  $('main').focus({preventScroll:true});
}
function go(page, replace = false) {
  if ($('overlay').open) $('overlay').close();
  if ($('layer').open) $('layer').close();
  S.allow = {};
  S.query = '';
  S.page = page;
  if (page==='tasks') S.taskLib=S.lib;
  const hash = '#'+page;
  if (location.hash !== hash) history[replace ? 'replaceState':'pushState']({},'',hash);
  render();
}
function changeLibrary(lib) {
  if (S.lib===lib) return;
  Object.assign(S,{lib,taskLib:lib,pageNo:0,openJob:0,filters:{},ids:[],pin:0,
    result:null,historyScope:null,allow:{},query:'',mode:'analysis'});
  S.picked.clear();
}
function fresh(lib = '') {
  changeLibrary(lib);
  Object.assign(S,{ lib, filters:{}, ids:[], pin:0, mode:'analysis', result:null, historyScope:null });
  go('home');
}
function route() {
  const hash = location.hash.slice(1);
  const special = {consent:'home', versions:'detail', evidence:'result'};
  const dest = Object.hasOwn(special,hash)?special[hash]:Object.hasOwn(titles,hash)?hash:'home';
  S.allow = {};
  S.query = '';
  if ($('overlay').open) $('overlay').close();
  if ($('layer').open) $('layer').close();
  if (dest==='result' && !S.result) {
    if (!document.querySelector('main[class]')) {
      if (hash==='evidence') history.replaceState({},'','#result');
      example();
      if (hash==='evidence' && evidenceOverlay.matches) toggleEvidence(true);
      return;
    }
    return go('home',true);
  }
  S.page = dest==='detail'?'archive':dest;
  render();
  if (dest==='detail') showDetail(1);
  if (hash==='versions') showDiff(record(1));
  if (hash==='consent') consentDialog();
  if (hash==='evidence' && evidenceOverlay.matches) toggleEvidence(true);
}
function about() {
  dialog('DocPilot 设计预览',`<div class="dialog-content help">
    <p>所有合同、账号和任务均为合成数据。原型离线运行，刷新后恢复初始状态。请勿输入真实合同信息。</p>
    <h3>试用分析</h3><p>打开示例结果，点击编号对照原文，再追问“续约条件呢？”或“解除条件呢？”。也可以切换到精确原文，检索“发票”。</p>
    <h3>核对版本</h3><p>打开第一份合同查看版本差异，或在任务中心展开失败原因与 OCR 复核。</p>
    <p class="note">只演示现有界面流程。没有连接服务器，不读取上传文件，不发送问题，不调用模型。</p>
    </div><footer class="actions">${btn('dismiss','关闭','button')}${btn('example','打开分析示例','button primary')}</footer>`);
}
function shellAction(action, value, trigger) {
  switch (action) {
    case 'new': fresh(); $('question')?.focus(); break;
    case 'page':
      if (value==='home' && !S.result && S.page==='home') { toggleNav(false); $('question').focus(); break; }
      if (value==='home' && S.result) go('result');
      else go(value);
      break;
    case 'collapse':
      S.collapsed = !S.collapsed;
      sidebar();
      $('sidebar').querySelector('.desktop-only').focus();
      break;
    case 'nav':
      toggleNav(!S.nav);
      if (!S.nav) $('bar').querySelector('.mobile-only').focus();
      break;
    case 'fold':
      if (S.folded.has(value)) S.folded.delete(value); else S.folded.add(value);
      sidebar();
      $('sidebar').querySelector(`[data-v="${value}"]`)?.focus();
      break;
    case 'library':
      changeLibrary(S.lib===value?'':value);
      S.picked.clear(); S.pageNo = 0; S.archiveFilter = {};
      if (S.page==='archive') go('archive');
      else if (S.page==='tasks') { S.taskLib = S.lib; go('tasks'); }
      else fresh(S.lib);
      break;
    case 'account':
      dialog('当前账号',`<div class="dialog-content"><h3>${myName} · 演示账号</h3>
        ${libraries.map(l=>`<div class="pair"><span>${l.name}</span>${l.role}</div>`).join('')}
        <p class="note">离线预览未连接企业登录。正式版从这里安全退出。</p></div>
        <footer class="actions">${btn('dismiss','关闭','button')}</footer>`);
      break;
    case 'about': about(); break;
    case 'dismiss': dismiss(); break;
    default: return false;
  }
  return true;
}
document.addEventListener('click', e => {
  const target = e.target.closest('[data-do]');
  if (popupTrigger && !popupTrigger.contains(e.target)) closePopup();
  if (!target) return;
  const {do:action, v:value} = target.dataset;
  if (!shellAction(action,value,target) && !analysisAction(action,value,target))
    recordsAction(action,value,target);
});
document.addEventListener('input', e => {
  if (e.target.id==='question') {
    S.query = e.target.value;
    S.allow = {};
    updateConsent();
    e.target.style.height = 'auto';
    e.target.style.height = e.target.scrollHeight+'px';
  }
});
document.addEventListener('keydown', e => {
  if (e.key==='Escape' && popupTrigger) {
    e.preventDefault();
    closePopup(true);
  } else if (e.key==='Escape' && !document.querySelector('dialog[open]')) {
    if (S.nav) {
      toggleNav(false);
      $('bar').querySelector('.mobile-only').focus();
    } else if (S.page==='result' && S.evidence) toggleEvidence(false);
  }
  if (e.key==='Enter' && e.target.id==='question' && !e.shiftKey && !e.isComposing && e.keyCode!==229) {
    e.preventDefault();
    submitQuery();
  }
  if (e.key==='Tab' && S.nav && !document.querySelector('dialog[open]')) {
    const stops = [...$('sidebar').querySelectorAll('button')].filter(n => n.offsetWidth);
    if (e.shiftKey && e.target===stops[0]) { e.preventDefault(); stops.at(-1).focus(); }
    else if (!e.shiftKey && e.target===stops.at(-1)) { e.preventDefault(); stops[0].focus(); }
  }
});
document.addEventListener('focusin', e => {
  if (popupTrigger && !popupTrigger.contains(e.target) && !$('popup').contains(e.target)) closePopup();
});
document.addEventListener('submit', e => {
  e.preventDefault();
  if (e.target.id==='composer') submitQuery();
  else if (e.target.id==='filter-form') saveFilters();
  else recordSubmit(e.target);
});
document.addEventListener('change', e => recordChange(e.target));
for (const d of document.querySelectorAll('dialog')) {
  d.addEventListener('click', e => {
    if (e.target!==d) return;
    const r = d.getBoundingClientRect();
    if (e.clientY<r.top || e.clientY>r.bottom || e.clientX<r.left || e.clientX>r.right) d.close();
  });
  d.addEventListener('close', () => {
    if (d.open) return;
    if (d.id==='layer' && d.classList.contains('mobile-evidence')) {
      S.evidence=false;
      document.querySelectorAll('.citation').forEach(n=>n.setAttribute('aria-pressed','false'));
    }
    if (d.id==='layer' && d.classList.contains('detail') && ['#detail','#versions'].includes(location.hash))
      history.replaceState({},'','#archive');
    if (d.id==='layer' && location.hash==='#consent') history.replaceState({},'','#home');
    if (d.id==='overlay' && location.hash==='#versions') history.replaceState({},'','#detail');
    d.replaceChildren();
  });
}
window.addEventListener('popstate', route);
window.addEventListener('resize', () => closePopup());
narrow.addEventListener('change', () => {toggleNav(false);sidebar();});
evidenceOverlay.addEventListener('change', () => {
  if ($('layer').classList.contains('mobile-evidence')) $('layer').close();
  if (S.page==='result') { S.evidence = !evidenceOverlay.matches; updateResult(); }
});
route();
