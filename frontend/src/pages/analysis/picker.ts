import { query } from '../../api/client.ts';
import { button, empty, Modal, pager, Region, tiny } from '../../components/controls.ts';
import { find, html, on } from '../../components/html.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import type { Catalog, Selection } from '../../types/contracts.ts';

export function picker(app: Workspace, owner: AbortSignal, selected: Selection[], done: (rows: Selection[]) => void) {
  const modal = new Modal(owner, '指定合同', 'wide');
  const picks = new Map(selected.map(r => [r.id, r]));
  const limit = 15;
  let number = '';
  modal.show(html`<div class="dialog-content">
      <p class="hint">${app.name} · 使用当前版本。若要分析历史版本，请从合同档案的版本记录进入。</p>
      <form class="picker-search" autocomplete="off" ${on('submit', e => {
        e.preventDefault();
        number = find<HTMLInputElement>(modal.root, 'input[name=number]').value.trim();
        load(0);
      })}>
        <input name="number" type="search" aria-label="合同编号" placeholder="完整合同编号" maxlength="100">
        <button class="button" type="submit">查找</button>
      </form>
      <div class="choices"></div></div>
      <footer class="actions">${button('清空', () => { picks.clear(); sync(); }, 'text-button push-left')}
        ${button('取消', () => modal.close())}
        ${button('应用选择', () => { modal.close(); done([...picks.values()]); }, 'button primary')}</footer>`);
  const area = new Region(find(modal.root,'.choices'), modal.signal);
  function sync() {
    find(modal.root,'.primary').textContent = '应用选择 · ' + picks.size;
    area.root.querySelectorAll<HTMLInputElement>('[data-id]').forEach(b => {
      b.checked = picks.has(b.dataset.id!);
      b.disabled = !b.checked && picks.size >= 100;
    });
  }
  function load(offset: number) {
    const path = '/api/contracts' + query({library_id:app.library,number,limit,offset});
    void area.load(signal => app.api.get<Catalog>(path,signal), ({items,total}) => {
      area.show(items.length ? html`${items.map(r => html`<label class="check-line">
        <input type="checkbox" data-id="${r.id}" ${on('change', e => {
          if ((e.currentTarget as HTMLInputElement).checked) picks.set(r.id, { id:r.id,number:r.number,title:r.title });
          else picks.delete(r.id);
          sync();
        })}><span>${tiny(r.title, r.number + ' · ' + (r.current_version_no ? 'V' + r.current_version_no : '未发布'))}</span>
        </label>`)}
        ${pager(`共 ${total} 份，最多选择 100 份`, offset ? () => load(offset-limit) : undefined,
          offset+limit < total ? () => load(offset+limit) : undefined)}` :
        empty('未找到合同', '请核对完整合同编号和当前合同库。'));
      sync();
      find(modal.root,'.dialog-content').scrollTop = 0;
    });
  }
  sync();
  load(0);
}
