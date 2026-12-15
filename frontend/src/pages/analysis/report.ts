import { button, empty, money, tiny } from '../../components/controls.ts';
import { html } from '../../components/html.ts';
import { icon } from '../../components/icons.ts';
import { clauseFields } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import type { Analysis, Finding, ResultPage, Row, Step, VersionChange } from '../../types/analysis.ts';
import { kinds, states, topics, type Kind } from '../../types/contracts.ts';
import { renewals, termFields, units, type Evidence, type Source } from '../../types/evidence.ts';
import { openDetail } from '../archive/detail.ts';
import { highlight, type Reader } from './reader.ts';

const steps: Record<string,string> = {
  plan:'解析条件', sql:'核定范围', search:'检索', supplemental_search:'缺证补查',
  read_parent:'回取原文', amendments:'核对补充协议', version_diff:'比较版本', compare:'归纳差异',
  generate:'模型选句', validate:'校验引用', supplements:'补充协议', compare_versions:'版本差异',
  retry:'补查', synthesize:'归纳', retrieve:'检索', fallback:'补查', synthesis:'归纳',
};
const planLabels: Record<string,string> = {
  qwen:'主题由 Qwen 识别，合同范围和条件由系统核对。', rules_fallback:'云端主题识别未成功，已按本地规则解析。',
  previous_page:'已沿用首次识别的主题。', rules:'按本地规则解析。', rules_scope:'已按本地规则核对范围和条件。',
};
const methods = {hybrid:'混合检索',lexical:'词法检索',none:'无可检索版本'};
const output = {structured:'档案字段',extractive:'原文摘录',model_assisted:'模型辅助选句'};
const synthesis: Record<string,string> = {
  verified:'已核对引用原文和期限差值，请确认条款适用条件。', rejected:'模型响应超时或未通过校验，已保留原文证据。',
  consent_required:'本次未授权发送至百炼，已保留原文证据。', unconfigured:'模型未配置，已保留原文证据。',
  insufficient:'没有适合生成的证据。',budget:'超过单次生成预算，已保留原文证据。',
};
export function traceSteps(events: Step[]) {
  return html`<ol>${events.map(event => html`<li>${steps[event.tool] || event.tool}
    ${event.elapsed_ms != null && ' · 累计 ' + event.elapsed_ms + ' ms'}
    ${event.source && planLabels[event.source] && ' · ' + planLabels[event.source]}</li>`)}</ol>`;
}

export function scopeDetails(result: ResultPage) {
  const {search, data} = result;
  const f = {...search.scope.filters,...data.filters,...data.scope.filters};
  const parts = [search.label];
  if (f.kind) parts.push(kinds[f.kind as Kind] || f.kind);
  if (data.scope.party || f.party) parts.push('主体 ' + (data.scope.party || f.party));
  if (f.minimum_amount != null) parts.push('金额 ' + (f.minimum_inclusive === false ? '> ' : '≥ ') + money(f.minimum_amount,f.currency));
  if (f.maximum_amount != null) parts.push('金额 ' + (f.maximum_inclusive === false ? '< ' : '≤ ') + money(f.maximum_amount,f.currency));
  if (!f.minimum_amount && !f.maximum_amount && f.currency) parts.push('币种 ' + f.currency);
  if (f.expires_from || f.expires_to) parts.push(`到期 ${f.expires_from || '不限'} 至 ${f.expires_to || '不限'}`);
  const t = f.reviewed_terms;
  if (t) {
    const op: Record<string,string> = { lt:'<',le:'≤',gt:'>',ge:'≥',eq:'=' };
    parts.push('仅按复核通过的条款筛选');
    if (t.days != null) parts.push(`付款期限 ${op[t.period_op]} ${t.days}${units[t.unit]}`);
    if (t.renewal_mode) parts.push(renewals[t.renewal_mode]);
    if (t.penalty != null) parts.push(`${t.daily ? '每日' : ''}违约金 ${op[t.penalty_op]} ${t.penalty}%`);
    if (t.sort) parts.push('按匹配的最长付款期限' + (t.sort === 'asc' ? '升序' : '降序'));
  }
  return parts.filter(Boolean).join(' · ');
}

function linked(row: Row, source: Source): Evidence | null {
  if (!row.version_id || !row.version) return null;
  return { ...source,contract_id:row.contract_id,version_id:row.version_id,version:row.version,title:row.title,number:row.number };
}

