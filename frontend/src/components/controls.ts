import { find, html, on, render, type Content, type Markup } from './html.ts';
import { icon, type Icon } from './icons.ts';
import { message } from '../api/client.ts';
import { states } from '../types/contracts.ts';
import logo from '../assets/ribbon.svg';

export const brand = html`<img src="${logo}" alt="" class="mark">`;
export type Action = (event: MouseEvent) => void;
export const button = (label: Content, action: Action, cls = 'button', attributes?: Markup) =>
  html`<button type="button" class="${cls}" ${attributes} ${on('click', action)}>${label}</button>`;
export const tool = (name: Icon, label: string, action: Action, cls = '', disabled = false) =>
  button(icon(name), action, 'icon-button ' + cls, html`title="${label}" aria-label="${label}" ${disabled && 'disabled'}`);
export const tiny = (title: Content, detail: Content) => html`<strong>${title}</strong><small>${detail}</small>`;
export const empty = (title: string, hint: string, action?: Content) =>
  html`<div class="empty">${icon('search', 26)}<h3>${title}</h3><p>${hint}</p>${action}</div>`;
export const loading = (label = '正在读取…') => html`<p class="loading" role="status">${label}</p>`;
export const failure = (error: unknown, retry?: () => void) => html`<div class="empty" role="alert">
  ${icon('alert', 24)}<p class="error">${message(error)}</p>${retry && button('重新加载', retry)}</div>`;
export const status = (state: string) => {
  const tone: Record<string,string> = { succeeded: 'done', ready: 'done', running: 'running', failed: 'failed', awaiting_review: 'review' };
  return html`<span class="status ${tone[state] || 'queued'}">${states[state] || state}</span>`;
};
export type Options = [string, string][];
export const options = (list: Options, selected = '') => html`${list.map(([id, label]) =>
  html`<option value="${id}" ${id === selected && 'selected'}>${label}</option>`)}`;
export const select = (name: string, title: string, list: Options, selected?: string, attrs?: Markup) =>
  html`<select name="${name}" aria-label="${title}" ${attrs}>${options(list, selected)}</select>`;
export const tabs = (names: string[], current: string, choose: (name: string) => void) =>
  html`<div class="tabs">${names.map(name => button(name, () => choose(name), 'tab',
    html`aria-pressed="${String(name === current)}"`))}</div>`;
export const pager = (label: string, prev?: () => void, next?: () => void) =>
  html`<div class="pagination"><span>${label}</span><div>
    ${tool('left', '上一页', () => prev?.(), 'page-btn', !prev)}
    ${tool('chevron', '下一页', () => next?.(), 'page-btn', !next)}
  </div></div>`;
const dateTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' });
export const when = (date?: string | null) => date ? dateTime.format(new Date(date)) : '—';
export function money(amount?: string | null, currency?: string | null) {
  if (amount == null) return '未填写';
  const [whole, fraction] = amount.split('.');
  return [currency, whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (fraction ? '.' + fraction : '')].filter(Boolean).join(' ');
}

// A new read supersedes the previous one. Leaving its owner cancels both the
// network work and any deferred rendering, including polling.
export class Region {
  readonly root: HTMLElement;
  readonly signal: AbortSignal;
  private active?: AbortController;
  constructor(root: HTMLElement, owner: AbortSignal) { this.root = root; this.signal = owner; }
  show(content: Markup) {
    if (!this.signal.aborted) render(this.root, content);
  }
  cancel() { this.active?.abort(); }
  async load<T>(request: (signal: AbortSignal) => Promise<T>, done: (data: T, signal: AbortSignal) => void, quiet = false) {
    this.cancel();
    this.active = new AbortController();
    const signal = AbortSignal.any([this.signal, this.active.signal]);
    if (!quiet) this.show(loading());
    try {
      const data = await request(signal);
      if (!signal.aborted) done(data, signal);
    } catch (error) {
      if (!signal.aborted) this.show(failure(error, () => void this.load(request, done)));
    }
  }
}

let dialogId = 0;
export class Modal extends Region {
  readonly dialog: HTMLDialogElement;
  private readonly life: AbortController;
  private readonly trigger: HTMLElement | null;
  constructor(owner: AbortSignal, title: string, cls = '') {
    const dialog = document.createElement('dialog');
    const life = new AbortController();
    const signal = AbortSignal.any([owner, life.signal]);
    const trigger = document.activeElement;
    const id = 'dialog-' + ++dialogId;
    dialog.setAttribute('aria-labelledby', id);
    dialog.className = cls;
    render(dialog, html`<header class="dialog-header"><h2 tabindex="-1" id="${id}">${title}</h2>
      ${tool('close', '关闭', () => this.close())}</header><div class="modal-body"></div>`);
    super(find(dialog, '.modal-body'), signal);
    this.dialog = dialog;
    this.life = life;
    this.trigger = trigger instanceof HTMLElement ? trigger : null;
    signal.throwIfAborted();
    signal.addEventListener('abort', () => {
      this.cancel();
      dialog.close();
      dialog.remove();
      if (!owner.aborted && this.trigger?.isConnected) this.trigger.focus({ preventScroll: true });
    }, { once: true });
    dialog.addEventListener('cancel', event => { event.preventDefault(); this.close(); });
    document.body.append(dialog);
    dialog.showModal();
    find(dialog, 'h2').focus({ preventScroll: true });
  }
  close() { this.life.abort(); }
  content(content: Markup) { this.show(html`<div class="dialog-content">${content}</div>`); }
  form(fields: Markup, label: string, submit: (data: FormData, form: HTMLFormElement) => Promise<void>, extra?: Markup) {
    const save = async (event: SubmitEvent) => {
      event.preventDefault();
      const form = event.currentTarget as HTMLFormElement;
      if (form.ariaBusy === 'true') return;
      const issue = find(form, '[role=alert]');
      const area = find(form, 'fieldset') as HTMLFieldSetElement;
      const control = find<HTMLButtonElement>(form, '[type=submit]');
      issue.textContent = '';
      form.ariaBusy = 'true';
      const data = new FormData(form);
      area.disabled = control.disabled = true;
      control.textContent = '正在提交…';
      try {
        await submit(data, form);
      } catch (error) {
        if (this.signal.aborted) return;
        issue.textContent = message(error);
        issue.focus();
      } finally {
        form.ariaBusy = 'false';
        area.disabled = control.disabled = false;
        control.textContent = label;
      }
    };
    this.show(html`<form autocomplete="off" ${on('submit', save)}>
      <div class="dialog-content"><fieldset>${fields}</fieldset>
      <div class="form-error" role="alert" tabindex="-1"></div></div>
      <footer class="actions">${extra}${button('取消', () => this.close())}
      <button type="submit" class="button primary">${label}</button></footer></form>`);
  }
}
