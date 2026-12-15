const pageSize = 7;
const canWrite = r => library(r.lib).role!=='只读';
const archiveRows = () => records.filter(d=>matches(d,S.archiveFilter,S.lib));
const visibleRows = () => archiveRows().slice(S.pageNo*pageSize,(S.pageNo+1)*pageSize);
const detailsTabs = ['概览','版本记录','结构化字段','补充协议'];
const detailIcon = d => `<span class="document-symbol">${icon('file',21)}</span>`;
const tabs = (values, current, action) => `<div class="tabs">${values.map(k=>
  btn(action,k,'tab',k,`aria-pressed="${k===current}"`)).join('')}</div>`;

function archiveView() {
  const f = S.archiveFilter;
  const total = archiveRows().length;
  if (S.pageNo && S.pageNo*pageSize>=total) S.pageNo=0;
  const rows = visibleRows();
  const pages = Math.ceil(total/pageSize);
  const filterCount = Object.keys(f).filter(k=>k!=='kind' && k!=='number').length;
  const newButton = !S.lib || library(S.lib).role!=='只读' ?
    btn('create',icon(record(11)?'file':'plus',17)+(record(11)?'已建样例':'新建合同'),'button primary'):'';
  const libName = library(S.lib)?.name||'全部合同';
  return `<section class="content">
    <div class="section-title"><h2>${libName}<span class="count">${total}</span></h2>${newButton}</div>
    <form id="archive-search" class="toolbar">
      <label class="search-box">${icon('search',17)}
        <input id="number" name="number" type="search" aria-label="合同编号" maxlength="100" value="${esc(f.number)}" placeholder="输入完整合同编号">
        <button aria-label="查询编号" title="查询编号">${icon('arrow',16)}</button></label>
      ${select('archive-kind','合同类型',kindOptions,f.kind||'')}
      ${btn('filters',icon('filter',16)+'高级筛选'+(filterCount?' '+filterCount:''),'button '+(filterCount?'tinted':''),'archive')}
      ${Object.keys(f).length||S.lib?btn('reset-archive','清空','text-button'):''}
      <div id="batch">${batchLabel()}</div>
    </form>
    ${rows.length?`<label class="mobile-pick"><input type="checkbox" id="all-mobile">本页全选</label>
      <div class="table-wrap archive-table"><table>
      <thead><tr><th class="tick"><input id="all" type="checkbox" aria-label="选择本页合同"></th><th>合同名称</th>
      <th>合同对方</th><th class="numeric">合同金额</th><th>到期日期</th><th>当前版本</th><th class="end-cell"><span class="sr">详情</span></th></tr></thead>
      <tbody>${rows.map(d=>`<tr class="${S.picked.has(d.id)?'picked':''}">
        <td class="tick"><input type="checkbox" data-pick="${d.id}" aria-label="选择${d.title}" ${S.picked.has(d.id)?'checked':''}></td>
        <td>${btn('detail',detailIcon(d)+`<span>${tiny(d.title,d.number+'　·　'+d.kind)}</span>`,'archive-link',d.id)}</td>
        <td data-label="合同对方">${d.party}</td>
        <td data-label="合同金额" class="numeric">${money(d.amount)}</td>
        <td data-label="到期日期">${d.expires||'未填写'}</td>
        <td data-label="当前版本"><span class="version">${d.v?'V'+d.v:'待发布'}</span></td>
        <td class="end-cell">${tool('detail','chevron','打开'+d.title,d.id)}</td>
      </tr>`).join('')}</tbody></table></div>
      <nav class="pagination" aria-label="合同档案分页">
        <span>第 ${S.pageNo*pageSize+1}–${S.pageNo*pageSize+rows.length} 份，共 ${total} 份</span>
        <div>${btn('paginate',icon('left',16),'page-btn',S.pageNo-1,'aria-label="上一页" '+(S.pageNo?'':'disabled'))}
          ${Array.from({length:pages},(_,i)=>btn('paginate',i+1,'page-btn',i,S.pageNo===i?'aria-current="page"':'')).join('')}
          ${btn('paginate',icon('chevron',16),'page-btn',S.pageNo+1,'aria-label="下一页" '+(S.pageNo+1<pages?'':'disabled'))}</div></nav>`:
      empty('没有匹配的档案','试试其他编号，或清空筛选条件。',btn('reset-archive','显示全部合同','button'))}
  </section>`;
}
function batchLabel() {
  return `${S.picked.size?btn('unpick','清除已选 '+S.picked.size,'text-button'):''}
    ${btn('compare-picked',icon('compare',16)+'比较所选','button', '',S.picked.size?'':'disabled')}`;
}
function syncPicked() {
  if (!$('all')) return;
  const boxes = [...document.querySelectorAll('[data-pick]')];
  boxes.forEach(b=>{
    b.checked=S.picked.has(Number(b.dataset.pick));
    b.closest('tr').classList.toggle('picked',b.checked);
  });
  $('all').checked=boxes.every(b=>b.checked);
  $('all').indeterminate=!$('all').checked && boxes.some(b=>b.checked);
  $('all-mobile').checked=$('all').checked;
  $('all-mobile').indeterminate=$('all').indeterminate;
  $('batch').innerHTML=batchLabel();
}
function resetArchive() {
  S.pageNo=0; S.picked.clear(); render();
}
function fields(d) {
  const other = '知衡科技有限公司';
  const pairs = [['甲方',d.lib==='sale'?d.party:other],['乙方',d.lib==='sale'?other:d.party],
    ['合同金额',money(d.amount)],['币种',d.amount==null?'未填写':'CNY'],['签署日期',d.signed],['到期日期',d.expires]];
  return `<dl class="fields-data">${pairs.map(([label,value])=>`<div><dt>${label}</dt><dd>${value||'未填写'}</dd></div>`).join('')}</dl>`;
}
function docExcerpt(d,v) {
  return samples.find(h=>h.id===d.id && h.v===v);
}
function versionLine(d,v,old=false) {
  const hit=docExcerpt(d,v);
  return `<div class="version-line">
    <div class="doc-line">${docIcon(d)}<div>${tiny(d.title+'.'+d.format.toLowerCase(),'V'+v+'　·　'+(old?'历史版本':'当前版本'))}</div></div>
    <div class="inline-actions">${hit?btn('history-ref','查看摘录','text-button',samples.indexOf(hit)):''}
    ${S.detailTab==='版本记录'?btn('ask-one','分析 V'+v,'text-button',d.id+'-'+v):''}</div>
  </div>`;
}
function detailBody(d) {
  const currentJob=jobs.find(t=>t.id===d.id && t.v>d.v);
  const diff = d.v>1 && docExcerpt(d,d.v-1);
  if (S.detailTab==='版本记录') return `<div class="subheading"><h3>已发布版本</h3>
    ${diff?btn('diff',icon('compare',16)+'比较版本','button',d.id):''}</div>
    ${Array.from({length:d.v},(_,i)=>versionLine(d,d.v-i,i>0)).join('') || '<p>首版待发布</p>'}`;
  if (S.detailTab==='结构化字段') {
    const matches=samples.filter(s=>s.id===d.id && s.v===d.v);
    return `<h3>档案字段</h3>${fields(d)}<h3>条款候选</h3>
      ${matches.map(h=>`<section class="clause">
        <h4>${topics[h.topic]} <small>${h.anchor}</small></h4><p>${h.quote}</p>
        <div class="inline-actions">${btn('history-ref','查看依据','text-button',samples.indexOf(h))}
        ${canWrite(d)?btn('review-clause','复核候选','text-button',samples.indexOf(h)):''}</div></section>`).join('')||'<p class="muted">没有预设条款样例。</p>'}`;
  }
  if (S.detailTab==='补充协议') return [1,10].includes(d.id)
    ? `<h3>已关联的协议</h3><section class="clause"><h4>设备采购补充协议 · V1</h4><small>付款 · 分批交付的结算范围</small>
        <p>分批交付的设备，每批独立验收和结算。</p>
        <div class="inline-actions">${btn('history-ref','主合同 V3','text-button',0)}
        ${btn('history-ref','补充协议 V1','text-button',samples.findIndex(s=>s.id===10))}</div></section>
        <p class="hint">影响范围来自人工核对，请结合两份原文判断。</p>`
    : '<p class="muted">暂无关联的补充协议。</p>';
  return `<div class="subheading"><h3>基本信息</h3>${d.v?'<span class="status done">当前版本 V'+d.v+'</span>':''}</div>
    ${fields(d)}
    <div class="subheading"><h3>合同原件</h3>
      ${diff?btn('diff','比较版本'+icon('chevron',14),'text-button',d.id):''}</div>
    ${d.v?versionLine(d,d.v):'<p class="muted">首版尚未发布。</p>'}
    ${currentJob && canWrite(d)?`<p class="note">V${currentJob.v} · ${currentJob.note}</p>`:''}
    <div class="subheading"><h3>所属合同库</h3></div>
    <div class="belongs">${icon('book',17)}${library(d.lib).name}<small>${library(d.lib).role}权限</small></div>`;
}
function showDetail(id,tab='概览') {
  const d = record(id);
  S.detailId=d.id;
  S.detailTab=tab;
  dialog('合同详情',`<div class="detail-title">${detailIcon(d)}<div><h2>${d.title}</h2>
      <p>${d.number}　·　${d.kind==='保密'?'保密协议':d.kind+'合同'}</p></div></div>
    ${tabs(detailsTabs,tab,'detail-tab')}
    <div class="dialog-content">${detailBody(d)}</div>
    <footer class="actions">${canWrite(d)?btn('upload',icon('upload',16)+'上传版本','button',d.id):''}
    ${d.v?btn('ask-one',icon('magic',17)+'分析当前合同','button primary',d.id+'-0'):''}</footer>`,'drawer detail');
  if (tab!=='概览') $('layer').querySelector('.tab[aria-pressed=true]')?.focus();
}
function showDiff(d) {
  const old=docExcerpt(d,d.v-1), current=docExcerpt(d,d.v);
  dialog('版本差异',`<div class="dialog-content">
    <h3>${d.title}</h3><p class="hint">V${old.v} → V${current.v}　·　付款期限修改示例</p>
    ${[old,current].map((hit,i)=>`<div class="diff ${i?'after':'before'}">
      <strong>V${hit.v} · ${hit.anchor}</strong><p>${highlight(hit.quote,hit.fact)}</p></div>`).join('')}</div>
    <footer class="actions">${btn('dismiss','返回详情','button')}</footer>`,'',true);
}

