const roles = { viewer: '只读', editor: '编辑', admin: '管理' };
const modes = { directory: '目录查询', comparison: '条款对比', full_text: '原文检索', analysis: '综合分析' };
const kinds = { user: '个人', department: '部门' };
const eventNames = {
  created: '创建档案', edited: '修改档案', version_uploaded: '上传版本', fields_reviewed: '更新字段',
  field_candidate_reviewed: '复核提取结果', term_reviewed: '复核条款', ocr_reviewed: '复核扫描件',
  task_retried: '重试任务', amendment_link_created: '关联补充协议', amendment_link_deleted: '解除协议关联',
};
const views = {
  tasks: ['处理任务', '查看版本的解析、索引和发布进度。编辑者可重试失败任务。'],
  history: ['我的查询', '只显示你仍有权查看的查询。打开记录时会重新核对版本和原文权限。'],
  audit: ['操作记录', '按时间查看你可以编辑的合同库中的操作。'],
  access: ['权限管理', '管理当前合同库的直接授权。账号和部门来自本租户的现有目录。'],
  changes: ['授权记录', '查看通过工作台修改的个人和部门授权。'],
};
const steps = { plan: '规划', sql: '筛选', search: '检索', read_parent: '核对上下文', validate: '验证',
  amendments: '补充协议', supplements: '补充协议', version_diff: '版本差异', compare_versions: '版本差异',
  retry: '补查', synthesize: '归纳', retrieve: '检索', fallback: '补查', synthesis: '归纳' };
const fmt = new Intl.DateTimeFormat('zh-CN', {dateStyle:'medium', timeStyle:'medium'});
const when = value => fmt.format(new Date(value));
const level = value => roles[value] || '无直接授权';
const pageSize = 12;

