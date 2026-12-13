// Real app.js handlers with an in-memory DOM and mocked HTTP responses.
const assert = require("node:assert/strict");
const { createHash, webcrypto } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

class Node {
  constructor(tag = "div") {
    this.tag = tag; this.children = []; this.listeners = {}; this.files = [];
    this.value = ""; this.checked = false; this.textContent = ""; this.hidden = false; this.className = "";
    const classes = new Set();
    this.classList = { add: v => classes.add(v), remove: v => classes.delete(v), toggle: v => classes.has(v) ? classes.delete(v) : classes.add(v) };
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  get firstChild() { return this.children[0] || this; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  setAttribute() {}
  scrollIntoView() {}
  focus() { this.focused = true; }
  reset() {}
  click() { this.clicked = true; return this.listeners.click?.(); }
  contains(node) { return this === node || this.children.some(child => child?.contains?.(node)); }
  remove() { this.removed = true; }
  close() { this.open = false; }
  showModal() { this.open = true; }
  querySelector(selector) {
    const cls = selector.slice(1);
    for (const child of this.children) {
      if (child.className.split(" ").includes(cls)) return child;
      const found = child.querySelector(selector); if (found) return found;
    }
    return null;
  }
  set innerHTML(_) { throw new Error("Unsafe HTML rendering"); }
}

function setup() {
  const nodes = new Map(), requests = [], conversations = [];
  const $ = id => { if (!nodes.has(id)) nodes.set(id, new Node()); return nodes.get(id); };
  let sequence = 0;
  const answer = { answer: "令牌过期后重新获取。<script>bad()</script>", answerable: true, citations: [] };
  const sandbox = {
    document: { getElementById: $, createElement: tag => new Node(tag), querySelectorAll: () => [], body: new Node("body") },
    window: { confirm: () => true }, Headers, FormData, AbortSignal, Intl, URLSearchParams, Blob, TextEncoder, crypto: webcrypto,
    URL: { createObjectURL: blob => { sandbox.downloadedBlob = blob; return "blob:test"; }, revokeObjectURL: () => {} },
    clearTimeout, setTimeout,
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ url, method: options.method || "GET", body });
      let payload;
      if (url.endsWith("/conversations") && options.method === "POST") {
        payload = { id: `c${++sequence}`, title: "新对话", turn_count: 0 };
        conversations.unshift(payload);
      } else if (url.endsWith("/conversations")) payload = { items: conversations };
      else if (url.includes("/conversations/")) payload = { turns: [{ question: "令牌过期了？", result: answer }] };
      else if (url === "/api/qa") payload = { ...answer, conversation_id: body.conversation_id };
      else payload = { items: [] };
      return { status: 200, ok: true, headers: new Headers(), json: async () => payload };
    },
  };
  vm.createContext(sandbox);
  const qualitySource = fs.readFileSync(path.join(__dirname, "../backend/app/static/quality.js"), "utf8").replace("export function", "function");
  const verificationSource = fs.readFileSync(path.join(__dirname, "../backend/app/static/verification.js"), "utf8").replace("export function", "function");
  const source = qualitySource + "\n" + verificationSource + "\n" + fs.readFileSync(path.join(__dirname, "../backend/app/static/app.js"), "utf8")
    .replace(/^import .*;\r?\n/gm, "").replace(/init\(\);\s*$/, "");
  vm.runInContext(source, sandbox);
  vm.runInContext('state.auth = { authenticated: true, epoch: 0, name: "Alice", token: async () => "test" }; state.kb = { id: "kb1", permission: "viewer" };', sandbox);
  const run = code => vm.runInContext(code, sandbox);
  const ask = async question => { $("question").value = question; await $("question-form").listeners.submit({ preventDefault() {} }); };
  return { $, requests, run, ask, sandbox };
}

test("document filters search only the loaded scope and keep totals from that scope", () => {
  const h = setup();
  h.run('state.documents = [{id:"a",file_name:"首件指导.pdf",status:"ready",version:1,chunk_count:3,updated_at:"2026-11-16T00:00:00Z",publication:{state:"published"}},{id:"b",file_name:"扫描件.pdf",status:"ready",version:1,chunk_count:2,updated_at:"2026-11-16T00:00:00Z",publication:{state:"draft"}}]');
  h.$('document-search').value = '首件';
  h.run('renderDocuments()');
  assert.equal(h.$('documents-body').children.length, 1);
  assert.match(treeText(h.$('documents-body')), /首件指导/);
  assert.equal(h.$('documents-total').textContent, 2);
  assert.equal(h.$('document-count').textContent, 1);
  h.$('document-filter').value = 'draft';
  h.run('renderDocuments()');
  assert.match(treeText(h.$('documents-body')), /没有符合条件/);
  h.run('state.documents = []; renderDocuments()');
  assert.equal(h.$('documents-total').textContent, 0);
  assert(!treeText(h.$('documents-body')).includes('首件指导'));
  assert.equal(h.requests.length, 0);
});

test("ordinary knowledge base admins can save a publication mode", async () => {
  const h = setup(), original = h.sandbox.fetch;
  h.sandbox.fetch = async (url, options = {}) => {
    if (url.endsWith("/publication-mode")) {
      const body = JSON.parse(options.body);
      h.requests.push({ url, method: options.method, body });
      return jsonResponse(body);
    }
    return original(url, options);
  };
  await h.run('selectBase({id:"kb1", name:"资料", permission:"admin", publication_mode:"manual"})');
  assert.equal(h.$("publication-mode-form").hidden, false);
  assert.equal(h.$("publication-mode").value, "manual");
  assert.equal(h.$("save-publication-mode").disabled, true);

  h.$("publication-mode").value = "auto";
  h.$("publication-mode").listeners.change();
  assert.equal(h.$("save-publication-mode").disabled, false);
  await h.$("publication-mode-form").listeners.submit({ preventDefault() {} });
  assert.deepEqual(h.requests.find(r => r.method === "PUT"), {
    url: "/api/knowledge-bases/kb1/publication-mode", method: "PUT", body: { publication_mode: "auto" },
  });
  assert.match(h.$("document-publication-help").textContent, /索引完成后自动发布.*人工发布/);
  assert.equal(h.$("save-publication-mode").disabled, true);

  h.run('state.kb.permission = "editor"; updateControls()');
  assert.equal(h.$("publication-mode-form").hidden, true);
  h.run('state.kb.permission = "admin"; state.config = {base_path: "/erp"}; updateControls()');
  assert.equal(h.$("publication-mode-form").hidden, true);
});

