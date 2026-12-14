import { Client, type Config } from '../api/client.ts';
import { type AuthSession } from '../auth/session.ts';
import { brand, button, empty, failure, loading, Modal, Region, tool, when } from '../components/controls.ts';
import { find, html, on, render, type Content } from '../components/html.ts';
import { icon } from '../components/icons.ts';
import { roles, traceTitle, type HistoryPage, type Library, type Scope, type Trace } from '../types/contracts.ts';

const titles = {
  home: ['chat', '智能分析'], archive: ['folder', '合同档案'], tasks: ['tasks', '任务中心'],
  history: ['history', '最近分析'], admin: ['settings', '系统管理'],
} as const;
export type PageName = keyof typeof titles;
export type Destination = { scope?: Scope; trace?: Trace; contract?: string };
export type Routes = Partial<Record<PageName, (app: Workspace, page: Region, dest: Destination) => void>>;

export function checkedLibraries(data: Library[]) {
  if (!Array.isArray(data) || !data.every(lib => lib && typeof lib.id === 'string' && lib.id &&
    typeof lib.name === 'string' && Object.hasOwn(roles, lib.permission))) throw new Error('合同库响应无效');
  return data;
}

export class Workspace {
  readonly api: Client;
  readonly config: Config;
  readonly root: HTMLElement;
  readonly signal: AbortSignal;
  readonly auth: AuthSession;
  private readonly life = new AbortController();
  private readonly routes: Routes;
  private readonly signedOut: (reason: string) => void;
  private readonly narrow = matchMedia('(max-width: 960px)');
  private current = new AbortController();
  private recentRequest?: AbortController;
  private folded = new Set<string>();
  private recent: Trace[] = [];
  private recentError = false;
  private collapsed = false;
  private messageTimer?: number;
  private pageName: PageName = 'home';
  libraries: Library[] = [];
  library = '';

