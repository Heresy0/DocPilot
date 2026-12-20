import { invalid, message, RequestError } from '../../api/client.ts';
import { transfer, type Progress, type Receipt, type Upload } from '../../api/uploads.ts';
import { button, Modal, pager, select, when } from '../../components/controls.ts';
import { html, on, render } from '../../components/html.ts';
import { openSource } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import { type Catalog, type Contract, type Detail } from '../../types/contracts.ts';
import { reference } from '../../types/evidence.ts';
import { ocrReview } from './actions.ts';
import { openDetail } from './detail.ts';

interface Item extends Progress {
  row_key: string;
  upload_id?: string;
  revision: number;
  spec: Upload['spec'] & { target: { create?: { number:string; title:string }; contract_id?:string; expected_version_no?:number } };
  state: string;
  issue?: string;
  receipt?: Receipt;
}
interface Batch {
  id: string;
  created: string;
  library_id: string;
  digest: string;
  confirmed: boolean;
  counts: Record<string,number>;
  registered: number;
  bytes: number;
  checked: string;
  items: Item[];
}
const labels: Record<string,string> = {
  waiting:'待上传', receiving:'上传中', staged:'待提交', submitting:'登记中', unknown:'待核对',
  processing:'处理中', awaiting_review:'待复核', ready:'可检索', failed:'失败',
};
const progressLabels: Record<string,string> = {
  ...labels, none:'未开始', pending:'待提交', accepted:'已受理', staged:'已暂存', rejected:'被拒绝',
  quarantined:'已隔离', expired:'已过期',
};
const issues: Record<string,string> = {
  invalid_fields:'核对金额、币种和日期', missing_file:'缺少原件，请补选', invalid_create:'核对编号、标题和类型',
  invalid_append:'核对合同 ID 和预期版本', invalid_mode:'模式须为 create 或 append',
  invalid_target:'核对本库目标及编辑权限', number_conflict:'编号已占用，请核对', version_conflict:'预期版本已变化',
  duplicate_filename:'文件名重复', duplicate_target:'合同目标重复', too_large:'文件超限', invalid_file:'检查格式和大小',
  invalid_content:'文件内容不符，请选择同名修正件', expired:'暂存已过期，请重选文件',
  integrity_check:'原件校验不一致，已隔离，请联系管理员核查',
  target_conflict:'目标或字段冲突，请核对后重新预检', task_failed:'文档处理失败，可重试原任务',
};
const template = 'row_key,mode,filename,number,title,kind,contract_id,expected_version_no,party_a,party_b,amount,currency,signed_on,expires_on';

function inventory(files: File[]) {
  const unique = new Map(files.map(f => [f.name, f]));
  if (!files.length || unique.size !== files.length || files.length > 100) invalid('请选择 1 至 100 份文件名唯一的原件。');
  return unique;
}

