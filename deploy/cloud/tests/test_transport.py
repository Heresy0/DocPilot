"""Run the real Actions entry points against synthetic, offline GitHub and SSH commands."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release import read_request
from stack import ROOT


@unittest.skipUnless(os.name == "posix", "Linux runner")
class Transport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.env = dict(PATH=f'{self.folder}:' + os.environ['PATH'], TMPDIR=temp.name,
                        LD_LIBRARY_PATH=os.environ.get('LD_LIBRARY_PATH', ''),
                        GITHUB_REF="refs/heads/release/docpilot", GITHUB_REPOSITORY="Heresy0/DocPilot",
                        GITHUB_SHA="d"*40, GH_TOKEN="not-a-credential-"+"a"*32, GITHUB_ACTOR="reviewer",
                        UPLOADS_DIGEST="sha256:"+"d"*64, IMPORTER_DIGEST="sha256:"+"e"*64,
                        RELAY_DIGEST="sha256:"+"f"*64, API_DIGEST="sha256:"+"a"*64, FRONTEND_DIGEST="sha256:"+"b"*64,
                        APP_HOST="app.example.test", SSH_HOST="cloud.example.test",
                        SSH_KNOWN_HOSTS="synthetic-host-key", SSH_PRIVATE_KEY="synthetic-private-key",
                        BRANCH_HEAD="d"*40, PIN="ok")
        self.stub("git", 'echo "$GITHUB_SHA"')
        self.stub("gh", 'echo "$BRANCH_HEAD"')
        self.stub("ssh-keygen", '[ "$PIN" = ok ]')
        self.stub("ssh", r'''
test -z "${GH_TOKEN:-}${SSH_PRIVATE_KEY:-}${SSH_KNOWN_HOSTS:-}"
[[ $* == *"StrictHostKeyChecking=yes"* && $* == *"docpilot-deploy -- $SSH_HOST docpilot-release" ]]
cat > "$TMPDIR/payload"
''')

    def stub(self, name, body):
        path = self.folder / name
        path.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
        path.chmod(0o700)

    def call(self, script, **extra):
        result = subprocess.run(["bash", f"deploy/cloud/{script}.sh"], cwd=ROOT, capture_output=True,
                                timeout=10, env={**self.env, **extra})
        for name in ("GH_TOKEN", "SSH_KNOWN_HOSTS", "SSH_PRIVATE_KEY"):
            self.assertNotIn(self.env[name].encode(), result.stdout + result.stderr)
        self.assertFalse(any(p.is_dir() for p in self.folder.iterdir()))
        return result.returncode

    def test_transport(self):
        self.assertEqual(self.call("request"), 0)
        payload = read_request((self.folder/"payload").read_bytes())
        self.assertEqual(payload["release"]["revision"], self.env["GITHUB_SHA"])
        self.assertEqual(payload["target"], self.env["APP_HOST"])

    def test_no_ssh(self):
        for key, value in (("PIN", "wrong"), ("BRANCH_HEAD", "e"*40),
                           ("GITHUB_REF", "refs/heads/main"), ("SSH_HOST", "-ProxyCommand")):
            with self.subTest(key=key):
                self.assertNotEqual(self.call("request", **{key: value}), 0)
                self.assertFalse((self.folder/"payload").exists())

    def test_tunnel_binds_the_approved_address(self):
        addr = "192.0.2.42"
        self.assertNotEqual(self.call("request", APP_HOST=addr), 0)
        self.assertFalse((self.folder/"payload").exists())
        self.assertEqual(self.call("request", APP_HOST=addr, SSH_HOST=addr), 0)
        payload = read_request((self.folder/"payload").read_bytes())
        self.assertEqual(payload["target"], addr)

    @unittest.skipUnless(shutil.which("jq"), "GitHub Ubuntu runner supplies jq")
    def test_approval_gate(self):
        self.stub("curl", 'if [[ $* == *branch-policies ]]; then echo "$POLICY"; else echo "$RULE"; fi')
        rule = {"name": "production-docpilot", "deployment_branch_policy": {"custom_branch_policies": True},
                "protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User"}]}]}
        policy = {"total_count": 1, "branch_policies": [{"name": "release/docpilot", "type": "branch"}]}
        self.env.update(RULE=json.dumps(rule), POLICY=json.dumps(policy))
        self.assertEqual(self.call("check-approval"), 0)
        for invalid in ({}, {**rule, "protection_rules": []},
                        {**rule, "protection_rules": [{"type": "required_reviewers", "reviewers": []}]}):
            self.assertNotEqual(self.call("check-approval", RULE=json.dumps(invalid)), 0)
        policy["branch_policies"][0]["name"] = "main"
        self.assertNotEqual(self.call("check-approval", POLICY=json.dumps(policy)), 0)
