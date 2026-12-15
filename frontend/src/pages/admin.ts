import { query } from '../api/client.ts';
import { button, empty, Modal, pager, Region, select, tabs, tiny, tool, when } from '../components/controls.ts';
import { find, html, on } from '../components/html.ts';
import { icon } from '../components/icons.ts';
import { checkedLibraries, type Destination, type Workspace } from '../layouts/workspace.ts';
import { roles, type Library, type Page, type Role } from '../types/contracts.ts';
import { read } from '../utils/fields.ts';
import { saveOrRefresh } from './archive/actions.ts';
import { openDetail } from './archive/detail.ts';

const actionNames: Record<string,string> = {
  created:'创建档案', edited:'修改档案', version_uploaded:'上传版本', fields_reviewed:'更新字段',
  field_candidate_reviewed:'复核提取结果', term_reviewed:'复核条款', ocr_reviewed:'复核扫描件',
  task_retried:'重试任务', amendment_link_created:'关联补充协议', amendment_link_deleted:'解除协议关联',
};
interface Audit {
  id:string;contract_id:string;number:string;title:string;version:number|null;
  actor:string|null;action:string;created_at:string;
}
type Subject = 'user' | 'department';
interface Grant {
  id:string; name:string; permission:Role|null; departments:{name:string;permission:Role}[];
  self:boolean; effective:Role|null;
}
interface Change {
  id:string;name:string;subject_kind:Subject;subject_id:string;previous:Role|null;permission:Role|null;
  actor:string;created_at:string;
}
interface Records<T> extends Page<T> { total:number; visibility?:string }
const level = (role: Role|null) => role ? roles[role] : '无直接授权';
const title = {user:'用户',department:'部门'};

