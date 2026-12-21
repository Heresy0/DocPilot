import { query } from '../../api/client.ts';
import { button, empty, money, pager, Region, select, tiny, tool } from '../../components/controls.ts';
import { filtersDialog, kindOptions } from '../../components/filters.ts';
import { find, html, on, render } from '../../components/html.ts';
import { icon } from '../../components/icons.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import { kinds, type Catalog, type Contract, type Filters, type Selection } from '../../types/contracts.ts';
import { read } from '../../utils/fields.ts';
import { imports } from './imports.ts';
import { recordForm } from './forms.ts';
import { openDetail } from './detail.ts';

export function archive(app: Workspace, page: Region) {
  let filters: Filters = {};
  let number = '';
  let offset = 0;
  const limit = 20;
  const picked = new Map<string,Selection>();
  let list: Region;
  function detail(id: string, upload = false) {
    openDetail(app, page.signal, id, () => refresh(offset, true), upload);
  }
  function refresh(start = 0, quiet = false) {
    offset = start;
    const path = '/api/contracts' + query({ library_id:app.library, ...filters, number, offset, limit });
    void list.load(signal => app.api.get<Catalog>(path, signal), ({items, total}) => {
      if (!items.length && offset > 0) return refresh(Math.max(0, Math.ceil(total / limit) - 1) * limit);
      find(page.root, '.count').textContent = String(total);
      const all = () => html`<input type="checkbox" class="select-page" aria-label="选择本页合同"
        ${on('change', e => pick(items, (e.currentTarget as HTMLInputElement).checked))}>`;
      list.show(items.length ? html`<label class="mobile-pick">${all()}本页全选</label>
        <div class="table-wrap archive-table"><table>
        <thead><tr><th class="tick">${all()}</th><th>合同名称</th>
        <th>甲方 / 乙方</th><th class="numeric">合同金额</th><th>到期日期</th><th>当前版本</th>
        <th class="end-cell"><span class="sr">详情</span></th></tr></thead>
        <tbody>${items.map(record => html`<tr>
          <td class="tick"><input type="checkbox" data-pick="${record.id}" aria-label="选择${record.title}"
            ${on('change', e => pick([record], (e.currentTarget as HTMLInputElement).checked))}></td>
          <td>${button(html`<span class="document-symbol">${icon('file', 21)}</span>
            <span>${tiny(record.title, record.number + '　·　' + kinds[record.kind])}</span>`,
            () => detail(record.id), 'archive-link')}</td>
          <td data-label="甲方 / 乙方"><div>${record.party_a || '未填写'}<small>${record.party_b || '未填写'}</small></div></td>
          <td data-label="合同金额" class="numeric">${money(record.amount,record.currency)}</td>
          <td data-label="到期日期">${record.expires_on || '未填写'}</td>
          <td data-label="当前版本"><span class="version">${record.current_version_no ? 'V' + record.current_version_no : '待发布'}</span></td>
          <td class="end-cell">${tool('chevron', '打开' + record.title, () => detail(record.id))}</td>
        </tr>`)}</tbody></table></div>
        ${pager(`第 ${offset + 1}–${offset + items.length} 份，共 ${total} 份 · 创建时间倒序`,
          offset ? () => refresh(offset-limit) : undefined, offset+limit < total ? () => refresh(offset+limit) : undefined)}` :
        empty('没有匹配的档案', '试试其他编号或筛选条件。', button('显示全部合同', reset)));
      sync();
      if (!quiet) page.root.scrollTop = 0;
    }, quiet);
  }
  function pick(records: Contract[], checked: boolean) {
    if (checked && picked.size + records.filter(r => !picked.has(r.id)).length > 100)
      app.notify('一次最多选择 100 份合同。');
    else for (const {id,title,number} of records) {
      if (checked) picked.set(id,{id,title,number}); else picked.delete(id);
    }
    sync();
  }
  function sync() {
    const boxes = Array.from(list.root.querySelectorAll<HTMLInputElement>('[data-pick]'));
    boxes.forEach(box => {
      box.checked = picked.has(box.dataset.pick || '');
      box.closest('tr')?.classList.toggle('picked', box.checked);
    });
    list.root.querySelectorAll<HTMLInputElement>('.select-page').forEach(box => {
      box.checked = boxes.length > 0 && boxes.every(b => b.checked);
      box.indeterminate = !box.checked && boxes.some(b => b.checked);
    });
    render(find(page.root,'#batch'), html`${picked.size > 0 && button('清除已选 ' + picked.size, () => {
      picked.clear(); sync();
    }, 'text-button')}
    ${button(html`${icon('compare',16)}比较所选`, () => app.go('home', { scope: {
      mode:'comparison', contracts:[...picked.values()],
    }}), 'button', html`${!picked.size && 'disabled'}`)}`);
  }
  function reset() {
    filters = {};
    number = '';
    app.changeLibrary('');
    picked.clear();
    show();
  }
  function show() {
    list?.cancel();
    const count = Object.keys(filters).filter(key => key !== 'kind').length;
    const search = (data: FormData) => {
      number = read(data, 'number');
      filters.kind = read(data, 'kind');
      if (!filters.kind) delete filters.kind;
      show();
    };
    const create = () => recordForm(app, page.signal, record => {
      if (record.library_id !== app.library && app.library) app.changeLibrary(record.library_id);
      filters = {};
      number = '';
      picked.clear();
      show();
      detail(record.id, true);
    });
    page.show(html`<section class="content"><div class="section-title">
      <h2>${app.library ? app.name : '全部合同'}<span class="count">…</span></h2>
      ${app.config.batch_import && app.editors.length > 0 && button('批量导入',()=>imports(app,page.signal,()=>refresh(offset,true)))}
      ${(app.library ? app.canEdit(app.library) : app.editors.length > 0) &&
        button(html`${icon('plus', 17)}新建合同`, create, 'button primary')}</div>
      <form id="archive-search" class="toolbar" autocomplete="off" ${on('submit', e => {
        e.preventDefault(); search(new FormData(e.currentTarget as HTMLFormElement));
      })}>
        <div class="search-box">${icon('search', 17)}
          <input id="number" name="number" type="search" aria-label="合同编号" maxlength="100" value="${number}" placeholder="输入完整合同编号">
          <button aria-label="查询编号" title="查询编号">${icon('arrow',16)}</button></div>
        ${select('kind', '合同类型', kindOptions, filters.kind, on('change', e => {
          search(new FormData((e.currentTarget as HTMLSelectElement).form!));
        }))}
        ${button(html`${icon('filter',16)}高级筛选${count ? ' ' + count : ''}`, () =>
          filtersDialog(page.signal, filters, values => {
            number = find<HTMLInputElement>(page.root, '#number').value.trim();
            filters = values;
            show();
          }), 'button ' + (count ? 'tinted' : ''))}
        ${Boolean(number || Object.keys(filters).length || app.library) && button('清空', reset, 'text-button')}
        ${tool('refresh', '刷新档案', () => refresh(offset))}
        <div id="batch"></div>
      </form><div class="catalog"></div></section>`);
    list = new Region(find(page.root,'.catalog'), page.signal);
    sync();
    refresh();
  }
  show();
}