function cell(row: Row, topic: string, reader: Reader) {
  const item: Finding | undefined = row.topics ? row.topics.find(item => item.topic === topic) : row;
  const reviewed = row.reviewed_terms?.filter(r => r.clause.topic === topic) || [];
  function cite(source: Source) {
    const hit = linked(row,source);
    return hit && reader.source(hit,topic);
  }
  const evidence = item?.evidence || [];
  const extract = item?.clauses || [];
  const summary = item?.summary?.text;
  return html`${reviewed.map(r => html`<div class="reviewed">
    <div class="fact">${termFields(r.clause).map(([key,value]) => key + ' ' + value).join(' · ')}
      ${r.citation ? reader.byId(r.citation) : cite(r.clause.source)}</div>
    <small>${r.action === 'correct' ? '已修正' : '已确认'}</small></div>`)}
    ${evidence.length ? html`<div class="fact">
      ${!reviewed.length && html`<span class="extract">${summary || evidence[0].text}</span>`}
      ${evidence.map(cite)}</div>` :
      html`<span class="gap">${states[item?.status || ''] || '证据不足'}</span>`}
    ${Boolean(evidence.length || extract.length) && html`<details class="row-sources">
      <summary>条款与依据</summary>
      ${item?.retrieval_mode && html`<small>${methods[item.retrieval_mode]}</small>`}
      ${summary && html`<p>${summary}</p>`}
      ${extract.map(c => html`<div><small>提取候选 · 待核对</small>${clauseFields(c)}${cite(c.source)}</div>`)}
      ${evidence.map(s => html`<blockquote>${s.text} ${cite(s)}</blockquote>`)}</details>`}
    ${item?.amendments?.map(link => html`<details><summary>补充协议</summary><p>${link.scope_note}</p>
      ${reader.source(link.base,topic,'主合同 V' + link.base.version)}
      ${reader.source(link.amendment,topic,'补充协议 V' + link.amendment.version)}</details>`)}`;
}

function changes(diff: VersionChange, reader: Reader) {
  const names = {added:'新增',modified:'修改',removed:'删除'};
  if (!diff.term_changes?.length) return null;
  return html`<details class="change-summary">
    <summary>自动提取的条款变化 · ${diff.term_changes.length} 项</summary>
    <small>多条无法唯一配对时会分列新增和删除，请核对双方原文。</small>
    ${diff.term_changes.map(change => html`<div>
      <strong>${topics[change.topic] || change.topic} · ${names[change.kind]}</strong>
      ${(['old','new'] as const).map(side => {
        const clause = change[side];
        if (!clause) return null;
        const version = side === 'old' ? diff.from : diff.to;
        const version_id = side === 'old' ? diff.old_version_id : diff.new_version_id;
        const hit = {...clause.source,contract_id:diff.contract_id,version_id,version,title:diff.title};
        return html`<p>${reader.source(hit,change.topic,'V' + version + ' 原文')}
          ${termFields(clause).map(([key,value]) => key + ' ' + value).join(' · ')}</p>`;
      })}
    </div>`)}
  </details>`;
}

function summary(a: Analysis, result: ResultPage, reader: Reader, detail: (id: string) => void) {
  const plan = a.steps.find(step => step.tool === 'plan')?.source;
  const refs = (ids: number[]) => ids.map(reader.byId);
  return html`${plan && plan !== 'rules' && html`<p class="hint">${planLabels[plan]}</p>`}
    ${a.totals && html`<div class="sum"><span>全部匹配档案合计</span>
      ${a.totals.groups.map(g => html`<strong>${money(g.amount,g.currency)}</strong><span>${g.count} 份</span>`)}
      ${a.totals.without_amount_or_currency > 0 && html`<span>${a.totals.without_amount_or_currency} 份缺金额或币种，已排除</span>`}</div>`}
    ${a.summary.map(s => html`<p class="analysis-line">${s.text} ${refs(s.citations)}</p>`)}
    ${a.amendments.map(s => html`<p class="analysis-line">补充协议 · ${s.scope} ${refs(s.citations)}</p>`)}
    ${a.changes.map(s => html`<p class="analysis-line">${button(s.title, () => detail(s.contract_id),'contract-link')}
      V${s.from} → V${s.to} · 正文片段新增 ${s.counts.added} · 修改 ${s.counts.modified} · 删除 ${s.counts.removed}</p>
      ${changes(s, reader)}`)}
    ${a.comparisons.map(s => html`<p class="analysis-line">${s.text} ${refs(s.citations)}</p>`)}
    ${a.lines.map(s => html`<p class="analysis-line">${s.sentence} ${reader.byId(s.citation)}</p>`)}
    ${a.model !== 'off' && html`<p class="hint">${synthesis[a.model] || a.model}</p>`}
    ${a.coverage.length > 0 && html`<p class="coverage">本页有据　${a.coverage.map(c =>
      `${topics[c.topic] || c.topic} ${c.count}/${a.page_count}`).join('　·　')}</p>`}
    ${a.missing.length > 0 && html`<details class="gaps"><summary>${a.missing.length} 项需人工核对</summary>
      ${a.missing.map(s => html`<p>${[result.data.rows.find(r => r.contract_id === s.contract_id)?.title,
        topics[s.topic], s.reason].filter(Boolean).join(' · ')}</p>`)}</details>`}`;
}

