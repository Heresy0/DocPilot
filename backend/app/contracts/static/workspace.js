import { AuthSession } from './auth.js';
import { createOperations } from './operations.js';

const $ = id => document.getElementById(id);
const workspace = new URL('../../', import.meta.url);
const pageSize = 20;
const filterNames = ['kind', 'party', 'minimum_amount', 'currency', 'expires_from', 'expires_to'];
const fieldNames = ['party_a', 'party_b', 'amount', 'currency', 'signed_on', 'expires_on'];
const fieldLabels = { number: '合同编号', kind: '合同类型', party_a: '甲方', party_b: '乙方', amount: '金额', currency: '币种', signed_on: '签署日期', expires_on: '到期日' };
const extractionFieldOrder = ['number', 'kind', 'party_a', 'party_b', 'currency', 'amount', 'signed_on', 'expires_on'];
const reviewLabels = { confirm: '已确认', correct: '已修正', reject: '已驳回' };
const periodUnits = { day: '天', business_day: '个工作日', calendar_day: '个自然日', month: '个月', year: '年', hour: '小时' };
const contractKinds = { procurement: '采购合同', service: '服务合同', sales: '销售合同', lease: '租赁合同',
  license: '许可合同', confidentiality: '保密协议', other: '其他' };
const renewalModes = {automatic:'自动续约', nonautomatic:'不自动续约', agreement:'另行协商'};
const comparisonTitles = new Map([
  ['payment', '付款条款比较'], ['renewal', '续约条款比较'],
  ['termination', '解除条款比较'], ['breach', '违约责任比较'],
]);
const comparisonTopics = { payment: '付款期限', renewal: '续约', termination: '解除', breach: '违约责任' };
const diffKinds = { added: '新增', removed: '删除', modified: '修改' };
const amendmentTopics = { payment: '付款', renewal: '续约', termination: '解除', breach: '违约责任', other: '其他' };
const states = {
  pending: '待处理', queued: '排队中', running: '处理中', ready: '可检索', succeeded: '已完成', failed: '处理失败',
  awaiting_review: '待复核扫描件',
  current: '当前版本', evidence: '已定位证据', insufficient_evidence: '证据不足', not_ready: '无可检索版本',
};
const stageNames = { parse: '解析', index: '索引', ready: '发布', awaiting_review: '复核扫描件' };
const docxMime = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';

const selected = new Map();
let libraries = new Map();
let auth;
let authEpoch = 0;
let catalogRequest = 0;
let detailRequest = 0;
let searchRequest = 0;
let sourceRequest = 0;
let diffRequest = 0;
let amendmentRequest = 0;
let amendmentListRequest = 0;
let ocrRequest = 0;
let ocrVersion = null;
let structuredVersion = null;
const amendmentChunks = { base: new Map(), amendment: new Map() };
const chunkRequests = { base: 0, amendment: 0 };
let offset = 0;
let total = 0;
let rows = [];
let activeFilters = {};
let contractId = null;
let detail = null;
let detailPoll;
let searchScope = null;
let comparisonPage = null;
let recordEditing = false;
let editingVersion = null;
let sourceUrl = null;
const tabs = ['archive', 'search', 'operations'];
const operations = createOperations({
  $, api, element, button, tag, states, stageNames, comparisonTopics, showNotice, presentError,
  openDetail, openSource, referenceLocation,
  refreshLibraries(items) {
    libraries = new Map(items.map(item => [item.id, item]));
    $('new-contract').hidden = !items.some(item => canWrite(item.id));
  },
  follow(traceId, question) {
    $('search-form').reset();
    setSearchScope(null);
    activateTab('search', true);
    $('question').value = question;
    void requestComparison({ payload: {question, previous_trace_id: traceId, generate: false},
      label: '追问 · 历史记录中的合同', filters: {}, analysis: true });
  },
});

function element(tag, className, text) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  if (text != null) result.textContent = text;
  return result;
}

function button(text, onClick, className = 'button button-quiet') {
  const control = element('button', className, text);
  control.type = 'button';
  control.addEventListener('click', onClick);
  return control;
}

function showNotice(id, message, tone = 'info') {
  const box = $(id);
  box.textContent = message || '';
  box.hidden = !message;
  box.dataset.tone = tone;
}

function presentError(error, id = 'notice') {
  if (error.name === 'AbortError') return;
  const message = error.name === 'TimeoutError' ? '请求超时，请稍后刷新查看结果。' : error.message;
  showNotice(id, message || '请求失败，请稍后重试。', 'error');
}

function assertSession(epoch) {
  if (epoch !== authEpoch) throw new DOMException('本次登录已结束。', 'AbortError');
}

async function api(path, { method = 'GET', body, download = false } = {}) {
  const epoch = authEpoch;
  let token;
  try {
    token = await auth.token();
  } catch (error) {
    assertSession(epoch);
    if (!auth.authenticated) {
      resetWorkspace();
      showNotice('notice', '登录已过期，请重新登录。', 'error');
    }
    throw error;
  }
  assertSession(epoch);
  const headers = { Authorization: `Bearer ${token}` };
  if (body && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const response = await fetch(new URL(path, workspace), {
    method, body, headers, credentials: 'same-origin', cache: 'no-store',
    signal: AbortSignal.timeout(download || method === 'POST' ? 60000 : 20000),
  });
  assertSession(epoch);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    assertSession(epoch);
    if (response.status === 401) {
      auth.clear();
      resetWorkspace();
      showNotice('notice', '登录已过期，请重新登录。', 'error');
      throw new DOMException('本次登录已结束。', 'AbortError');
    }
    const message = typeof error.detail === 'string' ? error.detail : null;
    throw new Error(message || (response.status === 422 ? '提交的条件或字段格式有误。' : `请求失败（${response.status}）。`));
  }
  const result = response.status === 204 ? null : download ? await response.blob() : await response.json();
  assertSession(epoch);
  return result;
}

function canWrite(libraryId) {
  return ['editor', 'admin'].includes(libraries.get(libraryId)?.permission);
}

function activateTab(name, focus = false) {
  clearModelOptions();
  for (const key of tabs) {
    const active = key === name;
    $(`${key}-tab`).setAttribute('aria-selected', String(active));
    $(`${key}-tab`).tabIndex = active ? 0 : -1;
    $(`${key}-panel`).hidden = !active;
  }
  if (name === 'operations') void operations.open();
  else operations.close();
  if (focus) $(`${name}-tab`).focus();
}

function resetWorkspace() {
  clearModelOptions();
  authEpoch += 1;
  clearTimeout(detailPoll);
  contractId = detail = null;
  offset = total = 0;
  rows = [];
  activeFilters = {};
  libraries.clear();
  operations.close();
  $('operations-panel').hidden = true;
  selected.clear();
  for (const id of ['source-dialog', 'ocr-dialog', 'structured-dialog', 'diff-dialog', 'amendment-dialog', 'version-dialog', 'record-dialog', 'detail-dialog']) {
    if ($(id).open) $(id).close();
  }
  clearSource();
  for (const id of ['contract-rows', 'version-rows', 'amendment-rows', 'result-rows']) $(id).replaceChildren();
  for (const id of ['record-form', 'version-form', 'archive-filters', 'search-form']) $(id).reset();
  $('account-name').textContent = '';
  $('detail-title').textContent = '合同详情';
  $('detail-number').textContent = '';
  for (const id of ['notice', 'detail-notice', 'record-notice', 'version-notice', 'source-notice']) showNotice(id);
  $('archive-filters').removeAttribute('aria-busy');
  $('archive-table').removeAttribute('aria-busy');
  $('run-search').disabled = false;
  $('run-full-text').disabled = $('run-analysis').disabled = false;
  $('workspace-tabs').hidden = $('account-name').hidden = $('logout').hidden = true;
  $('archive-panel').hidden = $('search-panel').hidden = true;
  $('sign-in').hidden = false;
  updateSelection();
  setSearchScope(null);
}

function parseFilters(form) {
  const fields = new FormData(form);
  const values = {};
  for (const name of (form.id === 'archive-filters' ? [...filterNames, 'number'] : filterNames)) {
    const value = String(fields.get(name) || '').trim();
    if (value) values[name] = name === 'currency' ? value.toUpperCase() : value;
  }
  if (values.minimum_amount) {
    if (!validAmount(values.minimum_amount)) throw new Error('最低金额需为非负数，最多两位小数。');
    if (!values.currency) throw new Error('按金额筛选时须选择币种。');
  }
  if (values.expires_from && values.expires_to && values.expires_from > values.expires_to) {
    throw new Error('到期起日须早于或等于到期止日。');
  }
  return values;
}

function validAmount(value) {
  return /^\d{1,16}(?:\.\d{1,2})?$/.test(value);
}

function money(amount, currency) {
  if (amount == null || amount === '') return '—';
  const text = String(amount);
  const formatted = text.replace(/\B(?=(\d{3})+(?:\.|$))/g, ',');
  return currency ? `${currency} ${formatted}` : formatted;
}

function tag(status, text) {
  const badge = element('span', 'status-tag', text || states[status] || status);
  badge.dataset.status = status;
  return badge;
}

function appendTextCell(row, value, className) {
  row.append(element('td', className, value));
}

