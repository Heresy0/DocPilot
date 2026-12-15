import { invalid, message, RequestError } from '../../api/client.ts';
import { button, Modal } from '../../components/controls.ts';
import { html, on } from '../../components/html.ts';
import { sourceButton } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import { versionPath, type Detail, type Version } from '../../types/contracts.ts';
import { reference } from '../../types/evidence.ts';

export async function saveOrRefresh(modal: Modal, save: () => Promise<unknown>, refresh: () => void) {
  try {
    await save();
    modal.close();
    refresh();
  } catch (error) {
    if (!(error instanceof RequestError && error.status === 409)) throw error;
    modal.content(html`<div class="stack"><p role="alert" class="error">${message(error)}</p>
      <p>请重新读取最新状态，核对后再操作。</p>
      ${button('刷新状态', () => { modal.close(); refresh(); })}</div>`);
  }
}

export function retryTask(app: Workspace, owner: AbortSignal, id: string, label: string, refresh: () => void) {
  const modal = new Modal(owner, '重试任务');
  modal.form(html`<p>${label}</p><p class="hint">仅失败任务可以重新排队。发布成功前保留原生效版本。</p>`,
    '确认重试', () => saveOrRefresh(modal, () => app.api.write(`/api/contract-tasks/${id}/retry`,modal.signal), refresh));
}

type Scan = { page:number; text:string; confidence?:number };
export function ocrReview(app: Workspace, owner: AbortSignal, detail: Detail, version: Version, refresh: () => void) {
  const modal = new Modal(owner, `复核扫描件 · V${version.number}`, 'wide');
  const path = versionPath(detail.id,version.id) + '/ocr-review';
  void modal.load(async signal => {
    const {pages} = await app.api.get<{pages:Scan[]}>(path, signal);
    if (!pages.length || pages.length > 20 || new Set(pages.map(p => p.page)).size !== pages.length ||
        !pages.every(p => Number.isInteger(p.page) && p.page > 0)) invalid('复核页清单异常，请重新读取版本。');
    return pages;
  }, (pages, signal) => {
    modal.form(html`<p class="note">逐页对照原件，特别核对金额、日期和否定词。确认空白页可留空。全部核对后一次提交。</p>
      ${pages.map(p => html`<section class="scan">
        <div class="subheading"><h3>第 ${p.page} 页</h3>
          ${sourceButton(app,signal,reference(detail,version,{page:p.page}),'对照原件')}</div>
        ${p.confidence != null && html`<small>最低词识别置信度 ${Math.round(p.confidence)}%</small>`}
        <label>核对后的完整页文本<textarea name="page-${p.page}" maxlength="30000" rows="7" ${on('input', e => {
          const box = (e.currentTarget as HTMLElement).closest('.scan')?.querySelector<HTMLInputElement>('input');
          if (box) box.checked = false;
        })}>${p.text}</textarea></label>
        <label class="check-line"><input type="checkbox" name="review-${p.page}" required>已核对第 ${p.page} 页</label>
      </section>`)}`, '确认并继续索引', async data => {
      const values = pages.map(({page}) => {
        const text = data.get('page-' + page);
        if (typeof text !== 'string' || text.length > 30000 || !data.has('review-' + page))
          invalid('请逐页核对，每页最多 30000 字。');
        return {page,text};
      });
      await saveOrRefresh(modal, () => app.api.write(path,signal,{pages:values}),refresh);
    });
  });
}
