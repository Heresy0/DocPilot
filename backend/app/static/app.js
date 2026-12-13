import { AuthSession } from "./auth.js";
import { createQualityWorkspace } from "./quality.js";
import { createVerificationWorkspace } from "./verification.js";

const $ = id => document.getElementById(id);
const statuses = { ready: "已就绪", pending: "等待索引", queued: "排队中", running: "索引中", succeeded: "已完成", failed: "失败", cancelled: "已取消" };
const permissions = { viewer: "只读", editor: "可编辑", admin: "管理员" };
const state = { auth: null, config: null, bases: [], kb: null, documents: [], jobs: [], conversations: [], conversationId: null, revision: 0, tab: "qa", asking: false, uploading: false, savingPublicationMode: false, loading: false, polling: null, deleting: null, feedbackCursor: null, feedbackEpoch: 0, snapshotEpoch: 0 };
const feedbackReasons = { incorrect: "答案错误", incomplete: "遗漏条件或要点", citation: "引用不正确", false_refusal: "不该拒答", outdated: "资料过期", other: "其他问题" };
const qualityWorkspace = createQualityWorkspace({ $, element, api, state, sameContext, errorNotice, onImprovement: id => verificationWorkspace.createForCase(id) });
const verificationWorkspace = createVerificationWorkspace({ $, element, api, state, sameContext, errorNotice });

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text; // Never render server/user content as HTML.
  if (className) node.className = className;
  return node;
}
function notice(text = "", error = false) {
  $("notice").textContent = text;
  $("notice").hidden = !text;
  $("notice").classList.toggle("error", error);
}
function editable() { return !state.kb?.documents_read_only && ["editor", "admin"].includes(state.kb?.permission); }
function canManagePublicationMode() {
  return !!state.auth?.authenticated && state.kb?.permission === "admin" && !state.kb.documents_read_only &&
    !state.kb.manufacturing_review_enabled && !["/erp", "/mes"].includes(state.config?.base_path);
}
function documentPublicationHelp() {
  if (state.kb?.documents_read_only) return "共享文档由发布工作区维护。";
  if (state.kb?.manufacturing_review_enabled) return "该资料库的制造标注已停用，请联系管理员。";
  return state.kb?.publication_mode === "auto"
    ? "符合条件的普通资料索引完成后自动发布，需复核的资料仍由人工发布。"
    : "索引完成后须复核发布才用于问答。";
}
function renderPublicationMode() {
  $("publication-mode").value = state.kb?.publication_mode || "manual";
  $("document-publication-help").textContent = documentPublicationHelp();
}
function canAsk() { return !!state.auth?.authenticated && (!!state.kb || state.bases.length > 0); }
function sameContext(revision) { return revision === state.revision && state.auth.authenticated; }
function errorNotice(error) {
  if (!state.auth?.authenticated) resetWorkspace();
  notice(error.message || "操作失败，请稍后重试。", true);
}
function updateManagementNavigation() {
  const managing = ["quality", "verification"].includes(state.tab);
  $("quality-nav").hidden = $("quality-nav").disabled;
  $("quality-nav").classList.toggle("active", managing);
  $("quality-nav").setAttribute("aria-current", managing ? "page" : "false");
  $("quality-subnav").hidden = !managing || $("quality-nav").disabled;
  $("management-access").hidden = !managing || !$("quality-nav").disabled;
}
function updateControls() {
  $("composer-access").hidden = !!state.auth?.authenticated;
  const composerState = !state.auth?.authenticated ? "" : state.loading ? "正在加载当前范围，请稍候…" : !canAsk() ? "当前账号没有可访问的知识库，请联系管理员授权。" : "";
  $("composer-state").hidden = !composerState; $("composer-state").textContent = composerState;
  $("permission").hidden = !state.auth?.authenticated || !state.bases.length;
  qualityWorkspace.updateControls();
  verificationWorkspace.updateControls();
  updateManagementNavigation();
  for (const [tab, id] of [["quality", "quality-nav"], ["verification", "verification-nav"]]) {
    document.querySelectorAll(`#quality-subnav [data-tab="${tab}"]`).forEach(button => { button.disabled = $(id).disabled; });
  }
  $("question").disabled = !canAsk() || state.asking || state.loading;
  $("ask-button").disabled = !canAsk() || state.asking || state.loading;
  $("ask-button").firstChild.textContent = state.asking ? "生成中… " : "发送问题 ";
  for (const id of ["new-conversation", "conversation-list"]) $(id).disabled = !canAsk() || state.asking || state.loading;
  $("delete-conversation").disabled = !state.conversationId || state.asking || state.loading;
  $("upload-form").hidden = !editable();
  $("documents-retry").disabled = state.loading;
  $("documents-body").setAttribute("aria-busy", String(state.loading));
  $("upload-file").disabled = !editable() || state.uploading || state.loading;
  $("upload-button").disabled = !editable() || !$("upload-file").files.length || state.uploading || state.loading;
  $("upload-button").textContent = state.uploading ? "正在上传…" : "上传并索引";
  $("publication-mode-form").hidden = !canManagePublicationMode();
  $("publication-mode").disabled = !canManagePublicationMode() || state.loading || state.savingPublicationMode;
  $("save-publication-mode").disabled = $("publication-mode").disabled || $("publication-mode").value === (state.kb?.publication_mode || "manual");
  $("refresh-button").disabled = !state.kb || state.loading;
  $("session-button").textContent = state.auth?.authenticated ? `${state.auth.name} · 退出` : "登录工作空间 ↗";
  $("feedback-shared-option").disabled = state.kb ? state.kb.permission !== "admin" : !state.bases.some(kb => kb.permission === "admin");
  if ($("feedback-shared-option").disabled && $("feedback-view").value === "shared") $("feedback-view").value = "mine";
  $("feedback-refresh").disabled = !canAsk();
}