function renderArchive() {
  const contents = document.createDocumentFragment();
  for (const entry of rows) {
    const row = element('tr');
    const check = document.createElement('input');
    check.type = 'checkbox';
    check.checked = selected.has(entry.id);
    check.setAttribute('aria-label', `选择 ${entry.number} ${entry.title}`);
    check.addEventListener('change', () => {
      if (check.checked) selected.set(entry.id, entry.title);
      else selected.delete(entry.id);
      updateSelection();
    });
    const checkCell = element('td', 'select-cell');
    checkCell.append(check);
    row.append(checkCell);
    const title = element('td');
    title.append(button(entry.title, () => openDetail(entry.id), 'button-link'));
    const library = libraries.get(entry.library_id)?.name;
    title.append(element('span', 'cell-meta', [entry.number, contractKinds[entry.kind] || entry.kind, library].filter(Boolean).join(' · ')));
    row.append(title);
    appendTextCell(row, [entry.party_a, entry.party_b].filter(Boolean).join(' / ') || '—');
    appendTextCell(row, money(entry.amount, entry.currency), 'nowrap');
    appendTextCell(row, entry.expires_on || '—', 'nowrap');
    const version = element('td');
    version.append(entry.current_version_id ? tag('current', `V${entry.current_version_no}`) : element('span', 'cell-meta', '尚未发布'));
    if (entry.latest_version_no > entry.current_version_no) {
      version.append(element('span', 'cell-meta', `最新提交 V${entry.latest_version_no}`));
    }
    row.append(version);
    const open = element('td');
    open.append(button('查看', () => openDetail(entry.id)));
    row.append(open);
    contents.append(row);
  }
  $('contract-rows').replaceChildren(contents);
  $('archive-count').textContent = `共 ${total} 份合同`;
  $('archive-empty').hidden = rows.length > 0;
  $('page-range').textContent = rows.length ? `${offset + 1}–${offset + rows.length} / ${total}` : '0 / 0';
  $('prev-page').disabled = offset === 0;
  $('next-page').disabled = offset + rows.length >= total || rows.length === 0;
  updateSelection();
}

function updateSelection() {
  const countOnPage = rows.filter(entry => selected.has(entry.id)).length;
  $('select-page').checked = rows.length > 0 && countOnPage === rows.length;
  $('select-page').indeterminate = countOnPage > 0 && countOnPage < rows.length;
  $('select-page').disabled = rows.length === 0;
  $('selection-label').textContent = selected.size ? `已选择 ${selected.size} 份合同` : '选择合同后可比较条款';
  $('compare-selected').disabled = selected.size === 0;
}

async function loadArchive(requestedOffset = offset) {
  const request = ++catalogRequest;
  const params = new URLSearchParams({ ...activeFilters, offset: String(requestedOffset), limit: String(pageSize) });
  $('archive-table').setAttribute('aria-busy', 'true');
  try {
    const page = await api(`api/contracts?${params}`);
    if (request !== catalogRequest) return;
    if (requestedOffset > 0 && requestedOffset >= page.total) {
      await loadArchive(0);
      return;
    }
    offset = requestedOffset;
    rows = page.items;
    total = page.total;
    renderArchive();
  } catch (error) {
    if (request === catalogRequest) presentError(error);
  } finally {
    if (request === catalogRequest) $('archive-table').removeAttribute('aria-busy');
  }
}

function applyFilters(values) {
  selected.clear();
  rows = [];
  total = 0;
  offset = 0;
  activeFilters = values;
  renderArchive();
  $('archive-count').textContent = '读取合同列表…';
  showNotice('notice');
  void loadArchive();
}

function isActiveTask(version) {
  return version.task && ['running', 'queued'].includes(version.task.status);
}

function openDetail(id, uploadAfterOpen = false) {
  contractId = id;
  detail = null;
  showNotice('detail-notice');
  $('detail-title').textContent = '合同详情';
  $('detail-number').textContent = '';
  $('detail-actions').hidden = true;
  $('amendments-section').hidden = true;
  $('amendment-rows').replaceChildren();
  $('version-rows').replaceChildren(element('p', 'empty', '读取合同…'));
  if (!$('detail-dialog').open) $('detail-dialog').showModal();
  return loadDetail(id).then(() => {
    if (contractId === id && detail) void loadAmendments(id);
    if (uploadAfterOpen && contractId === id && detail && canWrite(detail.library_id)) openVersionForm();
  });
}

async function loadDetail(id) {
  const request = ++detailRequest;
  clearTimeout(detailPoll);
  try {
    const data = await api(`api/contracts/${id}`);
    if (request !== detailRequest || id !== contractId || !$('detail-dialog').open) return;
    const previousVersion = detail?.current_version_id;
    const hadActive = detail?.versions.some(isActiveTask);
    const currentChanged = detail && previousVersion !== data.current_version_id;
    detail = data;
    renderDetail(data);
    const pending = data.versions.some(isActiveTask);
    if (pending) detailPoll = setTimeout(() => void loadDetail(id), 2500);
    if (currentChanged || (hadActive && !pending)) void loadArchive();
  } catch (error) {
    if (request !== detailRequest || id !== contractId || !$('detail-dialog').open) return;
    detail = null;
    $('detail-actions').hidden = true;
    $('amendments-section').hidden = true;
    $('detail-title').textContent = '合同详情';
    $('detail-number').textContent = '';
    $('version-rows').replaceChildren();
    presentError(error, 'detail-notice');
  }
}

function addField(list, label, value) {
  const item = element('div');
  item.append(element('dt', '', label), element('dd', '', value || '—'));
  list.append(item);
}

function sourceClues(evidence) {
  const lines = [];
  for (const [field, stored] of Object.entries(evidence || {})) {
    const label = fieldLabels[field] || field;
    for (const item of Array.isArray(stored) ? stored : [stored]) {
      if (typeof item === 'string') lines.push(`${label} · ${item}`);
      else if (item && (item.text || item.excerpt || item.quote || item.value)) {
        const page = item.page ? ` · 第 ${item.page} 页` : '';
        lines.push(`${label}${page} · ${item.text || item.excerpt || item.quote || item.value}`);
      }
    }
  }
  return lines;
}

function renderVersion(data, version, writable) {
  const card = element('article', 'version-card');
  const top = element('div', 'version-top');
  const name = element('div');
  name.append(element('h4', '', `V${version.number}`), element('p', 'subtitle', version.filename));
  const badges = element('div', 'version-badges');
  if (version.id === data.current_version_id) badges.append(tag('current'));
  badges.append(tag(version.task?.status === 'running' ? 'running' : version.state));
  top.append(name, badges);
  card.append(top);
  const fields = element('dl', 'version-fields');
  addField(fields, '甲方', version.party_a);
  addField(fields, '乙方', version.party_b);
  addField(fields, '金额', money(version.amount, version.currency));
  addField(fields, '签署日', version.signed_on);
  addField(fields, '到期日', version.expires_on);
  card.append(fields);
  if (version.task) {
    const task = version.task;
    const label = `任务 ${states[task.status] || task.status} · ${stageNames[task.stage] || task.stage} · ${task.attempts} 次尝试`;
    card.append(element('p', 'version-task', task.last_error ? `${label} · ${task.last_error}` : label));
  }
  const clues = sourceClues(version.field_evidence);
  if (clues.length) {
    const evidence = element('details', 'version-sources');
    const list = element('ul');
    for (const line of clues) list.append(element('li', '', line));
    evidence.append(element('summary', '', '字段原文线索'), list);
    card.append(evidence);
  }
  const actions = element('div', 'version-actions');
  if (version.state === 'ready' || writable) {
    actions.append(button('查看原文', () => openSource(data.id, version.id, `V${version.number} · ${version.filename}`,
      null, '', { filename: version.filename }), 'button button-secondary'));
  }
  if (version.state === 'ready') {
    actions.append(button('检索此版本', () => askFromDetail(data, version)));
    actions.append(button(writable ? '复核提取结果' : '查看提取结果', () => openStructured(data, version, writable)));
  }
  if (writable) {
    actions.append(button('核验字段', () => openVersionForm(version)));
    if (version.state === 'awaiting_review') actions.append(button('复核扫描件', () => openOcrReview(data, version), 'button button-primary'));
    if (version.task?.status === 'failed') actions.append(button('重试任务', event => retryTask(data.id, version.task.id, event.currentTarget)));
  }
  if (actions.childElementCount) card.append(actions);
  return card;
}

function renderDetail(data) {
  const writable = canWrite(data.library_id);
  $('detail-number').textContent = `${data.number} · ${contractKinds[data.kind] || data.kind}`;
  $('detail-title').textContent = data.title;
  $('detail-actions').hidden = false;
  $('upload-version').hidden = $('edit-contract').hidden = !writable;
  $('ask-contract').disabled = !data.current_version_id;
  $('show-version-diff').hidden = comparableVersions(data).length < 2;
  $('amendments-section').hidden = false;
  $('new-amendment').hidden = !writable || !data.versions.some(version => version.state === 'ready');
  const cards = data.versions.map(version => renderVersion(data, version, writable));
  $('version-rows').replaceChildren(...(cards.length ? cards : [element('p', 'empty', '尚未上传合同原件。')]));
}

function referenceLocation(reference) {
  const anchor = reference.source_anchor;
  const section = anchor?.section?.length ? `${anchor.section.join(' › ')} · ` : '';
  if (anchor?.kind === 'pdf_table') return '第 ' + reference.page + ' 页 · 表 ' + anchor.table + ' 第 ' + anchor.row + ' 行';
  if (anchor?.kind === 'paragraph') return `${section}第 ${anchor.paragraph} 段`;
  if (anchor?.kind === 'table_row') return `${section}表 ${anchor.table} 第 ${anchor.row} 行`;
  return reference.page ? `第 ${reference.page} 页` : '原文';
}