export function report(app: Workspace, owner: AbortSignal, result: ResultPage, reader: Reader) {
  const { data, search, offset } = result;
  const a = data.analysis;
  const literal = search.mode === 'full_text';
  const keys = data.scope.topics || (data.scope.topic ? [data.scope.topic] : []);
  const detail = (id: string) => openDetail(app, owner, id);
  const title = literal ? '原文检索结果' : !keys.length ? '合同查询结果' :
    keys.map(t => topics[t] || t).join('与') + '比较';
  const version = (r: Row) => r.version ? 'V' + r.version : '未发布';
  const contract = (r: Row) => button(r.title, () => detail(r.contract_id),'contract-link');
  const name = (r: Row) => html`${contract(r)}<small>${[r.number,version(r)].filter(Boolean).join(' · ')}</small>`;
  function literalResult(row: Row) {
    return html`<section class="literal-hit">${name(row)}
      ${row.evidence?.map(s => {
        const hit = linked(row,s);
        return html`<p>${highlight(s.text || '',search.question)} ${hit && reader.source(hit)}</p>`;
      })}
      ${Boolean(row.context?.length) && html`<details><summary>同页或同段上下文</summary>
        ${row.context?.map(s => {
          const hit = linked(row,s);
          return html`<small>${s.position === 'before' ? '上文' : '下文'}</small>
            <p>${s.text} ${hit && reader.source(hit)}</p>`;
        })}</details>`}</section>`;
  }
  function matrix(group: string[]) {
    return html`<div class="table-wrap matrix"><table class="${group.length === 1 ? 'single' : ''}">
      <thead><tr><th>合同</th>${group.map(t => html`<th>${topics[t] || t}</th>`)}</tr></thead>
      <tbody>${data.rows.map(r => html`<tr><td>${name(r)}</td>${group.map(t =>
        html`<td data-label="${topics[t] || t}"><div>${cell(r,t,reader)}</div></td>`)}</tr>`)}</tbody></table></div>`;
  }
  const groups: string[][] = [];
  for (let i = 0; i < keys.length; i+=2) groups.push(keys.slice(i,i+2));
  const table = !data.rows.length ? empty('没有符合条件的结果','请核对查询范围、筛选条件和版本发布状态。') :
    literal ? data.rows.map(literalResult) : groups.length ? groups.map(matrix) :
      data.rows.map(r => html`<div class="row-button"><span>${name(r)}
        <small>甲方 ${r.party_a || '未填写'} · 乙方 ${r.party_b || '未填写'}</small>
        <small>${tiny(money(r.amount,r.currency),'到期 ' + (r.expires_on || '未填写'))}</small></span></div>`);
  return html`<h2>${title}</h2><div class="report-meta"><span>${data.count} ${literal ? '个命中片段' : '份合同'}</span><i></i>
    <span>${scopeDetails(result)}</span>
    ${!a && !literal && data.analysis_mode && html`<i></i><span>${output[data.analysis_mode]}</span>`}</div>
    ${data.rows.length > 0 && (data.truncated || offset > 0 || data.next_offset != null) &&
      html`<small>本页显示第 ${offset+1}–${offset+data.rows.length} ${literal ? '个片段' : '份合同'}
        ${data.truncated && offset+data.rows.length < data.count && data.next_offset == null && ' · 可缩小范围查看其余结果'}</small>`}
    ${a && summary(a, result, reader, detail)}
    ${table}
    ${keys.length > 0 && data.rows.length > 0 && html`<div class="report-note">${icon('info',16)}
      <div>证据不足时请核对原件。${keys.includes('payment') && '比较付款期限时，请区分阶段、单位和起算条件。'}</div></div>`}
    ${a && html`<details class="trace"><summary>${icon('layers',15)}查看检索步骤和引用 · ${a.steps.length} 步${icon('down',14)}</summary>
        ${traceSteps(a.steps)}
        ${a.citations.map(hit => html`<p>${reader.byId(hit.citation)} ${hit.title} · V${hit.version} · ${hit.text}</p>`)}
      </details>`}`;
}