const statuses = {queued:'排队中',running:'处理中',review:'待复核',failed:'已失败',done:'已完成'};
const stageNames = {parse:'文档解析', index:'建立索引',ready:'发布版本'};
function progress(t) {
  const levels = Object.keys(stageNames);
  const active = levels.indexOf(t.stage);
  return `<div class="progress" aria-label="${stageNames[t.stage]} · ${statuses[t.status]}">${
    levels.map((s,i)=>{
      const color = t.status==='done'||i<active?'done':i===active?t.status:'later';
      return `<span class="${color}"><i>${color==='done'?icon('check',10):''}</i>${['解析','索引','发布'][i]}</span>`;
    }).join('')
  }</div>`;
}
function taskView() {
  const active = jobs.filter(t=>(!S.taskLib || record(t.id).lib===S.taskLib) &&
    (!S.taskStatus || t.status===S.taskStatus));
  return `<section class="content">
    <div class="section-title"><h2>处理任务</h2>${select('task-lib','任务合同库',libOptions,S.taskLib)}</div>
    <div class="tabs">${[['','全部'],['running','处理中'],['review','待复核'],['failed','已失败'],['done','已完成'],['queued','排队中']]
      .map(([v,k])=>btn('job-status',k,'tab',v,`aria-pressed="${v===S.taskStatus}"`)).join('')}</div>
    ${active.length?`<div class="jobs list">
      <div class="job-head"><span>合同与版本</span><span>处理进度</span><span>状态</span><span>创建时间</span><span>操作</span></div>
      ${active.map(t=>{
        const d=record(t.id);
        const jobKey=t.id+'-'+t.v;
        const expanded=S.openJob===jobKey;
        return `<div class="job ${expanded?'expanded':''}">
          <div class="job-line">
            ${btn('job-toggle',icon(expanded?'down':'chevron',15)+`<span>${tiny(d.title,'V'+t.v+'　·　'+(t.format||d.format)+(t.status==='review'?' 扫描件':''))}</span>`,
              'job-title',jobKey,`aria-expanded="${expanded}"`)}
            ${progress(t)}<div><span class="status ${t.status}">${statuses[t.status]}</span></div>
            <time>12-14 ${t.time}</time>
            <div class="job-action">${t.status==='review'?btn('ocr','复核扫描件','text-button',t.id):
              t.status==='failed'?btn('retry',icon('refresh',14)+'重试','text-button',t.id):
              btn('job-toggle',expanded?'收起':'查看详情','text-button',jobKey)}</div>
          </div>
          ${expanded?`<div class="attempt">
            <strong>${t.attempt?'第 2 次处理':'第 1 次处理'}</strong>
            ${t.attempt?'<p>上次索引失败 · 索引服务连接超时</p>':''}
            <p class="${t.status==='failed'?'error':''}">${stageNames[t.stage]} · ${t.note}</p>
            ${btn('detail','查看合同'+icon('chevron',14),'text-button',t.id)}
          </div>`:''}</div>`;
      }).join('')}</div>`:empty('暂无此类任务','切换状态或合同库查看更多处理记录。')}
  </section>`;
}
function jobReview(id) {
  dialog('OCR 扫描件复核',`<div class="dialog-content"><h3>${record(id).title} · V2</h3>
    <p class="hint">合成扫描页示意　·　第 3 页</p>
    <div class="scan-sheet">甲方应在收到合格发票后 30 个自然日内支付货款。</div>
    <label>核对识别文本<textarea id="ocr-text" rows="3" maxlength="30000">甲方应在收到合格发票后 3O 个自然日内支付货款。</textarea></label>
    <label class="check-line"><input type="checkbox" id="verified">我已对照原文复核全部待复核页</label>
    <p class="hint">合成流程仅更新演示状态，不保存输入内容。</p></div>
    <footer class="actions">${btn('dismiss','取消','button')}${btn('ocr-done','模拟提交复核','button primary',id,'disabled')}</footer>`);
}
function adminView() {
  const tab=S.adminTab;
  const entries = {
    '用户授权': [['林知夏（本人）','直接管理 · 采购部继承编辑','管理'],['陈航','无直接授权 · 采购部继承编辑','编辑'],['沈悦','直接只读','只读']],
    '部门授权': [['采购部','部门成员继承','编辑'],['财务部','部门成员继承','只读']],
    '操作审计': [['林知夏 · 上传版本','智能终端设备采购合同 · V3','12-14 13:52'],['陈航 · 复核字段','年度技术服务合同 · V2','12-14 11:43']],
    '授权记录': [['林知夏 · 采购部','只读 → 编辑','12-13 16:30'],['林知夏 · 沈悦','无 → 只读','12-12 09:37']]
  };
  return `<section class="content">
    <div class="section-title"><h2>采购合同库</h2><span class="version">管理权限</span></div>
    ${tabs(Object.keys(entries),tab,'admin-tab')}
    <p class="muted">只读设计预览 · 展示直接授权、继承来源与有效权限。</p>
    <div class="list">${entries[tab].map(([first,second,end])=>`<div class="row-button">
      ${icon(tab.endsWith('授权')?'user':'history',18)}<span>${tiny(first,second)}</span><time>${end}</time></div>`).join('')}</div>
  </section>`;
}
function createDialog() {
  dialog('新建合同',`<div class="dialog-content">
    <label>所属合同库${select('new-lib','所属合同库',libOptions.filter(([id])=>id && library(id).role!=='只读'),S.lib)}</label>
    <label>合同编号<input readonly value="HT-2026-0129"></label>
    <label>合同名称<input readonly value="测试设备采购合同"></label>
    <label>合同类型<input readonly value="采购合同"></label>
    <p class="note">只在本页内存中建立一份样例档案。下一步可以体验上传流程。</p>
    </div>${controls('模拟建档','create-sample')}`);
}
function uploadDialog(id) {
  const d=record(id);
  dialog('上传版本',`<div class="dialog-content">
    <h3>${d.title}</h3>
    <div class="upload-area">${icon('upload',28)}<strong>上传 PDF 或 DOCX</strong>
      <span>仅可选择预设合成文件</span>${select('sample-format','选择样例文件',[['PDF','合成原件.pdf'],['DOCX','合成原件.docx']],'PDF')}</div>
    <p class="note">预览不会访问本地文件，也不会启动解析或索引服务。</p>
    </div>${controls('预览处理流程','queue-sample',id)}`,'',$('layer').open);
}
function reviewDialog(hit) {
  dialog('复核条款候选',`<div class="dialog-content"><h3>${topics[hit.topic]} · ${hit.anchor}</h3>
    <p>${hit.quote}</p><label>复核结论${select('decision','复核结论',[['confirm','确认'],['correct','修正'],['reject','驳回']],'confirm')}</label>
    <p class="hint">合成资料仅演示复核入口，不写入结论。</p></div>${controls('返回字段','dismiss')}`,'',true);
}
function recordSubmit(form) {
  if (form.id==='archive-search') {
    const number = $('number').value.trim();
    if (number) S.archiveFilter.number=number;
    else delete S.archiveFilter.number;
    resetArchive();
  }
}
function recordChange(el) {
  if (el.id==='archive-kind') {
    if (el.value) S.archiveFilter.kind=el.value; else delete S.archiveFilter.kind;
    resetArchive();
  } else if (el.id==='all' || el.id==='all-mobile' || el.hasAttribute('data-pick')) {
    const ids=el.hasAttribute('data-pick')?[Number(el.dataset.pick)]:visibleRows().map(d=>d.id);
    for (const id of ids) { if (el.checked) S.picked.add(id); else S.picked.delete(id); }
    syncPicked();
  } else if (el.id==='task-lib') {
    changeLibrary(el.value); render();
  } else if (el.id==='verified') {
    document.querySelector('[data-do="ocr-done"]').disabled=!el.checked;
  }
}