function extractionReference(context, source, showQuote = true) {
  if (!source) return document.createDocumentFragment();
  const { record, version } = context;
  const evidence = element('div', 'extraction-source');
  if (showQuote && source.text) evidence.append(element('blockquote', '', source.text));
  evidence.append(button(`查看${referenceLocation(source)}`, () => {
    void openSource(record.id, version.id, `V${version.number} · ${version.filename || record.title}`, source.page, source.text,
      { ...source, filename: version.filename });
  }, 'button button-secondary'));
  return evidence;
}

function clauseFields(clause) {
  const fields = element('dl', 'version-fields');
  if (clause.stage) addField(fields, '阶段', clause.stage);
  if (clause.renewal_mode) addField(fields, '续约方式', renewalModes[clause.renewal_mode]);
  if (clause.notice_period != null) addField(fields, '提前通知', clause.notice_period + periodUnits[clause.notice_unit]);
  if (clause.ratio_percent != null) addField(fields, '比例', (clause.frequency === 'day' ? '每日 ' : '') + clause.ratio_percent + '%');
  if (clause.calculation_base) addField(fields, '计算基数', clause.calculation_base);
  if (clause.subject) addField(fields, '主体', clause.subject);
  if (clause.action) addField(fields, '行为', clause.action);
  if (clause.condition) addField(fields, '条件', clause.condition);
  if (clause.period != null) addField(fields, '期限', `${clause.period}${periodUnits[clause.period_unit] || clause.period_unit || ''}`);
  return fields;
}

function termControls(context, clause, prior) {
  const form = element('form', 'extraction-review');
  const current = prior?.clause || clause;
  const confirm = button('确认原始提取', () => save('confirm'));
  const reject = button('驳回', () => save('reject'));
  const details = element('details', 'extraction-correction');
  details.append(element('summary', '', '修正条款'));
  const inputs = new Map();
  function control(name, labelText, choices) {
    const label = element('label', '', labelText);
    const input = element(choices ? 'select' : 'input');
    if (choices) {
      for (const [key, text] of Object.entries({ '': '未明确', ...choices })) input.append(new Option(text, key));
    } else {
      input.maxLength = 200;
    }
    input.value = current[name] ?? '';
    label.append(input);
    details.append(label);
    inputs.set(name, input);
  }
  control('subject', '主体');
  control('action', '行为');
  control('condition', '触发条件');
  control('period', '期限数值');
  control('period_unit', '期限单位', periodUnits);
  if (clause.topic === 'renewal') control('renewal_mode', '续约方式', renewalModes);
  if (['termination','renewal'].includes(clause.topic)) {
    control('notice_period', '提前通知');
    const { hour, ...units } = periodUnits;
    control('notice_unit', '通知单位', units);
  } else {
    control('ratio_percent', '比例（%）');
    control('calculation_base', '计算基数');
    if (clause.topic === 'breach') control('frequency', '计收频率', {day:'每日'});
    if (clause.topic === 'payment') control('stage', '付款阶段');
  }
  const submit = element('button', 'button button-secondary', '写入修正值');
  submit.type = 'submit';
  details.append(submit);
  form.append(confirm, reject, details);
  form.addEventListener('submit', e => {e.preventDefault(); void save('correct');});
  async function save(action) {
    if (structuredVersion !== context || context.busy) return;
    const correction = {};
    for (const [name, field] of inputs) {
      const value = field.value.trim();
      correction[name] = value ? (['period','notice_period'].includes(name) ? Number(value) : value) : null;
    }
    const payload = {candidate_id: clause.id, action, previous_review: prior?.id || null};
    if (action === 'correct') payload.correction = correction;
    context.busy = true;
    try {
      const result = await api(context.path + '/clauses', {method:'POST', body:payload});
      if (structuredVersion !== context || !$('structured-dialog').open) return;
      renderStructured(context,result);
      showNotice('structured-notice', '条款' + reviewLabels[action] + '。请重新检索以更新结果。', 'success');
    } catch (error) {
      if (structuredVersion === context) presentError(error,'structured-notice');
    } finally {context.busy=false;}
  }
  return form;
}

function contextControl(row, reference) {
  const panel = element('details','result-clause');
  panel.append(element('summary','','阅读整页或原章节'));
  let offset = 0, busy = false, loaded = false;
  const more = button('继续阅读', load);
  const note = element('p', 'hint');
  panel.append(note);
  async function load() {
    if (busy || offset == null || !panel.open) return;
    busy = true;
    more.remove();
    note.textContent = '正在读取授权原文…';
    try {
      const path = 'api/contracts/' + row.contract_id + '/versions/' + row.version_id + '/context/' + reference.chunk_id;
      const data = await api(path + '?offset=' + offset);
      if (!panel.isConnected) return;
      loaded = true;
      note.textContent = '共 ' + data.count + ' 段，命中片段已标出。相邻段落可能含重叠文字。';
      for (const item of data.items) {
        const line = element('p', item.matched ? 'result-summary' : '', item.text);
        panel.append(line);
      }
      offset = data.next_offset;
      if (offset != null) panel.append(more);
    } catch (error) {
      note.textContent = '原文读取失败，请检查权限后重试。';
      panel.append(more);
    } finally {busy=false;}
  }
  panel.addEventListener('toggle', () => {if (!loaded && panel.open) void load();});
  return panel;
}

function termsDescription(terms) {
  const parts = [];
  const op = {lt:'<',le:'≤',gt:'>',ge:'≥',eq:'='};
  if (terms.days != null) parts.push('付款期限 ' + op[terms.period_op] + ' ' + terms.days + periodUnits[terms.unit]);
  if (terms.renewal_mode) parts.push(renewalModes[terms.renewal_mode]);
  if (terms.penalty != null) parts.push((terms.daily ? '每日' : '') + '违约金 ' + op[terms.penalty_op] + ' ' + terms.penalty + '%');
  if (terms.sort) parts.push('按匹配的最长付款期限' + (terms.sort === 'asc' ? '升序' : '降序'));
  return '仅按复核通过的条款筛选 · ' + parts.join(' · ');
}

function reviewControls(context, field, candidate) {
  const form = element('form', 'extraction-review');
  const confirm = button('确认写入', () => reviewExtraction(context, field, candidate, 'confirm'));
  const reject = button('驳回候选', () => reviewExtraction(context, field, candidate, 'reject'));
  const correction = element('details', 'extraction-correction');
  correction.append(element('summary', '', '修正候选'));
  const label = element('label', '', '核对后的值');
  const input = element(field === 'kind' ? 'select' : 'input');
  if (field === 'kind') for (const [key, text] of Object.entries(contractKinds)) input.append(new Option(text,key));
  input.value = candidate.value ?? '';
  input.required = true;
  input.maxLength = 200;
  if (field === 'signed_on' || field === 'expires_on') input.type = 'date';
  if (field === 'amount') input.inputMode = 'decimal';
  if (field === 'currency') input.maxLength = 3;
  label.append(input);
  const submit = element('button', 'button button-secondary', '写入修正值');
  submit.type = 'submit';
  correction.append(label, submit);
  form.append(confirm, reject, correction);
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (input.value.trim()) void reviewExtraction(context, field, candidate, 'correct', input.value.trim());
  });
  return form;
}

