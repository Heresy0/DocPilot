const modes = {
  analysis:['magic','智能分析','按条款比较、统计金额并追问'],
  compare:['layers','合同检索','按合同查找条款和原文'],
  literal:['search','精确原文','查找原文中连续的字词']
};
const resultMode = () => S.page==='result' && S.result?.mode==='analysis' && S.result.ids.length>0;
function scopeText() {
  if (S.ids.length===1) return record(S.ids[0]).number + (S.pin?' · V'+S.pin:'');
  if (S.ids.length) return '已选 '+S.ids.length+' 份合同';
  return library(S.lib)?.name || '全部合同库';
}
function composer(follow=false) {
  const [name,label] = modes[S.mode];
  const count = Object.keys(S.filters).length;
  const controls = S.historyScope && !follow
    ? `<span class="fixed-scope">${icon('history',16)}历史追问 · ${S.ids.length} 份合同${S.pin?' · V'+S.pin:''}</span>`
    : follow
    ? `<span class="fixed-scope">${icon('layers',16)}本页 ${S.result.ids.length} 份合同${S.result.version?' · V'+S.result.version:''}</span>`
    : `${btn('mode-menu',icon(name,17)+`<span>${label}</span>`+icon('down',14),'mode-button','','aria-expanded="false"')}
        ${btn('scope-menu',icon('layers',17)+`<span title="${scopeText()}">${scopeText()}</span>`+icon('down',14),'scope-button','','aria-expanded="false"')}
        ${btn('filters',icon('filter',17)+`<span>筛选</span>${count?' '+count:''}`,'filters-button '+(count?'tinted':''),'query','aria-label="高级筛选" title="高级筛选"')}`;
  const placeholder = S.historyScope?'在历史记录的版本范围内追问…':follow?'在本页合同中继续追问…':S.mode==='literal'?'输入原文中的连续字词，如“发票”':'输入问题，查询或比较合同条款…';
  return `<form id="composer" class="composer ${follow?'follow':''}" autocomplete="off">
    <label class="sr" for="question">${follow?'继续追问':'输入合同问题'}</label>
    <textarea id="question" rows="${follow?1:2}" placeholder="${placeholder}" maxlength="600" required>${esc(S.query)}</textarea>
    <div class="composer-tools"><div>${controls}</div><div>
      ${S.mode==='analysis'?btn('consent',icon('shield',17)+'<span>模型授权</span>','consent-button','','aria-label="模型授权" title="本次模型授权"'):''}
      <button class="send" type="submit" aria-label="${follow?'提交追问':'提交查询'}" title="发送 · Enter">${icon('up',21)}</button>
    </div></div></form>`;
}
function homeView() {
  return `<section class="welcome" aria-label="新建分析">
    <div class="ask">${brand}<h2>Ask DocPilot</h2></div>
    ${composer()}
    <div class="below-composer">${S.historyScope?btn('new','退出历史追问','example-link'):btn('example','查看分析示例'+icon('arrow',15),'example-link')}</div>
  </section>`;
}
function reloadComposer() {
  S.allow = {};
  $('composer').outerHTML = composer(resultMode());
  $('question').focus();
}
function updateConsent() {
  const button = document.querySelector('.consent-button');
  if (!button) return;
  const count = Number(!!S.allow.plan)+Number(!!S.allow.summary);
  button.classList.toggle('tinted',!!count);
  button.innerHTML = icon('shield',17)+'<span>模型授权</span>'+(count?' '+count:'');
  button.title = count?'本次已选择 '+count+' 项授权':'本次模型授权';
}
function consentDialog() {
  dialog('本次模型授权',`<div class="dialog-content">
    <p class="note">合成数据预览。勾选只演示授权状态，不发送资料，不调用模型。</p>
    <label class="check-line"><input type="checkbox" id="plan" autocomplete="off" ${S.allow.plan?'checked':''}>
      <span>${tiny('Qwen 主题解析','检索前向 Qwen 发送本次问题，即使没有命中。问题可能包含公司名称。')}</span></label>
    <label class="check-line"><input type="checkbox" id="summary" autocomplete="off" ${S.allow.summary?'checked':''}>
      <span>${tiny('Qwen 模型归纳','发送本次问题、候选原句、引用编号和可比较的已复核期限。原句可能包含名称和金额。')}</span></label>
    <p class="hint">两项独立，仅用于本次提交。修改问题或范围、再次查询和追问均需重新授权。</p>
  </div>${controls('确认本次选择','set-consent')}`);
}
function choice(action, name, value, text, selected, description='') {
  return btn(action,icon(name,17)+`<span>${text}${description?'<small>'+description+'</small>':''}</span>`+
    (selected?icon('check',16):''),'choice '+(selected?'selected':''),value);
}
function chooseRecords() {
  const available = records.filter(d=>!S.lib || d.lib===S.lib);
  dialog('指定合同',`<div class="dialog-content">
    <p class="hint">${library(S.lib)?.name||'全部合同库'} · 选择要比较的当前版本。指定历史版本请从档案详情进入。</p>
    ${available.map(d=>`<label class="check-line"><input type="checkbox" name="target" value="${d.id}" ${S.ids.includes(d.id)?'checked':''}>
      <span>${tiny(d.title,d.number+' · V'+d.v+' · '+d.party)}</span></label>`).join('')}
    </div>${controls('应用选择','apply-scope')}`);
}
function filterDialog(forArchive) {
  const f = forArchive? S.archiveFilter : S.filters;
  const field = (key,label,options) => `<label>${label}<input name="${key}" value="${esc(f[key])}" ${options}></label>`;
  const lib = forArchive?`<label>合同库${select('library','合同库',libOptions,S.lib)}</label>`:'';
  dialog('高级筛选',`<form id="filter-form" data-archive="${forArchive}" autocomplete="off"><div class="dialog-content">
    <div class="fields">${lib}<label>合同类型${select('kind','合同类型',kindOptions,f.kind||'')}</label>
    ${field('party','合同主体','placeholder="公司全称" maxlength="200"')}
    ${forArchive?field('number','合同编号','placeholder="完整编号" maxlength="100"'):''}
    ${field('min','最低金额','inputmode="decimal" placeholder="不限"')}
    ${field('currency','币种','maxlength="3" placeholder="如 CNY"')}
    ${field('from','到期起日','type="date"')}${field('to','到期止日','type="date"')}
    </div><p id="form-error" role="alert"></p></div>
    <footer class="actions">${btn('clear-filter','清空','text-button push-left')}
    ${btn('dismiss','取消','button')}<button class="button primary" type="submit">应用筛选</button></footer></form>`);
}
function saveFilters() {
  const form = $('filter-form');
  const fields = Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,v.trim()]).filter(([,v])=>v));
  if (fields.currency) fields.currency = fields.currency.toUpperCase();
  let error = '';
  if (fields.min && !/^\d{1,16}(?:\.\d{1,2})?$/.test(fields.min)) error = '请填写最多两位小数的非负金额。';
  else if (fields.min && !fields.currency) error = '按金额筛选时，请同时指定币种。';
  else if (fields.currency && !/^[A-Z]{3}$/.test(fields.currency)) error = '币种需为三个英文字母。';
  else if (fields.from && fields.to && fields.from>fields.to) error = '到期止日不能早于起日。';
  if (error) { $('form-error').textContent = error; return; }
  dismiss();
  if (form.dataset.archive==='true') {
    changeLibrary(fields.library || '');
    delete fields.library;
    S.archiveFilter = fields;
    resetArchive();
  } else {
    S.filters = fields;
    reloadComposer();
  }
}
function matches(d,f,lib) {
  return (!lib || d.lib===lib) && (!f.kind || d.kind===f.kind) &&
    (!f.party || [d.party,'知衡科技有限公司'].includes(f.party.replace(/\s/g,''))) &&
    (!f.number || d.number===f.number) && (!f.min || (d.amount!=null && d.amount>=Number(f.min))) &&
    (!f.currency || (d.amount!=null && f.currency==='CNY')) &&
    (!f.from || d.expires>=f.from) && (!f.to || d.expires<=f.to);
}
function example() {
  changeLibrary(''); S.ids=demoIds; S.filters={}; S.pin=0;
  loadSample(demoQuestion,demoIds,['pay','breach'],{total:true});
}
function loadSample(question,ids,keys,{version=0,total=false,mode='analysis',follow=false}={}) {
  const hits = [];
  const literal = mode==='literal';
  for (const id of ids) {
    for (const hit of samples) {
      if (hit.id!==id || hit.v!==(version||record(id).v)) continue;
      if (literal ? hit.quote.includes(question) : keys.includes(hit.topic))
        hits.push({...hit, n:hits.length+1});
    }
  }
  S.mode = mode;
  const previous = follow ? {report:S.result, cite:S.cite, open:S.evidence} : null;
  S.result = { question, ids, keys, version, total, mode, hits, follow, previous, fromHistory:!!S.historyScope };
  S.historyScope=null;
  S.cite = 0;
  S.evidence = !evidenceOverlay.matches && !!hits.length;
  go('result');
}
function submitQuery() {
  const q = $('question').value.trim();
  const follow = resultMode();
  S.allow = {};
  updateConsent();
  if (!q) { $('question').focus(); return; }
  const ids = follow ? S.result.ids : records.filter(d =>
    (!S.ids.length || S.ids.includes(d.id)) && matches(d,S.filters,S.lib)).map(d=>d.id);
  const version = follow ? S.result.version : S.pin;
  if (S.mode==='literal') return loadSample(q,ids,[],{version,mode:'literal'});
  // Only project named topics from the in-memory samples. Never interpret arbitrary prompts.
  const keys = Object.entries({pay:/付款|支付|账期|结算/,breach:/违约|逾期/,renewal:/续约|续签/,end:/解除|终止/})
    .filter(([,re])=>re.test(q)).map(([key])=>key);
  const total = S.mode==='analysis' && /金额|合计|总价/.test(q);
  const unsupported = /(?:\d|超过|低于|高于|哪些|风险|筛选|公司|合同库|到期|差值|最[高低长短])/.test(q);
  if ((!keys.length && !total) || unsupported) {
    dialog('此问题没有预设结果',`<div class="dialog-content">
      <p>原型只展示合成合同的付款、违约、续约、解除和金额样例。可用筛选面板限定范围，或切换到精确原文查找连续字词。</p>
      <p class="note">例如“${follow?'续约条件呢？':'比较付款期限和违约责任'}”</p>
      </div>${controls('打开分析示例','example')}`);
    return;
  }
  loadSample(q,ids,keys,{version,total,mode:S.mode,follow});
}

