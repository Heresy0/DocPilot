import { query } from '../../api/client.ts';
import { Modal, Region, select, type Options } from '../../components/controls.ts';
import { find, html, on } from '../../components/html.ts';
import { clauseFields, sourceButton } from '../../components/source.ts';
import type { Workspace } from '../../layouts/workspace.ts';
import { topics, type Detail } from '../../types/contracts.ts';
import { locationLabel, reference, type Clause, type Source } from '../../types/evidence.ts';
import { read } from '../../utils/fields.ts';

const kinds = { added:'新增', removed:'删除', modified:'修改' };
type Change<T> = { kind:keyof typeof kinds; old:T; new:T };
interface Diff {
  old_version_id: string;
  new_version_id: string;
  counts: Record<keyof typeof kinds, number>;
  includes_reviewed_ocr: boolean;
  term_changes?: (Change<Clause | null> & {topic:string})[];
  changes: Change<Source[]>[];
}

export const comparable = (detail: Detail) =>
  detail.versions.filter(v => v.state === 'ready' && ['pdf','docx'].includes(v.file_format));

export function compareVersions(app: Workspace, owner: AbortSignal, detail: Detail) {
  const versions = comparable(detail);
  if (versions.length < 2) return;
  const modal = new Modal(owner, '版本差异', 'wide');
  const options: Options = versions.map(v => [v.id, `V${v.number} · ${v.filename}`]);
  modal.content(html`<h3>${detail.title}</h3>
    <div class="fields" ${on('change', () => compare())}>
      <label>旧版本${select('old', '旧版本', options, versions[1].id)}</label>
      <label>新版本${select('new', '新版本', options, versions[0].id)}</label></div>
    <div class="diffs" aria-live="polite"></div>`);
  const area = new Region(find(modal.root, '.diffs'), modal.signal);
  function compare() {
    const values = new FormData();
    modal.root.querySelectorAll('select').forEach(s => values.set(s.name, s.value));
    const old_version_id = read(values, 'old');
    const new_version_id = read(values, 'new');
    area.cancel();
    if (old_version_id === new_version_id) {
      area.show(html`<p class="error">请选择两个不同的版本。</p>`);
      return;
    }
    const path = `/api/contracts/${detail.id}/version-diff` + query({old_version_id, new_version_id});
    void area.load(signal => app.api.get<Diff>(path, signal), (result, signal) => {
      const sides = ['old','new'] as const;
      const {added,removed,modified} = result.counts;
      function group(side: 'old' | 'new', sources: Source[], clause?: Clause) {
        const version = versions.find(v => v.id === result[`${side}_version_id`]);
        if (!sources.length || !version) return null;
        return html`<section class="diff ${side === 'old' ? 'before' : 'after'}">
          <strong>${side === 'old' ? '旧版本' : '新版本'} V${version.number}</strong>${clause && clauseFields(clause)}
          ${sources.map(s => html`<p>${s.text}</p>${sourceButton(app, signal, reference(detail, version, s),
            '原文 · ' + locationLabel(s))}`)}</section>`;
      }
      area.show(html`<p class="note">${added + removed + modified ?
        `正文片段　新增 ${added} · 删除 ${removed} · 修改 ${modified}` : '未检测到正文变化。'}
        ${result.includes_reviewed_ocr && ' 含 OCR 复核稿，请对照扫描页核实。'}</p>
        ${Boolean(result.term_changes?.length) && html`<h3>条款变化 · ${result.term_changes?.length} 项</h3>
          <p class="hint">条款从正文自动提取，无法唯一配对时分列新增和删除，请核对原文。</p>
          ${result.term_changes?.map(change => html`<article><h4>${topics[change.topic]} · ${kinds[change.kind]}</h4>
            <div class="diff-pair">${sides.map(side => {
              const clause = change[side];
              return clause && group(side, [clause.source], clause);
            })}</div></article>`)}<h3>原文变化</h3>`}
        ${result.changes.map(change => html`<article><h4>${kinds[change.kind]}</h4>
          <div class="diff-pair">${sides.map(side => group(side, change[side]))}</div></article>`)}`);
    });
  }
  compare();
}