function renderStructured(context, data) {
  const contents = document.createDocumentFragment();
  const fieldGroups = Object.entries(data.fields || {}).sort(([a], [b]) => extractionFieldOrder.indexOf(a) - extractionFieldOrder.indexOf(b));
  const hasCandidates = fieldGroups.some(([, candidates]) => candidates.length);
  const extractor = $('structured-extractor');
  extractor.textContent = data.schema_version ? `提取版本 ${data.schema_version}` : '';
  extractor.hidden = !extractor.textContent;
  if (hasCandidates) contents.append(element('h3', '', '合同字段候选'));
  for (const [field, candidates] of fieldGroups) {
    if (!candidates.length) continue;
    const group = element('section', 'version-card extraction-group');
    const heading = element('div', 'version-top');
    heading.append(element('h4', '', fieldLabels[field] || field));
    const latest = data.reviews?.[field];
    if (latest) heading.append(tag(latest.action === 'reject' ? 'failed' : 'ready', reviewLabels[latest.action]));
    group.append(heading);
    const current = data.current_values?.[field];
    if (current != null && current !== '') group.append(element('p', 'hint', `当前值 ${current}`));
    for (const candidate of candidates) {
      const item = element('div', 'extraction-candidate');
      item.append(element('p', 'extraction-value', field === 'kind' ? contractKinds[candidate.value] : candidate.value), extractionReference(context, candidate.source));
      if (context.writable && candidate.id != null && (!['kind','number'].includes(field) || context.record.current_version_id === context.version.id)) item.append(reviewControls(context, field, candidate));
      group.append(item);
    }
    if (field === 'amount' && context.writable && !(data.current_values?.currency || context.version.currency)) {
      group.append(element('p', 'hint', '写入金额前，请先确认币种。'));
    }
    contents.append(group);
  }
  const hints = data.review_hints || [];
  if (hints.length) contents.append(element('h3', '', '需要人工判断的线索'));
  for (const hint of hints) {
    const group = element('section','version-card extraction-group');
    const money = hint.kind === 'currency';
    group.append(element('h4','', money ? '原文只标明金额单位' : hint.label + ' · ' + hint.value),
      element('p','hint',money ? '请核对结算币种。只写“元”时不会推断货币代码。' : '角色名称不能确定甲乙方顺序，请对照原文选择。'),
      extractionReference(context, hint.source));
    if (context.writable) {
      const form = element('form','extraction-review');
      const field = element(money ? 'input' : 'select');
      field.required = true;
      field.setAttribute('aria-label', money ? '人工核定币种' : '人工指定' + hint.label + '角色');
      if (money) {
        field.placeholder = '三位货币代码';
        field.maxLength = 3; field.pattern = '[A-Za-z]{3}';
      } else {
        field.add(new Option('选择对应角色', ''));
        field.add(new Option('甲方','party_a')); field.add(new Option('乙方','party_b'));
      }
      const submit = element('button','button button-secondary','写入核定值');
      submit.type = 'submit'; form.append(field,submit);
      form.addEventListener('submit', e => {
        e.preventDefault();
        const key = money ? 'currency' : field.value;
        const value = money ? field.value.trim().toUpperCase() : hint.value;
        const old = data.current_values?.[key];
        if (value && key && (!old || old === value ||
            window.confirm('将' + fieldLabels[key] + '从“' + old + '”改为“' + value + '”？'))) {
          void reviewExtraction(context,key,hint,'correct',value);
        }
      });
      group.append(form);
    }
    for (const key of money ? ['currency'] : ['party_a','party_b']) {
      if (data.current_values?.[key]) group.append(element('p','hint', '当前' + fieldLabels[key] + ' · ' + data.current_values[key]));
    }
    contents.append(group);
  }
  const clauses = data.clauses || [];
  if (clauses.length) contents.append(element('h3', '', '识别到的条款'));
  for (const clause of clauses) {
    const group = element('section', 'version-card extraction-group');
    const prior = data.clause_reviews?.[clause.id];
    const fields = clauseFields(prior?.clause || clause);
    group.append(element('h4', '', comparisonTopics[clause.topic] || clause.topic));
    if (fields.childElementCount) group.append(fields);
    group.append(extractionReference(context, clause.source));
    group.append(element('p', 'hint', prior ? reviewLabels[prior.action] : '尚未复核，不参与数值与续约方式筛选。'));
    if (context.writable) group.append(termControls(context, clause, prior));
    contents.append(group);
  }
  if (!hasCandidates && !hints.length && !clauses.length) contents.append(element('p', 'empty', '当前版本暂无可核对的提取结果。'));
  $('structured-results').replaceChildren(contents);
}

async function openStructured(record, version, writable) {
  const context = { record, version, writable, busy: false, path: `api/contracts/${record.id}/versions/${version.id}/structured` };
  structuredVersion = context;
  $('structured-title').textContent = `V${version.number} · 结构化提取`;
  $('structured-results').replaceChildren();
  $('structured-extractor').hidden = true;
  showNotice('structured-notice', '正在读取提取结果…');
  if (!$('structured-dialog').open) $('structured-dialog').showModal();
  try {
    const data = await api(context.path);
    if (structuredVersion !== context || !$('structured-dialog').open) return;
    renderStructured(context, data);
    showNotice('structured-notice');
  } catch (error) {
    if (structuredVersion === context) presentError(error, 'structured-notice');
  }
}

async function reviewExtraction(context, field, candidate, action, value) {
  if (structuredVersion !== context || context.busy) return;
  context.busy = true;
  const container = $('structured-results');
  const controls = container.querySelectorAll('.extraction-review button, .extraction-review input');
  controls.forEach(control => { control.disabled = true; });
  showNotice('structured-notice', '正在保存复核结果…');
  try {
    const data = await api(`${context.path}/reviews`, { method: 'POST', body: { field, candidate_id: candidate.id, action, value } });
    if (contractId === context.record.id) {
      if (action !== 'reject' && detail?.current_version_id === context.version.id) void loadArchive();
      void loadDetail(contractId);
    }
    if (structuredVersion !== context || !$('structured-dialog').open) return;
    renderStructured(context, data);
    showNotice('structured-notice', `${fieldLabels[field] || field}${reviewLabels[action]}。`, 'success');
  } catch (error) {
    if (structuredVersion === context) presentError(error, 'structured-notice');
  } finally {
    controls.forEach(control => { control.disabled = false; });
    context.busy = false;
  }
}

function amendmentCard(link, onRemove) {
  const card = element('article', 'version-card amendment-card');
  card.append(element('h4', '', `${amendmentTopics[link.topic]} · 补充协议`), element('p', 'amendment-scope', link.scope_note));
  const actions = element('div', 'version-actions');
  for (const [role, reference] of [['主合同', link.base], ['补充协议', link.amendment]]) {
    actions.append(button(`${role} ${reference.number} · V${reference.version} · ${referenceLocation(reference)}`, () => {
      void openSource(reference.contract_id, reference.version_id, `${reference.title} · V${reference.version}`,
        reference.page, reference.text, reference);
    }, 'button button-secondary'));
  }
  if (link.editable && onRemove) actions.append(button('解除关联', event => onRemove(link, event.currentTarget)));
  card.append(actions);
  return card;
}

async function loadAmendments(id, offset = 0) {
  const request = ++amendmentListRequest;
  showNotice('amendments-notice');
  try {
    const { items, total } = await api(`api/contracts/${id}/amendments?offset=${offset}`);
    if (request !== amendmentListRequest || contractId !== id || !detail) return;
    const list = $('amendment-rows');
    if (!offset) list.replaceChildren();
    list.append(...items.map(link => amendmentCard(link, (item, control) => removeAmendment(id, item, control))));
    if (!total) list.append(element('p', 'empty', '暂无关联的补充协议。'));
    const next = offset + items.length;
    if (items.length && next < total) list.append(button('加载更多补充协议', event => {
      event.currentTarget.remove();
      void loadAmendments(id, next);
    }, 'button button-secondary'));
  } catch (error) {
    if (request === amendmentListRequest && contractId === id) presentError(error, 'amendments-notice');
  }
}

async function removeAmendment(id, link, control) {
  if (!window.confirm('解除这条补充协议关联？合同档案和原文会保留。')) return;
  control.disabled = true;
  try {
    await api(`api/contracts/${id}/amendments/${link.id}`, { method: 'DELETE' });
    if (contractId === id) await loadAmendments(id);
  } catch (error) {
    if (contractId === id) presentError(error, 'amendments-notice');
    control.disabled = false;
  }
}

function chooseAmendmentVersions(name, versions) {
  const form = $('amendment-form');
  const select = form.elements[`${name}_version_id`];
  const ready = versions.filter(version => version.state === 'ready');
  select.replaceChildren(...ready.map(version => new Option(`V${version.number} · ${version.filename}`, version.id)));
  void loadAmendmentChunks(name);
}

function openAmendment(data) {
  const form = $('amendment-form');
  form.reset();
  form.elements.amendment_contract_id.replaceChildren();
  showNotice('amendment-notice');
  $('amendment-dialog').showModal();
  chooseAmendmentVersions('amendment', []);
  chooseAmendmentVersions('base', data.versions);
}

async function findAmendment() {
  const form = $('amendment-form');
  const number = form.elements.number.value.trim();
  if (!number) return showNotice('amendment-notice', '请输入完整的补充协议合同编号。', 'error');
  const request = ++amendmentRequest;
  showNotice('amendment-notice');
  try {
    const { items } = await api(`api/contracts?${new URLSearchParams({ number, limit: 100 })}`);
    if (request !== amendmentRequest || !$('amendment-dialog').open) return;
    const choices = items.filter(item => item.id !== contractId && canWrite(item.library_id));
    form.elements.amendment_contract_id.replaceChildren(...choices.map(item => (
      new Option(`${item.title} · ${libraries.get(item.library_id)?.name || item.number}`, item.id)
    )));
    if (choices.length) await loadAmendmentContract();
    else {
      chooseAmendmentVersions('amendment', []);
      showNotice('amendment-notice', '没有找到可编辑的补充协议档案。', 'error');
    }
  } catch (error) {
    if (request === amendmentRequest) presentError(error, 'amendment-notice');
  }
}

async function loadAmendmentContract() {
  const id = $('amendment-form').elements.amendment_contract_id.value;
  const request = ++amendmentRequest;
  chooseAmendmentVersions('amendment', []);
  try {
    const data = await api(`api/contracts/${id}`);
    if (request === amendmentRequest && $('amendment-dialog').open) chooseAmendmentVersions('amendment', data.versions);
  } catch (error) {
    if (request === amendmentRequest) presentError(error, 'amendment-notice');
  }
}

function previewAmendmentChunk(side) {
  const chunk = amendmentChunks[side].get($('amendment-form').elements[`${side}_chunk_id`].value);
  const preview = $(`${side}-chunk-preview`);
  preview.textContent = chunk?.text || '';
  preview.hidden = !chunk;
}

