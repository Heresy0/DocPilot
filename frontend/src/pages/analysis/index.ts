import { message, RequestError } from '../../api/client.ts';
import { brand, button, loading, pager, type Region } from '../../components/controls.ts';
import { find, html } from '../../components/html.ts';
import { icon } from '../../components/icons.ts';
import type { Destination, Workspace } from '../../layouts/workspace.ts';
import type { Grants, ResultPage, Results, Search } from '../../types/analysis.ts';
import type { Scope } from '../../types/contracts.ts';
import { composer } from './composer.ts';
import { reader } from './reader.ts';
import { report } from './report.ts';
import { checkResults, requestBody, routes } from './request.ts';

export function analysis(app: Workspace, page: Region, destination: Destination) {
  let view = new AbortController();
  const turns: ResultPage[] = [];
  function reset(isResult = false) {
    view.abort();
    view = new AbortController();
    app.bar(isResult ? '分析结果' : '');
    page.root.className = isResult ? 'result' : 'home';
    page.root.scrollTop = 0;
    return AbortSignal.any([page.signal,view.signal]);
  }
  function home(scope: Scope, draft = '', error = '') {
    turns.length = 0;
    composer(app, reset(), page.root, scope, (s,once) => void run(s,once), draft,false,error);
  }
  function show(result: ResultPage, followDraft = '', error = '') {
    const signal = reset(true);
    const { search, data, offset, back } = result;
    const panel = reader(app, page.root, signal, result);
    const content = report(app,signal,result,panel);
    const follow = search.mode === 'analysis' && data.rows.length > 0;
    const edit = () => home(search.scope,search.question);
    const previous = turns.length > 0 && button(html`${icon('left',14)}上一轮`, () => show(turns.pop()!), 'text-button');
    const next = data.next_offset;
    page.show(html`<section class="conversation"><div class="result-scroll">
        <div class="result-body">
          <div class="question">${search.question}</div>
          <div class="assistant-label">${brand}DocPilot ${panel.toggle()}</div>
          <article>${content}</article>
          ${(back.length > 0 || next != null) && pager('本页 ' + data.rows.length + (search.mode === 'full_text' ? ' 个片段' : ' 份合同'),
            back.length ? () => void run(search,undefined,back.at(-1)!,back.slice(0,-1)) : undefined,
            next != null ? () => void run(search,undefined,next,[...back,offset]) : undefined)}
          <div class="inline-actions report-actions">${previous}
            ${button(html`${icon('pen',15)}修改查询`, edit,'text-button')}</div>
        </div>
      </div>${follow && html`<div class="follow-wrap"></div>`}</section>
      <aside class="evidence" aria-label="原文证据" tabindex="-1" hidden></aside>`);
    panel.mount();
    if (follow) composer(app, signal, find(page.root,'.follow-wrap'),
      {previous:{trace:data.trace_id,count:data.rows.length}}, (s,once) => {
        turns.push(result);
        void run(s,once);
      }, followDraft,true,error);
    find(page.root,'.result-scroll').scrollTop = 0;
    page.root.focus({preventScroll:true});
  }
  async function run(search: Search, grants?: Grants, offset = 0, back: number[] = []) {
    const signal = reset();
    page.show(html`<div class="welcome">${loading(search.mode === 'analysis' ? '正在分析合同…' : '正在检索合同…')}
      <div class="below-composer">${button('停止等待', () => home(search.scope, search.question),'text-button')}</div></div>`);
    let rendering = false;
    try {
      const body = requestBody(search,app.config.analysis_provider,grants,offset);
      const data = checkResults(await app.api.write<Results>(routes[search.mode], signal, body),search.mode,offset);
      if (signal.aborted) return;
      if (!search.planId && data.analysis?.steps.some(step => step.tool === 'plan' && step.source === 'qwen'))
        search = {...search,planId:data.trace_id};
      rendering = true;
      show({data,search,offset,back});
      app.refreshRecent();
    } catch (error) {
      // Rendering replaces the waiting view, so its signal may already be
      // aborted. Only discard a canceled request or a page we have left.
      if (page.signal.aborted || (!rendering && signal.aborted)) return;
      if (error instanceof RequestError && error.status === 409) {
        if (search.scope.previous) home(search.scope,search.question,message(error) + ' 请退出追问后重新选择合同。');
        else home(search.scope,search.question,message(error));
      } else if (grants && search.scope.previous && turns.length) show(turns.pop()!,search.question,message(error));
      else home(search.scope,search.question,message(error));
    }
  }
  home(destination.scope || {});
}