async function api(path, options = {}) {
  const { responseType, ...requestOptions } = options;
  const epoch = state.auth.epoch;
  const token = await state.auth.token();
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${token}`);
  if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
  const response = await fetch((state.config?.base_path || "") + path, { ...requestOptions, headers, signal: AbortSignal.timeout(path.endsWith("/qa") ? 180000 : 120000), credentials: "same-origin" });
  if (epoch !== state.auth.epoch) throw new Error("登录状态已改变，请重试。");
  let data = null;
  if (response.status !== 204) {
    try { data = responseType === "blob" && response.ok ? await response.blob() : responseType === "text" && response.ok ? await response.text() : await response.json(); } catch { throw new Error(`服务返回了无法解析的响应（HTTP ${response.status}），请检查 API 日志。`); }
  }
  if (!response.ok) {
    if (response.status === 401) state.auth.clear();
    const requestId = response.headers.get("X-Request-ID");
    const detail = typeof data?.detail === "string" ? data.detail : Array.isArray(data?.detail) ? data.detail.map(item => item.msg).join("；") : data?.detail?.message || `请求失败（HTTP ${response.status}）`;
    const retry = response.headers.get("Retry-After");
    const error = new Error(`${detail}${retry ? ` 建议 ${retry} 秒后重试。` : ""}${requestId ? `\n请求编号：${requestId}` : ""}`);
    error.status = response.status; error.errorCode = data?.detail?.error_code; throw error;
  }
  return { data, requestId: response.headers.get("X-Request-ID") };
}

function resetWorkspace() {
  state.revision += 1;
  state.asking = false;
  resetFeedback();
  $("feedback-view").value = "mine"; $("feedback-rating").value = "";
  clearTimeout(state.polling);
  state.bases = []; state.kb = null; state.documents = []; state.jobs = [];
  renderPublicationMode();
  state.conversations = []; renderConversations();
  state.loading = false;
  $("kb-list").replaceChildren(element("p", "登录后查看可访问的知识库", "sidebar-empty"));
  $("kb-count").textContent = "—";
  $("current-kb").textContent = "未登录";
  $("document-kb").textContent = "知识库文档";
  $("permission").textContent = "请先登录";
  $("upload-form").hidden = true;
  $("document-status").hidden = true; $("documents-retry").hidden = true;
  $("upload-status").textContent = "";
  $("upload-form").reset();
  $("selected-file").textContent = "尚未选择文件";
  clearConversation(); renderDocuments(); renderJobs(); updateControls();
}
function clearConversation() {
  clearCitationPreview();
  clearDocumentReview();
  state.snapshotEpoch += 1; $("snapshot-dialog").close(); $("snapshot-content").replaceChildren();
  state.conversationId = null;
  $("conversation-list").value = "";
  const welcome = $("welcome");
  $("answer-area").replaceChildren(welcome);
  welcome.hidden = false;
  $("question").value = "";
}
function renderBases() {
  $("kb-count").textContent = state.bases.length;
  $("kb-list").replaceChildren();
  if (!state.bases.length) $("kb-list").append(element("p", "当前账号没有可访问的知识库，请联系管理员授权。", "sidebar-empty"));
  if (state.bases.length) {
    const all = element("button", "全部可访问知识库", `kb-button${state.kb === null ? " selected" : ""}`);
    all.setAttribute("aria-pressed", String(state.kb === null));
    all.addEventListener("click", () => selectBase(null));
    $("kb-list").append(all);
  }
  for (const kb of state.bases) {
    const button = element("button", undefined, `kb-button${kb.id === state.kb?.id ? " selected" : ""}`);
    button.append(element("span", "", "kb-marker"), element("span", kb.name));
    button.setAttribute("aria-pressed", String(kb.id === state.kb?.id));
    button.addEventListener("click", () => selectBase(kb));
    $("kb-list").append(button);
  }
}
async function connect() {
  const revision = ++state.revision;
  state.loading = true; updateControls(); notice("正在加载你的知识库…");
  try {
    const { data } = await api("/api/knowledge-bases");
    if (!sameContext(revision)) return;
    state.bases = data.items;
    $("login-dialog").close();
    notice(); renderBases();
    if (state.bases.length) await selectBase(null);
    else notice("当前账号尚未获得知识库访问权限，请联系管理员。");
  } catch (error) { if (revision === state.revision) errorNotice(error); }
  finally { state.loading = false; updateControls(); }
}
async function selectBase(kb) {
  const revision = ++state.revision;
  state.asking = false;
  state.loading = true;
  clearTimeout(state.polling);
  state.kb = kb; state.documents = []; state.jobs = [];
  renderPublicationMode();
  resetFeedback();
  state.conversations = []; renderConversations();
  $("current-kb").textContent = kb?.name || "全部可访问知识库";
  $("document-kb").textContent = kb?.name || "请选择文档所属知识库";
  $("permission").textContent = kb ? (permissions[kb.permission] || kb.permission) : "按当前账号权限检索";
  $("upload-form").hidden = true;
  $("document-status").hidden = true; $("documents-retry").hidden = true;
  $("upload-status").textContent = "";
  $("upload-form").reset();
  $("selected-file").textContent = !kb ? "上传或管理文档，请先选择左侧的具体知识库。" : (editable() ? "尚未选择文件" : "你拥有只读权限，可查看文档和提问。");
  clearConversation(); renderBases(); renderDocuments(); renderJobs(); notice(); updateControls();
  try { await Promise.all([refreshDocuments(), refreshConversations()]); if (sameContext(revision)) { if (state.tab === "feedback") await refreshFeedback(); if (state.tab === "quality") await qualityWorkspace.refresh(); if (state.tab === "verification") await verificationWorkspace.refresh(); } }
  finally { if (revision === state.revision) { state.loading = false; updateControls(); } }
}
function conversationPath() { return state.kb ? `/api/knowledge-bases/${state.kb.id}/conversations` : "/api/conversations"; }
function conversationUrl(id = "") { return conversationPath() + (id ? `/${encodeURIComponent(id)}` : ""); }

function renderConversations() {
  const select = $("conversation-list");
  const first = element("option", "新对话"); first.value = "";
  select.replaceChildren(first);
  for (const item of state.conversations) {
    const option = element("option", item.title); option.value = item.id; select.append(option);
  }
  select.value = state.conversationId || "";
}
async function refreshConversations() {
  if (!canAsk()) return;
  const revision = state.revision;
  try {
    const { data } = await api(conversationUrl());
    if (!sameContext(revision)) return;
    state.conversations = data.items; renderConversations();
  } catch (error) { if (sameContext(revision)) errorNotice(error); }
}
function renderAnswer(container, data, requestId) {
  const answer = container.querySelector(".message-text"); answer.classList.remove("loading"); answer.textContent = data.answer;
  if (data.response_type === "clarify") container.append(element("p", `请补充：${(data.missing_fields || []).join("、")}。回复后会继续当前问题。`, "answer-meta"));
  if (!data.answerable && data.refusal_reason && data.refusal_reason.trim() !== data.answer.trim()) container.append(element("p", data.refusal_reason, "answer-meta"));
  const citations = element("div", undefined, "citation-list");
  for (const citation of data.citations || []) {
    const button = element("button", `[${citation.citation_id}] ${citation.knowledge_base_name ? `${citation.knowledge_base_name} · ` : ""}${citation.document_name} · ${citation.section_path} ↗`, "citation");
    button.type = "button";
    button.disabled = !citation.knowledge_base_id || !citation.document_id || !citation.chunk_id;
    button.addEventListener("click", () => previewCitation(citation, data.run_id));
    citations.append(button);
  }
  if (citations.children.length) {
    const evidence = element("section", undefined, "answer-evidence");
    evidence.setAttribute("aria-label", "回答依据");
    evidence.append(element("h3", "回答依据"), citations); container.append(evidence);
  }
  const seconds = data.timings ? `${(data.timings.total_ms / 1000).toFixed(1)} 秒 · ` : "";
  const details = element("details", undefined, "answer-details");
  details.append(element("summary", "回答详情"), element("div", `${seconds}文档引用 ${data.citations?.length || 0} 条${requestId ? ` · 请求编号 ${requestId}` : ""}`, "answer-meta"));
  container.append(details);
  if (data.run_id) addFeedbackControls(container, data.run_id);
  else if (data.snapshot_status === "unavailable") container.append(element("p", "本次回答快照暂不可用，无法关联反馈。", "answer-meta"));
}

function resetFeedback() {
  qualityWorkspace.reset();
  verificationWorkspace.reset();
  state.feedbackEpoch += 1; state.snapshotEpoch += 1; state.feedbackCursor = null;
  $("feedback-list").replaceChildren(element("p", "选择范围后查看反馈。", "empty-row"));
  $("feedback-more").hidden = true;
  $("snapshot-dialog").close(); $("snapshot-content").replaceChildren(); $("snapshot-meta").textContent = "";
}
function addFeedbackControls(container, runId, existing = null) {
  const controls = existing || element("div", undefined, "answer-feedback");
  controls.replaceChildren();
  for (const [rating, label] of [["up", "赞 · 有帮助"], ["down", "踩 · 待改进"]]) {
    const button = element("button", label, "secondary"); button.type = "button";
    button.addEventListener("click", () => editFeedback(container, controls, runId, rating)); controls.append(button);
  }
  const preview = element("button", "查看问答快照", "secondary"); preview.type = "button";
  preview.addEventListener("click", () => previewSnapshot(runId)); controls.append(preview);
  if (!existing) container.append(controls);
}
async function editFeedback(container, controls, runId, rating) {
  const revision = state.revision;
  const epoch = controls.feedbackEpoch = (controls.feedbackEpoch || 0) + 1;
  controls.replaceChildren(element("span", "正在加载评价…", "answer-meta"));
  try {
    const { data } = await api(`/api/qa/runs/${encodeURIComponent(runId)}`);
    if (!sameContext(revision) || controls.feedbackEpoch !== epoch) return;
    const form = element("form", undefined, "feedback-form");
    form.append(element("strong", rating === "up" ? "这次回答有帮助" : "这次回答需要改进"));
    const reason = element("select"); reason.setAttribute("aria-label", "问题原因");
    for (const [value, label] of Object.entries(feedbackReasons)) { const option = element("option", label); option.value = value; reason.append(option); }
    reason.value = data.feedback?.reason || "incorrect"; reason.hidden = rating !== "down";
    const comment = element("textarea"); comment.rows = 2; comment.maxLength = 2000;
    comment.placeholder = "可补充问题或改进建议（选填）"; comment.setAttribute("aria-label", "反馈说明"); comment.value = data.feedback?.comment || "";
    const label = element("label", undefined, "feedback-consent");
    const shared = element("input"); shared.type = "checkbox"; shared.checked = data.feedback?.share_with_admins || false;
    label.append(shared, element("span", "提交给相关知识库管理员，允许查看本次问题、答案、必要历史和证据。未勾选时仅自己可见。"));
    const exportLabel = element("label", undefined, "feedback-consent");
    const allowExport = element("input"); allowExport.type = "checkbox"; allowExport.checked = data.feedback?.allow_dataset_export || false; allowExport.disabled = !shared.checked;
    shared.addEventListener("change", () => { allowExport.disabled = !shared.checked; if (!shared.checked) allowExport.checked = false; });
    exportLabel.append(allowExport, element("span", "另行允许审核后的问题、参考答案和必要证据导出，用于本租户内部回归评测。"));
    const submit = element("button", "提交评价", "primary"); submit.type = "submit";
    const cancel = element("button", "取消", "secondary"); cancel.type = "button";
    const restore = () => addFeedbackControls(container, runId, controls);
    cancel.addEventListener("click", restore);
    const status = element("p", "", "answer-meta"); status.setAttribute("role", "status");
    form.append(reason, comment, label, exportLabel, submit, cancel, status);
    form.addEventListener("submit", async event => {
      event.preventDefault(); submit.disabled = true; cancel.disabled = true;
      try {
        await api(`/api/qa/runs/${encodeURIComponent(runId)}/feedback`, { method: "PUT", body: JSON.stringify({ rating, reason: rating === "down" ? reason.value : null, comment: comment.value, share_with_admins: shared.checked, allow_dataset_export: shared.checked && allowExport.checked }) });
        if (!sameContext(revision)) return;
        restore(); controls.append(element("span", rating === "up" ? "已记录：有帮助" : "已记录：待改进", "answer-meta"));
      } catch (error) { if (sameContext(revision)) { status.textContent = error.message; errorNotice(error); } }
      finally { submit.disabled = false; cancel.disabled = false; }
    });
    controls.replaceChildren(form);
  } catch (error) {
    if (sameContext(revision) && controls.feedbackEpoch === epoch) { controls.replaceChildren(element("span", error.message, "answer-meta")); const retry = element("button", "重试", "secondary"); retry.type = "button"; retry.addEventListener("click", () => editFeedback(container, controls, runId, rating)); controls.append(retry); errorNotice(error); }
  }
}
async function refreshFeedback(more = false) {
  if (!canAsk()) return;
  const revision = state.revision, epoch = ++state.feedbackEpoch;
  const params = new URLSearchParams({ view: $("feedback-view").value || "mine" });
  if (state.kb) params.set("knowledge_base_id", state.kb.id);
  if ($("feedback-rating").value) params.set("rating", $("feedback-rating").value);
  if (more && state.feedbackCursor) { params.set("before", state.feedbackCursor.before); params.set("before_id", state.feedbackCursor.before_id); }
  else { state.feedbackCursor = null; $("feedback-list").replaceChildren(element("p", "正在加载…", "empty-row")); }
  $("feedback-more").disabled = true;
  try {
    const { data } = await api(`/api/qa/feedback?${params}`);
    if (!sameContext(revision) || epoch !== state.feedbackEpoch) return;
    if (!more) $("feedback-list").replaceChildren();
    for (const item of data.items) {
      const card = element("article", undefined, "feedback-card");
      card.append(element("strong", item.question), element("p", `${item.rating === "up" ? "有帮助" : "待改进"}${item.reason ? ` · ${feedbackReasons[item.reason]}` : ""} · ${item.share_with_admins ? "已提交给管理员" : "仅自己可见"}`, "answer-meta"));
      if (item.comment) card.append(element("p", item.comment));
      card.append(element("p", item.answer_preview, "feedback-excerpt"));
      const preview = element("button", "查看快照", "secondary"); preview.addEventListener("click", () => previewSnapshot(item.run_id)); card.append(preview);
      if (params.get("view") === "shared") { const review = element("button", "审核与标注", "secondary"); review.addEventListener("click", () => qualityWorkspace.open(item.run_id)); card.append(review); }
      if (params.get("view") === "mine") {
        const remove = element("button", "撤回评价", "secondary");
        remove.addEventListener("click", async () => {
          remove.disabled = true;
          try { await api(`/api/qa/runs/${encodeURIComponent(item.run_id)}/feedback`, { method: "DELETE" }); if (sameContext(revision)) await refreshFeedback(); }
          catch (error) { if (sameContext(revision)) errorNotice(error); }
          finally { remove.disabled = false; }
        }); card.append(remove);
      }
      $("feedback-list").append(card);
    }
    if (!more && !data.items.length) $("feedback-list").append(element("p", "当前范围暂无可访问的反馈。", "empty-row"));
    state.feedbackCursor = data.next_cursor; $("feedback-more").hidden = !data.next_cursor;
  } catch (error) { if (sameContext(revision) && epoch === state.feedbackEpoch) { if (!more) $("feedback-list").replaceChildren(element("p", "反馈加载失败，请刷新重试。", "empty-row")); errorNotice(error); } }
  finally { if (epoch === state.feedbackEpoch) $("feedback-more").disabled = false; }
}
async function previewSnapshot(runId) {
  const revision = state.revision, epoch = ++state.snapshotEpoch;
  $("snapshot-content").replaceChildren(); $("snapshot-meta").textContent = "正在加载…";
  if (!$("snapshot-dialog").open) $("snapshot-dialog").showModal();
  try {
    const { data } = await api(`/api/qa/runs/${encodeURIComponent(runId)}`);
    if (!sameContext(revision) || epoch !== state.snapshotEpoch || !$("snapshot-dialog").open) return;
    $("snapshot-meta").textContent = `请求 ${data.request_id} · ${new Date(data.created_at).toLocaleString()} · ${data.snapshot_status === "captured" ? "上下文已保存" : "证据快照不完整或未采集"}`;
    const target = $("snapshot-content");
    target.append(element("h3", "原问题"), element("p", data.question), element("h3", "检索问题"), element("p", data.retrieval_question), element("h3", "当次回答"), element("pre", data.response.answer));
    for (const history of data.snapshot.history || []) target.append(element("h3", "必要历史"), element("p", history.question), element("pre", history.answer));
    for (const evidence of data.snapshot.context?.items || []) {
      target.append(element("h3", `[${evidence.citation_id}] ${evidence.document_name} · ${evidence.section_path}`), element("p", `文档版本 ${evidence.document_version ?? "未记录"} · 索引 ${evidence.vector_generation ?? "未记录"}`, "answer-meta"), element("pre", evidence.content));
    }
    if (!data.snapshot.context?.items?.length) target.append(element("p", "本次没有可展示的上下文证据。", "answer-meta"));
    if (data.snapshot.pipeline) {
      const stages = element("details"); stages.append(element("summary", "检索阶段记录（候选ID、名次与分数）"),
        element("pre", JSON.stringify(data.snapshot.pipeline, null, 2))); target.append(stages);
    }
  } catch (error) { if (sameContext(revision) && epoch === state.snapshotEpoch) { $("snapshot-content").replaceChildren(); $("snapshot-meta").textContent = error.message; errorNotice(error); } }
}
let previewRevision = 0;
function clearCitationPreview() {
  previewRevision += 1;
  $("citation-dialog").close();
  $("citation-title").textContent = "引用原文";
  $("citation-meta").textContent = "";
  $("citation-content").textContent = "";
  for (const node of $("citation-dialog").querySelectorAll?.(".citation-source") || []) node.remove();
  if (sourceBlobUrl) URL.revokeObjectURL(sourceBlobUrl);
  sourceBlobUrl = null;
}
async function previewCitation(citation, runId = null) {
  const revision = state.revision, preview = ++previewRevision;
  $("citation-title").textContent = "引用原文";
  $("citation-meta").textContent = "正在加载…";
  $("citation-content").textContent = "";
  if (!$("citation-dialog").open) $("citation-dialog").showModal();
  try {
    if (runId) await api(`/api/qa/runs/${encodeURIComponent(runId)}`);
    const ids = [citation.knowledge_base_id, citation.document_id, citation.chunk_id].map(encodeURIComponent);
    const params = new URLSearchParams();
    if (citation.parent_id) params.set("parent_id", citation.parent_id);
    if (citation.document_version) params.set("expected_version", citation.document_version);
    const suffix = params.size ? `?${params}` : "";
    const { data } = await api(`/api/knowledge-bases/${ids[0]}/documents/${ids[1]}/chunks/${ids[2]}${suffix}`);
    if (!sameContext(revision) || preview !== previewRevision) return;
    $("citation-title").textContent = data.document_name;
    $("citation-meta").textContent = `版本 ${data.document_version} · ${data.section_path}`;
    $("citation-content").textContent = data.content;
    $("citation-meta").textContent += data.page_start ? ` · 物理页 ${data.page_start}–${data.page_end}` : "";
    if (data.quality?.review_required) $("citation-meta").textContent += " · OCR识别结果仍需核对原件";
    const source = element("div"); $("citation-content").after ? $("citation-content").after(source) : $("citation-dialog").append(source);
    source.className = "citation-source";
    sourceLink(source, citation.knowledge_base_id, { id: data.document_id, file_name: data.document_name, mime_type: data.mime_type, version: data.document_version }, data.page_start,
      () => sameContext(revision) && preview === previewRevision && $("citation-dialog").open);
  } catch (error) {
    if (revision === state.revision && preview === previewRevision) {
      if (!state.auth.authenticated) { errorNotice(error); return; }
      $("citation-meta").textContent = error.message || "原文加载失败，请重试。";
    }
  }
}
async function restoreConversation(id) {
  if (!id) { clearConversation(); updateControls(); return; }
  const revision = ++state.revision;
  const previousId = state.conversationId;
  state.loading = true; updateControls(); notice();
  try {
    const { data } = await api(conversationUrl(id));
    if (!sameContext(revision)) return;
    clearConversation(); state.conversationId = id; $("conversation-list").value = id;
    for (const turn of data.turns) {
      message("user", turn.question); renderAnswer(message("assistant", ""), { ...turn.result, run_id: turn.run_id });
    }
    if (data.next_before) notice("当前显示最近 100 轮，追问使用最近 6 轮上下文。");
  } catch (error) {
    if (revision === state.revision) { $("conversation-list").value = previousId || ""; errorNotice(error); }
  } finally { if (revision === state.revision) { state.loading = false; updateControls(); } }
}
async function refreshDocuments(automatic = false) {
  if (!state.kb) return;
  const revision = state.revision;
  const path = `/api/knowledge-bases/${state.kb.id}`;
  if (!automatic) { state.loading = true; updateControls(); }
  $("document-status").hidden = false;
  $("document-status").textContent = automatic ? "正在更新文档与索引任务状态…" : "正在加载当前知识库文档…";
  $("documents-retry").hidden = true;
  try {
    const hadActiveJobs = state.jobs.some(job => ["queued", "running"].includes(job.status));
    const results = await Promise.all([api(`${path}/documents`), editable() ? api(`${path}/indexing-jobs?limit=20`) : Promise.resolve({ data: { items: [] } })]);
    if (!sameContext(revision)) return;
    state.documents = results[0].data.items; state.jobs = results[1].data.items;
    const hasActiveJobs = state.jobs.some(job => ["queued", "running"].includes(job.status));
    if (hadActiveJobs && !hasActiveJobs) {
      // The worker can finish between the two requests; read documents once more.
      const latest = await api(`${path}/documents`);
      if (!sameContext(revision)) return;
      state.documents = latest.data.items;
    }
    renderDocuments(); renderJobs(); $("document-status").hidden = true;
    clearTimeout(state.polling);
    if (hasActiveJobs) {
      state.polling = setTimeout(() => refreshDocuments(true), 5000);
    }
  } catch (error) { if (revision === state.revision) {
    $("document-status").hidden = false;
    $("document-status").textContent = state.documents.length ? "更新失败，列表保留上次加载结果。请重新加载。" : "文档加载失败，请重新加载。";
    $("documents-retry").hidden = false; errorNotice(error);
  } }
  finally { if (revision === state.revision) { state.loading = false; updateControls(); } }
}
function statusNode(status) { return element("span", statuses[status] || status, `status ${status}`); }
function formatDate(date) { return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(new Date(date)); }
const publicationLabels = { draft: "待复核发布", published: "已发布", legacy_published: "历史已发布", withdrawn: "已撤回" };
let documentReviewEpoch = 0, sourceBlobUrl = null;
function clearDocumentReview() {
  documentReviewEpoch += 1;
  $("document-review-dialog").close(); $("document-review-content").replaceChildren();
  if (sourceBlobUrl) URL.revokeObjectURL(sourceBlobUrl);
  sourceBlobUrl = null;
}
async function sourceLink(target, kbId, doc, page, valid) {
  const button = element("button", doc.mime_type === "application/pdf" ? "查看原始PDF" : "下载原件", "secondary");
  target.append(button);
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const { data } = await api(`/api/knowledge-bases/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(doc.id)}/source?version=${doc.version}`, { responseType: "blob" });
      if (!valid()) return;
      if (sourceBlobUrl) URL.revokeObjectURL(sourceBlobUrl);
      sourceBlobUrl = URL.createObjectURL(data);
      const link = element("a", "打开原件"); link.href = sourceBlobUrl + (page ? `#page=${page}` : "");
      link.target = "_blank"; link.rel = "noopener";
      if (doc.mime_type !== "application/pdf") link.download = doc.file_name;
      target.append(link);
    } catch (error) { if (valid()) errorNotice(error); }
    finally { button.disabled = false; }
  });
}
async function reviewDocument(doc) {
  if (!editable()) return;
  clearDocumentReview();
  const revision = state.revision, epoch = documentReviewEpoch, kbId = state.kb.id;
  const needsManufacturing = state.kb.manufacturing_review_enabled === true;
  const valid = () => sameContext(revision) && editable() && epoch === documentReviewEpoch && $("document-review-dialog").open;
  const target = $("document-review-content"); $("document-review-dialog").showModal();
  $("document-review-status").textContent = "正在加载…";
  const basePath = `/api/knowledge-bases/${kbId}/documents/${doc.id}`;
  try {
    const { data } = await api(`${basePath}/review`);
    if (!valid()) return;
    const preview = data.document;
    let current = preview;
    let stale = false, publicationBusy = false, publicationError = "";
    const description = element("p");
    target.append(description);
    sourceLink(target, kbId, preview, null, valid);
    const note = element("textarea"); note.maxLength = 2000;
    note.placeholder = "确认发布时选填，撤回或退回时请填写原因";
    note.setAttribute("aria-label", "复核说明");
    const acknowledged = element("input"); acknowledged.type = "checkbox";
    const label = element("label", "我已核对OCR原件并知悉剩余识别限制"); label.prepend ? label.prepend(acknowledged) : label.append(acknowledged);
    const publicationHint = element("p", undefined, "answer-meta");
    publicationHint.setAttribute("role", "status");
    const publicationActions = element("div", undefined, "document-review-actions");
    const buttons = [];
    function updateReviewControls() {
      const blocked = needsManufacturing;
      const busy = publicationBusy;
      $("document-review-status").textContent = stale ? "文档版本已变化，请关闭后重新预览。" :
        `${current.file_name} · v${current.version} · ${publicationLabels[current.publication.state] || "待复核"}`;
      const needsOCR = !!current.quality?.review_required;
      if (needsOCR && label.hidden) acknowledged.checked = false;
      label.hidden = !needsOCR;
      description.textContent = needsOCR ? "存在待复核 OCR，请逐页核对原件。" :
        "请核对正文、表格及版本后发布。";
      publicationHint.textContent = publicationError || (blocked ? "旧制造资料库已停止接受新标注。" : "");
      publicationHint.hidden = !publicationHint.textContent;
      for (const [value, button] of buttons) {
        button.disabled = stale || busy || (value === "published" && (current.status !== "ready" || blocked));
      }
    }
    target.append(note, label, publicationHint, publicationActions);
    for (const [value, title] of [["published", "确认发布"], ["withdrawn", "撤回问答使用"], ["draft", "退回待复核"]]) {
      const button = element("button", title, "secondary");
      buttons.push([value, button]);
      button.addEventListener("click", async () => {
        if (!valid() || button.disabled) return;
        const reviewNote = note.value.trim();
        if (value !== "published" && !reviewNote) {
          publicationError = "撤回或退回时请填写原因。";
          updateReviewControls(); note.focus(); return;
        }
        publicationError = "";
        publicationBusy = true; updateReviewControls();
        try {
          await api(`${basePath}/publication`, { method: "PUT", body: JSON.stringify({
            expected_version: current.version, expected_revision: current.publication.revision, state: value,
            review_note: reviewNote, acknowledge_ocr: acknowledged.checked }) });
          if (valid()) { clearDocumentReview(); await refreshDocuments(); notice("文档发布状态已更新。"); }
        } catch (error) {
          if (valid()) {
            publicationError = error.message || "文档发布状态更新失败。";
            errorNotice(error);
          }
        }
        finally { publicationBusy = false; if (valid()) updateReviewControls(); }
      });
      publicationActions.append(button);
    }
    updateReviewControls();
    let after = null;
    const blocks = element("div"), more = element("button", "加载更多分块", "secondary");
    const append = batch => {
      for (const item of batch.items) {
        const m = item.metadata, text = element("pre", item.content);
        blocks.append(element("h3", `分块${item.index + 1} · ${m.section_path || "文档说明"}`),
          element("p", `${m.parser || "原生解析"} · ${m.page_start ? `物理页 ${m.page_start}–${m.page_end}` : "非分页资料"}`, "answer-meta"), text);
        const audit = element("details"); audit.append(element("summary", "清洗与质量记录"), element("pre", JSON.stringify({ cleaning: m.cleaning, quality: m.quality }, null, 2))); blocks.append(audit);
      }
      after = batch.next_after; more.hidden = after === null;
    };
    more.addEventListener("click", async () => { more.disabled = true; try {
      const { data: batch } = await api(`${basePath}/review?after_index=${after}&expected_version=${preview.version}`);
      if (valid()) append(batch);
    } catch (error) { if (valid()) errorNotice(error); } finally { more.disabled = false; } });
    target.append(blocks, more); append(data);
  } catch (error) { if (valid()) $("document-review-status").textContent = error.message; }
}
function renderDocuments() {
  const body = $("documents-body"); body.replaceChildren();
  const query = $("document-search").value.trim().toLocaleLowerCase(), filter = $("document-filter").value;
  const processing = $("document-processing-filter").value;
  const isProcessing = doc => ["pending", "queued", "running"].includes(doc.status);
  $("document-clear-filters").hidden = !query && !filter && !processing;
  for (const [id, active] of [["total", !filter && !processing], ["published", filter === "published"], ["review", filter === "draft"], ["processing", processing === "processing"]]) $(`documents-${id}-filter`).setAttribute("aria-pressed", String(active));
  const documents = state.documents.filter(doc => (!query || doc.file_name.toLocaleLowerCase().includes(query)) && (!filter || (doc.publication?.state || "published") === filter) && (!processing || (processing === "processing" ? isProcessing(doc) : doc.status === processing)));
  $("documents-total").textContent = state.documents.length;
  $("documents-published").textContent = state.documents.filter(doc => (doc.publication?.state || "published") === "published").length;
  $("documents-review").textContent = state.documents.filter(doc => doc.publication?.state === "draft").length;
  $("documents-processing").textContent = state.documents.filter(doc => ["pending", "queued", "running"].includes(doc.status)).length;
  $("document-count").textContent = documents.length;
  if (!documents.length) {
    const row = element("tr"), cell = element("td", !state.auth?.authenticated ? "登录后选择知识库，即可查看文档。" : !state.kb ? "请从知识库菜单选择具体知识库查看文档。" : query || filter || processing ? "没有符合条件的文档，请调整搜索或筛选。" : editable() ? "这里还没有文档。点击上传资料，添加第一份文档。" : "当前知识库暂无可查看的文档，请联系管理员。", "empty-row");
    cell.colSpan = 6; row.append(cell); body.append(row); return;
  }
  for (const doc of documents) {
    const row = element("tr");
    const name = element("td"), file = element("div", undefined, "document-file");
    const extension = doc.file_name.split(".").pop().toLowerCase();
    const format = ["pdf", "docx", "txt", "md"].includes(extension) ? extension : "file";
    const icon = element("span", {pdf:"PDF",docx:"DOC",txt:"TXT",md:"MD",file:"FILE"}[format], `file-format file-format-${format}`);
    icon.setAttribute("aria-hidden", "true");
    file.append(icon, element("span", doc.file_name, "document-file-name")); name.append(file);
    const status = element("td"); status.append(statusNode(doc.status));
    const publication = element("td");
    const publicationState = ["published", "draft", "withdrawn"].includes(doc.publication?.state) ? doc.publication.state : "legacy";
    publication.append(element("span", publicationLabels[doc.publication?.state] || "历史已发布", `document-publication publication-${publicationState}`));
    if (doc.quality?.review_required) status.append(element("p", "OCR待复核", "answer-meta"));
    const action = element("td");
    if (editable()) {
      const review = element("button", "预览／复核", "secondary"); review.addEventListener("click", () => reviewDocument(doc)); action.append(review);
      const button = element("button", "删除", "delete-button");
      button.addEventListener("click", () => {
        state.deleting = { document: doc, kbId: state.kb.id, revision: state.revision };
        $("delete-description").textContent = doc.file_name;
        $("delete-dialog").showModal();
      });
      const more = element("details", undefined, "document-more"); more.append(element("summary", "更多"), button); action.append(more);
    } else {
      action.append(element("span", "只读", "answer-meta"));
      if (doc.status === "ready" && (doc.publication?.state || "published") === "published") {
        const revision = state.revision, kbId = state.kb.id;
        sourceLink(action, kbId, doc, null, () => sameContext(revision) && state.kb?.id === kbId);
      }
    }
    row.append(name, status, publication, element("td", `v${doc.version} / ${doc.chunk_count} 块`), element("td", formatDate(doc.updated_at)), action);
    Array.from(row.children).forEach((cell, index) => cell.setAttribute("data-label", ["文档名称", "处理状态", "发布状态", "版本 / 分块", "更新时间", "操作"][index]));
    body.append(row);
  }
}
function renderJobs() {
  $("jobs-section").hidden = !editable(); $("jobs-list").replaceChildren();
  if (!editable()) return;
  if (!state.jobs.length) $("jobs-list").append(element("p", "暂无索引任务", "sidebar-empty"));
  for (const job of state.jobs) {
    const container = element("div", undefined, "job"), info = element("div", undefined, "job-info");
    const doc = state.documents.find(item => item.id === job.document_id);
    info.append(element("div", doc?.file_name || `文档 ${job.document_id}`), element("p", `目标版本 v${job.target_version} · 尝试 ${job.attempt_count}/${job.max_attempts} · ${formatDate(job.updated_at)}`));
    if (job.last_error) info.append(element("p", job.last_error));
    const actions = element("div", undefined, "job-actions"); actions.append(statusNode(job.status));
    if (job.status === "failed") {
      const retry = element("button", "重试", "secondary");
      retry.addEventListener("click", async () => {
        if (!editable()) return;
        const revision = state.revision;
        retry.disabled = true;
        try {
          await api(`/api/knowledge-bases/${state.kb.id}/indexing-jobs/${job.id}/retry`, { method: "POST" });
          if (sameContext(revision)) { notice("索引任务已重新加入队列。"); await refreshDocuments(); }
        } catch (error) { if (revision === state.revision) errorNotice(error); }
        finally { retry.disabled = false; }
      });
      actions.append(retry);
    }
    container.append(info, actions); $("jobs-list").append(container);
  }
}
async function setTab(tab) {
  if (state.tab !== tab) notice();
  state.tab = tab;
  document.querySelectorAll("[data-tab]").forEach(button => { button.classList.toggle("active", button.dataset.tab === tab); button.setAttribute("aria-current", button.dataset.tab === tab ? "page" : "false"); });
  $("qa-panel").hidden = tab !== "qa"; $("documents-panel").hidden = tab !== "documents";
  $("feedback-panel").hidden = tab !== "feedback";
  $("quality-panel").hidden = tab !== "quality";
  $("verification-panel").hidden = tab !== "verification";
  const title = { qa:"知识问答", documents:"文档中心", feedback:"问答反馈", quality:"质量中心", verification:"评测与改进" }[tab];
  $("page-name").textContent = title; $("heading").textContent = title;
  $("subheading").textContent = { qa:"从授权资料中找到答案，沿引用核对依据。", documents:"管理文档与团队资料，跟进复核、发布和索引状态。", feedback:"回看问题、回答与当次依据，留下有用的改进线索。", quality:"审核共享反馈，核对证据，积累可追溯的回归样本。", verification:"对比基线与候选结果，跟进评测任务与改进记录。" }[tab];
  updateManagementNavigation();
  if (tab === "feedback") refreshFeedback();
  if (tab === "quality") qualityWorkspace.refresh();
  if (tab === "verification") verificationWorkspace.refresh(); else verificationWorkspace.pause();
}
function message(role, text) {
  $("welcome").hidden = true;
  const container = element("article", undefined, `message ${role}`);
  container.append(element("div", role === "user" ? "你" : "SOPilot", "message-label"), element("div", text, "message-text"));
  $("answer-area").append(container);
  container.scrollIntoView({ block: "nearest" });
  return container;
}