async function loadAmendmentChunks(side, more = false) {
  const form = $('amendment-form');
  const selected = () => [side === 'base' ? contractId : form.elements.amendment_contract_id.value,
    form.elements[`${side}_version_id`].value];
  const [id, version] = selected();
  const request = ++chunkRequests[side];
  const select = form.elements[`${side}_chunk_id`];
  const next = $(`more-${side}-chunks`);
  const chunks = amendmentChunks[side];
  if (!more) {
    chunks.clear();
    select.replaceChildren(new Option('请选择条款原文', ''));
    next.hidden = true;
  }
  previewAmendmentChunk(side);
  if (!id || !version) return;
  next.disabled = true;
  try {
    const { items, total } = await api(`api/contracts/${id}/versions/${version}/chunks?offset=${chunks.size}`);
    const [liveId, liveVersion] = selected();
    if (request !== chunkRequests[side] || !$('amendment-dialog').open || liveId !== id || liveVersion !== version) return;
    const options = [];
    for (const chunk of items) {
      if (chunks.has(chunk.chunk_id)) continue;
      chunks.set(chunk.chunk_id, chunk);
      options.push(new Option(`${referenceLocation(chunk)} · ${chunk.text.replace(/\s+/g, ' ').slice(0, 70)}`, chunk.chunk_id));
    }
    select.append(...options);
    next.hidden = chunks.size >= total;
  } catch (error) {
    if (request === chunkRequests[side] && $('amendment-dialog').open) presentError(error, 'amendment-notice');
  } finally {
    if (request === chunkRequests[side]) next.disabled = false;
  }
}

async function saveAmendment(event) {
  event.preventDefault();
  if (!contractId) return;
  const id = contractId;
  const body = Object.fromEntries(new FormData(event.currentTarget));
  delete body.number;
  $('save-amendment').disabled = true;
  showNotice('amendment-notice');
  try {
    await api(`api/contracts/${id}/amendments`, { method: 'POST', body });
    if (contractId === id) {
      $('amendment-dialog').close();
      await loadAmendments(id);
    }
  } catch (error) {
    presentError(error, 'amendment-notice');
  } finally {
    $('save-amendment').disabled = false;
  }
}

function comparableVersions(data) {
  return data.versions.filter(version => version.state === 'ready' && ['pdf', 'docx'].includes(version.file_format));
}

function openDiff(data) {
  const versions = comparableVersions(data);
  if (versions.length < 2) return;
  const form = $('diff-form');
  for (const input of [form.elements.old_version_id, form.elements.new_version_id]) {
    input.replaceChildren(...versions.map(version => new Option(`V${version.number} · ${version.filename}`, version.id)));
  }
  form.elements.old_version_id.value = versions[1].id;
  form.elements.new_version_id.value = versions[0].id;
  $('diff-dialog').showModal();
  form.requestSubmit();
}

async function runDiff(event) {
  event.preventDefault();
  if (!detail) return;
  const request = ++diffRequest;
  const { id, title, versions } = detail;
  const query = new URLSearchParams(new FormData(event.currentTarget));
  $('diff-counts').textContent = '';
  $('diff-changes').replaceChildren();
  showNotice('diff-notice');
  if (query.get('old_version_id') === query.get('new_version_id')) {
    showNotice('diff-notice', '请选择两个不同的版本。', 'error');
    return;
  }
  $('run-diff').disabled = true;
  try {
    const result = await api(`api/contracts/${id}/version-diff?${query}`);
    if (request !== diffRequest || !$('diff-dialog').open) return;
    const counts = result.counts;
    $('diff-counts').textContent = counts.added + counts.removed + counts.modified
      ? `新增 ${counts.added} · 删除 ${counts.removed} · 修改 ${counts.modified}` : '未检测到正文变化。';
    const cards = result.changes.map(change => {
      const card = element('article', 'version-card');
      card.append(element('h3', '', diffKinds[change.kind]));
      for (const [side, label] of [['old', '旧版本'], ['new', '新版本']]) {
        const version = versions.find(entry => entry.id === result[`${side}_version_id`]);
        if (!change[side].length || !version) continue;
        const group = element('div', 'diff-side');
        group.append(element('strong', '', `${label} V${version.number}`));
        for (const reference of change[side]) {
          group.append(element('blockquote', '', reference.text), button('原文 · ' + referenceLocation(reference), () => {
            void openSource(id, version.id, `${title} · V${version.number}`, reference.page, reference.text,
              { ...reference, filename: version.filename });
          }, 'button-link'));
        }
        card.append(group);
      }
      return card;
    });
    const values = [];
    if (result.includes_reviewed_ocr) values.push(element('p', 'hint', '含 OCR 复核稿，请对照扫描页核实。'));
    if (result.term_changes?.length) {
      values.push(element('p','hint', '以下为自动提取的条款变化。多项无法唯一配对时分列新增和删除，请核对原文。'));
      for (const item of result.term_changes) {
        const card = element('article', 'version-card term-diff');
        card.append(element('h3', '', comparisonTopics[item.topic] + ' · ' + diffKinds[item.kind]));
        for (const side of ['old', 'new']) {
          const clause = item[side];
          const entry = versions.find(v => v.id === result[side + '_version_id']);
          if (!clause || !entry) continue;
          const group = element('div', 'diff-side');
          group.append(element('strong', '', 'V' + entry.number), clauseFields(clause),
            extractionReference({record: {id, title}, version: entry}, clause.source));
          card.append(group);
        }
        values.push(card);
      }
      values.push(element('h3', '', '原文变化'));
    }
    $('diff-changes').replaceChildren(...values, ...cards);
  } catch (error) {
    if (request === diffRequest) showNotice('diff-notice', error.message, 'error');
  } finally {
    if (request === diffRequest) $('run-diff').disabled = false;
  }
}

async function retryTask(id, taskId, control) {
  control.disabled = true;
  showNotice('detail-notice');
  try {
    await api(`api/contract-tasks/${taskId}/retry`, { method: 'POST' });
    if (contractId === id) {
      showNotice('detail-notice', '任务已安排重试。');
      await loadDetail(id);
    }
  } catch (error) {
    if (contractId === id) presentError(error, 'detail-notice');
  } finally {
    control.disabled = false;
  }
}

function openRecordForm(data = null) {
  const form = $('record-form');
  form.reset();
  recordEditing = Boolean(data);
  showNotice('record-notice');
  $('record-title').textContent = data ? '编辑档案' : '新建档案';
  const library = form.elements.library_id;
  library.replaceChildren(...Array.from(libraries.values())
    .filter(item => canWrite(item.id))
    .map(item => new Option(item.name, item.id)));
  for (const name of ['library_id', 'number']) form.elements[name].disabled = recordEditing;
  $('record-library-field').hidden = $('record-number-field').hidden = recordEditing;
  if (data) {
    form.elements.title.value = data.title;
    form.elements.kind.value = data.kind;
  }
  $('record-dialog').showModal();
}

async function saveRecord(event) {
  event.preventDefault();
  const record = Object.fromEntries(new FormData(event.currentTarget));
  for (const key of Object.keys(record)) record[key] = String(record[key]).trim();
  if (!record.title || (!recordEditing && !record.number)) {
    showNotice('record-notice', '请输入合同编号和合同名称。', 'error');
    return;
  }
  const updating = recordEditing;
  const id = contractId;
  const control = $('save-record');
  control.disabled = true;
  showNotice('record-notice');
  try {
    const result = await api(updating ? `api/contracts/${id}` : 'api/contracts', { method: updating ? 'PATCH' : 'POST', body: record });
    $('record-dialog').close();
    void loadArchive();
    if (updating && contractId === id) await loadDetail(id);
    else if (!updating) await openDetail(result.id, true);
  } catch (error) {
    presentError(error, $('record-dialog').open ? 'record-notice' : 'notice');
  } finally {
    control.disabled = false;
  }
}

function openVersionForm(version = null) {
  const form = $('version-form');
  form.reset();
  editingVersion = version;
  $('version-dialog-title').textContent = version ? `核验 V${version.number} 字段` : '上传版本';
  $('save-version').textContent = version ? '保存字段' : '上传并处理';
  $('version-file-field').hidden = form.elements.file.disabled = Boolean(version);
  showNotice('version-notice');
  for (const name of fieldNames) form.elements[name].value = version?.[name] ?? '';
  $('version-dialog').showModal();
}

async function saveVersion(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = contractId;
  const existing = editingVersion;
  const values = {};
  for (const name of fieldNames) {
    const value = form.elements[name].value.trim();
    if (value || existing) values[name] = name === 'currency' ? value.toUpperCase() || null : value || null;
  }
  showNotice('version-notice');
  if (values.amount && (!values.currency || !validAmount(values.amount))) {
    showNotice('version-notice', '合同金额需为非负数且最多两位小数，同时选择币种。', 'error');
    return;
  }
  if (values.signed_on && values.expires_on && values.expires_on < values.signed_on) {
    showNotice('version-notice', '到期日期须晚于或等于签署日期。', 'error');
    return;
  }
  let path = `api/contracts/${id}/versions`;
  let body = values;
  if (existing) path += `/${existing.id}/fields`;
  else {
    const file = form.elements.file.files[0];
    if (!file || !/\.(pdf|docx)$/i.test(file.name) || file.size === 0) {
      showNotice('version-notice', '请选择有效的 PDF 或 DOCX 合同原件。', 'error');
      return;
    }
    if (auth.config.max_upload_bytes && file.size > auth.config.max_upload_bytes) {
      showNotice('version-notice', $('upload-limit').textContent, 'error');
      return;
    }
    body = new FormData();
    body.set('file', file);
    body.set('fields', JSON.stringify(values));
  }
  const control = $('save-version');
  control.disabled = true;
  try {
    await api(path, { method: existing ? 'PATCH' : 'POST', body });
    $('version-dialog').close();
    if (id === contractId) {
      showNotice('detail-notice', existing ? '已保存核验字段。' : '文件已接收，可在版本列表查看进度。');
      await loadDetail(id);
    }
    void loadArchive();
  } catch (error) {
    presentError(error, $('version-dialog').open ? 'version-notice' : 'notice');
  } finally {
    control.disabled = false;
  }
}

