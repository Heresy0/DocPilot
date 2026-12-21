import { button, Modal, money, Region, select, status, tabs, tiny, tool, when } from '../../components/controls.ts';
import { find, html, on, render } from '../../components/html.ts';
import { icon } from '../../components/icons.ts';
import { sourceButton } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import { fieldLabels, kinds, roles, stages, states, type Detail, type Fields, type Version } from '../../types/contracts.ts';
import { reference } from '../../types/evidence.ts';
import { ocrReview, retryTask } from './actions.ts';
import { amendments } from './amendments.ts';
import { structured } from './structured.ts';
import { comparable, compareVersions } from './diff.ts';
import { recentUploads, recordForm, versionForm } from './forms.ts';

function fieldGrid(record: Fields) {
  return html`<dl class="fields-data">${(Object.keys(fieldLabels) as Array<keyof Fields>).map(key =>
    html`<div><dt>${fieldLabels[key]}</dt><dd>${key === 'amount' ? money(record.amount) : record[key] || '未填写'}</dd></div>`)}</dl>`;
}
function clues(version: Version) {
  const lines = Object.entries(version.field_evidence || {}).flatMap(([field, stored]) => {
    const label = fieldLabels[field as keyof Fields] || field;
    return (Array.isArray(stored) ? stored : [stored]).flatMap(item => {
      const value = typeof item === 'string' ? item : item?.text || item?.excerpt || item?.quote || item?.value;
      return value ? [html`<li>${label}${item.page ? ' · 第 ' + item.page + ' 页' : ''} · ${String(value)}</li>`] : [];
    });
  });
  return lines.length > 0 && html`<details><summary>字段原文线索</summary><ul>${lines}</ul></details>`;
}

