import { button, Modal, Region, select, when } from '../../components/controls.ts';
import { html, type Markup } from '../../components/html.ts';
import { clauseFields, sourceButton } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import { fieldLabels, kinds, topics, versionPath, type Detail, type Kind, type Version } from '../../types/contracts.ts';
import { locationLabel, reference, renewals, units, type Clause, type Source } from '../../types/evidence.ts';
import { correction, termKeys, type TermKey } from '../../utils/corrections.ts';
import { required } from '../../utils/fields.ts';
import { saveOrRefresh } from './actions.ts';

const labels = { number:'合同编号', kind:'合同类型', ...fieldLabels };
const actions = { confirm:'已确认', correct:'已修正', reject:'已驳回' };
type Action = keyof typeof actions;
type Field = keyof typeof labels;
type Candidate = { id:string; value:string; source:Source };
type Hint = Candidate & {kind:'party'|'currency'; label:string};
type Extract = Clause & {id:string};
type Review = {id:string;action:Action;reviewed_at?:string};
type Prior = Review & {clause:Clause};
interface Structured {
  schema_version: string;
  fields: Partial<Record<Field,Candidate[]>>;
  current_values: Record<Field,string | null>;
  review_hints?: Hint[];
  clauses: Extract[];
  reviews?: Partial<Record<Field,Review & { candidate_id:string }>>;
  clause_reviews?: Record<string, Prior>;
}
const terms: Record<TermKey,string> = {
  subject:'主体', action:'行为', condition:'触发条件', period:'期限数值', period_unit:'期限单位',
  notice_period:'提前通知', notice_unit:'通知单位', ratio_percent:'比例（%）', calculation_base:'计算基数',
  frequency:'计收频率', stage:'付款阶段', renewal_mode:'续约方式',
};
const choices: Partial<Record<TermKey,Record<string,string>>> = {
  frequency:{day:'每日'}, renewal_mode:renewals, period_unit:units,
  notice_unit:Object.fromEntries(Object.entries(units).filter(([key]) => key !== 'hour')),
};
function termForm(c: Clause) {
  return html`<div class="fields">${termKeys(c.topic).map(key => {
    const options = choices[key];
    const value = String(c[key] ?? '');
    const numeric = key === 'period' || key === 'notice_period';
    return html`<label>${terms[key]}${options ?
      select(key,terms[key],[['','未明确'],...Object.entries(options)],value) :
      html`<input name="${key}" value="${value}" maxlength="${numeric ? 5 : 200}"
        inputmode="${numeric ? 'numeric' : key === 'ratio_percent' ? 'decimal' : 'text'}">`}</label>`;
  })}</div>`;
}
function fieldValue(key: Field, value?: string | null) {
  return key === 'kind' && value ? kinds[value as Kind] || value : value ?? '未填写';
}
function fieldForm(key: Field, value: string) {
  const attrs = key === 'currency' ? html`maxlength="3" pattern="[a-zA-Z]{3}"` :
    key === 'expires_on' || key === 'signed_on' ? html`type="date"` :
    key === 'amount' ? html`inputmode="decimal"` : html`maxlength="${key === 'number' ? 100 : 200}"`;
  return html`<label>核对后的值${key === 'kind' ? select('value','核对后的值',Object.entries(kinds),value) :
    html`<input name="value" required value="${value}" ${attrs}>`}</label>`;
}
function reviewLabel(review?: Review) {
  return review && html`<span class="status ${review.action === 'reject' ? 'failed' : 'done'}"
    title="${when(review.reviewed_at)}">${actions[review.action]}</span>`;
}