function clearSource() {
  sourceRequest += 1;
  $('source-frame').removeAttribute('src');
  $('source-frame').hidden = true;
  $('source-open').removeAttribute('href');
  $('source-open').removeAttribute('download');
  $('source-open').hidden = true;
  $('source-quote').textContent = '';
  $('source-quote').hidden = true;
  $('source-location').textContent = '';
  $('source-location').hidden = true;
  if (sourceUrl) URL.revokeObjectURL(sourceUrl);
  sourceUrl = null;
}

async function openSource(id, versionId, title, page = null, quote = '', reference = {}) {
  clearSource();
  const request = sourceRequest;
  $('source-title').textContent = title;
  showNotice('source-notice', '正在读取授权原件…');
  if (!$('source-dialog').open) $('source-dialog').showModal();
  try {
    const file = await api(`api/contracts/${id}/versions/${versionId}/file`, { download: true });
    if (request !== sourceRequest || !$('source-dialog').open) return;
    if (file.type !== 'application/pdf' && file.type !== docxMime) throw new Error('原件格式不受支持。');
    sourceUrl = URL.createObjectURL(file);
    const link = $('source-open');
    if (file.type === 'application/pdf') {
      const location = Number.isInteger(page) && page > 0 ? `#page=${page}` : '';
      $('source-frame').src = sourceUrl + location;
      $('source-frame').hidden = false;
      link.href = sourceUrl + location;
      link.textContent = '在新标签打开 PDF';
    } else {
      link.href = sourceUrl;
      link.download = reference.filename || `${title}.docx`;
      link.textContent = '下载 DOCX 原件';
    }
    $('source-open').hidden = false;
    $('source-quote').textContent = quote;
    $('source-quote').hidden = !quote;
    if (reference.source_anchor || reference.source_kind === 'pdf_ocr') {
      const label = referenceLocation(reference);
      $('source-location').textContent = reference.source_kind === 'pdf_ocr' ? `${label} · OCR 已复核` : label;
      $('source-location').hidden = false;
    }
    showNotice('source-notice');
  } catch (error) {
    if (request === sourceRequest) presentError(error, 'source-notice');
  }
}

async function openOcrReview(data, version) {
  const request = ++ocrRequest;
  const form = $('ocr-form');
  const path = `api/contracts/${data.id}/versions/${version.id}/ocr-review`;
  ocrVersion = { id: data.id, path };
  form.reset();
  $('save-ocr').disabled = true;
  $('ocr-pages').replaceChildren();
  showNotice('ocr-notice', '正在读取待复核页…');
  $('ocr-dialog').showModal();
  try {
    const { pages } = await api(path);
    if (request !== ocrRequest || !$('ocr-dialog').open) return;
    const entries = pages.map(page => {
      const section = element('section', 'version-card ocr-page');
      const top = element('div', 'version-top');
      top.append(element('h3', '', `第 ${page.page} 页`), button('打开原件', () => {
        void openSource(data.id, version.id, `V${version.number} · ${version.filename}`, page.page);
      }, 'button button-secondary'));
      const label = element('label', '', '核对后的完整页文本，确认空白可留空');
      const field = element('textarea');
      field.name = `page-${page.page}`;
      field.value = page.text;
      field.rows = 5;
      field.maxLength = 30000;
      field.dataset.page = page.page;
      label.append(field);
      section.append(top);
      if (page.confidence != null) section.append(element('p', 'hint', `最低词识别置信度 ${Math.round(page.confidence)}%`));
      section.append(label);
      return section;
    });
    $('ocr-pages').replaceChildren(...entries);
    $('save-ocr').disabled = !entries.length;
    showNotice('ocr-notice');
  } catch (error) {
    if (request === ocrRequest) presentError(error, 'ocr-notice');
  }
}

async function saveOcrReview(event) {
  event.preventDefault();
  if (!ocrVersion) return;
  const request = ocrRequest;
  const { id, path } = ocrVersion;
  const pages = [...event.currentTarget.querySelectorAll('textarea[data-page]')].map(field => ({
    page: Number(field.dataset.page), text: field.value,
  }));
  $('save-ocr').disabled = true;
  try {
    await api(path, { method: 'POST', body: { pages } });
    if (request !== ocrRequest || contractId !== id) return;
    $('ocr-dialog').close();
    showNotice('detail-notice', '复核内容已保存，正在安排索引。');
    await loadDetail(id);
  } catch (error) {
    if (request === ocrRequest) presentError(error, 'ocr-notice');
  } finally {
    if (request === ocrRequest) $('save-ocr').disabled = false;
  }
}

const planNotice = 'Qwen 识别主题 · 仅本次向阿里云百炼发送问题，检索前调用，即使没有匹配合同。';
const qwenNotice = 'Qwen 辅助选句 · 仅本次向阿里云百炼发送问题、候选原句和比较所需的已复核期限。';

function clearModelOptions() {
  document.querySelectorAll('.model-opt input').forEach(box => { box.checked = false; });
}

function analysisOptions(box, planBox) {
  const generate = box.checked;
  if (auth.config.analysis_provider !== 'qwen') return { generate };
  const qwen_plan_consent = planBox.checked;
  clearModelOptions();
  return { generate, qwen_consent: generate, qwen_plan_consent };
}

function setSearchScope(scope) {
  clearModelOptions();
  searchRequest += 1;
  searchScope = scope;
  comparisonPage = null;
  $('search-scope').textContent = scope?.label || '全部可访问合同 · 当前版本';
  $('clear-scope').hidden = !scope;
  $('run-search').disabled = false;
  $('run-full-text').disabled = $('run-analysis').disabled = false;
  $('analysis-summary').replaceChildren();
  $('analysis-summary').hidden = true;
  $('results').hidden = true;
  $('results').removeAttribute('aria-busy');
  $('result-rows').replaceChildren();
  updateResultNavigation();
}

function startSearch(scope, question) {
  showNotice('notice');
  $('search-form').reset();
  $('search-filter-details').open = false;
  setSearchScope(scope);
  activateTab('search', true);
  $('question').value = question;
  void compare();
}

function askFromDetail(data, version = null) {
  $('detail-dialog').close();
  startSearch({
    label: `${data.title} · ${version ? `V${version.number}` : '当前版本'}`,
    ids: [data.id], versionId: version?.id,
  }, '这份合同的付款条款、付款期限和起算条件是什么？');
}

function topicEvidence(row, topic, heading = false) {
  const content = document.createDocumentFragment();
  if (heading) {
    const header = element('div', 'result-top');
    header.append(element('h4', '', comparisonTopics[topic.topic] || topic.topic), tag(topic.status));
    content.append(header);
  }
  if (topic.summary?.text) content.append(element('p', 'result-summary', topic.summary.text));
  for (const clause of topic.clauses || []) {
    const fields = clauseFields(clause);
    if (!fields.childElementCount) continue;
    const details = element('div', 'result-clause');
    const context = { record: { id: row.contract_id, title: row.title }, version: { id: row.version_id, number: row.version } };
    details.append(fields, extractionReference(context, clause.source, false));
    content.append(details);
  }
  if (topic.evidence?.length) {
    const evidence = element('ul', 'result-evidence');
    for (const reference of topic.evidence) {
      const item = element('li');
      item.append(element('p', '', reference.text));
      item.append(button(`查看${referenceLocation(reference)}`, () => {
        void openSource(row.contract_id, row.version_id, `${row.title} · V${row.version}`, reference.page, reference.text, reference);
      }, 'button button-secondary'));
      if (reference.chunk_id) item.append(contextControl(row, reference));
      evidence.append(item);
    }
    content.append(evidence);
  }
  if (topic.amendments?.length) content.append(...topic.amendments.map(link => amendmentCard(link)));
  return content;
}

function directoryFields(row) {
  const fields = element('dl', 'version-fields');
  addField(fields, '甲方', row.party_a);
  addField(fields, '乙方', row.party_b);
  addField(fields, '金额', money(row.amount, row.currency));
  addField(fields, '到期日', row.expires_on);
  return fields;
}

const stepNames = {plan:'解析条件', sql:'核定范围', search:'混合检索', supplemental_search:'缺证补查',
  read_parent:'回取原文', amendments:'核对补充协议', version_diff:'比较版本', compare:'归纳差异',
  generate:'模型选句', validate:'校验引用'};
const synthesisLabels = {verified:'已核对引用原文和期限差值，请确认条款的适用条件', rejected:'模型响应超时或未通过校验，已保留原文证据',
  consent_required:'本次未授权发送至百炼，已保留原文证据', unconfigured:'模型未配置，已保留原文证据', insufficient:'没有适合生成的证据',budget:'超过单次生成预算，已保留原文证据'};