function recordsAction(action,value) {
  const id=Number(value);
  const task=jobs.find(t=>t.id===id);
  switch (action) {
    case 'paginate': S.pageNo=id; render(); syncPicked(); break;
    case 'reset-archive': changeLibrary(''); S.archiveFilter={}; resetArchive(); break;
    case 'unpick': S.picked.clear(); syncPicked(); break;
    case 'compare-picked': {
      S.ids=[...S.picked]; S.pin=0; S.filters={};
      loadSample('比较所选合同的付款期限和违约责任。',S.ids,['pay','breach']); break;
    }
    case 'detail': showDetail(id); break;
    case 'detail-tab': showDetail(S.detailId,value); break;
    case 'diff': showDiff(record(id)); break;
    case 'ask-one': {
      const [rid,v]=value.split('-').map(Number);
      changeLibrary(record(rid).lib); S.historyScope=null; S.ids=[rid]; S.pin=v; S.filters={}; S.mode='analysis'; S.result=null;
      go('home'); $('question').focus(); break;
    }
    case 'create':
      if (record(11)) showDetail(11);
      else createDialog();
      break;
    case 'create-sample': {
      const lib=$('new-lib').value;
      records.unshift({id:11,lib,number:'HT-2026-0129',title:'测试设备采购合同',kind:'采购',party:'未填写',
        amount:null,expires:'',signed:'',v:0,format:'PDF'});
      changeLibrary(lib); S.archiveFilter={}; resetArchive(); showDetail(11); break;
    }
    case 'upload': uploadDialog(id); break;
    case 'queue-sample': {
      const d=record(id);
      if (task && task.v>d.v) {
        dismiss(); toast('已有新版本任务，请先在任务中心处理。'); break;
      }
      jobs.unshift({id,v:d.v+1,status:'queued',stage:'parse',time:'15:00',note:'等待解析合成样例',format:$('sample-format').value});
      changeLibrary(d.lib); S.taskStatus=''; S.openJob=id+'-'+(d.v+1);
      go('tasks'); toast('已加入演示队列 · 未上传文件'); break;
    }
    case 'review-clause': reviewDialog(samples[id]); break;
    case 'job-status': S.taskStatus=value; S.openJob=0; render(); break;
    case 'job-toggle': {
      const top=$('main').scrollTop;
      S.openJob=S.openJob===value?0:value; render(); $('main').scrollTop=top; break;
    }
    case 'ocr': jobReview(id); break;
    case 'retry':
      dialog('重试索引任务',`<div class="dialog-content"><h3>${record(id).title} · V${task.v}</h3>
        <p class="error">${task.note}。</p>
        <p class="hint">本次模拟重试将保留已解析内容，不改变当前生效版本。</p></div>
        ${controls('模拟重试','retry-confirm',id)}`); break;
    case 'retry-confirm':
    case 'ocr-done':
      if (action==='ocr-done' && !$('verified').checked) return;
      task.status='queued'; task.stage='index'; task.attempt=action==='retry-confirm';
      task.note='等待索引 · 合成任务';
      S.openJob=id+'-'+task.v; S.taskStatus=''; dismiss(); render(); toast('演示任务已重新排队'); break;
    case 'admin-tab': S.adminTab=value; render(); break;
  }
}
