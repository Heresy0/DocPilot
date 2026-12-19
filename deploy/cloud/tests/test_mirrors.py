"""Offline validation of mirror locks, GHCR copy, and local Docker pull checks."""
import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mirrors


class MirrorChecks(unittest.TestCase):
    def setUp(self):
        self.image = mirrors.images()["caddy"]

    def test_approved_origins_and_destinations(self):
        images = mirrors.images()
        self.assertEqual(len(images), 11)
        self.assertEqual(len({x.target for x in images.values()}), 11)
        for name, img in images.items():
            self.assertTrue(img.target.startswith("ghcr.io/heresy0/docpilot-mirror-" + name + "@sha256:"))
            self.assertTrue(img.tag.endswith("-amd64-" + img.amd64[7:23]))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "lock.json"
            original = json.loads(mirrors.LOCK.read_text())
            for key, bad in (("source", self.image.source.replace("docker.io", "untrusted.invalid")),
                             ("source", "docker.io/library/caddy:latest"), ("amd64", "latest"),
                             ("config", "sha256:" + "0" * 63), ("amd64", None)):
                data = copy.deepcopy(original)
                data["caddy"][key] = bad
                path.write_text(json.dumps(data))
                with self.assertRaises(mirrors.MirrorError):
                    mirrors.images(path)
            for raw in ('{"x":1,"x":2}', '{}'):
                path.write_text(raw)
                with self.assertRaises(mirrors.MirrorError):
                    mirrors.images(path)

    def test_raw_bytes_are_verified_before_parsing(self):
        raw = b'{"schemaVersion":2}'
        ref = "repository@sha256:" + hashlib.sha256(raw).hexdigest()
        with patch("mirrors.command", return_value=raw):
            self.assertEqual(mirrors.manifest(ref)["schemaVersion"], 2)
        with patch("mirrors.command", return_value=raw + b" "), self.assertRaises(mirrors.MirrorError):
            mirrors.manifest(ref)

    def test_wrong_platform_or_config_never_copied(self):
        descriptor = {"platform": {"os": "linux", "architecture": "amd64"}, "digest": self.image.amd64}
        for items in ([], [descriptor, descriptor], [{**descriptor, "digest": self.image.config}],
                      [{**descriptor, "platform": {"os": "linux", "architecture": "arm64"}}], [descriptor]):
            with patch("mirrors.manifest", side_effect=[{"manifests": items}, {"config": {"digest": "wrong"}}]), \
                    patch("mirrors.command") as command, self.assertRaises(mirrors.MirrorError):
                self.image.sync()
            command.assert_not_called()

    def test_copy_by_digest_and_never_replace(self):
        img = self.image
        with patch.object(mirrors.Image, "verify_source"), patch.object(mirrors.Image, "verify_target") as verify:
            with patch("mirrors.command", side_effect=[mirrors.MirrorError("missing"), b"", img.amd64.encode()]) as run:
                img.sync()
                self.assertEqual(run.call_args_list[1].args,
                                 ("crane", "copy", "--no-clobber", "--jobs", "2", img.repo + "@" + img.amd64, img.tag))
            with patch("mirrors.command", return_value=img.amd64.encode()) as run:
                img.sync()
                run.assert_called_once_with("crane", "digest", img.tag)
            with patch("mirrors.command", return_value=img.config.encode()) as run, self.assertRaises(mirrors.MirrorError):
                img.sync()
            run.assert_called_once_with("crane", "digest", img.tag)
            self.assertEqual(verify.call_count, 2)

    def test_docker_classic_and_containerd(self):
        img = self.image
        env = {"DOCKER_CONFIG": "/run/isolated"}
        for identity in (img.config, img.amd64):
            inspect = f'linux/amd64 {identity} ["{img.target}"]'.encode()
            with patch("mirrors.command", side_effect=[b"", inspect]) as run:
                img.pull(env)
                self.assertEqual(run.call_args_list[0].args, ("docker", "pull", "--platform", "linux/amd64", img.target))
                self.assertTrue(all(c.kwargs["env"] is env for c in run.call_args_list))
        for bad in (f'linux/arm64 {img.config} ["{img.target}"]', f'linux/amd64 {img.amd64} []',
                    f'linux/amd64 invalid ["{img.target}"]'):
            with patch("mirrors.command", return_value=bad.encode()), self.assertRaises(mirrors.MirrorError):
                img.verify_local()

    def test_registry_error_masks_signed_urls(self):
        output = subprocess.CompletedProcess([], 1, b"", b"denied https://example.test/download?signature=secret")
        with patch("mirrors.subprocess.run", return_value=output), self.assertRaises(mirrors.MirrorError) as ctx:
            mirrors.command("crane", "copy", "in", "out")
        self.assertIn("denied", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))