function citeButton(hit) {
  return btn('cite',hit.n,'citation',hit.n-1,
    `aria-label="引用 ${hit.n}，${record(hit.id).title}，V${hit.v}，${hit.anchor}" aria-pressed="${S.evidence && S.cite===hit.n-1}"`);
}
function tableView(r) {
  if (!r.keys.length) return '';
  const single = r.keys.length===1;
  const cell = (id,key) => {
    const hit = r.hits.find(h=>h.id===id && h.topic===key);
    return `<td data-label="${topics[key]}">${hit?
      `<div class="fact">${hit.fact}${citeButton(hit)}</div><small>${hit.condition}</small>`:
      '<span class="gap">证据不足</span>'}</td>`;
  };
  // Keep at most two topic columns together at reading width.
  const groups = r.keys.length>2 ? [r.keys.slice(0,2), r.keys.slice(2)] : [r.keys];
  return groups.map(keys=>`<div class="table-wrap matrix"><table class="${single?'single':''}">
    <thead><tr><th>合同名称</th>${keys.map(k=>`<th>${topics[k]}</th>`).join('')}</tr></thead>
    <tbody>${r.ids.map(id=>`<tr><td>${btn('detail',record(id).title,'contract-link',id)}
    <small>${record(id).number} · V${r.version||record(id).v}</small></td>${keys.map(key=>cell(id,key)).join('')}</tr>`).join('')}</tbody>
  </table></div>`).join('');
}
function literalView(r) {
  if (!r.hits.length) return empty('未找到匹配的原文','在合成片段中尝试其他连续字词，例如“发票”。',btn('revise','修改检索','button'));
  return `<h2>精确原文检索</h2><p class="muted">共命中 ${r.hits.length} 个片段</p>${r.hits.map(hit=>
    `<section class="literal-hit"><h3>${record(hit.id).title} ${citeButton(hit)}</h3>
      <small>V${hit.v} · ${hit.anchor}</small><p>${highlight(hit.quote,r.question)}</p></section>`).join('')}`;
}
function highlight(text,term) {
  return text.split(term).map(esc).join(`<mark>${esc(term)}</mark>`);
}
function report(r) {
  if (!r.ids.length) return empty('没有符合条件的合同','请检查所选合同库、指定合同和筛选条件。',btn('revise','调整条件','button'));
  if (r.mode==='literal') return literalView(r);
  const missing = r.ids.flatMap(id=>r.keys.filter(k=>!r.hits.some(h=>h.id===id && h.topic===k)).map(k=>({id,k})));
  const gaps = missing.length;
  const amounts = r.ids.map(id=>record(id).amount).filter(n=>n!=null);
  const labels = r.keys.map(k=>topics[k]);
  const title = labels.length ? (labels.length>2?'合同条款':labels.join('与'))+(r.ids.length>1?'对比':'') : '合同金额汇总';
  const hasUnits = r.hits.some(h=>h.topic==='pay' && h.fact.includes('工作日')) &&
    r.hits.some(h=>h.topic==='pay' && h.fact.includes('自然日'));
  return `<h2>${title}</h2>
    <div class="report-meta"><span>${r.ids.length} 份合同</span><i></i><span>${r.version?'指定版本 V'+r.version:'当前版本'}</span>
    ${r.hits.length?`<i></i>${btn('cite',r.hits.length+' 处引用','text-button',S.cite)}`:''}</div>
    ${tableView(r)}
    ${r.total?`<div class="sum"><span>合计金额</span> <strong>${amounts.length?'CNY '+money(amounts.reduce((a,b)=>a+b,0)).slice(1):'无可汇总金额'}</strong>
      <span>${amounts.length} 份计入${amounts.length!==r.ids.length?' · '+(r.ids.length-amounts.length)+' 份缺金额或币种':''}</span></div>`:''}
    ${gaps || hasUnits?`<div class="report-note">${icon('info',16)}<div>
      ${gaps?`<p>${gaps===1?'《'+record(missing[0].id).title+'》未找到'+topics[missing[0].k]+'的原文依据。':gaps+' 项缺少原文依据，请核对原件。'}</p>`:''}
      ${hasUnits?'<p>付款起算条件不同，工作日与自然日需分别核对。</p>':''}</div></div>`:''}
    <details class="trace"><summary>${icon('layers',15)}查看检索步骤${icon('down',14)}</summary>
      <p>合成流程示例 · 未运行检索服务或模型</p>
      <ol><li>核对所选合同与版本范围</li><li>定位样例中的匹配条款与缺项</li><li>核对引用片段${r.total?'，按币种汇总金额':''}</li></ol>
    </details>`;
}
function resultView() {
  const r = S.result;
  const hasPanel = S.evidence && !evidenceOverlay.matches && r.hits.length;
  return `<div class="conversation">
      <div class="result-scroll">
        <div class="result-body">
          ${r.previous?btn('previous',icon('left',14)+'上一轮分析','text-button previous'):''}
          <div class="question">${r.follow?'<small>在上一页合同中追问</small>':r.fromHistory?'<small>在历史范围内追问</small>':''}${esc(r.question)}</div>
          <div class="assistant-label">${brand}DocPilot
            ${r.hits.length?btn('toggle-evidence',icon('panel',16)+'原文证据','panel-toggle','','aria-expanded="'+!!hasPanel+'"'):''}</div>
          <article>${report(r)}</article>
        </div>
      </div>
      <div class="follow-wrap">${resultMode()?composer(true):btn('revise',icon('pen',16)+'修改查询','button')}</div>
    </div>${hasPanel?' <aside class="evidence" aria-label="原文证据">'+evidenceView()+'</aside>':''}`;
}
function paper(hit) {
  const d = record(hit.id);
  const quote = S.result?.mode==='literal' && hit.quote.includes(S.result.question)
    ? highlight(hit.quote,S.result.question) : '<mark>'+esc(hit.quote)+'</mark>';
  return `<div class="paper">
    <div class="paper-heading"><span>${d.number}</span><span>V${hit.v}</span></div>
    <h3>${hit.article}　${hit.title}</h3>
    <p>${hit.before}</p><p>${quote}</p><p>${hit.after}</p>
    <div class="folio">—　${hit.anchor}　—</div></div>`;
}
function docIcon(r) {return `<span class="file-type ${r.format==='PDF'?'pdf':'docx'}">${r.format}</span>`;}
function evidenceView(mobile=false) {
  const hit = S.result.hits[S.cite];
  const d = record(hit.id);
  const n = S.result.hits.length;
  return `<div class="evidence-head">
    ${mobile?'<span>引用</span>':'<h2>原文证据</h2>'}
    <div>${tool('prev-cite','left','上一处引用')} <span>${S.cite+1} / ${n}</span> ${tool('next-cite','chevron','下一处引用')}</div>
    ${mobile?'':tool('toggle-evidence','close','收起原文证据')}</div>
    <div class="evidence-content" aria-live="polite">
      <div class="doc-line">${docIcon(d)}<div>${tiny(d.title,`V${hit.v}　·　${hit.anchor}　·　引用 ${hit.n}`)}</div></div>
      ${paper(hit)}
      <div class="source-actions">${btn('expand-source',icon('expand',16)+'查看原文','button',hit.n-1)}
        ${btn('download',icon('download',16)+'下载摘录','button',hit.n-1)}</div>
      <p class="hint">合成合同摘录，仅供界面预览</p>
    </div>`;
}
function updateResult() {
  if (S.page!=='result') return;
  const scroll = document.querySelector('.result-scroll')?.scrollTop || 0;
  const steps = document.querySelector('.trace')?.open;
  $('main').innerHTML = resultView();
  document.querySelector('.result-scroll').scrollTop=scroll;
  if (steps && document.querySelector('.trace')) document.querySelector('.trace').open=true;
  updateConsent();
}
function toggleEvidence(open,index=S.cite) {
  S.cite = index;
  S.evidence = open;
  const overlay = evidenceOverlay.matches;
  const existing = document.querySelector('.evidence');
  if (overlay && open) {
    dialog('原文证据',evidenceView(true),'mobile-evidence');
  } else if (!overlay && open && existing) {
    existing.innerHTML = evidenceView();
    existing.scrollTop=0;
  } else {
    updateResult();
    const target = document.querySelector(`.citation[data-v="${S.cite}"]`) || document.querySelector('.panel-toggle');
    target?.focus({preventScroll:true});
  }
  document.querySelectorAll('.citation').forEach(button=>{
    const active = open && Number(button.dataset.v)===S.cite;
    button.setAttribute('aria-pressed',String(active));
    if (active && !overlay) button.scrollIntoView({block:'nearest'});
  });
}
function downloadExcerpt(hit) {
  const d = record(hit.id);
  const content = ['DocPilot · 合成数据 · 仅为演示摘录',d.title,d.number+' · V'+hit.v,
    hit.anchor,hit.article+' '+hit.title,hit.before,hit.quote,hit.after].join('\r\n\r\n');
  const url = URL.createObjectURL(new Blob(['\ufeff',content],{type:'text/plain;charset=utf-8'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = '合成摘录-'+d.number+'-V'+hit.v+'.txt';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function expandExcerpt(hit, second = false) {
  dialog('合成原文 · '+record(hit.id).title,`<div class="full-paper">${paper(hit)}</div>
    <footer class="actions">${btn('dismiss','返回','button')}${btn('sample-download',icon('download',16)+'下载摘录','button primary',samples.findIndex(s=>s.id===hit.id&&s.v===hit.v&&s.topic===hit.topic))}</footer>`,
    'reader',second);
}

function historyView() {
  return `<section class="content">
    <div class="section-title"><h2>分析记录</h2>${btn('new',icon('plus',17)+'新建分析','button primary')}</div>
    <p class="muted">按主题和时间回看原文依据，历史记录不保存完整问题和回答。</p>
    <div class="list">${traces.map((t,i)=>btn('trace',icon('history',19)+
      `<span>${tiny(t.label,t.mode+' · '+t.ids.length+' 份合同'+(t.version?' · V'+t.version:''))}</span>
      <time>${t.time}</time>${icon('chevron',16)}`,'row-button',i)).join('')}</div></section>`;
}
function showTrace(i) {
  const trace = traces[i];
  const refs = samples.filter(h=>trace.ids.includes(h.id) && h.v===(trace.version||record(h.id).v) && trace.keys.includes(h.topic));
  dialog(trace.label,`<div class="dialog-content">
    <p class="hint">${trace.time}　·　${trace.mode}　·　${trace.ids.length} 份合同</p>
    <h3>历史引用</h3>${refs.map(hit=>btn('history-ref',icon('file',18)+
      `<span>${tiny(record(hit.id).title,'V'+hit.v+' · '+hit.anchor+' · '+topics[hit.topic])}</span>`+icon('chevron',16),'row-button',samples.indexOf(hit))).join('')}
    <p class="note">合成记录只展示范围和依据，不还原历史问题与回答。</p></div>
    <footer class="actions">${btn('dismiss','关闭','button')}${trace.mode==='智能分析'?btn('trace-follow','在此范围追问','button primary',i):''}</footer>`);
}
function analysisAction(action,value,target) {
  const i = Number(value);
  switch (action) {
    case 'example': example(); break;
    case 'previous': {
      const prev=S.result.previous;
      S.result=prev.report; S.cite=prev.cite; S.evidence=prev.open && !evidenceOverlay.matches;
      go('result'); break;
    }
    case 'mode-menu':
      menu(target,Object.entries(modes).map(([key,[name,label,hint]])=>choice('set-mode',name,key,label,S.mode===key,hint)).join('')); break;
    case 'set-mode': S.mode=value; reloadComposer(); break;
    case 'scope-menu':
      menu(target,libOptions.map(([id,name])=>choice('set-scope',id?'book':'layers',id,name,S.lib===id&&!S.ids.length)).join('')+
        '<hr>'+choice('pick','file','','指定合同',S.ids.length>0)); break;
    case 'set-scope': {
      const {query,mode,filters}=S;
      changeLibrary(value);
      Object.assign(S,{query,mode,filters,ids:[],pin:0});
      sidebar(); reloadComposer(); break;
    }
    case 'pick': chooseRecords(); break;
    case 'apply-scope':
      S.ids = [...document.querySelectorAll('[name=target]:checked')].map(n=>Number(n.value));
      S.pin=0; dismiss(); reloadComposer(); break;
    case 'filters': filterDialog(value==='archive'); break;
    case 'clear-filter':
      $('filter-form').querySelectorAll('select,input').forEach(n=>{n.value='';});
      $('form-error').textContent=''; break;
    case 'consent': consentDialog(); break;
    case 'set-consent':
      S.allow={plan:$('plan').checked,summary:$('summary').checked};
      dismiss(); updateConsent(); break;
    case 'revise':
      go('home'); S.query=S.result.question; S.result=null; reloadComposer(); break;
    case 'cite': toggleEvidence(true,i); break;
    case 'toggle-evidence': toggleEvidence(evidenceOverlay.matches || !S.evidence); break;
    case 'prev-cite':
    case 'next-cite': {
      const n = S.result.hits.length;
      toggleEvidence(true,(S.cite+n+(action==='next-cite'?1:-1))%n);
      document.querySelector(`.evidence-head [data-do="${action}"]`)?.focus();
      break;
    }
    case 'expand-source': expandExcerpt(S.result.hits[i],$('layer').open); break;
    case 'download': downloadExcerpt(S.result.hits[i]); break;
    case 'sample-download': downloadExcerpt(samples[i]); break;
    case 'trace': showTrace(i); break;
    case 'history-ref': expandExcerpt(samples[i],true); break;
    case 'trace-follow': {
      const t = traces[i];
      changeLibrary('');
      S.historyScope=t; S.ids=t.ids; S.pin=t.version||0; S.mode='analysis'; S.filters={}; S.result=null;
      go('home');
      $('question').focus();
      break;
    }
    default: return false;
  }
  return true;
}
