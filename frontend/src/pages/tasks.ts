import { message, query } from '../api/client.ts';
import { button, empty, failure, Modal, pager, Region, select, status, tiny, tool, when } from '../components/controls.ts';
import { find, html, on, render } from '../components/html.ts';
import { icon } from '../components/icons.ts';
import type { Destination, Workspace } from '../layouts/workspace.ts';
import { stages, states, type Detail, type Page, type TaskState } from '../types/contracts.ts';
import { ocrReview, retryTask } from './archive/actions.ts';
import { openDetail } from './archive/detail.ts';

interface Run { attempt:number; stage:string; status:string; started_at:string; finished_at:string | null }
interface Job extends TaskState {
  library_id:string; contract_id:string; title:string; number:string; version:number; created_at:string;
  retryable:boolean; runs:Run[];
}
const filters = [['','全部'],['running','处理中'],['awaiting_review','待复核'],['failed','已失败'],['succeeded','已完成'],['queued','排队中']];
const progress = (job: Job) => {
  const levels = ['parse','index','ready'];
  const at = job.status === 'awaiting_review' ? 0 : levels.indexOf(job.stage);
  return html`<div class="progress" aria-label="${stages[job.stage]} · ${states[job.status]}">
    ${levels.map((stage,i) => {
      const tone = job.status === 'succeeded' || i < at ? 'done' :
        i === at ? job.status === 'awaiting_review' ? 'review' : job.status : 'later';
      return html`<span class="${tone}"><i>${tone === 'done' && icon('check',10)}</i>${stages[stage]}</span>`;
    })}</div>`;
};

