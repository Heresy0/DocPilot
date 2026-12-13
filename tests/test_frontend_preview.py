"""The disposable knowledge preview serves real assets and only local fixtures."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from threading import Thread

from scripts import preview_frontend as preview


def test_preview_assets_and_conversation_scope(monkeypatch):
    monkeypatch.setattr(preview, "CONVERSATIONS", {})
    monkeypatch.setattr(preview, "RUNS", {})
    with ThreadingHTTPServer(("127.0.0.1", 0), preview.PreviewHandler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def request(path, body=None, *, status=200, raw=False):
            client = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
            try:
                client.request("GET" if body is None else "POST", path, json.dumps(body) if body is not None else None,
                               {"Authorization": "Bearer preview", "Content-Type": "application/json"})
                response = client.getresponse()
                assert response.status == status
                content = response.read()
                return content if raw else json.loads(content)
            finally:
                client.close()

        try:
            assert request("/ui/config")["workspaces"] == []
            assert request("/", raw=True)
            for name in preview.ASSETS:
                assert request("/ui/assets/" + name, raw=True)
            request("/ui/assets/openmes.js", status=404)
            for prefix in ("/erp/", "/mes/"):
                request(prefix, status=404)
            kb = request("/api/knowledge-bases")["items"][0]["id"]
            path = f"/api/knowledge-bases/{kb}/conversations"
            cid = request(path, {}, status=201)["id"]
            assert not request("/api/conversations")["items"]
            request(f"/api/conversations/{cid}", status=404)
            question = {"question": "差旅报销期限？", "conversation_id": cid}
            request("/api/qa", question, status=404)
            result = request("/api/qa", dict(question, knowledge_base_id=kb))
            assert result["citations"][0]["knowledge_base_id"] == kb
            assert request(f"{path}/{cid}")["turn_count"] == 1
        finally:
            server.shutdown()
            worker.join(timeout=4)
