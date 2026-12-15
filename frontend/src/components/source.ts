import { invalid, message, query } from '../api/client.ts';
import type { Workspace } from '../layouts/workspace.ts';
import { versionPath, type Page } from '../types/contracts.ts';
import { locationLabel, termFields, type Evidence, type Terms } from '../types/evidence.ts';
import { button, Modal } from './controls.ts';
import { find, html, on, render } from './html.ts';
import { icon } from './icons.ts';

const docx = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
export function openSource(app: Workspace, owner: AbortSignal, hit: Evidence) {
  const modal = new Modal(owner, `${hit.title} · V${hit.version}`, 'large source-view');
  const path = versionPath(hit.contract_id, hit.version_id) + '/file';
  void modal.load(async signal => {
    const blob = await app.api.file(path, signal);
    if (!['application/pdf',docx].includes(blob.type) || !blob.size) invalid('原件不存在或格式不受支持。');
    return blob;
  }, (blob, signal) => {
    const url = URL.createObjectURL(blob);
    const pdf = blob.type === 'application/pdf';
    const filename = hit.filename || hit.title + (pdf ? '.pdf' : '.docx');
    const src = url + (hit.page && Number.isInteger(hit.page) && hit.page > 0 ? '#page=' + hit.page : '');
    signal.addEventListener('abort', () => {
      modal.root.querySelector('iframe')?.removeAttribute('src');
      modal.root.replaceChildren();
      URL.revokeObjectURL(url);
    }, { once: true });
    modal.content(html`<div class="inline-actions">
        <span class="muted push-left">${locationLabel(hit)}${hit.source_kind === 'pdf_ocr' && ' · OCR 已复核'}</span>
        ${pdf && html`<a class="text-button" href="${src}" target="_blank" rel="noopener noreferrer">新标签打开 PDF ${icon('external', 14)}</a>`}
        <a class="button" href="${url}" download="${filename}">${icon('download',16)}下载${pdf ? ' PDF' : ' DOCX'} 原件</a>
      </div>
      ${hit.text && html`<blockquote>${hit.text}</blockquote>`}
      ${pdf ? html`<iframe title="原件预览" src="${src}"></iframe>` :
        html`<p class="note">下载原件后，可在文档中按段落或表格位置核对。</p>`}`);
  });
}

export const sourceButton = (app: Workspace, owner: AbortSignal, hit: Evidence, label = '查看原件') =>
  button(label, () => openSource(app, owner, hit), 'text-button');
export function clauseFields(terms: Terms) {
  const pairs = termFields(terms);
  return pairs.length ? html`<dl class="fields-data">${pairs.map(([name,value]) =>
    html`<div><dt>${name}</dt><dd>${value}</dd></div>`)}</dl>` : null;
}
interface ContextPage extends Page<{text:string; matched:boolean}> { count: number }
export function context(app: Workspace, owner: AbortSignal, hit: Evidence) {
  if (!hit.chunk_id) return null;
  const path = versionPath(hit.contract_id, hit.version_id) + '/context/' + hit.chunk_id;
  let offset: number | null = 0;
  let busy = false;
  async function load(panel: HTMLDetailsElement) {
    if (busy || offset == null || !panel.open) return;
    busy = true;
    const controls = find(panel,'.read-more');
    controls.textContent = '正在读取授权原文…';
    try {
      const result = await app.api.get<ContextPage>(path + query({ offset }), owner);
      if (!panel.isConnected) return;
      const block = document.createElement('div');
      render(block, html`${result.items.map(ref => html`<p>${ref.matched ? html`<mark>${ref.text}</mark>` : ref.text}</p>`)}`);
      find(panel,'.context-items').append(block);
      find(panel,'.hint').textContent = `共 ${result.count} 段，已标记命中片段。相邻段落可能含重叠文字。`;
      offset = result.next_offset;
      render(controls, html`${offset != null && button('继续阅读', () => void load(panel), 'text-button')}`);
    } catch (error) {
      if (!owner.aborted) render(controls, html`<p role="alert">${message(error)}</p>${button('重新加载', () => void load(panel), 'text-button')}`);
    } finally { busy = false; }
  }
  return html`<details class="context" ${on('toggle', e => { if (offset === 0) void load(e.currentTarget as HTMLDetailsElement); })}>
    <summary>阅读整页或原章节</summary><small class="hint"></small>
    <div class="context-items"></div><div class="read-more"></div></details>`;
}