export function structured(app: Workspace, area: Region, detail: Detail, version: Version, reload: () => void) {
  const path = versionPath(detail.id, version.id) + '/structured';
  const writable = app.canEdit(detail.library_id);
  void area.load(signal => app.api.get<Structured>(path,signal), (data,signal) => {
    const source = (s: Source, owner = signal) => html`<blockquote>${s.text}</blockquote>
      ${sourceButton(app,owner,reference(detail,version,s),'原件 · ' + locationLabel(s))}`;
    const save = (modal: Modal, route: string, body: object) => saveOrRefresh(modal,
      () => app.api.write(path + route, modal.signal, body), reload);
    function controls(fn: (action: Action) => void) {
      return html`<div class="inline-actions">${button('确认原始提取', () => fn('confirm'),'text-button')}
        ${button('修正', () => fn('correct'),'text-button')}${button('驳回', () => fn('reject'),'text-button')}</div>`;
    }
    function reviewField(field: Field, candidate: Candidate, action: Action) {
      const modal = new Modal(signal, '复核' + labels[field]);
      const label = { confirm:'确认写入', correct:'写入修正值', reject:'驳回候选' }[action];
      modal.form(html`<p>候选值　${fieldValue(field,candidate.value)}</p>
        <p class="hint">当前值　${fieldValue(field,data.current_values[field])}</p>
        ${source(candidate.source,modal.signal)}
        ${action === 'correct' && fieldForm(field,candidate.value)}`,label, async values => {
        const value = action === 'correct' ? required(values,'value','修正值') : undefined;
        await save(modal,'/reviews',{ field,candidate_id:candidate.id,action,
          ...(value && {value:field === 'currency' ? value.toUpperCase() : value}) });
      });
    }
    function assign(hint: Hint) {
      const modal = new Modal(signal, '核定原文线索');
      const currency = hint.kind === 'currency';
      modal.form(html`${source(hint.source,modal.signal)}
        ${currency ? fieldForm('currency','') : html`<label>${hint.label} · ${hint.value}
          ${select('role','对应角色',[['','选择对应角色'],['party_a','甲方'],['party_b','乙方']],'',html`required`)}</label>`}
        <p class="hint">${currency ? '当前币种 ' + (data.current_values.currency || '未填写') :
          '当前甲方 ' + (data.current_values.party_a || '未填写') + ' · 乙方 ' + (data.current_values.party_b || '未填写')}</p>`,
      '写入核定值', async values => {
        const field = currency ? 'currency' : required(values,'role','角色') as Field;
        const value = currency ? required(values,'value','币种').toUpperCase() : hint.value;
        const old = data.current_values[field];
        if (old && old !== value && !window.confirm(`将${labels[field]}从“${old}”改为“${value}”？`)) return;
        await save(modal,'/reviews',{field,candidate_id:hint.id,action:'correct',value});
      });
    }
    function reviewTerm(clause: Extract, action: Action, prior?: Prior) {
      const modal = new Modal(signal, '复核条款 · ' + topics[clause.topic],'wide');
      const label = {confirm:'确认原始提取',correct:'写入修正值',reject:'驳回条款'}[action];
      modal.form(html`${source(clause.source,modal.signal)}
        ${action === 'correct' ? termForm(prior?.clause || clause) : clauseFields(clause)}
        ${prior && html`<p class="note">上次结论为“${actions[prior.action]}”。本次复核会更新该结论，请核对原始提取与修正内容。</p>`}`,
      label, async values => {
        await save(modal,'/clauses',{ candidate_id:clause.id,action,previous_review:prior?.id ?? null,
          ...(action === 'correct' && {correction:correction(clause.topic,values)}) });
      });
    }
    function fieldGroup(field: Field): Markup | null {
      const candidates = data.fields[field] || [];
      if (!candidates.length) return null;
      const editable = writable && (!['number','kind'].includes(field) || detail.current_version_id === version.id);
      const review = data.reviews?.[field];
      return html`<section class="clause"><h4>${labels[field]} <small>当前值 · ${fieldValue(field,data.current_values[field])}</small></h4>
        ${candidates.map(c => html`<div><p>${fieldValue(field,c.value)} ${review?.candidate_id === c.id && reviewLabel(review)}</p>
          ${source(c.source)} ${editable && Boolean(c.id) && controls(action => reviewField(field,c,action))}</div>`)}
        ${field === 'amount' && editable && !data.current_values.currency && html`<p class="hint">写入金额前，请先核定币种。</p>`}</section>`;
    }
    const order: Field[] = ['number','kind','party_a','party_b','currency','amount','signed_on','expires_on'];
    const groups = order.map(fieldGroup).filter(Boolean);
    const hints = data.review_hints || [];
    const clauses = data.clauses || [];
    area.show(html`<p class="hint">提取版本 ${data.schema_version} · 候选需经核对，复核通过后请重新查询。</p>
      ${groups.length > 0 && html`<h3>合同字段候选</h3>${groups}`}
      ${hints.length > 0 && html`<h3>需要人工判断的线索</h3>${hints.map(h => html`<section class="clause">
        <h4>${h.kind === 'currency' ? '金额单位需核定币种' : h.label + ' · ' + h.value}</h4>
        ${source(h.source)} ${writable && button('人工核定', () => assign(h),'text-button')}</section>`)}`}
      ${clauses.length > 0 && html`<h3>识别到的条款</h3>${clauses.map(c => {
        const prior = data.clause_reviews?.[c.id];
        return html`<section class="clause"><div class="subheading"><h4>${topics[c.topic]}</h4>${reviewLabel(prior)}</div>
          ${clauseFields(prior?.clause || c)}${source(c.source)}
          ${!prior && html`<p class="hint">尚未复核，不参与数值与续约方式筛选。</p>`}
          ${writable && controls(action => reviewTerm(c,action,prior))}</section>`;
      })}`}
      ${!groups.length && !hints.length && !clauses.length && html`<p class="muted">当前版本暂无可核对的提取结果。</p>`}`);
  });
}
