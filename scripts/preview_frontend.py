"""Loopback-only frontend preview using disposable, in-memory demonstration data.

Run: .venv/Scripts/python.exe scripts/preview_frontend.py --port 8788
This script does not import the business application, use its configuration,
connect to databases, call models, or start workers. Restart to reset demo data.
The OIDC-shaped fixture is only for exercising the unchanged browser login flow.
It is not an authentication service and is never mounted by the application.
"""
from __future__ import annotations

import argparse
import base64
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

STATIC = Path(__file__).resolve().parents[1] / "backend/app/static"
ASSETS = {"app.js", "auth.js", "quality.js", "verification.js", "styles.css", "noto-sans-sc-variable.woff2", "FONT-OFL.txt"}
STAMP = "2026-11-16T09:42:16+08:00"
KB = "demo-travel"
BASES = [dict(id=KB, name="差旅与报销", permission="admin"), dict(id="demo-it", name="信息服务", permission="viewer")]
GUIDE = ("出差前应提交差旅申请，填写事由、时间和目的地。\n\n"
         "返程后 10 个工作日内，在费用系统提交报销单，并附审批记录、行程单和发票。"
         "材料不全的，补齐后重新提交。")
DOC_NAMES = ["差旅报销指南.pdf", "费用审批权限.pdf", "发票要求.docx", "报销申请示例.pdf", "旧版差旅报销指南.pdf"]
DOCUMENTS = [dict(id=f"demo-doc-{i+1}", file_name=name, status="ready", version=2 if i == 0 else 1, chunk_count=[18, 26, 12, 8, 16][i], updated_at=STAMP, mime_type="application/pdf" if name.endswith("pdf") else "application/vnd.openxmlformats-officedocument.wordprocessingml.document", publication=dict(state="draft" if i == 3 else "withdrawn" if i == 4 else "published", revision=1), quality=dict(review_required=i == 3)) for i, name in enumerate(DOC_NAMES)]
CITATION = dict(citation_id=1, knowledge_base_id=KB, knowledge_base_name=BASES[0]["name"],
                document_id="demo-doc-1", document_name=DOC_NAMES[0], document_version=2,
                chunk_id="demo-chunk-1", section_path="4.2 报销材料", mime_type="application/pdf", page_start=3, page_end=3)
FEEDBACK = [
    dict(id="demo-feedback-1", run_id="demo-run-1", question="差旅报销需要哪些材料？",
         answer_preview="提交报销单和发票。", rating="down", reason="incomplete",
         comment="请补充审批记录和行程单。", share_with_admins=True, allow_dataset_export=True, created_at=STAMP),
    dict(id="demo-feedback-2", run_id="demo-run-2", question="返程后多久内提交报销单？",
         answer_preview="返程后 10 个工作日内。", rating="up", reason=None,
         comment="期限和原文一致。", share_with_admins=False, allow_dataset_export=False, created_at=STAMP),
]
DATASETS = [dict(id="demo-fixed-v1", name="固定基线样本 · 演示", current=True, manifest=dict(sample_count=12), created_at=STAMP), dict(id="demo-feedback-v1", name="反馈回归样本 · 演示", current=True, manifest=dict(sample_count=4), created_at=STAMP)]
CONVERSATIONS: dict[str, dict] = {}
RUNS: dict[str, dict] = {}
REVIEWS: dict[str, dict] = {}


def answer(question: str) -> dict:
    data = dict(answer="演示回答 · 返程后 10 个工作日内提交报销单，附审批记录、行程单和发票。[1]",
                answerable=True, response_type="answer", citations=[CITATION], timings=dict(total_ms=0),
                snapshot_status="captured", run_id="demo-run-" + uuid4().hex[:8])
    RUNS[data["run_id"]] = dict(question=question, response=data, request_id="preview-only", created_at=STAMP, snapshot_status="captured", retrieval_question=question, snapshot=dict(history=[], context=dict(items=[dict(**CITATION, content=GUIDE)])))
    return data


def review_data(run_id: str) -> dict:
    if run_id not in REVIEWS:
        REVIEWS[run_id] = dict(case=dict(id="demo-case-1", run_id=run_id, revision=1, review_status="pending", sample_status="draft", export_blocked_reason="not_approved"), review=dict(review_status="pending", sample_status="draft", review_reason="演示待审核记录", required_facts=[], forbidden_claims=[], evidence=[]), source=dict(question=FEEDBACK[0]["question"], retrieval_question=FEEDBACK[0]["question"], response=dict(answer=FEEDBACK[0]["answer_preview"]), feedback=FEEDBACK[0], snapshot=dict(history=[], context=dict(items=[dict(**CITATION, content=GUIDE)]))), history=[], next_history_before=None)
    return deepcopy(REVIEWS[run_id])