export function admin(app: Workspace, page: Region, destination: Destination) {
  let id = app.editors.find(l => l.id === app.library)?.id || app.editors[0]?.id;
  let tab = '';
  let search = '';
  let contract = destination.contract;
  let listing: Region | undefined;
  const limit = 12;
  function recheck() {
    listing?.cancel();
    void page.load(async signal => checkedLibraries(await app.api.get<Library[]>('/api/contract-libraries',signal)), libs => {
      app.libraries = libs;
      if (app.library && !libs.some(l => l.id === app.library)) app.library = '';
      app.sidebar();
      if (!app.editors.length) {
        page.show(empty('没有可管理的合同库','请联系管理员核对当前权限。'));
        return;
      }
      if (!app.canEdit(id)) id = app.editors[0].id;
      show();
    });
  }
  function show(offset = 0) {
    listing?.cancel();
    const library = app.editors.find(l => l.id === id)!;
    const isAdmin = library.permission === 'admin';
    const names = isAdmin ? ['用户授权','部门授权','权限变更','操作审计'] : ['操作审计'];
    if (!names.includes(tab)) tab = contract ? '操作审计' : names[0];
    const audit = tab === '操作审计';
    const changes = tab === '权限变更';
    const subject: Subject = tab === '用户授权' ? 'user' : 'department';
    const base = `/api/contract-libraries/${id}`;
    const params = {limit,offset};
    const endpoint = audit ? '/api/contract-audit'+query({...params,library_id:id,contract_id:contract}) :
      changes ? base+'/access-audit'+query(params) : base+'/access'+query({...params,subject_kind:subject,search});
    page.show(html`<section class="content">
      <div class="section-title"><h2>合同库管理</h2><div class="inline-actions">
        ${select('library','管理合同库',app.editors.map(l => [l.id,l.name]),id,on('change',e => {
          id = (e.currentTarget as HTMLSelectElement).value;
          contract = undefined;
          tab = search = '';
          recheck();
        }))}${tool('refresh','刷新权限和记录',recheck)}</div></div>
      ${tabs(names,tab,next => { tab = next; search = ''; contract = undefined; show(); })}
      ${!changes && !audit && html`<form class="toolbar" autocomplete="off" ${on('submit',e => {
        e.preventDefault();
        search = read(new FormData(e.currentTarget as HTMLFormElement),'search');
        show();
      })}><input type="search" name="search" maxlength="80" value="${search}" placeholder="输入${title[subject]}名称" aria-label="搜索名称">
        <button class="button" type="submit">${icon('search',16)}查找</button>
        ${search && button('清空', () => {search='';show();},'text-button')}</form>`}
      ${audit && contract && button('清除指定合同', () => {contract=undefined;show();},'text-button')}
      <div class="admin-area"></div></section>`);
    const list = new Region(find(page.root,'.admin-area'), page.signal);
    listing = list;
    void list.load(signal => app.api.get<Records<Audit|Grant|Change>>(endpoint,signal), (data,signal) => {
      if (offset && !data.items.length) return show();
      function confirm(row: Grant, permission: Role|null) {
        if (row.permission === permission) return;
        const modal = new Modal(signal,'确认更改授权');
        const body = {subject_kind:subject, subject_id:row.id, previous:row.permission, permission};
        modal.form(html`<h3>${library.name}</h3><p>${title[subject]} · ${row.name} · ${row.id.slice(0,8)}</p>
          <p>${level(row.permission)} → ${level(permission)}</p>
          <p class="note">仅变更直接授权，部门或公司范围的权限仍可能生效。无法移除本人最后的管理权限。</p>`,
        '确认更改', () => saveOrRefresh(modal, () => app.api.write(base+'/access',modal.signal,body,'PUT'),recheck));
      }
      function grant(row: Grant) {
        const inherited = row.departments.map(d => d.name + '（'+roles[d.permission]+'）').join('、');
        return html`<div class="row-button admin-row">
          <span>${tiny(row.name+(row.self?'（我）':''),title[subject]+' · '+row.id.slice(0,8)+' · 有效权限 '+(row.effective ? roles[row.effective] : '无'))}
          ${inherited && html`<small>继承自 ${inherited}</small>`}</span>
          <div class="inline-actions">
            ${select('direct','修改 '+row.name+' 的直接授权',[['','无直接授权'],...Object.entries(roles)],row.permission || '',
              on('change', e => {
                const el = e.currentTarget as HTMLSelectElement;
                find<HTMLButtonElement>(el.parentElement!,'button').disabled = el.value === (row.permission || '');
              }))}
            ${button('更改', e => {
              const el = e.currentTarget as HTMLElement;
              const selected = find<HTMLSelectElement>(el.parentElement!,'select').value;
              confirm(row,selected as Role || null);
            },'button',html`disabled`)}
          </div></div>`;
      }
      function record(row: Audit|Change|Grant) {
        if ('contract_id' in row) return html`<div class="row-button admin-row">
          <span>${button(row.number+' · '+row.title, () => openDetail(app,signal,row.contract_id,() => show(offset)), 'contract-link')}
          <small>${[row.version && 'V'+row.version, row.actor || '账号不可用', when(row.created_at)].filter(Boolean).join(' · ')}</small></span>
          <strong>${actionNames[row.action.split('.').at(-1)!] || row.action}</strong></div>`;
        if ('subject_kind' in row) return html`<div class="row-button admin-row">
          <span>${tiny(title[row.subject_kind]+' · '+row.name,[row.actor,when(row.created_at),row.subject_id.slice(0,8)].join(' · '))}</span>
          <strong>${level(row.previous)} → ${level(row.permission)}</strong></div>`;
        return grant(row);
      }
      list.show(html`${data.visibility && html`<small>${data.visibility === 'company' ?
        '公司可见 · 本租户用户至少拥有只读权限' : '受限合同库 · 按个人和部门授权访问'}</small>`}
        ${data.items.length ? html`<div class="list">${data.items.map(record)}</div>` : empty('暂无对应记录','请检查合同库与筛选条件。')}
        ${pager(`第 ${offset/limit+1} 页，共 ${data.total} 条`,offset ? () => show(offset-limit) : undefined,
          data.next_offset != null ? () => show(data.next_offset!) : undefined)}`);
    });
  }
  recheck();
}
