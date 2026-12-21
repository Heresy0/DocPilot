"""Offline credential migration, failure handling and rendered-stack invariants."""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bailian
import stack


@unittest.skipUnless(os.name == "posix", "Linux permission bits and Compose bind paths")
class CredentialTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.private, self.state = Path(root.name) / "private", Path(root.name) / "state"
        stack.prepare(self.private, self.state, ssh_host="192.0.2.18")
        self.env = self.private / "cloud.env"
        self.path = self.private / "bailian.key"
        self.old, self.new = "synthetic-previous-secret", "synthetic-next-secret"
        self.env.write_text(self.env.read_text().replace("BAILIAN_WORKSPACE_ID=\n",
            "CONTRACT_EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1\n"
            "CONTRACT_EMBEDDING_MODEL=text-embedding-v4\nCONTRACT_EMBEDDING_API_KEY=" + self.old + "\n"))
        self.workspace = "ws-synthetic"
        self.app = stack.Stack(stack.manifest("c"*40, "sha256:"+"a"*64, "sha256:"+"b"*64, *(["sha256:"+"d"*64]*3)),
                               private=self.private, state=self.state)
        self.journal = self.state / "transaction.json"
        self.gate = self.state / "gate/maintenance"

    def install(self):
        bailian.configure(self.private, self.state, self.workspace, migrate=True)

    def test_explicit_migration_and_missing_credentials(self):
        original = self.env.read_text()
        with self.assertRaises(stack.Failure):
            bailian.configure(self.private, self.state, self.workspace)
        for bad in ("", "trial", "ws-a.example", "ws-b/evil", "ws-test\nBAD=1", "ws-invalid-"):
            with self.assertRaises(stack.Failure):
                bailian.configure(self.private, self.state, bad, migrate=True)
        self.assertEqual(self.env.read_text(), original)
        self.assertFalse(self.path.exists())
        self.install()
        self.assertEqual(stack.read_key(self.private), self.old)
        self.assertNotIn(self.old, self.env.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o440)
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.gate.exists())
        self.assertFalse((self.private / "enabled").exists())
        with self.assertRaises(stack.Failure):
            self.install()
        self.app.check()
        self.path.chmod(0o444)
        with self.assertRaises(stack.Failure):
            self.app.check()
        self.path.unlink()
        with self.assertRaises(stack.Failure):
            self.app.check()

    def test_interrupted_migration(self):
        with patch("bailian.atomic", side_effect=OSError), self.assertRaises(OSError):
            self.install()
        self.assertEqual(stack.read_key(self.private), self.old)
        self.install()
        self.assertNotIn(self.old, self.env.read_text())

    def test_rendered_credentials_and_paths(self):
        self.install()
        model = self.app.config()
        self.assertNotIn(self.old, json.dumps(model))
        for svc, field, value in [
            ("api", "CONTRACT_RERANK_API_KEY", "some plaintext"),
            ("api", "CONTRACT_RERANK_URL", "https://ws-other.cn-beijing.maas.aliyuncs.com/compatible-api/v1/reranks"),
            ("api", "CONTRACT_RERANK_MODEL", "other"),
            ("api", "CONTRACT_QWEN_BASE_URL", "https://ws-synthetic.cn-beijing.maas.aliyuncs.com.example/v1"),
            ("api", "CONTRACT_QWEN_API_KEY_FILE", "/tmp/other"),
            ("api", "CONTRACT_SUMMARY_MODEL", "unapproved"),
            ("document-worker", "CONTRACT_WORKER_MODEL_METRICS", "0"),
            ("document-worker", "CONTRACT_OCR_ENABLED", "false"),
            ("document-worker", "CONTRACT_EMBEDDING_MODEL", "other"),
        ]:
            changed = copy.deepcopy(model)
            changed["services"][svc]["environment"][field] = value
            with self.subTest(field=field), patch.object(self.app, "config", return_value=changed), \
                    self.assertRaises(stack.Failure):
                self.app.check()
        for svc in ("frontend", "vector-init", "contract-prometheus"):
            changed = copy.deepcopy(model)
            changed["services"][svc].setdefault("secrets", []).append({"source": "bailian"})
            with patch.object(self.app, "config", return_value=changed), self.assertRaises(stack.Failure):
                self.app.check()

    def test_offline_rotation_no_network_or_restart(self):
        self.install()
        with patch("bailian.prompt", return_value=self.new), patch("bailian.up") as up:
            bailian.rotate(self.private, self.state)
        self.assertEqual(stack.read_key(self.private), self.new)
        up.assert_not_called()

    def test_active_rotation_and_recovery(self):
        self.install()
        self.gate.unlink()
        self.app.compose = Mock()
        with patch("bailian.prompt", return_value=self.new), patch("bailian.drained"), \
                patch("bailian.up") as up, patch("bailian.healthy") as healthy:
            healthy.side_effect = [None, stack.Failure("probe failed"), None]
            with self.assertRaises(stack.Failure):
                bailian.rotate(self.private, self.state, self.app)
            self.assertEqual(stack.read_key(self.private), self.old)
            self.assertFalse(self.journal.exists())
            self.assertFalse(self.gate.exists())
            self.assertEqual(up.call_count, 2)
            healthy.side_effect = None
            bailian.rotate(self.private, self.state, self.app)
            self.assertEqual(stack.read_key(self.private), self.new)
            up.assert_called_with(self.app, "document-worker", "api", replace=True)

    def test_drain_timeout_does_not_stop_the_worker(self):
        self.install()
        self.gate.unlink()
        self.app.compose = Mock()
        with patch("bailian.prompt", return_value=self.new), patch("bailian.retry", side_effect=stack.Failure("busy")), \
                patch("bailian.up") as up, patch("bailian.healthy"), self.assertRaises(stack.Failure):
            bailian.rotate(self.private, self.state, self.app)
        self.app.compose.assert_called_once_with("stop", "-t", "90", "api")
        up.assert_called_once_with(self.app, "api")
        self.assertEqual(stack.read_key(self.private), self.old)
        self.assertFalse(self.gate.exists())

    def test_failed_recovery_preserves_maintenance(self):
        self.install()
        self.gate.unlink()
        self.app.compose = Mock()
        with patch("bailian.prompt", return_value=self.new), patch("bailian.drained"), \
                patch("bailian.up", side_effect=stack.Failure("unhealthy")), patch("bailian.healthy"), \
                self.assertRaises(stack.Failure):
            bailian.rotate(self.private, self.state, self.app)
        self.assertEqual(stack.read_key(self.private), self.old)
        self.assertTrue(self.gate.exists())
        self.assertNotIn(self.old, self.journal.read_text())
        self.assertNotIn(self.new, self.journal.read_text())
