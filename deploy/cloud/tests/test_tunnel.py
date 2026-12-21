"""Offline safety checks for loopback-only ingress and first provisioning."""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bailian
import release
import stack


class Tunnel(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.private = Path(folder.name) / "private"
        self.state = Path(folder.name) / "state"
        self.target = "192.0.2.18"
        self.release = stack.manifest("c"*40, "sha256:"+"a"*64, "sha256:"+"b"*64, *(["sha256:"+"d"*64]*3))
        stack.prepare(self.private, self.state, ssh_host=self.target)
        self.env = self.private / "cloud.env"

    def cloud(self):
        return stack.Stack(self.release, private=self.private, state=self.state,
                           project=stack.PROJECT if os.name == "posix" else "tunnel-check")

    def test_fresh_empty_state(self):
        self.assertEqual((self.private / "ingress").read_text().strip(), "ssh")
        self.assertTrue((self.state / "gate/maintenance").exists())
        self.assertFalse((self.private / "enabled").exists())
        self.assertFalse((self.state / "active.json").exists())
        realm = json.loads((self.private / "realm.json").read_text())
        self.assertFalse(realm.get("users"))
        self.assertEqual(realm["sslRequired"], "external")
        self.assertEqual(realm["clients"][0]["redirectUris"], ["${CONTRACT_BROWSER_ORIGIN}/"])
        self.assertNotIn("CONTRACT_EMBEDDING_API_KEY", self.env.read_text())
        self.assertFalse((self.private / "bailian.key").exists())
        with self.assertRaises(stack.Failure):
            self.cloud().check()
        with self.assertRaises(stack.Failure):
            stack.prepare(self.private, self.state, ssh_host=self.target)
        for bad in ("", "127.0.0.1", "0.0.0.0", "::1", "user@host", "192.0.2.1:22", "169.254.1.1"):
            with self.assertRaises(stack.Failure):
                stack.prepare(None, None, ssh_host=bad)

    def test_ingress_fail_closed(self):
        marker = self.private / "ingress"
        for value in ("", "unknown", "ssh\nhttps"):
            marker.write_text(value)
            with patch("stack.run") as run, self.assertRaises(stack.Failure):
                self.cloud().compose("up")
            run.assert_not_called()
        marker.unlink()
        with self.assertRaises(stack.Failure):
            self.cloud().config()

    def test_tunnel_config(self):
        self.env.write_text(self.env.read_text().replace("BAILIAN_WORKSPACE_ID=", "BAILIAN_WORKSPACE_ID=ws-synthetic"))
        if os.name == "posix":
            bailian.write_key(self.private, "synthetic-model-key")
        else:
            (self.private / "bailian.key").write_text("synthetic-model-key")
        with patch.dict(os.environ, {"COMPOSE_PROFILES": "reserved-split", "COMPOSE_FILE": "other.yaml",
                                    "APP_HOST": "other.example", "CONTRACT_BROWSER_ORIGIN": "https://outside.test"}):
            svc = self.cloud()
            edge = svc.check()
            model = svc.config()
        self.assertEqual(edge["DEPLOY_TARGET"], self.target)
        self.assertEqual(edge["ACCESS_MODE"], "ssh")
        dashboard = model["services"]["contract-grafana"]
        self.assertEqual(int(dashboard["mem_limit"]), 768 * 1024**2)
        self.assertEqual(int(dashboard["memswap_limit"]), 768 * 1024**2)
        self.assertIn("/api/health", dashboard["healthcheck"]["test"][-1])
        self.assertEqual({(n, p["host_ip"], int(p["published"]), p["target"])
                          for n, s in model["services"].items() for p in s.get("ports", [])},
                         {("edge", "127.0.0.1", 18112, 18112), ("contract-grafana", "127.0.0.1", 8312, 3000)})
        services = model["services"]
        self.assertEqual(services["keycloak"]["environment"]["KC_HOSTNAME"], stack.TUNNEL_ORIGIN)
        self.assertEqual(services["api"]["environment"]["CONTRACT_OIDC_ISSUER"],
                         stack.TUNNEL_ORIGIN + "/realms/contracts")
        self.assertEqual(services["api"]["environment"]["CONTRACT_EMBEDDING_MODEL"], "text-embedding-v4")
        self.assertEqual(services["document-worker"]["environment"]["CONTRACT_EMBEDDING_BASE_URL"],
                         "https://ws-synthetic.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
        self.assertNotIn("synthetic-model-key", json.dumps(model))
        self.assertEqual({n for n, spec in services.items() if any(
            k["source"] == "bailian" for k in spec.get("secrets", []))}, {"api", "document-worker"})
        self.assertEqual(services["api"]["environment"]["CONTRACT_RERANK_URL"],
                         "https://ws-synthetic.cn-beijing.maas.aliyuncs.com/compatible-api/v1/reranks")
        for name, key, bad in [("edge", "ACCESS_MODE", "https"), ("edge", "DEPLOY_TARGET", "127.0.0.1"),
                               ("frontend", "CONTRACT_OIDC_ISSUER", "https://other.test"),
                               ("keycloak", "CONTRACT_BROWSER_ORIGIN", "http://127.0.0.1:8012")]:
            changed = copy.deepcopy(model)
            changed["services"][name]["environment"][key] = bad
            with patch.object(svc, "config", return_value=changed), self.assertRaises(stack.Failure):
                svc.check()
        if os.name == "posix":
            for url in ("https://example.com/compatible-mode/v1", "http://dashscope.aliyuncs.com/compatible-mode/v1",
                        "https://a.cn-beijing.maas.aliyuncs.com.example/compatible-mode/v1"):
                changed = copy.deepcopy(model)
                for name in ("api", "document-worker", "vector-init"):
                    changed["services"][name]["environment"]["CONTRACT_EMBEDDING_BASE_URL"] = url
                with patch.object(svc, "config", return_value=changed), self.assertRaises(stack.Failure):
                    svc.check()
        services["edge"]["ports"][0]["host_ip"] = "0.0.0.0"
        with patch.object(svc, "config", return_value=model), self.assertRaises(stack.Failure):
            svc.check()

    @unittest.skipUnless(os.name == "posix", "Mode bits are checked on the Linux host")
    def test_interactive_secret_only_before_enabling(self):
        def provision():
            bailian.configure(self.private, self.state, "ws-synthetic")

        with patch("bailian.sys.stdin.isatty", return_value=True), patch("bailian.getpass.getpass") as ask:
            gate = self.private / "enabled"
            gate.write_text("deploy")
            with self.assertRaises(stack.Failure):
                provision()
            ask.assert_not_called()
            gate.unlink()
            ask.return_value = "bad\nEXTRA=unsafe"
            with self.assertRaises(stack.Failure):
                provision()
            ask.return_value = "unit-test-only-credential"
            provision()
            self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(ask.return_value, self.env.read_text())
            self.assertEqual(stack.read_key(self.private), ask.return_value)
            with self.assertRaises(stack.Failure):
                provision()

    def test_host_checks_never_follow_redirects(self):
        issuer = stack.TUNNEL_ORIGIN + "/realms/contracts"
        endpoints = {k: issuer + "/protocol/openid-connect/" + v for k, v in
                     (("authorization_endpoint", "auth"), ("token_endpoint", "token"), ("jwks_uri", "certs"))}
        outputs = ["<html>", '{"status":"ready"}', json.dumps({"issuer": issuer}),
                   json.dumps({"issuer": issuer, **endpoints})]
        with patch("release.run", side_effect=outputs) as run:
            release.verify_entry({"ACCESS_MODE": "ssh"})
            for call in run.call_args_list:
                self.assertTrue(call.args[-1].startswith(stack.TUNNEL_ORIGIN + "/"))
                self.assertNotIn("--location", call.args)
                self.assertNotIn("--insecure", call.args)
        endpoints["token_endpoint"] = "https://outside.test/"
        outputs[-1] = json.dumps({"issuer": issuer, **endpoints})
        with patch("release.run", side_effect=outputs), self.assertRaises(stack.Failure):
            release.verify_entry({"ACCESS_MODE": "ssh"})