async function checkHealth() {
  try {
    const response = await fetch("./health/ready", { signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error();
    $("health").classList.add("online"); $("health").lastChild.textContent = "服务在线";
  } catch { $("health").classList.remove("online"); $("health").lastChild.textContent = "服务暂不可用"; }
}

document.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click", () => setTab(button.dataset.tab)));
$("session-button").addEventListener("click", () => {
  if (state.auth?.authenticated) { state.auth.logout(); resetWorkspace(); notice("已退出当前工作空间。"); }
  else $("login-dialog").showModal();
});
$("oidc-login").addEventListener("click", async () => {
  if (!state.auth) { notice("登录配置尚未加载，请刷新页面。", true); return; }
  try { await state.auth.login(); } catch (error) { $("login-help").textContent = error.message; }
});
$("token-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (!state.auth) return;
  try { state.auth.useToken($("token").value); $("token").value = ""; resetWorkspace(); $("login-dialog").close(); await connect(); }
  catch (error) { $("login-help").textContent = error.message; }
});
$("refresh-button").addEventListener("click", () => refreshDocuments());
$("publication-mode").addEventListener("change", updateControls);
$("publication-mode-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (!canManagePublicationMode() || $("save-publication-mode").disabled) return;
  const kb = state.kb, revision = state.revision;
  const publicationMode = $("publication-mode").value;
  state.savingPublicationMode = true; updateControls();
  try {
    const { data } = await api(`/api/knowledge-bases/${kb.id}/publication-mode`, {
      method: "PUT", body: JSON.stringify({ publication_mode: publicationMode }),
    });
    if (state.kb === kb || state.bases.includes(kb)) kb.publication_mode = data.publication_mode;
    if (state.kb === kb) renderPublicationMode();
    if (sameContext(revision)) notice("已保存当前知识库的发布方式。");
  } catch (error) { if (revision === state.revision) errorNotice(error); }
  finally { state.savingPublicationMode = false; updateControls(); }
});
$("feedback-refresh").addEventListener("click", () => refreshFeedback());
$("feedback-view").addEventListener("change", () => refreshFeedback());
$("feedback-rating").addEventListener("change", () => refreshFeedback());
$("feedback-more").addEventListener("click", () => refreshFeedback(true));
$("new-conversation").addEventListener("click", () => { clearConversation(); updateControls(); notice("已开始新对话，发送问题后自动保存。追问使用最近 6 轮上下文。"); });
$("conversation-list").addEventListener("change", event => restoreConversation(event.target.value));
$("delete-conversation").addEventListener("click", async () => {
  if (!state.conversationId || state.asking || !window.confirm("删除这段对话及其全部历史？此操作无法撤销。")) return;
  const revision = state.revision;
  state.loading = true; updateControls();
  try {
    await api(conversationUrl(state.conversationId), { method: "DELETE" });
    if (sameContext(revision)) { clearConversation(); await refreshConversations(); notice("对话记录已删除。"); }
  } catch (error) { if (revision === state.revision) errorNotice(error); }
  finally { if (revision === state.revision) { state.loading = false; updateControls(); } }
});
$("upload-file").addEventListener("change", () => { $("selected-file").textContent = $("upload-file").files[0]?.name || "尚未选择文件"; updateControls(); });
$("upload-form").addEventListener("submit", async event => {
  event.preventDefault();
  const file = $("upload-file").files[0];
  if (!file || !editable() || state.uploading) return;
  if (!/\.(pdf|docx|txt|md)$/i.test(file.name)) { notice("请选择 PDF、DOCX、TXT 或 Markdown 文件。", true); return; }
  if (file.size > state.config.max_upload_bytes) { notice("文件超过单次上传大小限制，请选择较小的文件。", true); return; }
  const revision = state.revision;
  state.uploading = true; $("upload-status").textContent = "正在上传文件，请勿重复提交…"; updateControls();
  const form = new FormData(); form.append("file", file);
  try {
    const { data } = await api(`/api/knowledge-bases/${state.kb.id}/documents`, { method: "POST", body: form });
    if (!sameContext(revision)) return;
    const help = documentPublicationHelp();
    $("upload-status").textContent = `文件已接收，等待索引。${help}`;
    notice(`已接收「${data.document.file_name}」，正在等待后台索引。${help}`);
    $("upload-form").reset(); $("selected-file").textContent = "尚未选择文件";
    await refreshDocuments();
  } catch (error) { if (revision === state.revision) { $("upload-status").textContent = "上传未完成，已保留所选文件。请检查错误提示后重试。"; errorNotice(error); } }
  finally { state.uploading = false; updateControls(); }
});
$("delete-cancel").addEventListener("click", () => $("delete-dialog").close());
$("delete-confirm").addEventListener("click", async () => {
  const target = state.deleting;
  if (!target || !editable() || !sameContext(target.revision)) { $("delete-dialog").close(); return; }
  $("delete-confirm").disabled = true;
  try {
    await api(`/api/knowledge-bases/${target.kbId}/documents/${target.document.id}`, { method: "DELETE" });
    $("delete-dialog").close();
    if (sameContext(target.revision)) { notice("文档已删除，后续问答将不再检索该文档。历史回答仍保留原引用。"); await refreshDocuments(); }
  } catch (error) { $("delete-dialog").close(); if (target.revision === state.revision) errorNotice(error); }
  finally { $("delete-confirm").disabled = false; state.deleting = null; }
});
$("question-form").addEventListener("submit", async event => {
  event.preventDefault();
  const originalQuestion = $("question").value;
  const question = originalQuestion.trim();
  if (!question || !canAsk() || state.asking || state.loading) return;
  if (question.length > 1000) { notice("问题不能超过1000字，请适当缩短。", true); return; }
  const revision = state.revision;
  state.asking = true; updateControls(); notice();
  message("user", question); $("question").value = "";
  const pending = message("assistant", "正在处理问题，请稍候…");
  const started = Date.now(); let waitTimer;
  const showWait = () => {
    if (!sameContext(revision) || !state.asking) return;
    pending.querySelector(".message-text").textContent = `请求处理中，已等待 ${Math.floor((Date.now() - started) / 1000)} 秒。请勿重复提交，完成后会显示答案。`;
    waitTimer = setTimeout(showWait, 15000);
  };
  waitTimer = setTimeout(showWait, 15000);
  pending.querySelector(".message-text").classList.add("loading");
  try {
    if (!state.conversationId) {
      const { data } = await api(conversationPath(), { method: "POST" });
      if (!sameContext(revision)) return;
      state.conversationId = data.id;
      state.conversations.unshift(data); renderConversations();
    }
    const input = { knowledge_base_id: state.kb?.id || null, question, conversation_id: state.conversationId };
    const { data, requestId } = await api("/api/qa", { method: "POST", body: JSON.stringify(input) });
    if (!sameContext(revision)) return;
    clearTimeout(waitTimer);
    renderAnswer(pending, data, requestId);
    await refreshConversations();
  } catch (error) {
    if (revision === state.revision) {
      if (!state.auth.authenticated) errorNotice(error);
      else {
        pending.classList.add("error"); const text = pending.querySelector(".message-text"); text.classList.remove("loading"); text.textContent = error.name === "TimeoutError" ? "请求超时，请稍后重新提问。" : error.message;
        $("question").value = originalQuestion;
        notice("问题已保留在输入框。请检查错误提示，确认当前范围后再发送。", true);
      }
    }
  } finally { clearTimeout(waitTimer); if (revision === state.revision) { state.asking = false; updateControls(); } }
});
$("question").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("question-form").requestSubmit(); }
});

