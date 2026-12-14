import { brand, button, Modal, tiny } from '../../components/controls.ts';
import { filtersDialog } from '../../components/filters.ts';
import { find, html, on, render, type Markup } from '../../components/html.ts';
import { icon, type Icon } from '../../components/icons.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import type { Grants, Mode, Search } from '../../types/analysis.ts';
import type { Scope } from '../../types/contracts.ts';
import { picker } from './picker.ts';

const modes = {
  analysis: ['magic', '智能分析', '比较条款、统计金额并在结果中追问'],
  comparison: ['layers', '合同检索', '查找合同、条款和原文'],
  full_text: ['search', '精确原文', '查找原文中连续的字词'],
} as const;
const choice = (name: Icon, label: string, active: boolean, action: () => void, detail?: string) =>
  button(html`${icon(name, 17)}<span>${label}${detail && html`<small>${detail}</small>`}</span>${active && icon('check',16)}`,
    action, 'choice ' + (active ? 'selected' : ''), html`aria-pressed="${String(active)}"`);

function menu(owner: AbortSignal, event: MouseEvent, content: (close: () => void) => Markup) {
  const anchor = event.currentTarget as HTMLElement;
  const popup = document.createElement('div');
  popup.id = 'popup';
  popup.popover = 'auto';
  const close = () => {
    popup.remove();
    anchor.setAttribute('aria-expanded','false');
    owner.removeEventListener('abort',close);
  };
  owner.addEventListener('abort',close, { once:true });
  popup.addEventListener('toggle', () => { if (!popup.matches(':popover-open')) close(); });
  render(popup, content(close));
  document.body.append(popup);
  anchor.setAttribute('aria-expanded','true');
  popup.showPopover();
  const pos = anchor.getBoundingClientRect();
  popup.style.left = Math.max(8, Math.min(pos.left, innerWidth - popup.offsetWidth - 8)) + 'px';
  popup.style.top = Math.max(8, pos.bottom + popup.offsetHeight + 14 > innerHeight ?
    pos.top - popup.offsetHeight - 6 : pos.bottom + 6) + 'px';
  find(popup, 'button').focus({ preventScroll:true });
}

function permissions(app: Workspace, owner: AbortSignal, grants: Grants, save: (grants: Grants) => void) {
  const modal = new Modal(owner, '本次模型授权');
  const cloud = app.config.analysis_provider === 'qwen';
  modal.form(html`${cloud && html`<label class="check-line"><input type="checkbox" name="plan" autocomplete="off" ${grants.plan && 'checked'}>
    <span>${tiny('Qwen 主题解析','检索前会向阿里云百炼发送本次问题，即使没有命中。问题可能含公司名称。')}</span></label>`}
    <label class="check-line"><input type="checkbox" name="summary" autocomplete="off" ${grants.summary && 'checked'}>
      <span>${cloud ? tiny('Qwen 模型归纳','向阿里云百炼发送本次问题、候选原句、引用编号及可比较的已复核期限。原句可能包含名称和金额。') :
        tiny('本机模型选句','使用已配置的本机模型从检索结果中选取原句。')}</span></label>
    <p class="hint">${cloud && '两项独立，云端调用可能产生费用。'}仅用于本次提交。修改问题或范围、翻页和追问时均会清空。</p>`,
  '确认本次选择', async data => {
    modal.close();
    save({plan:cloud && data.has('plan'),summary:data.has('summary')});
  });
}