class PreviewHandler(BaseHTTPRequestHandler):
    def respond(self, value, status=200, mime="application/json; charset=utf-8", headers=None):
        raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        for key, val in {"Content-Type": mime, "Content-Length": str(len(raw)), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Request-ID": "frontend-preview", **(headers or {})}.items(): self.send_header(key, val)
        self.end_headers()
        self.wfile.write(raw)

    def route(self, method):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path
        length = int(self.headers.get("Content-Length", "0"))
        if length > 21 * 1024 * 1024: return self.respond(dict(detail="文件超过预览限制。"), 413)
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw) if raw and "application/json" in self.headers.get("Content-Type", "") else {}
        if path in {"/", "/index.html"} and method == "GET":
            html = (STATIC / "index.html").read_text("utf-8").replace('<body>', '<body><div class="preview-banner">前端预览 · 使用演示数据 · 登录为本地模拟流程 · 不连接业务服务，不调用模型</div>')
            for asset in ("app.js", "styles.css"):
                html = html.replace(f'/ui/assets/{asset}"', f'/ui/assets/{asset}?preview={int((STATIC / asset).stat().st_mtime_ns)}"')
            return self.respond(html.encode(), mime="text/html; charset=utf-8")
        if path == "/health/ready": return self.respond(dict(status="preview"))
        if path.startswith("/ui/assets/") and method == "GET":
            name = path.removeprefix("/ui/assets/")
            if name not in ASSETS: return self.respond(dict(detail="资源不存在"), 404)
            asset = (STATIC / name).read_bytes()
            if name == "app.js":
                source = asset.decode("utf-8")
                for module in ("auth.js", "quality.js", "verification.js"):
                    source = source.replace(f'"./{module}"', f'"./{module}?preview={int((STATIC / module).stat().st_mtime_ns)}"')
                asset = source.encode("utf-8")
            return self.respond(asset, mime=mimetypes.guess_type(name)[0] or "application/octet-stream", headers={"Cache-Control": "public, max-age=3600" if name.endswith(".woff2") else "no-store"})
        if path == "/ui/config":
            return self.respond(dict(issuer=f"http://127.0.0.1:{self.server.server_port}/preview-oidc",
                                     client_id="local-preview-only", max_upload_bytes=20971520, base_path="", workspaces=[]))
        if parsed.path == "/preview-oidc/protocol/openid-connect/auth":
            redirect = query.get("redirect_uri", [""])[0]
            allowed = {f"http://127.0.0.1:{self.server.server_port}/"}
            if redirect not in allowed: return self.respond(dict(detail="仅限本地预览回调"), 400)
            return self.respond(b"", 302, headers={"Location": redirect + "?" + urlencode(dict(code="local-preview", state=query.get("state", [""])[0]))})
        if parsed.path == "/preview-oidc/protocol/openid-connect/token" and method == "POST":
            enc = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
            token = enc(dict(alg="none", typ="JWT")) + "." + enc(dict(exp=int(time.time()) + 3600, sub="demo-user", name="林工（演示）")) + ".preview"
            return self.respond(dict(access_token=token, token_type="Bearer"))
        if not path.startswith("/api/"): return self.respond(dict(detail="预览页面不存在"), 404)
        if not self.headers.get("Authorization", "").startswith("Bearer "): return self.respond(dict(detail="请先进入演示工作空间"), 401)
        if path == "/api/knowledge-bases": return self.respond(dict(items=BASES))
        if path.endswith("/documents") and method == "GET": return self.respond(dict(items=DOCUMENTS))
        if path.endswith("/indexing-jobs"): return self.respond(dict(items=[]))
        if "/documents/" in path and path.endswith("/review"):
            doc = next((d for d in DOCUMENTS if f"/{d['id']}/" in path), None)
            if not doc: return self.respond(dict(detail="演示文档不存在"), 404)
            return self.respond(dict(document=doc, items=[dict(id="demo-chunk-1", index=0, content=GUIDE, metadata=dict(section_path="4.2 报销材料", parser="pdf_native", page_start=3, page_end=3, quality={}, cleaning={}))], next_after=None))
        if "/documents/" in path and path.endswith("/publication") and method == "PUT":
            doc = next((d for d in DOCUMENTS if f"/{d['id']}/" in path), None)
            if not doc: return self.respond(dict(detail="演示文档不存在"), 404)
            doc["publication"] = dict(state=body["state"], revision=doc["publication"]["revision"] + 1)
            return self.respond(doc)
        if "/chunks/" in path: return self.respond(dict(**CITATION, content=GUIDE, quality=dict(review_required=False)))
        if path.endswith("/source"): return self.respond(("演示原文\n\n" + GUIDE).encode(), mime="text/plain; charset=utf-8")
        conversation_roots = {"/api/conversations", *(f"/api/knowledge-bases/{kb['id']}/conversations" for kb in BASES)}
        if path in conversation_roots:
            if method == "POST":
                item = dict(id="demo-conversation-" + uuid4().hex[:8], title="新对话", turn_count=0, turns=[], scope=path)
                CONVERSATIONS[item["id"]] = item
                return self.respond(item, 201)
            return self.respond(dict(items=[row for row in CONVERSATIONS.values() if row["scope"] == path]))
        scope, _, identifier = path.rpartition("/")
        if scope in conversation_roots:
            item = CONVERSATIONS.get(identifier)
            if not item or item["scope"] != scope:
                return self.respond(dict(detail="演示会话不存在"), 404)
            if method == "DELETE":
                del CONVERSATIONS[identifier]
                return self.respond(b"", 204)
            return self.respond(item)
        if path == "/api/qa" and method == "POST":
            conversation = CONVERSATIONS.get(body.get("conversation_id"))
            if body.get("conversation_id") and not conversation:
                return self.respond(dict(detail="演示会话不存在"), 404)
            if conversation:
                expected = f"/api/knowledge-bases/{body['knowledge_base_id']}/conversations" if body.get("knowledge_base_id") else "/api/conversations"
                if conversation["scope"] != expected:
                    return self.respond(dict(detail="演示会话不存在"), 404)
            result = answer(body["question"])
            if conversation:
                conversation["turns"].append(dict(question=body["question"], result=result, run_id=result["run_id"])); conversation.update(title=body["question"][:36], turn_count=len(conversation["turns"]))
            return self.respond(result)
        if "/api/qa/runs/" in path:
            identifier = path.split("/runs/")[1].split("/")[0]
            if path.endswith("/feedback"):
                if method == "GET": return self.respond(dict(feedback=next((x for x in FEEDBACK if x["run_id"] == identifier), None)))
                if method == "PUT":
                    record = dict(id="demo-feedback-"+uuid4().hex[:6], run_id=identifier, question=RUNS.get(identifier, {}).get("question", "演示问题"), answer_preview=RUNS.get(identifier, {}).get("response", {}).get("answer", "演示回答"), **body)
                    FEEDBACK[:] = [f for f in FEEDBACK if f["run_id"] != identifier]; FEEDBACK.append(record)
                    return self.respond(dict(feedback=record))
                if method == "DELETE": FEEDBACK[:] = [f for f in FEEDBACK if f["run_id"] != identifier]; return self.respond(b"", 204)
            return self.respond(RUNS.get(identifier) or dict(question=FEEDBACK[0]["question"], retrieval_question=FEEDBACK[0]["question"], response=dict(answer=FEEDBACK[0]["answer_preview"]), request_id="demo-preview", created_at=STAMP, snapshot_status="captured", snapshot=dict(history=[], context=dict(items=[dict(**CITATION, content=GUIDE)]))))
        if path == "/api/qa/feedback": return self.respond(dict(items=[f for f in FEEDBACK if (not query.get("rating") or f["rating"] == query["rating"][0]) and (query.get("view", ["mine"])[0] != "shared" or f["share_with_admins"])], next_cursor=None))
        if path == "/api/quality/cases":
            if method == "POST": return self.respond(review_data(body["run_id"]))
            items = [dict(id="demo-case-1", run_id=FEEDBACK[0]["run_id"], question=FEEDBACK[0]["question"], review_status="pending", sample_status="draft", export_eligible=False, export_blocked_reason="not_approved", feedback=FEEDBACK[0])]
            return self.respond(dict(items=[x for x in items if not query.get("review_status") or x["review_status"] == query["review_status"][0]], next_cursor=None))
        if path == "/api/quality/datasets": return self.respond(dict(items=DATASETS))
        if path.endswith("/manifest"): return self.respond(dict(name="前端演示样本", sample_count=4))
        if path.endswith("/samples"): return self.respond((json.dumps(dict(question=FEEDBACK[0]["question"], answer=GUIDE), ensure_ascii=False)+"\n").encode(), mime="application/x-ndjson")
        if "/api/quality/runs/" in path: return self.respond(review_data(path.split("/runs/")[1].split("/")[0]))
        if "/api/quality/cases/" in path and method == "PUT":
            data = review_data("demo-run-1"); data["review"] = body; data["case"].update(revision=data["case"]["revision"]+1, review_status=body["review_status"], sample_status=body["sample_status"]); REVIEWS["demo-run-1"] = data
            return self.respond(data)
        if path == "/api/quality/evaluations" and method == "GET": return self.respond(dict(items=[dict(id="demo-evaluation-1", status="succeeded", completed_cases=16, expected_cases=16, current=True)]))
        if path == "/api/quality/evaluations/demo-evaluation-1": return self.respond(dict(id="demo-evaluation-1", status="succeeded", completed_cases=16, expected_cases=16, current=True, summary=dict(note="界面演示数据，不是本项目评测成绩", passed=14, total=16), records=[]))
        if path == "/api/quality/improvements": return self.respond(dict(items=[]))
        return self.respond(dict(detail="此操作未配置演示数据。预览不会启动模型、索引或评测任务。"), 409)

    def do_GET(self): self.route("GET")
    def do_POST(self): self.route("POST")
    def do_PUT(self): self.route("PUT")
    def do_DELETE(self): self.route("DELETE")
    def log_message(self, *args): pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8788)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), PreviewHandler)
    print(f"Local: http://127.0.0.1:{args.port}/ — disposable demo data only", flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