$("documents-retry").addEventListener("click", () => refreshDocuments());
function clearDocumentFilters() {
  for (const id of ["document-search", "document-filter", "document-processing-filter"]) $(id).value = "";
}
for (const [id, value] of [["total", ""], ["published", "published"], ["review", "draft"], ["processing", "processing"]]) $(`documents-${id}-filter`).addEventListener("click", () => {
  clearDocumentFilters(); $(id === "processing" ? "document-processing-filter" : "document-filter").value = value; renderDocuments();
});
$("document-clear-filters").addEventListener("click", () => { clearDocumentFilters(); renderDocuments(); });
$("document-processing-filter").addEventListener("change", renderDocuments);
$("document-search").addEventListener("input", renderDocuments);
$("document-filter").addEventListener("change", renderDocuments);
$("composer-login").addEventListener("click", () => $("login-dialog").showModal());
$("mobile-library-toggle").addEventListener("click", () => {
  const expanded = $("mobile-library-toggle").getAttribute("aria-expanded") !== "true";
  $("mobile-library-toggle").setAttribute("aria-expanded", String(expanded));
  document.body.classList.toggle("mobile-library-open", expanded);
});
$("help-button").addEventListener("click", () => $("help-dialog").showModal());

async function init() {
  try {
    const response = await fetch("./ui/config");
    if (!response.ok) throw new Error("无法加载登录配置，请检查 API 服务。");
    state.config = await response.json(); state.auth = new AuthSession(state.config);
    const workspaces = state.config.workspaces || [];
    $("workspace-selector").hidden = workspaces.length === 0;
    for (const workspace of workspaces) {
      const option = element("option", workspace.label); option.value = workspace.path;
      $("workspace-switch").append(option);
    }
    $("workspace-switch").value = (state.config.base_path || "") + "/";
    const workspaceName = workspaces.find(item => item.path === (state.config.base_path || "") + "/")?.label || "知识工作区";
    $("workspace-name").textContent = workspaceName; $("page-scope").textContent = workspaceName;
    await setTab("qa");
    $("upload-description").textContent = `支持 PDF、DOCX、TXT、Markdown · 单文件最大 ${Math.round(state.config.max_upload_bytes / 1048576)} MB`;
    if (await state.auth.callback()) await connect();
  } catch (error) { notice(error.message, true); }
  updateControls(); await checkHealth();
  setInterval(checkHealth, 60000);
}
$("workspace-switch").addEventListener("change", async event => {
  const select = event.currentTarget;
  if (!state.auth || select.disabled) return;
  select.disabled = true;
  try {
    await state.auth.switchWorkspace(select.value);
  } finally {
    select.value = (state.config.base_path || "") + "/";
    select.disabled = false;
  }
});
init();