test("a late publication mode update stays scoped to its original knowledge base", async () => {
  const h = setup();
  h.run('var libraryA = {id:"a", name:"资料 A", permission:"admin", publication_mode:"manual"}; var libraryB = {id:"b", name:"资料 B", permission:"admin", publication_mode:"manual"}; state.bases = [libraryA, libraryB]');
  await h.run('selectBase(libraryA)');
  let finishUpdate;
  h.sandbox.fetch = async url => {
    if (url === "/api/knowledge-bases/a/publication-mode") return new Promise(resolve => { finishUpdate = resolve; });
    return jsonResponse({ items: [] });
  };
  h.$("publication-mode").value = "auto";
  h.$("publication-mode").listeners.change();
  const saving = h.$("publication-mode-form").listeners.submit({ preventDefault() {} });
  await new Promise(resolve => setImmediate(resolve));
  await h.run('selectBase(libraryB)');
  finishUpdate(jsonResponse({ publication_mode: "auto" }));
  await saving;
  assert.equal(h.$("publication-mode").value, "manual");
  assert.doesNotMatch(h.$("notice").textContent, /已保存/);
  await h.run('selectBase(libraryA)');
  assert.equal(h.$("publication-mode").value, "auto");
});

test("upload confirmation describes automatic publication and manual exceptions", async () => {
  const h = setup();
  h.run('state.config = {max_upload_bytes: 1024}; state.kb = {id:"kb1", permission:"editor", publication_mode:"auto"}');
  h.$("upload-file").files = [new File(["example"], "policy.txt")];
  h.sandbox.fetch = async (url, options) => {
    if (options.method !== "POST") return jsonResponse({ items: [] });
    assert.equal(options.body.get("manufacturing_review_required"), null);
    return jsonResponse({ document: { file_name: "policy.txt" } });
  };
  await h.$("upload-form").listeners.submit({ preventDefault() {} });
  assert.match(h.$("upload-status").textContent, /索引完成后自动发布.*人工发布/);
  assert.match(h.$("notice").textContent, /policy\.txt.*自动发布/);
});

test("legacy publisher library indicates that annotation has been retired", async () => {
  const h = setup();
  h.run('state.config = {max_upload_bytes: 1024}; state.kb = {id:"kb1", permission:"editor", publication_mode:"auto", manufacturing_review_enabled:true}');
  h.$("upload-file").files = [new File(["example"], "guide.txt")];
  let upload;
  h.sandbox.fetch = async (url, options) => {
    if (options.method !== "POST") return jsonResponse({ items: [] });
    upload = options.body;
    assert.equal(url, "/api/knowledge-bases/kb1/documents");
    return jsonResponse({ document: { file_name: "guide.txt" } });
  };
  await h.$("upload-form").listeners.submit({ preventDefault() {} });
  assert.equal(upload.get("file").name, "guide.txt");
  assert.deepEqual([...upload.keys()], ["file"]);
  const markup = fs.readFileSync(path.join(__dirname, "../backend/app/static/index.html"), "utf8");
  assert.doesNotMatch(markup, /manufacturing_review_required|需要制造复核/);
  assert.match(h.$("upload-status").textContent, /制造标注已停用/);
});

test("viewers can open published originals without receiving review or deletion controls", () => {
  const h = setup();
  h.run('state.documents = [{id:"a",file_name:"已发布.pdf",mime_type:"application/pdf",status:"ready",version:1,chunk_count:3,updated_at:"2026-11-16T00:00:00Z",publication:{state:"published"}},{id:"b",file_name:"草稿.pdf",mime_type:"application/pdf",status:"ready",version:1,chunk_count:2,updated_at:"2026-11-16T00:00:00Z",publication:{state:"draft"}}]; renderDocuments()');
  const rows = h.$('documents-body').children;
  assert.match(treeText(rows[0]), /查看原始PDF/);
  assert(!treeText(rows[1]).includes('查看原始PDF'));
  assert(!treeText(h.$('documents-body')).includes('预览／复核'));
  assert(!treeText(h.$('documents-body')).includes('删除'));
  assert.equal(h.requests.length, 0);
});

test("MES projected libraries remain document read-only for admins and support questions", async () => {
  const h = setup();
  h.run(`state.config = {base_path:"/mes", max_upload_bytes:1024};
    state.kb = {id:"kb1", permission:"admin", documents_read_only:true};
    state.documents = [{id:"guide", file_name:"指导书.pdf", mime_type:"application/pdf", status:"ready",
      version:1, chunk_count:1, updated_at:"2026-12-09T00:00:00Z", publication:{state:"published"}}];
    state.jobs = [{id:"job", document_id:"guide", status:"failed"}];
    updateControls(); renderPublicationMode(); renderDocuments(); renderJobs();`);
  assert.equal(h.run('state.kb.permission'), "admin");
  assert.equal(h.run('canAsk()'), true);
  assert.equal(h.$("ask-button").disabled, false);
  assert.equal(h.$("upload-form").hidden, true);
  assert.equal(h.$("publication-mode-form").hidden, true);
  assert.equal(h.$("jobs-section").hidden, true);
  assert.equal(h.$("jobs-list").children.length, 0);
  assert.match(h.$("document-publication-help").textContent, /发布工作区维护/);
  const rows = treeText(h.$("documents-body"));
  assert.match(rows, /只读.*查看原始PDF/);
  assert.doesNotMatch(rows, /预览／复核|删除/);

  h.$("upload-file").files = [new File(["example"], "guide.txt")];
  await h.$("upload-form").listeners.submit({ preventDefault() {} });
  await h.run('reviewDocument(state.documents[0])');
  assert.equal(h.requests.length, 0);
});

test("workspace API calls retain their prefix instead of reaching the general database", async () => {
  for (const prefix of ["", "/erp", "/mes"]) {
    const h = setup();
    h.run(`state.config = { base_path: ${JSON.stringify(prefix)} };`);
    h.sandbox.fetch = async (url, options) => {
      h.requests.push({ url, authorization: options.headers.get("Authorization") });
      return { ok: true, status: 200, headers: new Headers(), json: async () => ({ items: [] }) };
    };
    await h.run('api("/api/conversations")');
    assert.equal(h.requests[0].url, prefix + "/api/conversations");
    assert.equal(h.requests[0].authorization, "Bearer test");
  }
});

