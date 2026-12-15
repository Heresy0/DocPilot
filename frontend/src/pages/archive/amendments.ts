import { query } from '../../api/client.ts';
import { button, Modal, pager, Region, select } from '../../components/controls.ts';
import { find, html, on, render } from '../../components/html.ts';
import { sourceButton } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import type { Amendment } from '../../types/analysis.ts';
import { topics, versionPath, type Catalog, type Detail } from '../../types/contracts.ts';
import { locationLabel, reference, type Source } from '../../types/evidence.ts';
import { read, required } from '../../utils/fields.ts';
import { saveOrRefresh } from './actions.ts';

type Side = 'base' | 'amendment';
type Slice<T> = {items:T[]; total:number};
const ready = (d: Detail) => d.versions.filter(v => v.state === 'ready');

function chunks(app: Workspace, area: Region, side: Side, record: Detail) {
  const versions = ready(record);
  if (!versions.length) return area.show(html`<p class="hint">这份合同暂无已发布版本。</p>`);
  const member = side === 'base' ? '主合同' : '补充协议';
  area.show(html`<label>${member}版本
    ${select(side + '_version_id', member+'版本', versions.map(v => [v.id, 'V' + v.number + ' · ' + v.filename]),
      versions[0].id, on('change', () => load(0)))}</label>
    <div class="snippets"></div>`);
  const list = new Region(find(area.root,'.snippets'),area.signal);
  function load(offset: number) {
    const version = versions.find(v => v.id === find<HTMLSelectElement>(area.root,'select').value)!;
    const path = versionPath(record.id,version.id) + '/chunks' + query({offset,limit:30});
    void list.load(signal => app.api.get<Slice<Source & {chunk_id:string}>>(path,signal), ({items,total},signal) => {
      list.show(html`<label>${member}片段
        ${select(side + '_chunk_id',member+'片段',[['','请选择条款原文'],...items.map<[string,string]>(item =>
          [item.chunk_id,locationLabel(item)+' · '+item.text?.slice(0,65)])],'',html`required ${on('change', e => {
            const item = items.find(i => i.chunk_id === (e.currentTarget as HTMLSelectElement).value);
            render(find(list.root,'.preview'),html`${item && html`<blockquote>${item.text}</blockquote>
              ${sourceButton(app,signal,reference(record,version,item))}`}`);
          })}`)}</label>
        ${total > 30 && pager(`${offset+1}–${offset+items.length} / ${total} 段`, offset ? () => load(Math.max(0,offset-30)) : undefined,
          items.length && offset + items.length < total ? () => load(offset+items.length) : undefined)}
        <div class="preview"></div>`);
    });
  }
  load(0);
}

function createLink(app: Workspace, owner: AbortSignal, detail: Detail, refresh: () => void) {
  const modal = new Modal(owner,'关联补充协议','wide');
  modal.form(html`<p class="note">核对两份档案的版本和原文。关联仅记录影响范围，不推定替代效力。</p>
    <section><h3>主合同 · ${detail.number}</h3><p>${detail.title}</p><div class="base stack"></div></section>
    <section><h3>补充协议</h3>
      <div class="inline-actions"><input name="number" aria-label="补充协议编号" placeholder="输入完整合同编号" required maxlength="100"
        ${on('input', () => { choices.cancel(); choices.root.replaceChildren(); })}
        ${on('keydown', e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); search(); } })}>
        ${button('查找档案', () => search())}</div><div class="candidates stack"></div></section>
    <label>条款主题${select('topic','条款主题',['payment','renewal','termination','breach','other'].map(t => [t,topics[t]]))}</label>
    <label>影响范围<textarea name="scope_note" rows="3" maxlength="500" required></textarea></label>`,
  '确认关联', async data => {
    const payload = {
      base_version_id:required(data,'base_version_id','主合同版本'),base_chunk_id:required(data,'base_chunk_id','主合同片段'),
      amendment_contract_id:required(data,'amendment_contract_id','补充协议档案'),
      amendment_version_id:required(data,'amendment_version_id','补充协议版本'),
      amendment_chunk_id:required(data,'amendment_chunk_id','补充协议片段'),
      topic:read(data,'topic'), scope_note:required(data,'scope_note','影响范围'),
    };
    await saveOrRefresh(modal, () => app.api.write(`/api/contracts/${detail.id}/amendments`, modal.signal, payload), refresh);
  });
  chunks(app,new Region(find(modal.root,'.base'),modal.signal),'base',detail);
  const choices = new Region(find(modal.root,'.candidates'), modal.signal);
  function search() {
    const number = find<HTMLInputElement>(modal.root,'input[name=number]').value.trim();
    if (!number) return choices.show(html`<p role="alert">请填写补充协议的完整编号。</p>`);
    const path = '/api/contracts' + query({number,limit:100});
    void choices.load(signal => app.api.get<Catalog>(path,signal), ({items},signal) => {
      const records = items.filter(r => r.id !== detail.id && app.canEdit(r.library_id));
      if (!records.length) return choices.show(html`<p class="hint">没有找到其他可编辑的补充协议档案。</p>`);
      choices.show(html`<label>协议档案
        ${select('amendment_contract_id','协议档案',records.map(r =>
          [r.id,r.title+' · '+app.libraries.find(l => l.id === r.library_id)?.name]),
          records[0].id, on('change', () => choose()))}</label>
        <div class="other stack"></div>`);
      const other = new Region(find(choices.root,'.other'),signal);
      function choose() {
        const id = find<HTMLSelectElement>(choices.root,'select').value;
        void other.load(owner => app.api.get<Detail>('/api/contracts/'+id,owner), (record,life) =>
          chunks(app,new Region(other.root,life),'amendment',record));
      }
      choose();
    });
  }
}

export function amendments(app: Workspace, area: Region, detail: Detail) {
  const path = `/api/contracts/${detail.id}/amendments`;
  const limit = 12;
  function load(offset = 0) {
    void area.load(signal => app.api.get<Slice<Amendment>>(path+query({limit,offset}),signal), ({items,total},signal) => {
      if (!items.length && offset) return load(0);
      function unlink(link: Amendment) {
        const modal = new Modal(signal,'解除关联');
        modal.form(html`<p>${link.base.number} · V${link.base.version} 和 ${link.amendment.number} · V${link.amendment.version}</p>
          <p>${link.scope_note}</p><p class="hint">只解除这条关联，保留合同和原件。</p>`,
        '确认解除', () => saveOrRefresh(modal, () => app.api.write(path+'/'+link.id,modal.signal,undefined,'DELETE'), () => load(offset)));
      }
      area.show(html`<div class="subheading"><h3>已关联协议 · ${total}</h3>
        ${app.canEdit(detail.library_id) && ready(detail).length > 0 &&
          button('关联补充协议', () => createLink(app,signal,detail, () => load()))}</div>
        ${!total && html`<p class="muted">暂无关联的补充协议。</p>`}
        ${items.map(link => html`<section class="clause"><h4>${topics[link.topic]} · ${link.scope_note}</h4>
          ${([link.base,link.amendment]).map((ref,i) => html`<p>${i ? '补充协议' : '主合同'} · ${ref.title}</p>
            ${sourceButton(app,signal,ref,`${ref.number} · V${ref.version} · ${locationLabel(ref)}`)}
            <blockquote>${ref.text}</blockquote>`)}
          ${link.editable && button('解除关联', () => unlink(link),'text-button')}</section>`)}
        ${total > limit && pager(`共 ${total} 条`,offset ? () => load(offset-limit) : undefined,
          offset+limit < total ? () => load(offset+limit) : undefined)}`);
    });
  }
  load();
}