function renderAnalysis(data) {
  const target = $('analysis-summary');
  target.replaceChildren();
  const a = data.analysis;
  target.hidden = !a;
  if (!a) return;
  const byId = new Map(a.citations.map(c=>[c.citation,c]));
  function citation(id) {
    const hit = byId.get(id);
    const title = hit.title + ' · V' + hit.version;
    const control = button('[' + id + '] ' + title + ' · ' + referenceLocation(hit), () => {
      void openSource(hit.contract_id, hit.version_id, title, hit.page, hit.text, hit);
    },'button-link citation');
    return control;
  }
  target.append(element('h3','','本页对比 · ' + a.page_count + ' 份合同'));
  const plan = a.steps.find(step => step.tool === 'plan');
  if (plan?.source === 'qwen') target.append(element('p', 'hint', '主题由 Qwen 识别，合同范围和筛选条件由系统核对。'));
  if (plan?.source === 'rules_fallback') target.append(element('p', 'hint', '云端主题识别未成功，本次已按本地规则解析。'));
  if (a.coverage.length) {
    const counts = element('div','metric-strip');
    for (const item of a.coverage) counts.append(element('span','',comparisonTopics[item.topic] + '有据 ' + item.count + '/' + a.page_count));
    target.append(counts);
  }
  if (a.totals) {
    target.append(element('strong','','全部匹配档案 · 按币种合计'));
    for (const group of a.totals.groups) target.append(element('p','',group.currency + ' ' + group.amount + ' · ' + group.count + ' 份'));
    if (a.totals.without_amount_or_currency) target.append(element('p','hint',a.totals.without_amount_or_currency + ' 份缺金额或币种，已排除。'));
  }
  for (const statement of a.summary) {
    const p=element('p','analysis-line',statement.text);
    for (const ref of statement.citations) p.append(citation(ref));
    target.append(p);
  }
  for (const link of a.amendments) {
    const p=element('p','analysis-line','补充协议 · ' + link.scope);
    for (const ref of link.citations) p.append(citation(ref));
    target.append(p);
  }
  for (const diff of a.changes) {
    const line=element('p','analysis-line');
    line.append(button(diff.title,()=>openDetail(diff.contract_id),'button-link'));
    line.append(' V' + diff.from + ' → V' + diff.to + '，新增 ' + diff.counts.added + '，修改 ' + diff.counts.modified + '，删除 ' + diff.counts.removed);
    target.append(line);
  }
  if (a.model !== 'off') target.append(element('p','hint',synthesisLabels[a.model]));
  for (const item of a.comparisons) {
    const p=element('p','analysis-line',item.text);
    for (const id of item.citations) p.append(citation(id));
    target.append(p);
  }
  for (const item of a.lines) {
    const p=element('p','analysis-line',item.sentence);
    p.append(citation(item.citation));
    target.append(p);
  }
  if (a.missing.length) {
    const list=element('details','analysis-gaps');
    list.append(element('summary','',a.missing.length + ' 项需人工核对'));
    for (const item of a.missing) {
      const row=data.rows.find(x=>x.contract_id===item.contract_id);
      list.append(element('p','', [row?.title,comparisonTopics[item.topic],item.reason].filter(Boolean).join(' · ')));
    }
    target.append(list);
  }
  const trace=element('details','analysis-trace');
  trace.append(element('summary','','查看检索步骤和引用 · ' + a.steps.length + ' 步'));
  const steps=element('ol','');
  for (const event of a.steps) steps.append(element('li','',stepNames[event.tool] + ' · 累计 ' + event.elapsed_ms + ' ms'));
  trace.append(steps);
  for (const hit of a.citations) {
    const row=element('p','analysis-line');
    row.append(citation(hit.citation), hit.text);
    trace.append(row);
  }
  target.append(trace);
  if (data.rows.length) {
    const form=element('form','follow-up');
    const field=element('input');
    field.placeholder='在本页合同中追问，例如「这些合同的续约条件呢？」';
    field.setAttribute('aria-label','在本页合同中追问');
    field.maxLength=600;
    field.required=true;
    const submit=element('button','button button-secondary','继续分析');
    submit.type='submit';
    form.append(field,submit);
    let modelBox = $('use-model');
    let planBox = $('use-plan');
    if (auth.config.analysis_provider === 'qwen') {
      const option = (id, text) => {
        const label = element('label', 'model-opt');
        const box = element('input');
        box.type = 'checkbox';
        box.autocomplete = 'off';
        box.id = id;
        label.append(box, element('span', '', text));
        form.append(label);
        return box;
      };
      planBox = option('follow-up-plan', planNotice);
      modelBox = option('follow-up-model', qwenNotice);
      field.addEventListener('input', clearModelOptions);
    }
    form.addEventListener('submit', e=>{
      e.preventDefault();
      const question=field.value.trim();
      if (!question) return;
      $('question').value=question;
      void requestComparison({payload:{question, previous_trace_id:data.trace_id, ...analysisOptions(modelBox, planBox)},
        label:'追问 · 上一页所列合同', filters:{}, analysis:true});
    });
    target.append(form);
  }
}

function renderResults(data, label, filters, pageOffset) {
  renderAnalysis(data);
  const scope = data.scope || {};
  const fullText = scope.mode === 'full_text';
  const directory = scope.mode === 'directory';
  const multiTopic = scope.topics?.length > 1;
  $('results-title').textContent = fullText ? '原文检索结果' : directory ? '合同查询结果'
    : multiTopic ? `${scope.topics.map(topic => comparisonTopics[topic] || topic).join('与')}比较`
      : comparisonTitles.get(scope.topic) || '比较结果';
  const scopeParts = [`${label} · ${data.count} 份${directory ? '合同' : '候选'}`];
  if (fullText) scopeParts[0] = label + ' · ' + data.count + ' 个命中片段';
  const applied = { ...filters, ...data.filters, ...scope.filters };
  if (applied.reviewed_terms) scopeParts.push(termsDescription(applied.reviewed_terms));
  if (applied.kind) scopeParts.push(contractKinds[applied.kind]);
  const party = scope.party || applied.party;
  if (party) scopeParts.push(`对方：${party}`);
  if (applied.minimum_amount != null) scopeParts.push(`金额 ${applied.minimum_inclusive === false ? '>' : '≥'} ${money(applied.minimum_amount, applied.currency)}`);
  if (applied.maximum_amount != null) scopeParts.push(`金额 ${applied.maximum_inclusive === false ? '<' : '≤'} ${money(applied.maximum_amount, applied.currency)}`);
  if (applied.minimum_amount == null && applied.maximum_amount == null && applied.currency) scopeParts.push(`币种：${applied.currency}`);
  if (applied.expires_from || applied.expires_to) scopeParts.push(`到期 ${applied.expires_from || '不限'} 至 ${applied.expires_to || '不限'}`);
  if (data.rows.length && (data.truncated || pageOffset > 0 || data.next_offset != null)) {
    scopeParts.push(`本批显示第 ${pageOffset + 1}–${pageOffset + data.rows.length} ${fullText ? '个片段' : '份'}`);
    if (data.truncated && pageOffset + data.rows.length < data.count && data.next_offset == null) {
      scopeParts.push('可缩小范围查看其余合同');
    }
  }
  $('results-scope').textContent = scopeParts.join(' · ');
  const cards = document.createDocumentFragment();
  for (const row of data.rows) {
    const card = element('article', 'surface search-result');
    const header = element('div', 'result-top');
    const info = element('div');
    const h = element('h3');
    h.append(button(row.title, () => openDetail(row.contract_id), 'button-link'));
    info.append(h, element('p', 'subtitle', row.version ? `V${row.version}` : '尚未发布'));
    header.append(info);
    if (!directory && !multiTopic && row.status) header.append(tag(row.status));
    card.append(header);
    for (const decision of row.reviewed_terms || []) {
      const term = decision.clause;
      const info = element('div','result-clause');
      info.append(element('strong','', comparisonTopics[term.topic] + ' · ' + reviewLabels[decision.action]), clauseFields(term));
      info.append(topicEvidence(row,{evidence:[term.source]}));
      card.append(info);
    }
    if (directory) {
      card.append(directoryFields(row));
    } else if (multiTopic) {
      const topics = element('div', 'result-topics');
      for (const topic of row.topics || []) {
        const section = element('section', 'result-topic');
        section.append(topicEvidence(row, topic, true));
        topics.append(section);
      }
      card.append(topics);
    } else {
      card.append(topicEvidence(row, row));
      if (row.context?.length) {
        const details = element('details', 'result-clause');
        details.append(element('summary', '', '查看同页或同段上下文'));
        for (const reference of row.context) {
          details.append(element('p', '', reference.position === 'before' ? '上文' : '下文'));
          details.append(topicEvidence(row, { evidence: [reference] }));
        }
        card.append(details);
      }
    }
    cards.append(card);
  }
  if (!cards.childElementCount) cards.append(element('p', 'surface empty', '没有符合条件的合同。'));
  $('result-rows').replaceChildren(cards);
}

function updateResultNavigation(busy = false) {
  const previous = Boolean(comparisonPage?.history.length);
  const next = comparisonPage?.nextOffset != null;
  $('results-pagination').hidden = !previous && !next;
  $('results-prev').disabled = busy || !previous;
  $('results-next').disabled = busy || !next;
}

async function compare(fullText = false, analysis = false) {
  showNotice('notice');
  const question = $('question').value.trim();
  if (!question) {
    showNotice('notice', '请先输入合同问题。', 'error');
    return;
  }
  let filters;
  try {
    filters = parseFilters($('search-form'));
  } catch (error) {
    presentError(error);
    return;
  }
  const label = searchScope?.label || '全部可访问合同 · 当前版本';
  const payload = { question, ...filters };
  if (searchScope?.ids) payload.contract_ids = searchScope.ids;
  if (searchScope?.versionId) payload.version_id = searchScope.versionId;
  if (payload.contract_ids?.length > 100) {
    showNotice('notice', '一次最多选择 100 份合同，请缩小范围。', 'error');
    return;
  }
  if (analysis) Object.assign(payload, analysisOptions($('use-model'), $('use-plan')));
  else clearModelOptions();
  await requestComparison({ payload, label, filters, fullText, analysis });
}