test("first question creates a conversation, followup reuses it, new conversation resets it", async () => {
  const { $, requests, run, ask } = setup();
  await ask("令牌有效期？"); await ask("它过期怎么办？");
  const qa = requests.filter(r => r.url === "/api/qa");
  assert.equal(qa[0].body.conversation_id, "c1");
  assert.equal(qa[1].body.conversation_id, "c1");
  assert.equal(requests.filter(r => r.method === "POST" && r.url.endsWith("/conversations")).length, 1);
  $("new-conversation").listeners.click();
  assert.equal(run("state.conversationId"), null);
  await ask("新主题");
  assert.equal(requests.filter(r => r.url === "/api/qa").at(-1).body.conversation_id, "c2");
});

test("ordinary review ignores historical manufacturing markers and preserves notes and OCR rules", async () => {
  const { $, run, sandbox, requests } = setup(); const original = sandbox.fetch; let submitted;
  const doc = { id: "doc-review", file_name: "扫描.pdf", version: 2, status: "ready", mime_type: "application/pdf",
    publication: { state: "draft", revision: 4 }, quality: { review_required: true }, manufacturing_review_required: true };
  sandbox.fetch = async (url, options = {}) => {
    if (url.endsWith("/review")) return { ok: true, status: 200, headers: new Headers(), json: async () => ({ document: doc,
      items: [{ content: "<script>不可作为HTML执行</script>", metadata: { parser: "tesseract", page_start: 2, page_end: 2 } }], next_after: null }) };
    if (url.endsWith("/publication")) { submitted = JSON.parse(options.body); return { ok: true, status: 200, headers: new Headers(), json: async () => doc }; }
    return original(url, options);
  };
  run('state.kb.permission = "editor"; state.kb.manufacturing_review_enabled = false');
  await run('reviewDocument({ id: "doc-review", version: 2 })');
  const all = root => [root, ...root.children.flatMap(all)]; const nodes = all($("document-review-content"));
  assert(nodes.some(n => n.tag === "pre" && n.textContent.includes("<script>")));
  assert.doesNotMatch(treeText($("document-review-content")), /制造适用性标注|引用原文/);
  assert(requests.every(request => !request.url.endsWith("/manufacturing-metadata")));
  const publish = nodes.find(n => n.textContent === "确认发布");
  nodes.find(n => n.tag === "textarea").value = "   ";
  for (const title of ["撤回问答使用", "退回待复核"]) {
    await nodes.find(n => n.textContent === title).listeners.click();
    assert.equal(submitted, undefined);
  }
  assert.equal(nodes.find(n => n.tag === "textarea").focused, true);
  nodes.find(n => n.tag === "input").checked = true; await publish.listeners.click();
  assert.deepEqual(submitted, { expected_version: 2, expected_revision: 4, state: "published", review_note: "", acknowledge_ocr: true });
});

test("late document preview after scope switch cannot restore private text", async () => {
  const { $, run, sandbox } = setup(); let finish, start;
  const started = new Promise(resolve => { start = resolve; });
  sandbox.fetch = async () => { start(); return new Promise(resolve => { finish = resolve; }); };
  run('state.kb.permission = "editor"');
  const pending = run('reviewDocument({ id: "private", version: 1 })');
  await started;
  run('clearConversation(); state.revision += 1');
  finish({ ok: true, status: 200, headers: new Headers(), json: async () => ({ document: { file_name: "私密资料", publication: {}, quality: {} }, items: [] }) });
  await pending; assert.equal($("document-review-dialog").open, false);
  assert.equal($("document-review-content").children.length, 0);
});

test("restore renders stored text safely and continues the selected conversation", async () => {
  const { $, run, ask, requests } = setup();
  await run('restoreConversation("existing")');
  assert.equal(run("state.conversationId"), "existing");
  assert.equal($("answer-area").children.at(-1).querySelector(".message-text").textContent, "令牌过期后重新获取。<script>bad()</script>");
  await ask("那如何更新？");
  assert.equal(requests.filter(r => r.url === "/api/qa")[0].body.conversation_id, "existing");
  assert.equal(requests.filter(r => r.method === "POST" && r.url.endsWith("/conversations")).length, 0);
});

test("switching knowledge base clears memory and ignores late answers from the old scope", async () => {
  const { $, run, ask, sandbox } = setup();
  await ask("先建立历史");
  const fetch = sandbox.fetch;
  let finish, started;
  const qaStarted = new Promise(resolve => { started = resolve; });
  sandbox.fetch = async (url, options) => {
    if (url === "/api/qa") { started(); return new Promise(resolve => { finish = resolve; }); }
    return fetch(url, options);
  };
  const pending = ask("旧知识库的追问"); await qaStarted;
  await run('selectBase({ id: "kb2", name: "第二个知识库", permission: "viewer" })');
  assert.equal(run("state.conversationId"), null);
  finish({ status: 200, ok: true, headers: new Headers(), json: async () => ({ answer: "不应显示", citations: [] }) });
  await pending;
  assert.equal(run("state.conversationId"), null);
  assert.equal($("answer-area").children.length, 1);
  assert.equal($("welcome").hidden, false);
});

test("logout clears the current conversation and recent conversation list", async () => {
  const { run, ask } = setup();
  await ask("一个问题");
  run("state.auth.authenticated = false; resetWorkspace()");
  assert.equal(run("state.conversationId"), null);
  assert.equal(run("state.conversations.length"), 0);
});

test("all-accessible mode uses global conversations and null KB, without enabling uploads", async () => {
  const { $, run, requests, ask } = setup();
  run('state.bases = [{ id: "kb1", name: "技术部", permission: "admin" }, { id: "kb2", name: "公共", permission: "viewer" }]');
  await run("selectBase(null)");
  assert.equal($("current-kb").textContent, "全部可访问知识库");
  assert.equal($("question").disabled, false);
  assert.equal($("upload-file").disabled, true);
  assert.equal($("upload-button").disabled, true);
  assert.equal($("kb-list").children.length, 3);
  await ask("哪些资料适用？"); await ask("它的条件呢？");
  const qa = requests.filter(r => r.url === "/api/qa");
  assert.equal(qa[0].body.knowledge_base_id, null);
  assert.equal(qa[0].body.conversation_id, qa[1].body.conversation_id);
  assert.equal(requests.filter(r => r.url === "/api/conversations" && r.method === "POST").length, 1);
  assert.equal(requests.some(r => r.url.includes("/documents")), false);
  await run('selectBase({ id: "kb1", name: "技术部", permission: "admin" })');
  assert.equal(run("state.conversationId"), null);
  assert.equal($("upload-file").disabled, false);
  await ask("仅在技术部查询");
  assert.equal(requests.filter(r => r.url === "/api/qa").at(-1).body.knowledge_base_id, "kb1");
});