export type Run = (search: Search, grants: Grants) => void;
export function composer(app: Workspace, owner: AbortSignal, root: HTMLElement, initial: Scope, run: Run,
  draft = '', follow = false, error = '') {
  let scope = { ...initial };
  let mode = scope.mode || 'analysis';
  let grants: Grants = {};
  const cloud = app.config.analysis_provider === 'qwen';
  const available = cloud || app.config.analysis_provider === 'local';
  const scopeLabel = () => scope.previous ? `${follow ? '本页' : '历史追问 · '} ${scope.previous.count} 份合同` :
    scope.contracts?.length === 1 ? scope.contracts[0].number + (scope.version ? ' · V' + scope.version.number : '') :
    scope.contracts?.length ? '已选 ' + scope.contracts.length + ' 份合同' : app.name;
  const field = () => find<HTMLTextAreaElement>(root, '#question');
  const setGrants = (next: Grants = {}) => {
    grants = next;
    const btn = root.querySelector<HTMLElement>('.consent-button');
    if (!btn) return;
    const count = Number(!!grants.plan) + Number(!!grants.summary);
    btn.classList.toggle('tinted', count > 0);
    btn.title = count ? '本次已选择 ' + count + ' 项授权' : '本次模型授权';
    render(btn, html`${icon('shield',17)}<span>模型授权</span>${count ? ' ' + count : ''}`);
  };
  function change(next: Scope, library = app.library) {
    draft = field().value;
    grants = {};
    error = '';
    scope = next;
    mode = next.mode || mode;
    if (app.library !== library) app.changeLibrary(library);
    draw();
    field().focus();
  }
  function chooseMode(e: MouseEvent) {
    menu(owner, e, close => html`${(Object.keys(modes) as Mode[]).map(key => {
      const [name,label,detail] = modes[key];
      return choice(name, label, key === mode, () => { close(); change({...scope,mode:key}); }, detail);
    })}`);
  }
  function chooseScope(e: MouseEvent) {
    menu(owner,e,close => html`${app.choices.map(([id,label]) => choice('book',label,!scope.contracts && id === app.library, () => {
      close(); change({mode}, id);
    }))}<hr>${choice('file','指定合同',!!scope.contracts, () => {
      close();
      picker(app, owner, scope.contracts || [], rows => change({...scope,version:undefined,contracts:rows.length ? rows : undefined}));
    })}`);
  }
  function examples() {
    const modal = new Modal(owner,'分析示例');
    const questions = ['比较合同的付款期限和违约责任', '哪些合同约定了自动续约？', '统计采购合同的金额'];
    modal.content(html`<p class="hint">选择后填入问题，可编辑后提交。</p>${questions.map(q =>
      button(q, () => { modal.close(); field().value = q; change({...scope, mode:'analysis'}); }, 'row-button'))}`);
  }
  function submit(event: SubmitEvent) {
    event.preventDefault();
    const text = field().value.trim();
    const once = grants;
    setGrants();
    if (!text) {
      find(root, '[role=alert]').textContent = '请先输入合同问题。';
      field().focus();
      return;
    }
    run({question:text,mode,scope:{...scope,mode}, library:scope.previous ? '' : app.library, label:scopeLabel()}, once);
  }
  function resize() {
    const input = field();
    input.style.height = 'auto';
    input.style.height = input.scrollHeight + 'px';
  }
  function draw() {
    const [name,label] = modes[mode];
    const count = Object.keys(scope.filters || {}).length;
    const range = scopeLabel();
    const placeholder = scope.previous ? follow ? '在本页合同中继续追问…' : '在历史记录的版本范围内追问…' :
      mode === 'full_text' ? '输入原文中的连续字词…' : '输入问题，查询或比较合同条款…';
    const form = html`<form id="composer" class="composer ${follow ? 'follow' : ''}" autocomplete="off" ${on('submit',submit)}>
      <label class="sr" for="question">${follow ? '继续追问' : '输入合同问题'}</label>
      <textarea id="question" rows="${follow ? 1 : 2}" placeholder="${placeholder}" maxlength="600" required
        ${on('input', () => { setGrants(); find(root,'[role=alert]').textContent = ''; resize(); })}
        ${on('keydown', event => {
          if (!event.isComposing && event.keyCode !== 229 && event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            field().form?.requestSubmit();
          }
        })}>${draft}</textarea>
      <div class="composer-tools"><div>${scope.previous
        ? html`<span class="fixed-scope">${icon(follow ? 'layers' : 'history',16)}${range}</span>`
        : html`${button(html`${icon(name,17)}<span>${label}</span>${icon('down',14)}`,chooseMode,'mode-button',html`aria-expanded="false"`)}
          ${button(html`${icon('layers',17)}<span title="${range}">${range}</span>${icon('down',14)}`,chooseScope,'scope-button',html`aria-expanded="false"`)}
          ${button(html`${icon('filter',17)}<span>筛选</span>${count ? ' ' + count : ''}`,
            () => filtersDialog(owner, scope.filters || {}, filters => change({...scope,filters})),
            'filters-button ' + (count ? 'tinted' : ''),html`aria-label="高级筛选" title="高级筛选"`)}`}</div>
        <div>${mode === 'analysis' && available && button('', () => permissions(app,owner,grants,setGrants),
          'consent-button',html`aria-label="模型授权"`)}
          <button class="send" type="submit" aria-label="${follow ? '提交追问' : '提交查询'}" title="发送 · Enter">${icon('up',21)}</button>
        </div></div></form>
        <div class="form-error" role="alert">${error}</div>`;
    render(root, follow ? form : html`<section class="welcome" aria-label="新建分析">
      <div class="ask">${brand}<h2>Ask DocPilot</h2></div>
      ${form}<div class="below-composer">${scope.previous ? button('退出追问', () => app.go('home'),'example-link') :
        button(html`查看分析示例${icon('arrow',15)}`, examples, 'example-link')}</div></section>`);
    setGrants();
    resize();
  }
  draw();
}