async function requestComparison(search, pageOffset = 0, history = []) {
  const epoch = authEpoch;
  const request = ++searchRequest;
  const navigating = comparisonPage?.search === search;
  const { payload, label, filters } = search;
  const body = pageOffset ? { ...payload, offset: pageOffset } : { ...payload };
  if (auth.config.analysis_provider === 'qwen') {
    // One submission only. Neither history nor pagination can replay the grant.
    clearModelOptions();
    delete payload.qwen_consent;
    delete payload.qwen_plan_consent;
    if (search.analysis) payload.generate = false;
  }
  showNotice('notice');
  if (!navigating) {
    comparisonPage = null;
    $('results').hidden = false;
    $('analysis-summary').replaceChildren();
    $('analysis-summary').hidden = true;
    $('results-title').textContent = search.analysis ? '正在分析合同…' : '合同检索结果';
    $('results-scope').textContent = label;
    $('result-rows').replaceChildren(element('p', 'surface empty', '正在检索合同…'));
  }
  const results = $('results');
  results.setAttribute('aria-busy', 'true');
  updateResultNavigation(true);
  const control = $('run-search');
  $('run-analysis').disabled = true;
  $('run-full-text').disabled = true;
  control.disabled = true;
  try {
    const result = await api(search.fullText ? 'api/contracts/full-text' : search.analysis ? 'api/contracts/analyze' : 'api/contracts/compare', { method: 'POST', body });
    if (request === searchRequest) {
      const nextOffset = Number.isInteger(result.next_offset) && result.next_offset > pageOffset ? result.next_offset : null;
      if (result.analysis?.steps?.some(step => step.tool === 'plan' && step.source === 'qwen')) {
        payload.page_plan_id = result.trace_id;
      }
      comparisonPage = { search, offset: pageOffset, history, nextOffset };
      renderResults(result, label, filters, pageOffset);
    }
  } catch (error) {
    if (request === searchRequest && epoch === authEpoch) {
      if (!navigating) results.hidden = true;
      presentError(error);
    }
  } finally {
    if (request === searchRequest) {
      control.disabled = false;
      $('run-full-text').disabled = $('run-analysis').disabled = false;
      results.removeAttribute('aria-busy');
      updateResultNavigation();
    }
  }
}

function installEvents() {
  $('login').addEventListener('click', () => auth.login().catch(presentError));
  $('logout').addEventListener('click', () => {
    auth.logout();
    resetWorkspace();
  });
  for (const name of tabs) {
    const tab = $(`${name}-tab`);
    tab.addEventListener('click', () => activateTab(name));
    tab.addEventListener('keydown', event => {
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        const step = event.key === 'ArrowLeft' ? -1 : 1;
        const target = { Home: tabs[0], End: tabs.at(-1) }[event.key] ||
          tabs[(tabs.indexOf(name) + step + tabs.length) % tabs.length];
        activateTab(target, true);
      }
    });
  }
  $('archive-filters').addEventListener('submit', event => {
    event.preventDefault();
    try {
      applyFilters(parseFilters(event.currentTarget));
    } catch (error) {
      presentError(error);
    }
  });
  $('archive-filters').addEventListener('reset', () => {
    if (auth?.authenticated) applyFilters({});
  });
  $('prev-page').addEventListener('click', () => {
    void loadArchive(Math.max(0, offset - pageSize));
  });
  $('next-page').addEventListener('click', () => {
    if (offset + pageSize < total) void loadArchive(offset + pageSize);
  });
  $('select-page').addEventListener('change', event => {
    const choice = event.currentTarget.checked;
    for (const entry of rows) {
      if (choice) selected.set(entry.id, entry.title);
      else selected.delete(entry.id);
    }
    renderArchive();
    $('select-page').focus();
  });
  $('compare-selected').addEventListener('click', () => {
    startSearch({ label: `已选 ${selected.size} 份合同 · 当前版本`, ids: [...selected.keys()] }, '比较这些合同的付款条款、付款期限和起算条件。');
  });
  window.addEventListener('pageshow', clearModelOptions);
  $('search-form').addEventListener('input', event => {
    if (!event.target.closest('.model-opt') && auth?.config.analysis_provider === 'qwen') clearModelOptions();
  });
  $('search-form').addEventListener('submit', event => {
    event.preventDefault();
    void compare(event.submitter?.id === "run-full-text", event.submitter?.id === "run-analysis");
  });
  $('results-prev').addEventListener('click', () => {
    const page = comparisonPage;
    if (page?.history.length) void requestComparison(page.search, page.history.at(-1), page.history.slice(0, -1));
  });
  $('results-next').addEventListener('click', () => {
    const page = comparisonPage;
    if (page?.nextOffset != null) void requestComparison(page.search, page.nextOffset, [...page.history, page.offset]);
  });
  for (const example of $('search-form').querySelectorAll('[data-question]')) {
    example.addEventListener('click', () => {
      const question = $('question');
      clearModelOptions();
      question.value = example.dataset.question;
      question.focus();
    });
  }
  $('clear-scope').addEventListener('click', () => setSearchScope(null));
  $('new-contract').addEventListener('click', () => openRecordForm());
  $('edit-contract').addEventListener('click', () => detail && openRecordForm(detail));
  $('record-form').addEventListener('submit', saveRecord);
  $('version-form').addEventListener('submit', saveVersion);
  $('upload-version').addEventListener('click', () => detail && openVersionForm());
  $('ask-contract').addEventListener('click', () => detail && askFromDetail(detail));
  $('show-version-diff').addEventListener('click', () => detail && openDiff(detail));
  $('diff-form').addEventListener('submit', runDiff);
  $('ocr-form').addEventListener('submit', saveOcrReview);
  $('ocr-dialog').addEventListener('close', () => {
    ocrRequest += 1;
    ocrVersion = null;
    $('ocr-pages').replaceChildren();
  });
  $('structured-dialog').addEventListener('close', () => {
    if ($('structured-dialog').open) return;
    structuredVersion = null;
    $('structured-results').replaceChildren();
    $('structured-extractor').textContent = '';
    showNotice('structured-notice');
  });
  $('new-amendment').addEventListener('click', () => detail && openAmendment(detail));
  $('find-amendment').addEventListener('click', findAmendment);
  $('amendment-form').addEventListener('submit', saveAmendment);
  $('amendment-form').elements.amendment_contract_id.addEventListener('change', loadAmendmentContract);
  for (const side of ['base', 'amendment']) {
    $('amendment-form').elements[`${side}_version_id`].addEventListener('change', () => loadAmendmentChunks(side));
    $('amendment-form').elements[`${side}_chunk_id`].addEventListener('change', () => previewAmendmentChunk(side));
    $(`more-${side}-chunks`).addEventListener('click', () => loadAmendmentChunks(side, true));
  }
  $('amendment-dialog').addEventListener('close', () => {
    amendmentRequest += 1;
    for (const side of ['base', 'amendment']) {
      chunkRequests[side] += 1;
      amendmentChunks[side].clear();
      $('amendment-form').elements[`${side}_chunk_id`].replaceChildren();
      previewAmendmentChunk(side);
    }
  });
  $('diff-dialog').addEventListener('close', () => {
    diffRequest += 1;
    $('run-diff').disabled = false;
    $('diff-counts').textContent = '';
    $('diff-changes').replaceChildren();
  });
  for (const close of document.querySelectorAll('[data-close]')) {
    close.addEventListener('click', () => $(close.dataset.close).close());
  }
  $('source-dialog').addEventListener('close', () => {
    if (!$('source-dialog').open) clearSource();
  });
  $('detail-dialog').addEventListener('close', () => {
    if ($('detail-dialog').open) return;
    contractId = detail = null;
    detailRequest += 1;
    clearTimeout(detailPoll);
  });
}

async function boot() {
  try {
    const response = await fetch(new URL('ui/config', workspace), { cache: 'no-store', signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error('暂时无法读取登录配置。');
    const config = await response.json();
    auth = new AuthSession(config);
    if (config.analysis_provider === 'qwen') {
      $('plan-option').hidden = false;
      $('plan-notice').textContent = planNotice;
      $('model-notice').textContent = qwenNotice;
    }
    clearModelOptions();
    const maxBytes = Number(config.max_upload_bytes);
    if (maxBytes > 0) {
      const limit = maxBytes < 1048576 ? `${Math.ceil(maxBytes / 1024)} KiB` : `${Math.floor(maxBytes / 1048576 * 10) / 10} MiB`;
      $('upload-limit').textContent = `PDF 或 DOCX，上限 ${limit}。`;
    }
    $('login').disabled = false;
    await auth.callback();
    if (!auth.authenticated) return;
    $('sign-in').hidden = true;
    $('workspace-tabs').hidden = $('account-name').hidden = $('logout').hidden = false;
    $('account-name').textContent = auth.name;
    activateTab('archive');
    const items = await api('api/contract-libraries');
    libraries = new Map(items.map(item => [item.id, item]));
    $('new-contract').hidden = !items.some(item => canWrite(item.id));
    await loadArchive();
  } catch (error) {
    presentError(error);
  }
}

installEvents();
void boot();
