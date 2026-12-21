"""Offline gates and fault injection. Compose config never starts or inspects a daemon."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup
import metrics
import mirrors
import ops
import release
import stack


def candidate(letter):
    return stack.manifest(letter*40, "sha256:"+letter*64, "sha256:"+"1"*64, *(["sha256:"+"d"*64]*3))


@unittest.skipUnless(os.name == "posix", "Linux backup paths")
class BackupSpace(unittest.TestCase):
    gib = 1024**3

    def disk(self, free):
        return SimpleNamespace(total=40*self.gib, free=free*self.gib)

    def test_same_disk_accounts_for_both_copies_then_actual_archive(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            repo = root / "repo"
            repo.mkdir()
            # 40 GiB filesystem, 6 GiB reserve, 5 GiB each for staging and snapshot.
            with patch.object(backup.shutil, "disk_usage", return_value=self.disk(15)):
                with self.assertRaisesRegex(stack.Failure, "reserve"):
                    backup.check_space(root, str(repo), 4*self.gib)
                backup.check_space(root, "local:" + str(repo), 4*self.gib, staged=True)
                with self.assertRaisesRegex(stack.Failure, "reserve"):
                    backup.check_space(root, str(repo), 8*self.gib, staged=True)
            with patch.object(backup.shutil, "disk_usage", return_value=self.disk(17)):
                backup.check_space(root, str(repo), 4*self.gib)

    def test_separate_disk_checks_each_location(self):
        with tempfile.TemporaryDirectory() as name:
            root = Mock()
            root.stat.return_value.st_dev = Path(name).stat().st_dev + 1
            with patch.object(backup.shutil, "disk_usage", side_effect=[self.disk(12), self.disk(7)]):
                backup.check_space(root, name, 4*self.gib)
            with patch.object(backup.shutil, "disk_usage", side_effect=[self.disk(12), self.disk(5)]):
                with self.assertRaisesRegex(stack.Failure, "staging"):
                    backup.check_space(root, name, 4*self.gib)
            with patch.object(backup.shutil, "disk_usage", return_value=self.disk(10)):
                with self.assertRaisesRegex(stack.Failure, "reserve"):
                    backup.check_space(root, name, 4*self.gib)

    def test_remote_repo_only_needs_staging_and_local_paths_must_be_absolute(self):
        with patch.object(backup.shutil, "disk_usage", return_value=self.disk(7)):
            backup.check_space(Path("/"), "s3:example.invalid/repo", 4*self.gib)
            with self.assertRaisesRegex(stack.Failure, "staging"):
                backup.check_space(Path("/"), "s3:example.invalid/repo", 6*self.gib)
            for name in ("local:repo", "repo"):
                with self.assertRaisesRegex(stack.Failure, "absolute"):
                    backup.check_space(Path("/"), name, 1)


class Inputs(unittest.TestCase):
    def setUp(self):
        self.payload = dict(actor="operator", target="app.example.test", release=candidate("a"),
                            token="x"*36)

    def parse(self):
        return release.read_request(json.dumps(self.payload).encode())

    def test_manifest(self):
        data = self.parse()
        refs = stack.refs(data["release"])
        self.assertEqual(refs["api"], "ghcr.io/heresy0/docpilot-api@sha256:"+"a"*64)
        self.assertNotIn(self.payload["token"], json.dumps(data["release"]))

    def test_fails_closed(self):
        for field, invalid in (("api", "latest"), ("frontend", "sha256:"+"1"*63),
                               ("revision", "f"*40+"\n"), ("version", "v00.1.2"),
                               ("config", "0"*64), ("script", "whoami")):
            with self.subTest(field=field), self.assertRaises(stack.Failure):
                self.payload["release"] = {**candidate("a"), field: invalid}
                self.parse()
        for raw in (b'{"token":"a","token":"b"}', b" " * 8193, b"null"):
            with self.assertRaises(stack.Failure):
                release.read_request(raw)

    def test_bad_credentials(self):
        for key, bad in (("actor", "bad\nactor"), ("token", "invalid"), ("target", "host; command")):
            with self.subTest(key=key), self.assertRaises(stack.Failure):
                release.read_request(json.dumps(dict(self.payload, **{key: bad})).encode())

    def test_command_errors_never_include_environment(self):
        mock = subprocess.CompletedProcess(["docker"], 1, b"", b"private secret")
        with patch("stack.subprocess.run", return_value=mock), self.assertRaises(stack.Failure) as error:
            stack.run("docker", "login", data=b"private secret")
        self.assertNotIn("private", str(error.exception))

    def test_secret_in_stdin_only(self):
        s = stack.Stack(candidate("a"))
        with patch("release.run") as command, patch("release.tempfile.TemporaryDirectory") as folder:
            folder.return_value.__enter__.return_value = "/private"
            release.pull(s, self.payload["actor"], self.payload["token"])
            self.assertEqual(command.call_count, 1 + len(stack.PACKAGES))
            self.assertEqual(command.call_args_list[0].kwargs["data"], self.payload["token"].encode())
            for call in command.call_args_list:
                self.assertNotIn(self.payload["token"], str(call.args))
                self.assertNotIn(self.payload["token"], str(call.kwargs["env"]))

    def test_wrong_target_or_disabled_host_cannot_pull(self):
        with tempfile.TemporaryDirectory() as work, patch("ops.PRIVATE", Path(work)), \
                patch("ops.STATE", Path(work)), patch("ops.pull") as pull, \
                patch.object(stack.Stack, "check", return_value={"DEPLOY_TARGET": "app.example.test"}):
            Path(work, "enabled").write_text("deploy")
            for target in ("other.example.test", "app.example.test"):
                with self.assertRaises(stack.Failure):
                    ops.accept(dict(self.payload, target=target))
            pull.assert_not_called()

    def test_private_infrastructure_only_on_first_install(self):
        s = stack.Stack(self.payload["release"])
        with patch("release.run"), patch("release.tempfile.TemporaryDirectory") as folder, \
                patch.object(mirrors.Image, "pull", autospec=True) as pull:
            folder.return_value.__enter__.return_value = "/run/temporary-login"
            release.pull(s, "operator", "disposable")
            pull.assert_not_called()
            release.pull(s, "operator", "disposable", first=True)
            self.assertEqual([c.args[0] for c in pull.call_args_list], list(s.infrastructure.values()))
            for call in pull.call_args_list:
                self.assertEqual(call.args[1]["DOCKER_CONFIG"], "/run/temporary-login")
                self.assertNotIn("disposable", str(call.args[1]))
            self.assertNotIn("DOCKER_CONFIG", s.env)

    def test_wrong_image_revision(self):
        with patch("release.run", return_value="linux/amd64 " + "b"*40), self.assertRaises(stack.Failure):
            release.image_head(stack.Stack(candidate("a")))

    def test_metrics(self):
        self.assertEqual(metrics.as_bytes("2GiB"), 2*1024**3)
        self.assertEqual(metrics.as_bytes("12.5MiB"), 13107200)


class Configuration(unittest.TestCase):
    def test_merged_cloud_config(self):
        with tempfile.TemporaryDirectory() as folder:
            private, state = Path(folder)/"private", Path(folder)/"state"
            stack.prepare(private, state, "app.example.test", "auth.example.test")
            self.assertTrue((state/"gate/maintenance").is_file())
            realm = json.loads((private/"realm.json").read_text())
            self.assertEqual(realm["sslRequired"], "external")
            self.assertFalse(realm.get("users"))
            self.assertEqual(realm["clients"][0]["attributes"]["pkce.code.challenge.method"], "S256")
            with self.assertRaises(stack.Failure):
                stack.prepare(private, state, "other.example.test", "login.example.test")
            config = private / "cloud.env"
            config.write_text(config.read_text().replace("BAILIAN_WORKSPACE_ID=", "BAILIAN_WORKSPACE_ID=ws-synthetic"))
            if os.name == "posix":
                from bailian import write_key
                write_key(private, "disposable-non-secret")
            else:
                (private / "bailian.key").write_text("disposable-non-secret")
            with patch.dict(os.environ, {"COMPOSE_PROJECT_NAME": "foreign", "CONTRACT_PORT": "8012",
                                         "COMPOSE_PROFILES": "reserved-split", "CONTRACT_IMAGE": "bad"}):
                s = stack.Stack(candidate("a"), private=private, state=state, project="docpilot-config-check")
                s.check()
                model = s.config()
                self.assertEqual({model["services"][k]["image"] for k in stack.INFRA},
                                 {img.source for img in mirrors.images().values()})
            if os.name == "posix":
                prod = stack.Stack(candidate("a"), private=private, state=state)
                prod.check()
                actual = prod.config()
                self.assertEqual({actual["services"][k]["image"] for k in stack.INFRA},
                                 {img.target for img in mirrors.images().values()})
                actual["services"]["edge"]["image"] = mirrors.images()["caddy"].source
                with patch.object(prod, "config", return_value=actual), self.assertRaises(stack.Failure):
                    prod.check()
                with (private/"cloud.env").open("a") as env:
                    env.write("CONTRACT_EMBEDDING_BASE_URL=http://public.example.test/v1\n")
                with self.assertRaises(stack.Failure):
                    prod.check()
            services = model["services"]
            self.assertEqual(services["keycloak"]["command"][0], "start")
            self.assertTrue(services["contract-milvus"]["networks"])
            self.assertNotIn("vector-storage", services["api"]["networks"])
            self.assertFalse(services["api"]["environment"]["CONTRACT_SUMMARY_API_KEY"])
            self.assertNotIn("host.docker.internal", json.dumps(model))
            for name in ("api", "document-worker"):
                spec = services[name]
                self.assertEqual(spec["environment"]["CONTRACT_VECTOR_MODE"], "milvus")
                self.assertNotIn("vector_admin", {x["source"] for x in spec["secrets"]})
            self.assertNotIn("8012", str(services["frontend"].get("ports")))
            services["api"]["ports"] = [{"published": "8000", "target": 8000}]
            with patch.object(s, "config", return_value=model), self.assertRaises(stack.Failure):
                s.check()

    def test_host_filter(self):
        for value in ("http://x.com", "x.com/path", "x.com:443", "invalid", "*.test", "auth.example.test"):
            with self.assertRaises(stack.Failure):
                stack.prepare(None, None, value, "auth.example.test")


@unittest.skipUnless(os.name == "posix", "Linux atomic journal and flock")
class Deployment(unittest.TestCase):
    def setUp(self):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.state = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        (self.state / "gate").mkdir()
        self.old = stack.Stack(candidate("a"), state=self.state, private=self.state)
        self.new = stack.Stack(candidate("b"), state=self.state, private=self.state)
        self.head = "contract0007"
        self.calls = []
        self.repo = ctx.enter_context(patch.object(release, "restic"))
        ctx.enter_context(patch.object(stack.Stack, "check", return_value={}))
        for name in ("quiesce", "snapshot", "resume", "healthy", "up", "once", "schema", "image_head"):
            def effect(s, *args, action=name, **kwargs):
                self.calls.append((action, s.release["revision"][0]))
                if action == "schema":
                    return self.head
                if action == "image_head":
                    return "contract0007"
                if action == "snapshot":
                    return "c"*64
            setattr(self, name, ctx.enter_context(patch.object(release, name, side_effect=effect)))
        release.store(self.old, self.old.release, None, None)

    def record(self):
        return json.loads((self.state/"active.json").read_text())

    def test_deploy_then_rollback(self):
        release.maintain(self.old, self.new)
        self.assertLess(self.calls.index(("snapshot", "a")), self.calls.index(("up", "b")))
        self.assertEqual(self.record()["previous"], self.old.release)
        release.maintain(self.new, self.old, rollback=True)
        self.assertEqual(self.record()["active"], self.old.release)
        self.once.assert_not_called()
        self.assertFalse((self.state/"gate/maintenance").exists())

    def test_failed_candidate(self):
        self.healthy.side_effect = [None, stack.Failure("candidate unhealthy"), None]
        with self.assertRaisesRegex(stack.Failure, "candidate"):
            release.maintain(self.old, self.new)
        self.assertEqual(self.calls[-2:], [("schema", "a"), ("up", "a")])
        self.assertTrue(self.up.call_args.kwargs["replace"])
        self.assertEqual(self.up.call_args.args[0], self.old)
        self.assertEqual(self.record()["active"], self.old.release)
        self.assertFalse((self.state/"transaction.json").exists())

    def test_recovery_failure_keeps_gate_closed(self):
        self.healthy.side_effect = [None, stack.Failure("bad candidate"), stack.Failure("bad rollback")]
        with self.assertRaisesRegex(stack.Failure, "bad rollback"):
            release.maintain(self.old, self.new)
        self.assertTrue((self.state/"gate/maintenance").exists())
        with self.assertRaises(stack.Failure):
            release.gate(self.old, "deploy")

    def test_cold_restore_retries_only_stale_frontend_after_api(self):
        self.up.side_effect = [None, stack.Failure("stale probe"), None]
        with patch.object(release.time, "sleep"):
            self.assertEqual(release.maintain(self.old), "c"*64)
        calls = [c.args[1:] for c in self.up.call_args_list]
        self.assertEqual(calls, [tuple(s for s in stack.APPS if s != "frontend"),
                                 ("frontend",), ("frontend",)])
        self.assertFalse((self.state / "gate/maintenance").exists())
        self.assertFalse((self.state / "transaction.json").exists())
        self.snapshot.assert_called_once()
        self.assertEqual(self.healthy.call_count, 2)

    def test_persistent_frontend_failure_keeps_backup_journal(self):
        self.up.side_effect = [None, stack.Failure("probe"), None, stack.Failure("probe")]
        with patch.object(release.time, "monotonic", side_effect=[0, 50, 55, 110]):
            with self.assertRaisesRegex(stack.Failure, "probe"):
                release.maintain(self.old)
        self.assertTrue((self.state / "gate/maintenance").exists())
        self.assertTrue((self.state / "transaction.json").exists())
        self.snapshot.assert_called_once()

    def test_backup_failure_never_switches(self):
        self.snapshot.side_effect = stack.Failure("snapshot failed")
        with self.assertRaisesRegex(stack.Failure, "snapshot"):
            release.maintain(self.old, self.new)
        self.assertNotIn(("up", "b"), self.calls)
        self.once.assert_not_called()

        self.assertFalse(self.up.call_args.kwargs["replace"])

    def test_offline_repository_does_not_stop_services(self):
        self.repo.side_effect = stack.Failure("repository offline")
        with self.assertRaisesRegex(stack.Failure, "repository offline"):
            release.maintain(self.old, self.new)
        self.quiesce.assert_not_called()
        self.up.assert_not_called()
        self.assertFalse((self.state/"gate/maintenance").exists())

    def test_incompatible_migration(self):
        self.image_head.side_effect = ["contract0007", "contract0008"]
        with self.assertRaisesRegex(stack.Failure, "compatibility"):
            release.maintain(self.old, self.new)
        self.quiesce.assert_not_called()

    def test_compatible_migration_survives_image_rollback(self):
        self.image_head.side_effect = ["contract0007", "contract0008"]
        def migrate(*args):
            self.head = "contract0008"
        self.once.side_effect = migrate
        (self.state/"compatible.json").write_text(json.dumps({
            "from": "contract0007", "to": "contract0008", "revision": "b"*40,
            "prior": "a"*40, "previous_image_tested": True}))
        self.healthy.side_effect = [None, stack.Failure("probe"), None]
        with self.assertRaisesRegex(stack.Failure, "probe"):
            release.maintain(self.old, self.new)
        self.once.assert_called_once_with(self.new, "migrate")
        self.assertEqual(self.record()["active"], self.old.release)
        self.assertEqual(self.record()["schema"], "contract0008")

    def test_lock_and_restore_guards(self):
        with patch.object(ops, "STATE", self.state), ops.exclusive(), self.assertRaises(stack.Failure):
            with ops.exclusive():
                self.fail("Second release acquired lock")
        with self.assertRaises(stack.Failure):
            backup.restore_copy(self.old, "../live", self.state)
        with patch.object(backup, "restic", return_value="[]"), self.assertRaises(stack.Failure):
            backup.restore_copy(self.old, "a"*64, self.state)