test("login defaults to all-accessible mode; no readable bases disables asking", async () => {
  const { $, run, sandbox, requests } = setup();
  const original = sandbox.fetch;
  sandbox.fetch = async (url, options) => url === "/api/knowledge-bases"
    ? { status: 200, ok: true, headers: new Headers(), json: async () => ({ items: [{ id: "kb1", name: "技术部", permission: "admin" }] }) }
    : original(url, options);
  await run("connect()");
  assert.equal(run("state.kb"), null);
  assert.equal($("question").disabled, false);
  assert.equal(requests.some(r => r.url === "/api/conversations"), true);
  run("state.bases = []; state.kb = null; updateControls()");
  assert.equal($("question").disabled, true);
  assert.equal($("ask-button").disabled, true);
});

test("switching from a loading single KB to all-accessible mode does not leave questions disabled", async () => {
  const { $, run } = setup();
  run('state.bases = [{ id: "kb1", name: "技术部", permission: "admin" }]; state.loading = true');
  await run("selectBase(null)");
  assert.equal(run("state.loading"), false);
  assert.equal($("question").disabled, false);
});

test("cross-KB citations render the server KB name safely", () => {
  const { $, run } = setup();
  run('renderAnswer(message("assistant", ""), { answer: "结论", answerable: true, citations: [{ citation_id: "资料1", document_name: "手册", section_path: "条件", knowledge_base_name: "技术部<script>" }] })');
  assert.equal($("answer-area").children.at(-1).querySelector(".citation").textContent, "[资料1] 技术部<script> · 手册 · 条件 ↗");
});

test("answer metadata counts document references and ignores legacy business fields", () => {
  for (const [documents, business] of [[0, 0], [1, 0], [0, 2], [1, 2]]) {
    const { $, run, sandbox } = setup();
    sandbox.response = { answer: "结论", answerable: true,
      citations: Array.from({ length: documents }, (_, i) => ({ citation_id: `资料${i + 1}`, document_name: "手册" })),
      business_citations: Array.from({ length: business }, (_, i) => ({ citation_id: `业务${i + 1}`, field_name: "step_actual_started_at" })) };
    run('renderAnswer(message("assistant", ""), response, "request-1")');
    const rendered = $("answer-area").children.at(-1);
    assert.equal(rendered.querySelector(".citation-list")?.children.length || 0, documents);
    assert.equal(!!rendered.querySelector(".answer-evidence"), documents > 0);
    assert.equal(rendered.querySelector(".answer-details").querySelector(".answer-meta").textContent, `文档引用 ${documents} 条 · 请求编号 request-1`);
    assert.equal(rendered.querySelector(".answer-meta").textContent, `文档引用 ${documents} 条 · 请求编号 request-1`);
  }
});

test("refusal prose appears once when equal; a distinct reason remains visible as plain text", () => {
  for (const reason of ["仅允许只读查询。", " 仅允许只读查询。\n", "缺少授权<script>原文</script>"]) {
    const { $, run, sandbox } = setup();
    sandbox.response = { answer: "仅允许只读查询。", answerable: false, response_type: "refuse", refusal_reason: reason };
    run('renderAnswer(message("assistant", ""), response)');
    const rendered = $("answer-area").children.at(-1);
    assert.equal(rendered.querySelector(".message-text").textContent, "仅允许只读查询。");
    const explanations = rendered.children.filter(node => node.tag === "p" && node.className === "answer-meta");
    assert.deepEqual(explanations.map(node => node.textContent), reason.trim() === "仅允许只读查询。" ? [] : [reason]);
  }
});

test("citation preview uses authorized endpoint and renders source as text", async () => {
  const { $, run, sandbox } = setup();
  sandbox.fetch = async url => {
    assert.equal(url, "/api/knowledge-bases/kb1/documents/doc1/chunks/hash1");
    return { status: 200, ok: true, headers: new Headers(), json: async () => ({ document_name: "手册", document_version: 2, section_path: "范围", content: "<script>原文</script>" }) };
  };
  run('renderAnswer(message("assistant", ""), { answer: "结论", citations: [{ citation_id: "1", knowledge_base_id: "kb1", document_id: "doc1", chunk_id: "hash1" }] })');
  await $("answer-area").children.at(-1).querySelector(".citation").listeners.click();
  assert.equal($("citation-content").textContent, "<script>原文</script>");
  assert.equal($("citation-dialog").open, true);
  run("resetWorkspace()");
  assert.equal($("citation-content").textContent, "");
  assert.equal($("citation-dialog").open, false);
});

test("late citation response after scope switch is discarded", async () => {
  const { $, run, sandbox } = setup();
  let finish;
  sandbox.fetch = async () => new Promise(resolve => { finish = resolve; });
  const pending = run('previewCitation({ knowledge_base_id: "kb1", document_id: "doc1", chunk_id: "hash1" })');
  await new Promise(resolve => setImmediate(resolve));
  run("resetWorkspace()");
  finish({ status: 200, ok: true, headers: new Headers(), json: async () => ({ content: "旧库内容" }) });
  await pending;
  assert.equal($("citation-content").textContent, "");
});

function jsonResponse(data, status = 200) {
  return { status, ok: status < 400, headers: new Headers(), json: async () => data };
}