  constructor(root: HTMLElement, config: Config, auth: AuthSession, routes: Routes, signedOut: (reason: string) => void) {
    this.root = root;
    this.config = config;
    this.signal = this.life.signal;
    this.auth = auth;
    this.routes = routes;
    this.signedOut = signedOut;
    this.api = new Client(auth, this.signal, () => this.end('登录已过期，请重新登录。'));
    this.narrow.addEventListener('change', () => this.nav(false), { signal: this.signal });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && this.root.querySelector('.show-nav') && !document.querySelector('dialog[open]')) {
        this.nav(false);
        this.root.querySelector<HTMLElement>('#bar .mobile-only')?.focus();
      }
    }, { signal: this.signal });
    this.start();
  }

  canEdit(id: string) {
    const role = this.libraries.find(lib => lib.id === id)?.permission;
    return role === 'editor' || role === 'admin';
  }
  get editors() { return this.libraries.filter(lib => this.canEdit(lib.id)); }
  get name() { return this.libraries.find(lib => lib.id === this.library)?.name || '全部合同库'; }
  get choices(): [string,string][] {
    return [['', '全部合同库'], ...this.libraries.map<[string,string]>(l => [l.id, l.name])];
  }
  private end(reason: string) {
    this.life.abort();
    this.current.abort();
    this.recent = [];
    this.libraries = [];
    window.clearTimeout(this.messageTimer);
    this.signedOut(reason);
  }
  private logout() {
    this.end('');
    this.auth.logout();
  }
  private start() {
    this.current.abort();
    this.recentRequest?.abort();
    this.library = '';
    this.libraries = [];
    this.recent = [];
    this.api.onDenied = undefined;
    const section = (content: Content) => render(this.root, html`<main class="gate" id="main"><div>
      <div class="brand">${brand} DocPilot</div>${content}
      ${button('退出登录', () => this.logout(), 'text-button')}</div></main>`);
    section(loading('正在确认合同库权限…'));
    this.api.get<Library[]>('/api/contract-libraries', this.signal).then(data => {
      if (this.signal.aborted) return;
      this.libraries = checkedLibraries(data);
      if (!this.libraries.length) {
        section(empty('暂无可访问的合同库', '请联系管理员为当前账号分配合同库权限。',
          button('刷新权限', () => this.start())));
        return;
      }
      render(this.root, html`<div id="app">
        <aside id="sidebar" aria-label="工作区导航"></aside>
        <button type="button" id="nav-shade" tabindex="-1" ${on('click', () => this.nav(false))} aria-label="关闭导航" hidden></button>
        <div id="workspace"><header id="bar"></header><main id="main" tabindex="-1"></main></div>
        </div><div id="message" role="status" aria-live="polite"></div>`);
      this.api.onDenied = error => {
        this.current.abort();
        this.recentRequest?.abort();
        this.recent = [];
        this.libraries = [];
        section(failure(error, () => this.start()));
      };
      this.go('home');
      this.refreshRecent();
    }).catch(error => {
      if (!this.signal.aborted) section(failure(error, () => this.start()));
    });
  }

  refreshRecent() {
    this.recentRequest?.abort();
    this.recentRequest = new AbortController();
    const signal = this.recentRequest.signal;
    this.api.get<HistoryPage>('/api/contract-query-traces?limit=3', signal).then(data => {
      if (signal.aborted) return;
      this.recent = data.items;
      this.recentError = false;
      this.sidebar();
    }).catch(() => {
      if (signal.aborted || this.signal.aborted) return;
      this.recent = [];
      this.recentError = true;
      this.sidebar();
    });
  }
  go(page: PageName, destination: Destination = {}) {
    if (this.signal.aborted || (page === 'admin' && !this.editors.length)) return;
    this.current.abort();
    this.current = new AbortController();
    this.pageName = page;
    this.sidebar();
    this.bar();
    this.nav(false);
    const main = find(this.root, '#main');
    main.scrollTop = 0;
    main.className = page;
    main.replaceChildren();
    main.focus({ preventScroll: true });
    const view = new Region(main, AbortSignal.any([this.signal, this.current.signal]));
    const route = this.routes[page];
    if (route) route(this, view, destination);
    else view.show(empty(titles[page][1], this.name));
  }
  changeLibrary(id: string) {
    if (id && !this.libraries.some(lib => lib.id === id)) return;
    this.library = id;
    this.sidebar();
  }
  notify(text: string) {
    const el = this.root.querySelector('#message');
    if (!el) return;
    el.textContent = text;
    window.clearTimeout(this.messageTimer);
    this.messageTimer = window.setTimeout(() => { el.textContent = ''; }, 3900);
  }
  private account() {
    const dialog = new Modal(this.current.signal, '当前账号');
    dialog.content(html`<div class="section-title"><h3>${this.auth.name}</h3>
      ${button('退出登录', () => this.logout(), 'button')}</div>
      ${this.libraries.map(l => html`<div class="pair"><span>${l.name}</span><small>${roles[l.permission]}</small></div>`)}
      ${button('重新读取合同库和权限', () => this.start(), 'text-button')}`);
  }
  private help() {
    new Modal(this.current.signal, '使用帮助').content(html`<div class="help stack">
      <section><h3>分析与检索</h3>可按付款期限、违约责任、续约和解除等主题查询。精确原文检索用于寻找连续文字。金额按币种分别汇总。</section>
      <section><h3>核对证据</h3>选择引文编号可查看来源、版本和上下文。缺少证据时，请核对合同原件。追问只使用上一页结果中的合同。</section>
      <section><h3>档案与任务</h3>进入合同档案可按编号定位记录。解析、索引或扫描件复核进度在任务中心查看。仅发布成功的版本可检索。</section>
      <section><h3>登录与权限</h3>仅显示当前账号有权读取的合同库。刷新页面后需要重新登录。可在左下角账号菜单刷新权限或退出。</section>
    </div>`);
  }
  nav(open: boolean) {
    const app = this.root.querySelector('#app');
    if (!app) return;
    const show = open && this.narrow.matches;
    app.classList.toggle('show-nav', show);
    app.classList.toggle('rail', this.collapsed && !this.narrow.matches);
    find(app, '#nav-shade').hidden = !show;
    find(app, '#workspace').inert = show;
    find(app, '#sidebar').inert = this.narrow.matches && !show;
    app.querySelector('.bar-title button')?.setAttribute('aria-expanded', String(show));
    if (show) find(app, '#sidebar button').focus();
  }
  bar(crumb = '') {
    const [name, title] = titles[this.pageName];
    render(find(this.root, '#bar'), html`<div class="bar-title">
      ${tool('menu', '打开菜单', () => this.nav(true), 'mobile-only')}
      <span class="page-icon">${icon(name, 20)}</span><h1>${title}</h1>
      ${crumb && html`<span class="crumb">${icon('chevron', 14)}${crumb}</span>`}</div>
      <div class="bar-end">${tool('help', '使用帮助', () => this.help())}</div>`);
    document.title = 'DocPilot · ' + title;
  }

  sidebar() {
    const side = find(this.root, '#sidebar');
    const scroll = side.querySelector('.nav-scroll')?.scrollTop || 0;
    const item = (slug: PageName) => {
      const [name, label] = titles[slug];
      const active = slug === this.pageName;
      return button(html`${icon(name, 19)}<span>${label}</span>`, () => this.go(slug), 'nav-item ' + (active ? 'active' : ''),
        html`title="${label}" aria-label="${label}" ${active && html`aria-current="page"`}`);
    };
    const group = (name: string, rows: Content, more?: Content) => {
      const closed = this.folded.has(name);
      return html`<section class="nav-section"><div class="nav-heading">
        ${button(html`${name}${icon(closed ? 'chevron' : 'down', 13)}`, () => {
          if (closed) this.folded.delete(name); else this.folded.add(name);
          this.sidebar();
          side.querySelector<HTMLElement>(`[aria-label="${name}"]`)?.focus();
        }, '', html`aria-label="${name}" aria-expanded="${String(!closed)}"`)}
        ${more}</div>${!closed && rows}</section>`;
    };
    const home = () => this.go('home');
    render(side, html`<div class="brand-row">
      ${button(html`${brand}<span>DocPilot</span>`, home, 'brand', html`aria-label="DocPilot 首页"`)}
      ${tool('panel', this.collapsed ? '展开侧栏' : '收起侧栏', () => {
        this.collapsed = !this.collapsed;
        this.nav(false);
        this.sidebar();
        find(side, '.desktop-only').focus();
      }, 'desktop-only')}
      ${tool('close', '关闭菜单', () => { this.nav(false); find(this.root, '#bar .mobile-only').focus(); }, 'mobile-only')}
      </div>
      ${button(html`${icon('plus', 19)}<span>新建分析</span>`, home, 'new-analysis', html`title="新建分析" aria-label="新建分析"`)}
      <div class="nav-scroll"><nav aria-label="主导航">${item('home')}${item('archive')}${item('tasks')}
      ${button(icon('history', 19), () => this.go('history'), 'nav-item rail-only', html`aria-label="全部分析记录" title="全部分析记录"`)}</nav>
      ${group('我的合同库', this.libraries.map(l => button(html`${icon('book', 17)}<span>${l.name}</span>`, () => {
        this.library = l.id;
        this.go(['history','admin'].includes(this.pageName) ? 'home' : this.pageName);
      }, 'nav-sub ' + (this.library === l.id ? 'selected' : ''), html`title="${l.name} · ${roles[l.permission]}"`)))}
      ${group('最近分析', this.recentError ? button('重新读取', () => this.refreshRecent(), 'nav-sub') :
        this.recent.length ? this.recent.map(t => button(html`<span>${traceTitle(t)}</span>`,
          () => this.go('history', { trace: t }), 'nav-sub recent', html`title="${traceTitle(t)} · ${when(t.created_at)}"`)) :
          html`<small class="nav-hint">暂无记录</small>`, tool('history', '全部分析记录', () => this.go('history')))}
      </div>
      <div class="sidebar-foot">${this.editors.length > 0 && item('admin')}
      ${button(html`<span class="avatar">${Array.from(this.auth.name)[0]}</span><span>${this.auth.name}</span>${icon('dots', 17)}`,
        () => this.account(), 'account', html`aria-label="当前账号" title="${this.auth.name}"`)}</div>`);
    find(side, '.nav-scroll').scrollTop = scroll;
  }
}