export function tasks(app: Workspace, page: Region, dest: Destination) {
  let filter = '';
  let contract = dest.contract;
  let expanded = '';
  let list: Region;
  const limit = 12;
  function renderList(offset = 0) {
    list?.cancel();
    function reset() { expanded = ''; renderList(); }
    page.show(html`<section class="content"><div class="section-title"><h2>处理任务</h2>
      <div class="inline-actions">${select('library','任务合同库',app.choices,app.library,on('change', e => {
        app.changeLibrary((e.currentTarget as HTMLSelectElement).value);
        contract = undefined;
        reset();
      }))}${tool('refresh','刷新任务', () => renderList(offset))}</div></div>
      <div class="tabs">${filters.map(([key,label]) => button(label, () => { filter = key; reset(); },
        'tab',html`aria-pressed="${String(filter === key)}"`))}</div>
      ${contract && button('清除指定合同', () => {contract = undefined; reset();},'text-button')}
      <div class="jobs-area"></div></section>`);
    list = new Region(find(page.root,'.jobs-area'), page.signal);
    const path = '/api/contract-tasks' + query({library_id:app.library,contract_id:contract,status:filter,limit,offset});
    void list.load(signal => app.api.get<Page<Job> & {total:number}>(path,signal), (data,signal) => {
      if (offset && !data.items.length) return reset();
      if (!data.items.length) return list.show(empty('暂无此类任务','切换状态或合同库查看更多处理记录。'));
      const refresh = () => renderList(offset);
      function review(job: Job) {
        const modal = new Modal(signal, '核对待复核版本');
        void modal.load(owner => app.api.get<Detail>('/api/contracts/'+job.contract_id,owner), detail => {
          const version = detail.versions.find(v => v.id === job.version_id && v.state === 'awaiting_review');
          modal.close();
          if (!version || !app.canEdit(detail.library_id)) { refresh(); return; }
          ocrReview(app,signal,detail,version,refresh);
        });
      }
      function jobLine(job: Job) {
        const open = job.id === expanded;
        const toggle = () => { expanded = open ? '' : job.id; draw(); };
        const jobStatus = job.status === 'awaiting_review' ? '待复核' : states[job.status];
        return html`<div class="job ${open ? 'expanded' : ''}" data-job="${job.id}">
          <div class="job-line">
            ${button(html`${icon(open ? 'down' : 'chevron',15)}
              <span>${tiny(job.title, job.number + '　·　V' + job.version)}</span>`,
              toggle,'job-title',html`aria-expanded="${String(open)}"`)}
            ${progress(job)}<div title="${jobStatus}">${status(job.status)}</div>
            <time>${when(job.created_at)}</time>
            <div class="job-action">${job.status === 'awaiting_review' && app.canEdit(job.library_id)
              ? button('复核扫描件', () => review(job),'text-button')
              : job.status === 'failed' && job.retryable && app.canEdit(job.library_id)
                ? button('重试', () => retryTask(app,signal,job.id,job.title+' · V'+job.version,refresh),'text-button')
                : button(open ? '收起' : '查看详情',toggle,'text-button')}</div>
          </div>
          ${open && html`<div class="attempt">
            <strong>${app.libraries.find(l => l.id === job.library_id)?.name} · ${stages[job.stage] || job.stage} · ${job.attempts} 次尝试</strong>
            ${job.last_error && html`<p class="error">${job.last_error}</p>`}
            ${job.runs.map(r => html`<p>第 ${r.attempt} 次 · ${stages[r.stage] || r.stage} · ${states[r.status] || r.status}
              <small>${when(r.started_at)} → ${when(r.finished_at)}</small></p>`)}
            <div class="job-check" role="status"></div>
            ${button(html`查看合同${icon('chevron',14)}`, () => openDetail(app,signal,job.contract_id,refresh),'text-button')}
          </div>`}</div>`;
      }
      let check: AbortController | undefined;
      const paused = () => document.hidden || !!document.querySelector('dialog[open]');
      const active = () => data.items.some(j => j.status === 'running' || j.status === 'queued');
      let remaining = 40;
      let timer: number;
      signal.addEventListener('abort', () => window.clearTimeout(timer), { once:true });
      function schedule() {
        if (signal.aborted || !active()) return;
        if (remaining > 0) timer = window.setTimeout(update, 3000);
        else find(list.root,'.list-check').textContent = '自动刷新已暂停，可点击刷新任务获取最新进度。';
      }
      async function update() {
        if (signal.aborted) return;
        if (paused()) return schedule();
        remaining--;
        try {
          const latest = await app.api.get<typeof data>(path, signal);
          if (signal.aborted) return;
          if (paused()) return schedule();
          if (!latest.items.length) return refresh();
          if (JSON.stringify(latest) !== JSON.stringify(data)) {
            const focused = document.activeElement?.closest<HTMLElement>('[data-job]');
            const focusId = focused?.dataset.job;
            const action = document.activeElement?.closest('.job-action');
            data = latest;
            draw();
            if (focusId) {
              const row = Array.from(list.root.querySelectorAll<HTMLElement>('[data-job]'))
                .find(r => r.dataset.job === focusId);
              row?.querySelector<HTMLButtonElement>(action ? '.job-action button' : '.job-title')?.focus({preventScroll:true});
            }
          }
          schedule();
        } catch (error) {
          if (!signal.aborted) find(list.root,'.list-check').textContent = message(error) + ' 请刷新任务。';
        }
      }
      function draw() {
        check?.abort();
        list.show(html`<div class="jobs list">
          <div class="job-head"><span>合同与版本</span><span>处理进度</span><span>状态</span><span>创建时间</span><span>操作</span></div>
          ${data.items.map(jobLine)}</div><div class="list-check hint" role="status"></div>
          ${pager(`第 ${offset+1}–${offset+data.items.length} 项，共 ${data.total} 项`,
            offset ? () => {expanded='';renderList(offset-limit);} : undefined, data.next_offset != null ?
              () => {expanded='';renderList(data.next_offset!);} : undefined)}`);
        const job = data.items.find(job => job.id === expanded);
        if (!job) return;
        const target = find(list.root,'.job-check');
        check = new AbortController();
        const life = AbortSignal.any([check.signal,signal]);
        const verify = async () => {
          if (life.aborted || paused()) return;
          try {
            const current = await app.api.get<TaskState>('/api/contract-tasks/'+job.id,life);
            if (!life.aborted && !paused() && (current.status !== job.status || current.attempts !== job.attempts ||
                current.stage !== job.stage)) refresh();
          } catch (error) {
            if (!life.aborted) render(target,failure(error,refresh));
          }
        };
        void verify();
      }
      draw();
      schedule();
    });
  }
  renderList();
}