export function createOperations({ $, api, element, button, tag, states, stageNames, comparisonTopics,
  showNotice, presentError, openDetail, openSource, referenceLocation, refreshLibraries, follow }) {
  const nav = $('ops-nav'), filters = $('ops-filters'), items = $('ops-items'), pager = $('ops-pager');
  const dialog = $('grant-dialog'), refresh = $('ops-refresh');
  let epoch = 0, libraries = [], view = 'tasks', pending, choice, subject = 'user', search = '', status = '';
  let pages = [0];
  const note = text => element('span', 'ops-meta', text);
  const row = () => element('article', 'ops-row');
  const isAdminView = () => ['access', 'changes'].includes(view);
  const topic = key => key === 'full_text' ? '原文' : comparisonTopics[key] || key;

  function clear() {
    epoch += 1;
    if (dialog.open) dialog.close();
    pending = null;
    $('grant-message').textContent = '';
    for (const part of [nav, filters, items, pager]) part.replaceChildren();
    showNotice('ops-notice');
    items.removeAttribute('aria-busy');
    $('ops-summary').textContent = '';
    refresh.disabled = false;
  }

  function close() {
    clear();
    view = 'tasks';
    subject = 'user';
    libraries = [];
    status = choice = search = '';
    pages = [0];
  }

  function scope() {
    return libraries.filter(l => isAdminView() ? l.permission === 'admin' : view !== 'audit' || l.permission !== 'viewer');
  }

  function select(label, id, options, value, changed) {
    const box = element('label', '', label);
    const field = element('select');
    field.id = id;
    for (const [key, text] of options) field.add(new Option(text, key));
    field.value = value || '';
    field.addEventListener('change', () => { changed(field.value); pages = [0]; void load(); });
    box.append(field);
    filters.append(box);
  }

  function controls() {
    const allowed = Object.keys(views).filter(key => {
      if (['access', 'changes'].includes(key)) return libraries.some(l => l.permission === 'admin');
      return key !== 'audit' || libraries.some(l => l.permission !== 'viewer');
    });
    if (!allowed.includes(view)) { view = 'tasks'; pages = [0]; }
    $('ops-summary').textContent = views[view][1];
    nav.replaceChildren();
    for (const key of allowed) {
      const tab = button(views[key][0], () => {
        if (view === key) return;
        view = key; pages = [0]; search = ''; status = '';
        void load();
      }, 'ops-tab');
      tab.dataset.view = key;
      tab.setAttribute('aria-pressed', String(view === key));
      nav.append(tab);
    }
    filters.replaceChildren();
    filters.hidden = view === 'history';
    if (filters.hidden) return;
    const libs = scope().map(item => [item.id, item.name]);
    if (!isAdminView()) libs.unshift(['', '全部可见合同库']);
    if (!libs.some(([id]) => id === choice)) { choice = libs[0]?.[0] || ''; pages = [0]; }
    select('合同库', 'ops-library', libs, choice, value => { choice = value; });
    if (view === 'tasks') {
      select('处理状态', 'ops-status', [['', '全部状态'], ...['queued','running','awaiting_review','failed','succeeded']
        .map(key => [key, states[key]])], status, value => { status = value; });
    }
    if (view === 'access') {
      select('授权对象', 'ops-kind', Object.entries(kinds), subject, value => { subject = value; search = ''; });
      const box = element('label', '', '按名称查找');
      const field = element('input');
      field.type = 'search'; field.id = 'ops-keyword'; field.maxLength = 80;
      field.value = search; field.placeholder = subject === 'user' ? '账号显示名' : '部门名称';
      box.append(field);
      const submit = element('button', 'button button-secondary', '查找');
      submit.type = 'submit';
      filters.append(box, submit);
    }
  }

  function url() {
    const params = new URLSearchParams({limit: pageSize});
    const cursor = pages.at(-1);
    if (view === 'history') {
      if (cursor) params.set('before', cursor);
      return 'api/contract-query-traces?' + params;
    }
    params.set('offset', cursor);
    if (isAdminView()) {
      if (view === 'access') { params.set('subject_kind', subject); params.set('search', search); }
      return 'api/contract-libraries/' + choice + (view === 'access' ? '/access?' : '/access-audit?') + params;
    }
    if (choice) params.set('library_id', choice);
    if (status && view === 'tasks') params.set('status', status);
    return (view === 'tasks' ? 'api/contract-tasks?' : 'api/contract-audit?') + params;
  }

  function docTitle(data) {
    return button(data.number + ' · ' + data.title, () => void openDetail(data.contract_id || data.id), 'button-link');
  }

  function renderDocument(data) {
    const card = row(), main = element('div', 'ops-main'), actions = element('div', 'ops-actions');
    const lib = libraries.find(l => l.id === data.library_id)?.name;
    main.append(docTitle(data), note([lib, data.version ? 'V' + data.version : null, when(data.created_at)].filter(Boolean).join(' · ')));
    if (view === 'tasks') {
      actions.append(tag(data.status));
      if (data.retryable) {
        actions.append(button('重试', event => void mutate(event.currentTarget,
          'api/contract-tasks/' + data.id + '/retry', {method:'POST'}, '任务已重新排队。'), 'button button-secondary'));
      }
      if (data.status === 'awaiting_review') {
        actions.append(button('查看待复核版本', () => void openDetail(data.contract_id), 'button button-secondary'));
      }
      const summary = (stageNames[data.stage] || data.stage) + ' · 已执行 ' + data.attempts + ' 次';
      if (data.runs.length) {
        const detail = element('details', 'ops-runs');
        detail.append(element('summary', '', summary));
        for (const run of data.runs) {
          const elapsed = run.finished_at ? ' · ' + Math.max(0, (Date.parse(run.finished_at) - Date.parse(run.started_at))/1000).toFixed(2) + ' 秒' : '';
          detail.append(note('第 ' + run.attempt + ' 次 · ' + (stageNames[run.stage] || run.stage) + ' · ' +
            (states[run.status] || run.status) + ' · ' + when(run.started_at) + elapsed));
        }
        main.append(detail);
      } else main.append(note(summary));
      if (data.last_error) main.append(element('p', 'ops-error', data.last_error));
    } else {
      actions.append(note(data.actor || '账号不可用'), element('strong', '', eventNames[data.action.split('.').at(-1)] || data.action));
    }
    card.append(main, actions);
    items.append(card);
  }

  async function expand(trace, target, toggle) {
    if (target.childElementCount) {
      target.replaceChildren();
      toggle.textContent = '查看依据';
      toggle.setAttribute('aria-expanded','false');
      return;
    }
    const stamp = epoch;
    toggle.disabled = true;
    try {
      const data = await api('api/contract-query-traces/' + trace.id + '/review');
      if (stamp !== epoch) return;
      toggle.textContent = '收起依据';
      toggle.setAttribute('aria-expanded','true');
      if (data.steps.length) target.append(note(data.steps.map(step => steps[step.tool] || step.tool).join(' → ')));
      const docs = new Map(data.documents.map(doc => [doc.id, doc]));
      const links = element('div', 'ops-links');
      for (const doc of docs.values()) links.append(docTitle(doc));
      if (docs.size) target.append(links);
      for (const ref of data.evidence) {
        const box = element('div', 'ops-citation');
        const title = ref.number + ' · V' + ref.version;
        const open = button('查看原文', () => void openSource(ref.contract_id, ref.version_id, title, ref.page, ref.text, ref),
          'button button-secondary');
        box.append(note([title, referenceLocation(ref), ref.labels.map(topic).join('、')].filter(Boolean).join(' · ')),
                   element('p', '', ref.text), open);
        target.append(box);
      }
      if (!data.evidence.length) target.append(note('该次查询未引用原文片段。'));
      if (trace.mode === 'analysis' && docs.size) {
        const form = element('form', 'follow-up');
        const input = element('input'); input.required = true; input.maxLength = 600;
        input.placeholder = '仅在本页原有版本范围内追问';
        input.setAttribute('aria-label', '追问历史分析');
        const submit = element('button', 'button button-secondary', '继续分析'); submit.type = 'submit';
        form.append(input, submit);
        form.addEventListener('submit', e => {
          e.preventDefault();
          if (stamp === epoch && input.value.trim()) follow(trace.id, input.value.trim());
        });
        target.append(form);
      }
    } catch (error) { if (stamp === epoch) presentError(error, 'ops-notice'); }
    finally { toggle.disabled = false; }
  }

  function renderTrace(data) {
    const card = row(), main = element('div', 'ops-main'), body = element('div','ops-evidence');
    const title = [modes[data.mode] || data.mode, ...data.topics.filter(key => key !== 'full_text').map(topic)].join(' · ');
    const count = data.result_count + (data.mode === 'full_text' ? ' 处命中' : ' 份合同');
    main.append(element('strong', '', title), note([when(data.created_at), count, data.elapsed_ms + ' 毫秒',
                data.offset ? '从第 ' + (data.offset+1) + ' 项开始' : ''].filter(Boolean).join(' · ')));
    const toggle = button('查看依据', () => void expand(data, body, toggle), 'button button-secondary');
    toggle.setAttribute('aria-expanded', 'false');
    card.append(main, toggle, body);
    items.append(card);
  }

  function renderGrant(data) {
    const card = row(), main = element('div', 'ops-main'), actions = element('div', 'ops-actions');
    if (view === 'changes') {
      main.append(element('strong', '', kinds[data.subject_kind] + ' · ' + data.name),
                  note(data.actor + ' · ' + when(data.created_at) + ' · ' + data.subject_id.slice(0,8)));
      actions.append(element('span', '', level(data.previous) + ' → ' + level(data.permission)));
    } else {
      main.append(element('strong', '', data.name + (data.self ? '（我）' : '')),
        note([kinds[subject], data.id.slice(0,8), subject === 'user' ?
          '当前有效权限 · ' + (roles[data.effective] || '无') : '部门授权 · ' + level(data.permission)].join(' · ')));
      if (data.departments.length) main.append(note('继承自 ' + data.departments.map(g => g.name + '（' + roles[g.permission] + '）').join('、')));
      const field = element('select');
      field.setAttribute('aria-label', '修改 ' + data.name + ' 的直接授权');
      field.add(new Option('无直接授权',''));
      for (const [key,label] of Object.entries(roles)) field.add(new Option(label,key));
      field.value = data.permission || '';
      const save = button('更改', () => {
        const body = {subject_kind:subject, subject_id:data.id, previous:data.permission, permission:field.value || null};
        const library = scope().find(l => l.id === choice);
        $('grant-message').textContent = [library.name, kinds[subject], data.name, data.id.slice(0,8),
          level(data.permission) + ' → ' + level(body.permission)].join(' · ');
        pending = {stamp:epoch, body, save, id:choice};
        dialog.returnValue = ''; dialog.showModal();
      }, 'button button-secondary');
      save.disabled = true;
      field.addEventListener('change', () => { save.disabled = field.value === (data.permission || ''); });
      actions.append(field, save);
    }
    card.append(main, actions); items.append(card);
  }

  async function mutate(control, path, options, notice) {
    const stamp = epoch;
    control.disabled = true;
    try {
      await api(path, options);
      if (stamp === epoch) await load(notice, true);
    } catch (error) { if (stamp === epoch) { presentError(error,'ops-notice'); control.disabled = false; } }
  }

  function navigation(data) {
    const next = data.next_before || data.next_offset;
    const prev = button('上一页', () => { if (pages.length > 1) { pages.pop(); void load(); } });
    const more = button('下一页', () => { if (next) { pages.push(next); void load(); } });
    prev.disabled = pages.length === 1;
    more.disabled = !next;
    pager.append(prev, note('第 ' + pages.length + ' 页' + (data.total == null ? '' : ' · 共 ' + data.total + ' 条')), more);
  }

  async function load(notice = '', reload = false) {
    const stamp = ++epoch;
    refresh.disabled = true;
    showNotice('ops-notice');
    pager.replaceChildren(); items.replaceChildren(element('p','empty','读取记录…'));
    items.setAttribute('aria-busy','true');
    try {
      if (reload) {
        const current = await api('api/contract-libraries');
        if (stamp !== epoch) return;
        libraries = current;
        refreshLibraries(current);
      }
      controls();
      const result = await api(url());
      if (stamp !== epoch) return;
      if (!result.items.length && pages.length > 1) { pages = [0]; void load(notice); return; }
      items.replaceChildren();
      if (view === 'access') {
        items.append(element('p','ops-visibility',result.visibility === 'company' ?
          '公司可见 · 本租户所有有效账号至少拥有只读权限。' : '受限合同库 · 权限取个人与所属部门授权中的最高级别。'));
      }
      for (const data of result.items) {
        if (view === 'history') renderTrace(data);
        else if (isAdminView()) renderGrant(data);
        else renderDocument(data);
      }
      if (!result.items.length) items.append(element('p','empty','当前范围内没有记录。'));
      navigation(result);
      if (notice) showNotice('ops-notice', notice);
    } catch (error) {
      if (stamp === epoch) { items.replaceChildren(); presentError(error, 'ops-notice'); }
    } finally {
      if (stamp === epoch) { refresh.disabled = false; items.removeAttribute('aria-busy'); }
    }
  }

  refresh.addEventListener('click', () => { pages = [0]; void load('', true); });
  filters.addEventListener('submit', event => {
    event.preventDefault();
    if (view === 'access') { search = $('ops-keyword').value.trim(); pages = [0]; void load(); }
  });
  dialog.addEventListener('close', () => {
    const change = pending;
    pending = null;
    $('grant-message').textContent = '';
    if (dialog.returnValue === 'confirm' && change && change.stamp === epoch) {
      void mutate(change.save, 'api/contract-libraries/' + change.id + '/access',
        {method:'PUT', body:change.body}, '授权已更新，操作已写入授权记录。');
    }
  });
  return { open() { close(); return load('', true); }, close };
}
