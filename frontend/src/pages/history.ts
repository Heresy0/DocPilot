import { query } from '../api/client.ts';
import { button, empty, Modal, pager, tiny, tool, when, type Region } from '../components/controls.ts';
import { html } from '../components/html.ts';
import { icon } from '../components/icons.ts';
import { context, sourceButton } from '../components/source.ts';
import type { Destination, Workspace } from '../layouts/workspace.ts';
import type { Step } from '../types/analysis.ts';
import { states, topics, traceTitle, type HistoryPage, type Selection, type Trace } from '../types/contracts.ts';
import { locationLabel, type Evidence } from '../types/evidence.ts';
import { traceSteps } from './analysis/report.ts';
import { openDetail } from './archive/detail.ts';

interface RecordItem {
  library_id:string;
  contract_id:string;
  version_id:string | null;
  results:{topic:string; status:string}[];
}
interface Saved extends Trace {contracts: RecordItem[]; page_only?:boolean; pinned?:string}
interface Review {documents:Selection[]; evidence:(Evidence & {labels:(string|number)[]})[]; steps:Step[]}
const base = '/api/contract-query-traces';
function metadata(row: Trace) {
  return [when(row.created_at),row.result_count + (row.mode === 'full_text' ? ' 个命中片段' : ' 份合同'),
    row.elapsed_ms + ' 毫秒',row.offset ? '从第 ' + (row.offset+1) + ' 项开始' : ''].filter(Boolean).join(' · ');
}

function review(app: Workspace, owner: AbortSignal, trace: Trace) {
  const modal = new Modal(owner, '分析记录', 'drawer');
  const path = base + '/' + trace.id;
  void modal.load(async signal => {
    const saved = await app.api.get<Saved>(path,signal);
    const data = await app.api.get<Review>(path+'/review',signal);
    return {saved,data};
  }, ({saved,data},signal) => {
    const docs = new Map(data.documents.map(d => [d.id,d]));
    const canFollow = saved.mode === 'analysis' && docs.size > 0 && (!saved.offset || saved.page_only);
    const follow = () => app.go('home',{scope:{previous:{trace:saved.id,count:docs.size}}});
    modal.show(html`<div class="dialog-content stack">
      <div><h3>${traceTitle(saved)}</h3><p class="muted">${metadata(saved)}</p></div>
      <p class="note">历史仅保留主题、范围和证据位置，原文按当前权限重新读取。未保存原问题和完整回答。</p>
      <section><h3>该页合同${saved.pinned && ' · 固定历史版本'}</h3>
      ${saved.contracts.map(record => {
        const doc = docs.get(record.contract_id);
        const ref = data.evidence.find(r => r.version_id === record.version_id);
        const library = app.libraries.find(l => l.id === record.library_id);
        return doc && html`<div class="history-doc">
          ${button(doc.number+' · '+doc.title, () => openDetail(app,signal,doc.id),'contract-link')}
          <small>${[library?.name,ref ? 'V'+ref.version : record.version_id ? '版本标识 '+record.version_id.slice(0,8) : '未发布',
            ...record.results.map(r => (topics[r.topic] || r.topic)+' · '+(states[r.status] || r.status))].filter(Boolean).join('　')}</small>
        </div>`;
      })}
      ${docs.size === 0 && html`<p class="hint">当次查询没有返回合同。</p>`}</section>
      ${data.steps.length > 0 && html`<details class="trace"><summary>查看检索步骤</summary>${traceSteps(data.steps)}</details>`}
      <section><h3>原文证据 · ${data.evidence.length}</h3>
      ${data.evidence.map(hit => html`<div class="clause">
        <h4>${hit.title} · V${hit.version}</h4>
        <small>${hit.labels.map(k => typeof k === 'number' ? '引用 ' + k : topics[k] || k).join(' · ')}</small>
        <blockquote>${hit.text}</blockquote>
        ${sourceButton(app,signal,hit,'原件 · '+locationLabel(hit))}
        ${context(app,signal,hit)}</div>`)}
      ${!data.evidence.length && html`<p class="hint">这次查询没有引用原文片段。</p>`}</section>
      </div>${canFollow && html`<footer class="actions">${button('在该页合同中追问',follow,'button primary')}</footer>`}`);
  });
}

export function historyPage(app: Workspace, page: Region, dest: Destination) {
  const cursors: string[] = [];
  function load() {
    const path = base + query({before:cursors.at(-1),limit:15});
    void page.load(signal => app.api.get<HistoryPage>(path,signal), (data,signal) => {
      page.show(html`<section class="content">
        <div class="section-title"><h2>我的分析记录</h2>${tool('refresh','刷新记录', () => {
          cursors.length = 0; load(); app.refreshRecent();
        })}</div>
        <p class="muted">按主题和时间查找记录。打开时会重新核对合同、版本和原文权限。</p>
        ${data.items.length ? html`<div class="list">${data.items.map(t => button(
          html`${icon('history')}<span>${tiny(traceTitle(t),metadata(t))}</span>${icon('chevron',16)}`,
          () => review(app,signal,t),'row-button'))}</div>` :
          empty('暂无分析记录','完成查询后，可在这里回看仍有权限的证据。',button('新建分析', () => app.go('home')))}
        ${(cursors.length > 0 || data.next_before) && pager('第 '+(cursors.length+1)+' 页',
          cursors.length ? () => {cursors.pop(); load();} : undefined,
          data.next_before ? () => {cursors.push(data.next_before!); load();} : undefined)}
      </section>`);
      page.root.scrollTop = 0;
    });
  }
  load();
  if (dest.trace) review(app,page.signal,dest.trace);
}
