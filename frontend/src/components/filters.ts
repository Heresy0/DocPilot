import { button, Modal, select, type Options } from './controls.ts';
import { html } from './html.ts';
import { kinds, type Filters } from '../types/contracts.ts';
import { readFilters } from '../utils/fields.ts';

export const kindOptions: Options = [['', '全部类型'], ...Object.entries(kinds)];
export function filtersDialog(owner: AbortSignal, values: Filters, apply: (filters: Filters) => void) {
  const modal = new Modal(owner, '高级筛选');
  function save(filters: Filters) { modal.close(); apply(filters); }
  modal.form(html`<div class="fields">
    <label>合同类型${select('kind', '合同类型', kindOptions, values.kind)}</label>
    <label>合同主体<input name="party" maxlength="200" value="${values.party}" placeholder="甲方或乙方完整名称"></label>
    <label>最低金额<input name="minimum_amount" value="${values.minimum_amount}" inputmode="decimal" placeholder="含此金额"></label>
    <label>币种<input name="currency" maxlength="3" pattern="[A-Za-z]{3}" value="${values.currency}" placeholder="如 CNY"></label>
    <label>到期起日<input name="expires_from" type="date" value="${values.expires_from}"></label>
    <label>到期止日<input name="expires_to" type="date" value="${values.expires_to}"></label>
  </div><p class="hint">主体按完整名称匹配。日期包含起止两天，按金额筛选需同时指定币种。</p>`,
  '应用筛选', async data => save(readFilters(data)), button('清空筛选', () => save({}), 'text-button push-left'));
}