test("answer feedback collects a reason and explicit sharing consent", async () => {
  const { $, run, sandbox } = setup();
  let submitted;
  sandbox.fetch = async (url, options = {}) => {
    if (options.method === "PUT") { submitted = JSON.parse(options.body); return jsonResponse({}); }
    return jsonResponse({ feedback: null });
  };
  run('renderAnswer(message("assistant", ""), { answer: "答案", citations: [], run_id: "run1" })');
  const controls = $("answer-area").children.at(-1).querySelector(".answer-feedback");
  await controls.children[1].listeners.click();
  const form = controls.children[0];
  assert.equal(form.className, "feedback-form");
  assert.equal(form.children[3].children[0].checked, false);
  form.children[1].value = "incomplete";
  form.children[2].value = "遗漏了例外";
  form.children[3].children[0].checked = true;
  await form.listeners.submit({ preventDefault() {} });
  assert.deepEqual(submitted, { rating: "down", reason: "incomplete", comment: "遗漏了例外", share_with_admins: true, allow_dataset_export: false });
  assert.equal(controls.children.at(-1).textContent, "已记录：待改进");
});

test("feedback save error retains the form and enables retry", async () => {
  const { $, run, sandbox } = setup();
  sandbox.fetch = async (url, options = {}) => options.method === "PUT" ? jsonResponse({ detail: "暂时无法保存" }, 503) : jsonResponse({ feedback: null });
  run('renderAnswer(message("assistant", ""), { answer: "答案", run_id: "run1" })');
  const controls = $("answer-area").children.at(-1).querySelector(".answer-feedback");
  await controls.children[0].listeners.click();
  const form = controls.children[0];
  await form.listeners.submit({ preventDefault() {} });
  assert.equal(controls.children[0], form);
  assert.equal(form.children.find(node => node.type === "submit").disabled, false);
  assert.match(form.children.at(-1).textContent, /暂时无法保存/);
});

test("restored conversation keeps the snapshot feedback link", async () => {
  const { $, run, sandbox } = setup();
  sandbox.fetch = async () => jsonResponse({ turns: [{ question: "q", run_id: "saved-run", result: { answer: "a", citations: [] } }] });
  await run('restoreConversation("c1")');
  assert.equal($("answer-area").children.at(-1).querySelector(".answer-feedback").children.length, 3);
});

test("snapshot preview renders frozen evidence as text and logout erases it", async () => {
  const { $, run, sandbox } = setup();
  sandbox.fetch = async () => jsonResponse({ request_id: "r1", created_at: "2026-10-27T01:00:00Z", snapshot_status: "captured",
    question: "<script>问题</script>", retrieval_question: "检索问题", response: { answer: "<img onerror=bad()>" },
    snapshot: { context: { items: [{ citation_id: "1", document_name: "制度", section_path: "范围", content: "<script>证据</script>", document_version: 3 }] } } });
  await run('previewSnapshot("r1")');
  assert.equal($("snapshot-dialog").open, true);
  assert.equal($("snapshot-content").children.at(-1).textContent, "<script>证据</script>");
  assert.match($("snapshot-meta").textContent, /上下文已保存/);
  run("resetWorkspace()");
  assert.equal($("snapshot-dialog").open, false);
  assert.equal($("snapshot-content").children.length, 0);
});

test("late snapshot after a scope change cannot refill the dialog", async () => {
  const { $, run, sandbox } = setup();
  let finish;
  sandbox.fetch = async () => new Promise(resolve => { finish = resolve; });
  const pending = run('previewSnapshot("r1")');
  await new Promise(resolve => setImmediate(resolve));
  run("resetWorkspace()");
  finish(jsonResponse({ question: "旧资料" }));
  await pending;
  assert.equal($("snapshot-content").children.length, 0);
  assert.equal($("snapshot-dialog").open, false);
});

test("feedback list passes KB and rating filters and follows its cursor", async () => {
  const { $, run, sandbox } = setup();
  const requested = [];
  $("feedback-view").value = "mine"; $("feedback-rating").value = "down";
  sandbox.fetch = async url => {
    requested.push(url);
    return jsonResponse({ items: [{ id: "f1", run_id: "r1", question: "<script>问题</script>", rating: "down", reason: "incomplete", comment: "说明", answer_preview: "旧回答" }], next_cursor: requested.length === 1 ? { before: "2026-10-27T01:00:00Z", before_id: "f1" } : null });
  };
  await run("refreshFeedback()");
  assert.match(requested[0], /knowledge_base_id=kb1/);
  assert.match(requested[0], /rating=down/);
  assert.equal($("feedback-list").children[0].children[0].textContent, "<script>问题</script>");
  assert.equal($("feedback-more").hidden, false);
  await run("refreshFeedback(true)");
  assert.match(requested[1], /before_id=f1/);
  assert.equal($("feedback-more").hidden, true);
  assert.equal($("feedback-list").children.length, 2);
});

test("a later filter response wins over an earlier feedback request", async () => {
  const { $, run, sandbox } = setup();
  let finish, count = 0;
  sandbox.fetch = async () => ++count === 1 ? new Promise(resolve => { finish = resolve; }) : jsonResponse({ items: [], next_cursor: null });
  const pending = run("refreshFeedback()");
  await new Promise(resolve => setImmediate(resolve));
  await run("refreshFeedback()");
  finish(jsonResponse({ items: [{ question: "旧筛选的私有问题", rating: "up" }], next_cursor: null }));
  await pending;
  assert.equal($("feedback-list").children[0].textContent, "当前范围暂无可访问的反馈。");
});

function qualityData() {
  return { case: { id: "case1", run_id: "run1", revision: 1, review_status: "pending", sample_status: "draft", export_blocked_reason: "not_approved" },
    review: { review_status: "pending", sample_status: "draft", review_reason: "新建审核", required_facts: [], forbidden_claims: [], evidence: [] },
    source: { question: "<script>问题</script>", retrieval_question: "独立问题", response: { answer: "旧答案<script>" },
      feedback: { comment: "遗漏条件", allow_dataset_export: true }, snapshot: { context: { items: [
        { citation_id: "1", document_name: "制度<script>", section_path: "适用范围", document_version: 1, content: "必须核对例外条件<script>" }] } } },
    history: [], next_history_before: null };
}
function admin(run) { run('state.bases = [{id:"kb1", permission:"admin"}]; state.kb = state.bases[0]; updateControls()'); }