export function openDetail(app: Workspace, owner: AbortSignal, id: string, changed?: () => void, upload = false) {
  const modal = new Modal(owner, '合同详情', 'drawer detail');
  let tab = '概览';
  let timer: number | undefined;
  let dirty = false;
  let scroll = 0;
  let structuredId = '';
  let tabView: AbortController | undefined;
  const path = '/api/contracts/' + id;
  function reload() {
    dirty = true;
    load();
  }
  function load(quiet = false) {
    window.clearTimeout(timer);
    if (modal.signal.aborted) return;
    scroll = modal.root.querySelector('.dialog-content')?.scrollTop || 0;
    void modal.load(signal => app.api.get<Detail>(path, signal), show, quiet);
  }
  modal.signal.addEventListener('abort', () => {
    window.clearTimeout(timer);
    if (dirty && !owner.aborted) changed?.();
  }, { once:true });

  function show(detail: Detail, signal: AbortSignal) {
    const library = app.libraries.find(l => l.id === detail.library_id);
    const writable = app.canEdit(detail.library_id);
    const current = detail.versions.find(v => v.id === detail.current_version_id);
    const latest = detail.versions[0];
    const hasDiff = comparable(detail).length > 1;
    const uploadVersion = () => versionForm(app, signal, detail, () => { tab = '版本记录'; reload(); });
    const ask = (version?: Version) => {
      app.changeLibrary(detail.library_id);
      app.go('home', { scope: { contracts: [{id, number:detail.number, title:detail.title}],
        version: version ? { id:version.id, number:version.number } : undefined } });
    };
    const diffButton = () => hasDiff && button(html`比较版本 ${icon('chevron',14)}`,
      () => compareVersions(app, signal, detail), 'text-button');

    function versionCard(v: Version, full: boolean) {
      const active = current?.id === v.id;
      const task = v.task;
      const hit = reference(detail, v);
      return html`<article class="version-line">
        <div class="doc-line"><span class="file-type ${v.file_format}">${v.file_format.toUpperCase()}</span>
          <div>${tiny(v.filename, `V${v.number}　·　${active ? '当前版本' : v.state === 'ready' ? '历史版本' : '未发布'}　·　${when(v.created_at)}`)}</div>
        </div>
        ${full && status(task?.status === 'running' ? 'running' : v.state)}
        ${full && html`<div class="version-meta">
          ${task && html`<p class="hint">任务 · ${stages[task.stage] || task.stage} · ${states[task.status]} · ${task.attempts} 次尝试</p>
            ${task.last_error && html`<p class="error">${task.last_error}</p>`}`}
          ${v.ocr_reviewed_at && html`<small>扫描件复核于 ${when(v.ocr_reviewed_at)}</small>`}
          <details><summary>查看版本字段</summary>${fieldGrid(v)}</details>${clues(v)}
        </div>`}
        <div class="inline-actions">
          ${(v.state === 'ready' || writable) && sourceButton(app, signal, hit)}
          ${full && v.state === 'ready' && button('分析 V' + v.number, () => ask(v), 'text-button')}
          ${full && v.state === 'ready' && button(writable ? '复核提取结果' : '查看提取结果', () => {
            structuredId = v.id;
            switchTab('结构化字段');
          }, 'text-button')}
          ${full && writable && v.state === 'awaiting_review' && button('复核扫描件', () =>
            ocrReview(app, signal, detail, v, reload), 'button primary')}
          ${full && writable && task?.status === 'failed' && button('重试任务', () =>
            retryTask(app, signal, task.id, v.filename, reload), 'text-button')}
          ${full && writable && button('核验字段', () => versionForm(app, signal, detail, reload, v), 'text-button')}
        </div>
      </article>`;
    }
    function overview() {
      return html`<div class="subheading"><h3>基本信息</h3>
        ${current && html`<span class="status done">当前版本 V${current.number}</span>`}</div>
        ${fieldGrid(detail)}
        <div class="subheading"><h3>合同原件</h3>${diffButton()}</div>
        ${current ? versionCard(current,false) : html`<p class="muted">首版尚未发布。</p>`}
        ${latest && latest.id !== current?.id && writable && html`<p class="note">
          最新上传 V${latest.number} · ${states[latest.task?.status || latest.state]}
          ${button('查看版本记录', () => switchTab('版本记录'), 'text-button')}</p>`}
        <div class="subheading"><h3>所属合同库</h3></div>
        <div class="belongs">${icon('book',17)}${library?.name}<small>${library && roles[library.permission]}权限</small></div>
        <div class="inline-actions history-links">
          ${button('本合同任务', () => { app.changeLibrary(detail.library_id); app.go('tasks',{contract:id}); }, 'text-button')}
          ${writable && button('本合同操作审计', () => { app.changeLibrary(detail.library_id); app.go('admin',{contract:id}); }, 'text-button')}
        </div>`;
    }
    function switchTab(next: string) {
      tab = next;
      scroll = 0;
      draw();
      modal.root.querySelector<HTMLElement>('.tab[aria-pressed=true]')?.focus();
    }
    function draw() {
      tabView?.abort();
      tabView = new AbortController();
      const active = AbortSignal.any([signal, tabView.signal]);
      modal.show(html`<div class="detail-title"><span class="document-symbol">${icon('file',21)}</span>
          <div><h2>${detail.title}</h2><p>${detail.number}　·　${kinds[detail.kind]}</p></div>
          ${writable && tool('pen','编辑档案', () => recordForm(app, signal, reload, detail))}
          ${tool('refresh','刷新详情', () => load())}
        </div>
        ${tabs(['概览', '版本记录', '结构化字段', '补充协议'], tab, switchTab)}
        <div class="dialog-content"></div>
        <footer class="actions">
          ${writable && (app.config.upload_service || app.config.upload_paused) &&
            button('我的上传',()=>recentUploads(app,signal,detail,reload),'text-button')}
          ${writable && button(html`${icon('upload',16)}上传版本`, uploadVersion)}
          ${current && button(html`${icon('magic',17)}分析当前合同`, () => ask(), 'button primary')}</footer>`);
      const body = find(modal.root, '.dialog-content');
      if (tab === '补充协议') {
        amendments(app, new Region(body,active),detail);
        return;
      }
      if (tab === '结构化字段') {
        const ready = detail.versions.filter(v => v.state === 'ready');
        if (!ready.length) return render(body, html`<p class="muted">版本发布后可查看提取结果。</p>`);
        const version = ready.find(v => v.id === structuredId) || current || ready[0];
        render(body, html`<label>提取版本${select('version','提取版本', ready.map(v =>
          [v.id, 'V' + v.number + ' · ' + v.filename]), version.id, on('change', e => {
            structuredId = (e.currentTarget as HTMLSelectElement).value;
            scroll = 0;
            draw();
          }))}</label><div class="extraction"></div>`);
        structured(app, new Region(find(body,'.extraction'),active), detail,version,reload);
        return;
      }
      render(body, tab === '概览' ? overview() : html`<div class="subheading"><h3>全部版本</h3>${diffButton()}</div>
        ${detail.versions.map(v => versionCard(v, true))}
        ${!detail.versions.length && html`<p class="muted">尚未上传合同原件。</p>`}`);
      body.scrollTop = scroll;
    }
    draw();
    if (upload && writable) {
      upload = false;
      uploadVersion();
    }
    if (detail.versions.some(v => ['queued', 'running'].includes(v.task?.status || ''))) {
      dirty = true;
      const poll = () => {
        if (signal.aborted) return;
        if (document.hidden || !modal.dialog.matches(':modal:last-of-type') || tab !== '概览' && tab !== '版本记录') {
          timer = window.setTimeout(poll, 3000);
        } else load(true);
      };
      timer = window.setTimeout(poll, 3000);
    }
  }
  load();
}
