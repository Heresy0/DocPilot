import { button, Modal, tiny, tool } from '../../components/controls.ts';
import { find, html, render } from '../../components/html.ts';
import { icon } from '../../components/icons.ts';
import { context, openSource } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import type { Citation, ResultPage } from '../../types/analysis.ts';
import { topics } from '../../types/contracts.ts';
import { locationLabel, type Evidence } from '../../types/evidence.ts';
import { openDetail } from '../archive/detail.ts';

export function highlight(text: string, term: string) {
  if (!term) return html`${text}`;
  const literal = new RegExp(term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu');
  const chunks = [];
  let offset = 0;
  for (const match of text.matchAll(literal)) {
    chunks.push(text.slice(offset, match.index), html`<mark>${match[0]}</mark>`);
    offset = match.index + match[0].length;
  }
  return html`${chunks}${text.slice(offset)}`;
}
type Hit = Evidence & Partial<Pick<Citation,'citation'|'topic'|'role'>>;

export function reader(app: Workspace, root: HTMLElement, owner: AbortSignal, result: ResultPage) {
  const {data,search} = result;
  const hits: Hit[] = [...(data.analysis?.citations || [])];
  const overlay = matchMedia('(max-width:1180px)');
  let active = 0;
  let mobile: Modal | undefined;
  let excerpt: AbortController | undefined;
  let visible = !overlay.matches;
  const toggle = () => root.querySelector<HTMLButtonElement>('.panel-toggle');
  const aside = () => find(root,'.evidence');

  function select(index: number, pressed = true) {
    if (index < 0 || index >= hits.length || owner.aborted) return;
    active = index;
    visible = true;
    if (overlay.matches && !mobile) {
      const dialog = new Modal(owner, '原文证据', 'mobile-evidence');
      mobile = dialog;
      dialog.signal.addEventListener('abort', () => {
        mobile = undefined;
        if (!owner.aborted) hide();
      }, {once:true});
    }
    const target = mobile?.root || aside();
    excerpt?.abort();
    excerpt = new AbortController();
    const signal = AbortSignal.any([owner, excerpt.signal]);
    target.hidden = false;
    target.scrollTop = 0;
    const hit = hits[active];
    const text = hit.text || '';
    const parent = hit.citation && data.analysis?.parents?.[hit.citation];
    const format = hit.file_format || (hit.source_anchor?.kind === 'paragraph' || hit.source_anchor?.kind === 'table_row' ? 'docx' :
      hit.source_kind?.startsWith('pdf') ? 'pdf' : '');
    const title = hit.citation ? '引用 ' + hit.citation : '原文片段';
    const term = search.mode === 'full_text' ? search.question : '';
    const detail = () => openDetail(app, signal, hit.contract_id);
    render(target,html`<header class="evidence-head"><h2>${mobile ? title : '原文证据'}</h2>
      <div>${tool('left','上一条证据', () => select(active-1),'',active === 0)}
        <span aria-live="polite">${active+1} / ${hits.length}</span>
        ${tool('chevron','下一条证据', () => select(active+1),'',active+1 === hits.length)}
      </div>${!mobile && tool('close','收起原文证据', () => { hide(); toggle()?.focus(); })}</header>
      <div class="evidence-content">
        <div class="doc-line">${format ? html`<span class="file-type ${format}">${format.toUpperCase()}</span>` : icon('file',25)}
          <div>${tiny(hit.title, [hit.number, 'V' + hit.version, locationLabel(hit)].filter(Boolean).join(' · '))}</div>
        </div>
        <div class="paper">
          <div class="paper-heading"><span>${title}</span><span>${hit.source_kind === 'pdf_ocr' ? '已复核 OCR' : locationLabel(hit)}</span></div>
          ${hit.topic && html`<h3>${topics[hit.topic] || hit.topic}</h3>`}
          <p class="excerpt">${term ? highlight(text,term) : html`<mark>${text}</mark>`}</p>
          ${parent && parent.nearby?.length > 0 && html`<details><summary>相邻原文 · 非命中</summary>
            ${parent.nearby.map(source => html`<p>${source.text}</p>`)}</details>`}
          ${context(app, signal, hit)}
        </div>
        <div class="source-actions">
          ${button(html`${icon('external',15)}查看原件`, () => openSource(app, signal, hit))}
          ${button('合同详情',detail)}</div>
        <p class="hint">摘录供定位，请结合完整条款与生效版本核对。</p>
      </div>`);
    toggle()?.setAttribute('aria-expanded','true');
    for (const el of root.querySelectorAll<HTMLElement>('[data-ref]')) {
      el.setAttribute('aria-pressed',String(Number(el.dataset.ref) === index));
    }
    if (pressed && !mobile) target.focus({preventScroll:true});
  }

  function hide() {
    visible = false;
    excerpt?.abort();
    aside().hidden = true;
    aside().replaceChildren();
    toggle()?.setAttribute('aria-expanded','false');
    for (const el of root.querySelectorAll('[data-ref]')) el.setAttribute('aria-pressed','false');
  }
  function link(index: number, label?: string) {
    const hit = hits[index];
    if (!hit) return null;
    const name = hit.citation ? '引用 ' + hit.citation : '查看原文';
    const tip = `${name} · ${hit.title} · V${hit.version} · ${locationLabel(hit)}`;
    return button(label || hit.citation || locationLabel(hit), () => select(index), label || !hit.citation ? 'text-button excerpt-link' : 'citation',
      html`data-ref="${index}" title="${tip}" aria-label="${tip}" aria-pressed="false"`);
  }
  return {
    byId: (id: number) => link(hits.findIndex(hit => hit.citation === id)),
    source(hit: Evidence, topic?: string, label?: string) {
      let index = hits.findIndex(h => h.contract_id === hit.contract_id && h.version_id === hit.version_id &&
        h.chunk_id === hit.chunk_id && h.text === hit.text && (!topic || h.topic === topic));
      if (index < 0) index = hits.push({...hit,topic}) - 1;
      return link(index, label);
    },
    toggle: () => hits.length > 0 && button(html`${icon('panel',15)}原文证据`, () => select(active),
      'panel-toggle',html`aria-expanded="false"`),
    mount() {
      if (!hits.length) return;
      if (visible) select(0,false);
      overlay.addEventListener('change', () => {
        if (mobile) mobile.close();
        if (overlay.matches) hide();
        else if (!visible) select(active,false);
      }, {signal:owner});
    },
  };
}
export type Reader = ReturnType<typeof reader>;