test("feedback export consent is separate and is cleared when sharing is withdrawn", async () => {
  const { $, run, sandbox } = setup();
  let submitted;
  sandbox.fetch = async (url, options = {}) => {
    if (options.method === "PUT") { submitted = JSON.parse(options.body); return jsonResponse({}); }
    return jsonResponse({ feedback: { share_with_admins: true, allow_dataset_export: true } });
  };
  run('renderAnswer(message("assistant", ""), {answer:"a",run_id:"run1"})');
  const controls = $("answer-area").children.at(-1).querySelector(".answer-feedback");
  await controls.children[0].click();
  const form = controls.children[0], sharing = form.children[3].children[0], exporting = form.children[4].children[0];
  assert.equal(exporting.checked, true);
  sharing.checked = false; sharing.listeners.change();
  assert.equal(exporting.checked, false); assert.equal(exporting.disabled, true);
  await form.listeners.submit({ preventDefault() {} });
  assert.equal(submitted.allow_dataset_export, false); assert.equal(submitted.share_with_admins, false);
});

test("quality queue requires administrator capability and uses current KB and status filters", async () => {
  const { $, run, sandbox } = setup();
  run("updateControls()"); assert.equal($("quality-nav").disabled, true);
  admin(run); assert.equal($("quality-nav").disabled, false);
  const urls = []; $("quality-status").value = "pending";
  sandbox.fetch = async url => { urls.push(url); return jsonResponse({ items: [], next_cursor: null }); };
  await run("qualityWorkspace.refresh()");
  assert.match(urls[0], /knowledge_base_id=kb1/); assert.match(urls[0], /review_status=pending/);
});

test("review form submits explicit criteria, exact quote and the revision it loaded", async () => {
  const { $, run, sandbox } = setup(); admin(run);
  let submitted;
  sandbox.fetch = async (url, options = {}) => {
    if (options.method === "PUT") { submitted = JSON.parse(options.body); const result = qualityData(); result.case.revision = 2; return jsonResponse(result); }
    if (options.method === "POST") return jsonResponse(qualityData());
    return jsonResponse({ items: [], next_cursor: null });
  };
  await run('qualityWorkspace.open("run1")');
  const form = $("quality-detail").querySelector(".quality-form");
  const field = text => form.children.find(node => node.className === "quality-field" && node.children[0].textContent === text).children[1];
  field("问题审核结论").value = "confirmed"; field("根因").value = "generation"; field("样本状态").value = "approved";
  field("审核说明（必填）").value = "确认遗漏"; field("预期可回答性").value = "true";
  field("参考答案 / 拒答依据").value = "须核对例外条件"; field("必答事实（每行一项，最多32项）").value = "例外条件";
  const evidence = $("quality-detail").querySelector(".quality-evidence");
  evidence.children[3].children[0].checked = true; evidence.children[4].value = "例外条件";
  await form.listeners.submit({ preventDefault() {} });
  assert.equal(submitted.expected_revision, 1); assert.equal(submitted.reference_answer, "须核对例外条件");
  assert.deepEqual(submitted.evidence, [{citation_id:"1",quote:"例外条件"}]);
  assert.equal($("quality-dialog-status").textContent, "已保存审核，新修订已记录。");
});

test("concurrent-review conflict keeps unsaved criteria and allows reload", async () => {
  const { $, run, sandbox } = setup(); admin(run);
  sandbox.fetch = async (url, options = {}) => options.method === "PUT" ? jsonResponse({ detail: "记录已更新，请重新加载" }, 409) : jsonResponse(qualityData());
  await run('qualityWorkspace.open("run1")');
  const form = $("quality-detail").querySelector(".quality-form");
  await form.listeners.submit({ preventDefault() {} });
  assert.equal($("quality-detail").querySelector(".quality-form"), form);
  assert.match(form.children.at(-1).textContent, /重新加载/);
  assert.equal(form.children.find(node => node.type === "submit").disabled, false);
});

test("review data renders as text and late detail after logout is discarded", async () => {
  const { $, run, sandbox } = setup(); admin(run);
  sandbox.fetch = async () => jsonResponse(qualityData());
  await run('qualityWorkspace.open("run1")');
  assert.equal($("quality-detail").querySelector(".quality-source").children[1].textContent, "<script>问题</script>");
  let finish; sandbox.fetch = async () => new Promise(resolve => { finish = resolve; });
  const pending = run('qualityWorkspace.open("run2")'); await new Promise(resolve => setImmediate(resolve));
  run("resetWorkspace()"); finish(jsonResponse(qualityData())); await pending;
  assert.equal($("quality-dialog").open, false); assert.equal($("quality-detail").children.length, 0);
});

test("approved sample selection creates a version and downloads JSONL as text", async () => {
  const { $, run, sandbox } = setup(); admin(run);
  let created;
  const version = { id:"version1", name:"v1", created_at:"2026-10-28T00:00:00Z", current:true, manifest:{sample_count:1} };
  sandbox.fetch = async (url, options = {}) => {
    if (options.method === "POST") { created = JSON.parse(options.body); return jsonResponse(version); }
    if (url.endsWith("/samples")) return { ...jsonResponse({}), text: async () => '{"id":"sample1"}\n' };
    if (url.startsWith("/api/quality/cases")) return jsonResponse({ items: [{...qualityData().case, question:"q", feedback:{}, export_eligible:true}], next_cursor:null });
    return jsonResponse({items:[version]});
  };
  await run("qualityWorkspace.refresh()");
  const choose = $("quality-list").children[0].children.at(-1).children[0]; choose.checked = true; choose.listeners.change();
  assert.equal($("quality-export").disabled, false);
  $("quality-name").value = "已审核v1"; await $("quality-export").click();
  assert.deepEqual(created, {name:"已审核v1",case_ids:["case1"]});
  const download = $("quality-versions").children[0].children.find(node => node.textContent === "下载 JSONL");
  await download.click();
  assert.equal(await sandbox.downloadedBlob.text(), '{"id":"sample1"}\n');
  assert.equal(sandbox.document.body.children.at(-1).download, "feedback-regression-version1.jsonl");
});

test("evaluation submission needs explicit consent and sends numeric budgets", async () => {
  const { $, run, sandbox } = setup(); admin(run);
  let submitted = null;
  sandbox.fetch = async (url, options = {}) => {
    if (options.method === "POST") { submitted = JSON.parse(options.body); return jsonResponse({id:"job1"}); }
    return jsonResponse({items:[]});
  };
  $("evaluation-fixed").value = "fixed"; $("evaluation-feedback").value = "feedback";
  for (const [id,value] of [["evaluation-max-cases","40"],["evaluation-max-calls","200"],["evaluation-max-tokens","1000000"],["evaluation-max-seconds","600"]]) $(id).value=value;
  await $("evaluation-form").listeners.submit({preventDefault(){}}); assert.equal(submitted,null);
  $("evaluation-consent").checked=true;$("evaluation-consent").listeners.change();
  await $("evaluation-form").listeners.submit({preventDefault(){}});
  assert.equal(submitted.allow_model_calls,true);assert.equal(submitted.max_model_calls,200);assert.equal(submitted.max_tokens,1000000);
  assert.equal($("evaluation-consent").checked,false);
});