export function imports(app: Workspace, owner: AbortSignal, changed: () => void) {
  const modal = new Modal(owner, '批量导入合同', 'large');
  const api = app.api;
  const signal = modal.signal;
  let files = new Map<string,File>();
  let path = '';
  let filter = '';
  let offset = 0;
  let delay = 1800;
  let timer = 0;
  let busy = false;
  let epoch = 0;
  let lastChecked = '';
  const targets = new Map<string,Contract>();
  function drawTargets() {
    const el = modal.root.querySelector('.selected-targets');
    if (el) render(el,html`${[...targets].map(([key,c]) => html`
      <div>${key} · ${c.number} · ${c.title} · V${c.latest_version_no}
      ${button('移除 '+key, () => { targets.delete(key); drawTargets(); }, 'text-button')}</div>`)}`);
  }
  function resetTargets() { targets.clear(); drawTargets(); }
  const fileControl = html`<label>合同原件<input type="file" name="originals" accept=".pdf,.docx" multiple required></label>`;
  function begin() {
    targets.clear();
    const key = crypto.randomUUID();
    modal.form(html`<label>目标合同库${select('library','目标合同库',app.editors.map(l => [l.id,l.name]),app.library,on('change',resetTargets))}</label>
      <label>UTF-8 清单<input type="file" accept=".csv" name="manifest" required ${on('change',resetTargets)}></label>
      <details><summary>CSV 列名与追加规则</summary><p class="note">${template}</p>
        <p>新建用 create，填写编号、标题与类型。追加用 append，填写目标 ID 和最新版本号，或将这两列留空后按行键选择目标。每行对应唯一文件和目标。</p>
        ${button('查询追加目标', lookup, 'text-button')}</details><div class="selected-targets"></div>
      ${fileControl}<p class="hint">每批最多 100 份。预检后仅导入有效行。关闭窗口会停止后续上传，已受理任务继续处理。</p>`,
    '预检清单', async data => {
      const csv = data.get('manifest') as File;
      if (csv.size > 262144) invalid('清单不得超过 256 KiB。');
      let text: string;
      try { text = new TextDecoder('utf-8', {fatal:true}).decode(await csv.arrayBuffer()); }
      catch { invalid('请使用 UTF-8 编码。'); }
      files = inventory(data.getAll('originals') as File[]);
      const batch = await api.create<Batch>('/api/imports?limit=100', signal, {
        library_id:data.get('library'), csv:text,
        targets:[...targets].map(([row_key,c])=>({row_key,contract_id:c.id,expected_version_no:c.latest_version_no})),
        files:[...files.values()].map(f => ({filename:f.name,size:f.size})),
      }, key);
      path = '/api/imports/' + batch.id;
      show(batch);
    }, button('找回批次', () => history(0), 'text-button'));
  }
  function lookup() {
    const dialog = new Modal(signal, '按编号查询追加目标');
    const lib = modal.root.querySelector<HTMLSelectElement>('[name=library]')!.value;
    dialog.form(html`<label>清单行键<input name="row" pattern="[a-zA-Z0-9_\\-]{1,64}" required></label>
      <label>本库完整合同编号<input name="number" required></label>`, '查询', async data => {
      const result = await api.get<Catalog>('/api/contracts?library_id=' + lib + '&number=' +
        encodeURIComponent(String(data.get('number')).trim()), dialog.signal);
      const c = result.items[0];
      const row = String(data.get('row'));
      if (!c || c.library_id !== lib || result.total !== 1) invalid('本库未找到该编号。');
      dialog.content(html`<strong>${c.number} · ${c.title}</strong><p>${c.id} · 最新 V${c.latest_version_no}</p>
        ${button('回填 '+row, () => { targets.set(row,c); drawTargets(); dialog.close(); }, 'button primary')}`);
    });
  }
  function history(start: number) {
    void modal.load(s => api.get<Pick<Batch, 'id'|'created'|'library_id'|'confirmed'>[]>('/api/imports?offset='+start,s), rows => {
      modal.content(html`<div class="stack">${!rows.length && '尚无可见批次'}
        ${rows.map(b => button(when(b.created) + ' · ' + app.libraries.find(l => l.id===b.library_id)?.name +
          (b.confirmed ? ' · 已确认' : ' · 预检'), () => {
          lastChecked = '';
          path = '/api/imports/' + b.id;
          files.clear();
          void refresh();
        }))}${pager('按创建时间倒序',start ? () => history(start-20) : undefined,
          rows.length===20 ? () => history(start+20) : undefined)}
        ${button('新建批次', begin)}</div>`);
    });
  }
  async function refresh() {
    if (busy) return;
    clearTimeout(timer);
    const generation = ++epoch;
    try {
      const batch = await api.get<Batch>(path+'?limit=100',signal);
      if (generation === epoch && !signal.aborted) show(batch);
    } catch (error) {
      if (generation === epoch && !signal.aborted)
        modal.content(html`<p role="alert">暂不可核实 · ${message(error)}</p>
          ${lastChecked && html`<p>上次核对 ${when(lastChecked)}</p>`}${button('重新核对', refresh)}`);
    }
  }
  async function run(items: Item[], batch?: Batch) {
    if (busy) return;
    busy = true;
    epoch++;
    clearTimeout(timer);
    const report = (text: string) => {
      const el = modal.root.querySelector('[role=status]');
      if (el) el.textContent = text;
    };
    const errors: string[] = [];
    try {
      if (batch && !batch.confirmed) {
        const result = await api.write<Batch>(path+'/confirm?limit=100',signal,{digest:batch.digest});
        items = result.items.filter(i => !i.issue);
      }
      // One active transfer/registration by default. All retries keep their original ID.
      for (const [index,item] of items.entries()) {
        signal.throwIfAborted();
        if (!item.upload_id || item.receipt) continue;
        const progress = (text: string) => report(`${index+1} / ${items.length} · ${item.row_key} · ${text}`);
        try {
          const session = await api.get<Upload>('/api/uploads/'+item.upload_id,signal);
          await transfer(api,signal,session,files.get(item.spec.filename) ?? null,progress);
        } catch (error) {
          if (error instanceof RequestError && [409,422].includes(error.status)) {
            errors.push(item.row_key);
            continue;
          }
          throw error;
        }
      }
      if (errors.length) app.notify(errors.length+' 行需核对，请查看失败原因。');
    } catch (error) {
      if (!signal.aborted) app.notify(message(error));
    } finally {
      busy = false;
      if (!signal.aborted) await refresh();
    }
  }
  function resume(batch: Batch, items:Item[]) {
    if (busy) return;
    const missing = items.filter(i => i.state==='waiting' && files.get(i.spec.filename)?.size !== i.spec.size);
    if (!missing.length) return void run(items,batch);
    const dialog = new Modal(signal,'重新选择本机文件');
    dialog.form(html`<p>${missing.map(i => i.spec.filename).join('、')}</p>${fileControl}`, '继续导入', async data => {
      const chosen = inventory(data.getAll('originals') as File[]);
      if (missing.some(i => chosen.get(i.spec.filename)?.size !== i.spec.size)) invalid('文件名或大小不符。');
      for (const [name,f] of chosen) files.set(name,f);
      dialog.close();
      void run(items,batch);
    });
  }
  function fix(item: Item) {
    const dialog = new Modal(signal,'重试 '+item.row_key);
    const replace = item.issue !== 'task_failed';
    dialog.form(replace ? html`<label>同名修正件 · ${item.spec.filename}<input type="file" name="file" required></label>
      <p>确认后将创建该行的新修订，其他行保持不变。</p>` : html`<p>重试原文档处理任务。</p>`,
    replace ? '确认修订并上传' : '确认重试', async data => {
      const f = data.get('file') as File | null;
      if (f && f.name !== item.spec.filename) invalid('请选择同名文件。');
      const updated = await api.write<Item>(path+'/items/'+item.row_key+'/retry',dialog.signal,{
        revision:item.revision, file:f ? {filename:f.name,size:f.size} : undefined,
      });
      dialog.close();
      if (f) { files.set(f.name,f); void run([updated]); }
      else void refresh();
    });
  }
  async function source(rec: Receipt) {
    try {
      const d = await api.get<Detail>('/api/contracts/'+rec.contract_id,signal);
      const v = d.versions.find(v => v.id===rec.version_id);
      if (!v) invalid('版本不可用。');
      if (v.state==='awaiting_review') ocrReview(app,signal,d,v,refresh);
      else openSource(app,signal,reference(d,v));
    } catch (e) { if (!signal.aborted) app.notify(message(e)); }
  }
  function show(b: Batch) {
    lastChecked = b.checked;
    clearTimeout(timer);
    const items = (b.items || []).filter(i => !filter || i.state===filter);
    if (offset >= items.length) offset = 0;
    const pending = b.items.filter(i => !i.issue && ['waiting','staged','unknown','submitting'].includes(i.state));
    const creates = b.items.filter(i => i.spec.target.create).length;
    const appends = b.items.filter(i => i.spec.target.expected_version_no != null).length;
    const change = (n:number) => { offset=n; show(b); };
    const choose = (e: Event) => { filter=(e.target as HTMLSelectElement).value; change(0); };
    modal.show(html`<div class="dialog-content stack">
      <strong>${app.libraries.find(l => l.id===b.library_id)?.name} · 新建 ${creates} · 追加 ${appends}</strong>
      <div role="status">${(b.bytes/1048576).toFixed(2)} MiB 已传 · 已登记 ${b.registered} · 可检索 ${b.counts.ready || 0}
        · 待复核 ${b.counts.awaiting_review || 0} · 失败 ${b.counts.failed || 0}</div>
      <div class="inline-actions">${select('state','按状态筛选',[['','全部状态'],...Object.entries(labels) as [string,string][]],filter,on('change',choose))}
        <small>上次核对 ${when(b.checked)}</small>${button('刷新进度',refresh,'text-button')}</div>
      <div class="table-wrap"><table><thead><tr><th>行 / 文件</th><th>目标</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>${items.slice(offset,offset+20).map(i => {
        const t=i.spec.target;
        const v=i.receipt;
        return html`<tr><td>${i.row_key}<small>${i.spec.filename}</small></td>
          <td>${t.create ? t.create.number+' · '+t.create.title : t.contract_id && t.expected_version_no != null ? '追加至 '+t.contract_id+'（最新 V'+t.expected_version_no+'）' : '请核对目标'}</td>
          <td>${labels[i.state]}${i.upload_id && html`<small>传输 ${progressLabels[i.transfer]} · 登记 ${progressLabels[i.registration]} · 文档 ${progressLabels[i.document]}</small>`}
            ${v && html`<small>${v.reused && '复用 '}V${v.number}${v.current ? ' · 当前' : ''}</small>`}
            ${i.issue && html`<small>${issues[i.issue] || i.issue}</small>`}</td>
          <td>${v && button('档案',()=>openDetail(app,signal,v.contract_id,refresh),'text-button')}
            ${v && button(i.state==='awaiting_review'?'复核':'原件',()=>source(v),'text-button')}
            ${['invalid_content','expired','task_failed'].includes(i.issue || '') && button('重试',()=>fix(i),'text-button')}
            ${b.confirmed && pending.includes(i) && button('继续',()=>resume(b,[i]),'text-button')}</td></tr>`;
      })}</tbody></table></div>
      ${pager('共 '+items.length+' 行',offset ? ()=>change(offset-20) : undefined,offset+20<items.length ? ()=>change(offset+20) : undefined)}
      </div><footer class="actions">${button('关闭',()=>modal.close())}
      ${pending.length>0 && button((b.confirmed?'继续':'确认导入')+' '+pending.length+' 项',()=>resume(b,pending),'button primary')}</footer>`);
    if (!busy && ['processing','receiving','submitting','unknown'].some(k => b.counts[k])) {
      timer = window.setTimeout(refresh,delay);
      delay = Math.min(15000,Math.ceil(delay*1.5));
    }
  }
  signal.addEventListener('abort',()=>{clearTimeout(timer); if (!owner.aborted) changed();},{once:true});
  begin();
}
