import { checkSignature, type Upload, transfer } from '../../api/uploads.ts';
import { invalid } from '../../api/client.ts';
import { Modal, select } from '../../components/controls.ts';
import { html } from '../../components/html.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import { fieldLabels, kinds, versionPath, type Contract, type Detail, type Version } from '../../types/contracts.ts';
import { read, readFields, required, uploadData } from '../../utils/fields.ts';

export function recordForm(app: Workspace, owner: AbortSignal, saved: (record: Contract) => void, existing?: Detail) {
  const modal = new Modal(owner, existing ? '编辑档案' : '新建合同');
  const fields = existing
    ? html`<p class="note">${existing.number} · ${app.libraries.find(l => l.id === existing.library_id)?.name}</p>`
    : html`<label>所属合同库${select('library_id', '所属合同库', app.editors.map(l => [l.id, l.name]), app.library)}</label>
      <label>合同编号<input name="number" maxlength="100" required placeholder="完整的合同编号"></label>`;
  modal.form(html`${fields}<label>合同名称<input name="title" required maxlength="200" value="${existing?.title}"></label>
    <label>合同类型${select('kind', '合同类型', Object.entries(kinds), existing?.kind)}</label>
    ${!existing && html`<p class="hint">创建档案后可上传首个版本，也可稍后从合同详情上传。</p>`}`,
  existing ? '保存修改' : '创建并继续', async data => {
    const input = { title: required(data, 'title', '合同名称'), kind: read(data, 'kind') };
    const result = existing
      ? await app.api.write<Contract>('/api/contracts/' + existing.id, modal.signal, input, 'PATCH')
      : await app.api.write<Contract>('/api/contracts', modal.signal, {
        ...input, library_id: read(data, 'library_id'), number: required(data, 'number', '合同编号'),
      });
    modal.close();
    saved(result);
  });
}

export function versionForm(app: Workspace, owner: AbortSignal, detail: Detail, saved: () => void, version?: Version) {
  // Scope a recovery hint to this login. The server rechecks ownership on every read.
  const slot = 'docpilot-upload-' + JSON.stringify([app.config.issuer, app.auth.claims?.sub, detail.id]);
  const pending = !version && sessionStorage.getItem(slot);
  if (!version && !pending && app.config.upload_paused) {
    app.notify('上传已暂停，请先核对在途操作。');
    return;
  }
  const modal = new Modal(owner, version ? `核验 V${version.number} 字段` : '上传版本');
  const max = app.config.max_upload_bytes;
  const resume = Boolean(pending);
  const key = crypto.randomUUID();
  const inputs = (Object.keys(fieldLabels) as Array<keyof typeof fieldLabels>).map(key => {
    const attrs = key === 'currency' ? html`maxlength="3" placeholder="如 CNY" pattern="[A-Za-z]{3}"` :
      key === 'amount' ? html`inputmode="decimal" placeholder="最多两位小数"` :
      key.endsWith('_on') ? html`type="date"` : html`maxlength="200"`;
    return html`<label>${fieldLabels[key]}<input name="${key}" value="${version?.[key]}" ${attrs}></label>`;
  });
  modal.form(html`<div>${detail.title}<small>${detail.number}</small></div>
    ${resume && html`<p>上次上传结果待核对。已暂存的文件可以直接核对。传输中断时请重选原文件。</p>
      <label>补传原件（可选）<input type="file" name="file" accept=".pdf,.docx"></label>`}
    ${!resume && !version && html`<label class="upload-area">合同原件
      <input type="file" name="file" accept=".pdf,.docx" required>
      <span>PDF 或 DOCX · 上限 ${max.toLocaleString('zh-CN')} 字节</span></label>`}
    ${!resume && html`<div class="fields">${inputs}</div>`}
    <p role="status" class="upload-progress"></p>
    <p class="hint">${version ? '清空已填写的字段并保存，将移除该字段的值。' : '字段可选。相同原件会返回已有版本，解析完成前保留原生效版本。'}</p>`,
  version ? '保存字段' : resume ? '核对上次上传' : '上传并处理', async (data, form) => {
    if (version) {
      await app.api.write(versionPath(detail.id, version.id) + '/fields', modal.signal, readFields(data, true), 'PATCH');
    } else if (app.config.upload_service || resume) {
      const progress = (text: string) => { form.querySelector('.upload-progress')!.textContent = text; };
      const id = sessionStorage.getItem(slot);
      const selected = data.get('file');
      const file = resume && (!(selected instanceof File) || !selected.size) ? null : uploadData(data, max).get('file') as File;
      if (!id && file) await checkSignature(file);
      const session = id ? await app.api.get<Upload>('/api/uploads/' + id, modal.signal)
        : await app.api.create<Upload>('/api/uploads', modal.signal, {
          target: { library_id: detail.library_id, contract_id: detail.id,
            expected_version_no: detail.latest_version_no, fields: readFields(data, false) },
          filename: file!.name, size: file!.size,
        }, key);
      if (['expired','rejected'].includes(session.state)) {
        sessionStorage.removeItem(slot);
        modal.close();
        app.notify('该操作未登记，请重新打开上传表单。');
        return;
      }
      if (session.state !== 'accepted' && !app.config.upload_service)
        invalid('原操作尚未受理，上传入口已关闭，请联系管理员核对。');
      if (session.state === 'waiting' && !file) invalid('传输未完成，请重选原件后继续。');
      sessionStorage.setItem(slot, session.id);
      try {
        const result = await transfer(app.api, modal.signal, session, file, progress);
        sessionStorage.removeItem(slot);
        app.notify((result.reused ? '已复用' : '已受理') + ' V' + result.number + (result.current ? ' · 当前版本' : ''));
      } catch (error) {
        progress('待核对，可重新打开上传表单查询原操作。');
        throw error;
      }
    } else {
      await app.api.write(`/api/contracts/${detail.id}/versions`, modal.signal, uploadData(data, max));
    }
    modal.close();
    saved();
  });
}