test("evaluation answer review binds the exact returned response and renders as text", async () => {
  const { $,run,sandbox }=setup();admin(run);let review;
  const record={sample:{id:"FB-case1",role:"feedback",question:"<script>问题</script>",reference_answer:"参考条件"},response:{answer:"<img onerror=bad()>"},context:[],proxy_pass:true,response_binding:"f".repeat(64)};
  const job={id:"job1",status:"succeeded",current:true,completed_cases:1,expected_cases:1,summary:{},records:[record]};
  sandbox.fetch=async(url,options={})=>{
    if(options.method==="POST"){review=JSON.parse(options.body);return jsonResponse(job);}
    if(url==="/api/quality/evaluations/job1")return jsonResponse(job);
    return jsonResponse({items:url==="/api/quality/evaluations"?[job]:[]});
  };
  await run("verificationWorkspace.refresh()");
  await $("verification-jobs").children[0].children.find(node=>node.textContent==="查看结果与复核").click();
  const card=$("verification-detail").querySelector(".feedback-card");
  assert.match(card.children[0].textContent,/<script>/);
  const form=card.querySelector(".quality-form");form.children[0].children[1].value="passed";form.children[1].children[1].value="核对条件与引用";
  await form.listeners.submit({preventDefault(){}});
  assert.equal(review.response_binding,"f".repeat(64));assert.equal(review.verdict,"passed");
});

test("improvement creation, verification and closure carry current revisions", async () => {
  const {$,run,sandbox}=setup();admin(run);const actions=[];
  let row={id:"improvement1",case_id:"case1",revision:1,status:"open",description:"修复遗漏",change_ref:"commit:abc",policy:{max_latency_ratio:1.5,max_token_ratio:1.3}};
  sandbox.fetch=async(url,options={})=>{
    if(options.method==="POST"){
      const body=JSON.parse(options.body);actions.push({url,body});
      if(url.endsWith("/verify"))row={...row,revision:2,status:"verified",verification:{baseline_job_id:"baseline",candidate_job_id:"candidate"}};
      if(url.endsWith("/close"))row={...row,revision:3,status:"closed"};
      return jsonResponse(row);
    }
    return jsonResponse({items:[{id:"baseline",status:"succeeded",current:true,created_at:"2026-10-28T00:00:00Z"},{id:"candidate",status:"succeeded",current:true,created_at:"2026-10-28T01:00:00Z"}]});
  };
  await run('verificationWorkspace.createForCase("case1")');
  let form=$("verification-detail").querySelector(".quality-form");
  form.children[0].children[1].value="修复遗漏";form.children[1].children[1].value="commit:abc";
  await form.listeners.submit({preventDefault(){}});
  let controls=$("verification-detail").children.find(node=>node.className==="quality-form"&&node.tag==="section");
  controls.children[0].children[1].value="baseline";controls.children[1].children[1].value="candidate";controls.children[2].children[1].value="已核对两组结果";
  await controls.children.find(node=>node.textContent==="执行发布检查并标记已验证").click();
  controls=$("verification-detail").children.find(node=>node.className==="quality-form"&&node.tag==="section");
  controls.children[2].children[1].value="依据仍有效，关闭问题";
  await controls.children.find(node=>node.textContent==="重新检查依据并关闭问题").click();
  assert.equal(actions[0].body.case_id,"case1");assert.equal(actions[1].body.expected_revision,1);assert.equal(actions[2].body.expected_revision,2);
  assert.match($("verification-detail").children[0].textContent,/已关闭/);
});

test("late improvement dialog response after logout cannot restore private content", async () => {
  const {$,run,sandbox}=setup();admin(run);let finish;
  sandbox.fetch=async()=>new Promise(resolve=>{finish=resolve;});
  const pending=run('verificationWorkspace.createForCase("case1")');await new Promise(resolve=>setImmediate(resolve));
  run("resetWorkspace()");finish(jsonResponse({items:[]}));await pending;
  assert.equal($("verification-dialog").open,false);assert.equal($("verification-detail").children.length,0);
});

function treeText(node) { return [node.textContent, ...node.children.map(treeText)].join(" "); }

test("zero-call evaluation sends hard zero budgets and resets consent on mode changes", async () => {
  const { $, run, sandbox } = setup(); admin(run); let submitted;
  sandbox.fetch = async (url, options={}) => { if(options.method==="POST") submitted=JSON.parse(options.body); return jsonResponse({items:[]}); };
  $("evaluation-fixed").value="fixed"; $("evaluation-feedback").value="feedback";
  $("evaluation-max-cases").value="2"; $("evaluation-max-seconds").value="120";
  $("evaluation-mode").value="zero"; $("evaluation-mode").listeners.change();
  assert.equal($("evaluation-max-calls").disabled,true);assert.equal($("evaluation-consent").checked,false);
  $("evaluation-consent").checked=true; await $("evaluation-form").listeners.submit({preventDefault(){}});
  assert.equal(submitted.allow_model_calls,false);assert.equal(submitted.max_model_calls,0);assert.equal(submitted.max_tokens,0);
  $("evaluation-consent").checked=true;$("evaluation-mode").value="model";$("evaluation-mode").listeners.change();
  assert.equal($("evaluation-consent").checked,false);assert.equal($("evaluation-max-calls").disabled,false);
});

test("document overview filters processing separately and clearing restores the loaded scope", () => {
  const h = setup();
  h.run('state.documents = [{id:"a",file_name:"已发布.pdf",status:"ready",version:1,chunk_count:3,updated_at:"2026-11-16T00:00:00Z",publication:{state:"published"}},{id:"b",file_name:"待索引.pdf",status:"queued",version:1,chunk_count:0,updated_at:"2026-11-16T00:00:00Z",publication:{state:"draft"}}]; renderDocuments()');
  h.$('documents-processing-filter').click();
  assert.match(treeText(h.$('documents-body')), /待索引/);
  assert(!treeText(h.$('documents-body')).includes('已发布.pdf'));
  assert.equal(h.$('documents-total').textContent, 2);
  h.$('documents-published-filter').click();
  assert.equal(h.$('document-processing-filter').value, '');
  assert.match(treeText(h.$('documents-body')), /已发布.pdf/);
  h.$('document-clear-filters').click();
  assert.equal(h.$('documents-body').children.length, 2);
  assert.equal(h.requests.length, 0);
});

test("failed document reads stop loading and expose local recovery without erasing the last loaded list", async () => {
  const h = setup();
  h.run('state.documents = [{id:"old", file_name:"上次加载.pdf"}];');
  h.sandbox.fetch = async () => { throw new Error('offline'); };
  await h.run('refreshDocuments()');
  assert.equal(h.$('documents-retry').hidden, false);
  assert.match(h.$('document-status').textContent, /上次加载结果/);
  assert.equal(h.run('state.loading'), false);
  assert.equal(h.run('state.documents[0].id'), 'old');
  h.sandbox.fetch = async () => jsonResponse({items:[]});
  await h.$('documents-retry').click();
  assert.equal(h.$('documents-retry').hidden, true);
  assert.equal(h.$('document-status').hidden, true);
});

test("failed QA keeps the original editable question and resends the same question on manual retry", async () => {
  const h = setup(); let attempts = 0; const submitted = [];
  h.run('state.conversationId = "c1";');
  h.sandbox.fetch = async (url, options = {}) => {
    if (url === '/api/qa') {
      attempts++; submitted.push(JSON.parse(options.body).question);
      if (attempts === 1) throw new Error('offline');
      return jsonResponse({answer:'完成',answerable:true,citations:[]});
    }
    return jsonResponse({items:[]});
  };
  const original = '  首件检查条件？  ';
  await h.ask(original);
  assert.equal(h.$('question').value, original);
  assert.equal(attempts, 1);
  assert.match(h.$('notice').textContent, /问题已保留/);
  await h.ask(h.$('question').value);
  assert.equal(attempts, 2); assert.equal(submitted[0], submitted[1]);
  assert.equal(h.$('question').value, '');
});

test("wait notices report elapsed time without sending another request and stop after completion", async () => {
  const h = setup(); const timers = []; const cancelled = [];
  h.sandbox.setTimeout = (callback, delay) => { const timer = {callback, delay}; timers.push(timer); return timer; };
  h.sandbox.clearTimeout = timer => cancelled.push(timer);
  h.run('state.conversationId = "c1";');
  let release, started; const ready = new Promise(resolve => { started = resolve; }); let calls = 0;
  h.sandbox.fetch = async url => {
    if (url === '/api/qa') { calls++; started(); await new Promise(resolve => { release = resolve; }); return jsonResponse({answer:'最终回答',answerable:true,citations:[]}); }
    return jsonResponse({items:[]});
  };
  const pending = h.ask('问题'); await ready;
  const timer = timers.find(item => item.delay === 15000); timer.callback();
  assert.match(treeText(h.$('answer-area')), /已等待/); assert.equal(calls, 1);
  release(); await pending;
  assert.match(treeText(h.$('answer-area')), /最终回答/);
  assert(cancelled.includes(timers.at(-1)));
  timer.callback(); assert(!treeText(h.$('answer-area')).includes('已等待'));
});

test("management navigation follows the selected library permission and remains grouped on verification", async () => {
  const h = setup(); h.run('updateControls()');
  assert.equal(h.$('quality-nav').hidden, true);
  admin(h.run); await h.run('setTab("verification")');
  assert.equal(h.$('quality-nav').hidden, false);
  assert.equal(h.$('quality-subnav').hidden, false);
  await h.run('setTab("feedback")'); assert.equal(h.$('quality-subnav').hidden, true);
  h.run('state.kb.permission = "viewer"; updateControls()');
  assert.equal(h.$('quality-nav').hidden, true);
});

test("quality list read failure replaces the loading placeholder with actionable local text", async () => {
  const h = setup(); admin(h.run);
  h.sandbox.fetch = async () => { throw new Error('offline'); };
  await h.run('qualityWorkspace.refresh()');
  assert.match(treeText(h.$('quality-list')), /审核列表加载失败/);
  assert(!treeText(h.$('quality-list')).includes('正在加载'));
});

test("verification read failure is explicit and permission loss prevents additional reads", async () => {
  const h = setup(); admin(h.run); let calls = 0;
  h.sandbox.fetch = async () => { calls++; throw new Error('offline'); };
  await h.run('verificationWorkspace.refresh()');
  assert.equal(h.$('verification-status').hidden, false);
  assert.match(h.$('verification-status').textContent, /上次加载结果/);
  const previous = calls;
  h.run('state.kb.permission="viewer"; updateControls()');
  await h.run('verificationWorkspace.refresh()'); assert.equal(calls, previous);
  h.run('resetWorkspace()'); assert.equal(h.$('verification-status').hidden, true);
});

test("answer completion cancels the wait notice before a slow conversation list refresh", async () => {
  const h = setup(); const timers = [], cancelled = [];
  h.sandbox.setTimeout = (callback, delay) => { const timer = {callback, delay}; timers.push(timer); return timer; };
  h.sandbox.clearTimeout = timer => cancelled.push(timer);
  h.run('state.conversationId="c1"'); let release, started;
  const ready = new Promise(resolve => { started = resolve; });
  h.sandbox.fetch = async url => {
    if (url === '/api/qa') return jsonResponse({answer:'已完成回答',answerable:true,citations:[]});
    started(); await new Promise(resolve => { release=resolve; }); return jsonResponse({items:[]});
  };
  const pending = h.ask('问题'); await ready;
  assert.match(treeText(h.$('answer-area')), /已完成回答/);
  assert(cancelled.includes(timers.find(item=>item.delay===15000)));
  release(); await pending;
});


test("retired workflows are absent from the generic workbench", () => {
  const markup = fs.readFileSync(path.join(__dirname, "../backend/app/static/index.html"), "utf8");
  for (const tab of ["qa", "documents", "quality"]) {
    assert.match(markup, new RegExp('<button class="nav-item[^"]*" data-tab="' + tab + '"'));
  }
  assert.match(markup, /id="quality-nav"/);
  assert.doesNotMatch(markup, /data-tab="guidance"|id="manufacturing-panel"|id="openmes-execution"/);
});
