"""Pinned v0.1 -> v0.2 bridge. Both bundles must already be trusted, root-owned local files."""
import json
import sys
from pathlib import Path

import async_stack as flow
import release
from backup import atomic, sql
from stack import APPS, PRIVATE, STATE, require, run

OLD = Path("/opt/docpilot-v010/deploy/cloud")
PRIOR = "0cd4b96c63a2e28bec847062373a288cf7ce727c"
CONFIG = "64a80a54ed82a32f72a8964c0eb89d796fcde5ac3a5b247dd545e644d1cf5033"
MONITORING = ("contract-prometheus", "contract-grafana")
# A separate interpreter keeps the previous release validator, Compose paths and image allowlist intact.
LEGACY = """
import json, sys
sys.path.insert(0, '/opt/docpilot-v010/deploy/cloud')
import release as r
from backup import snapshot, restic, atomic
from stack import Stack, STATE, require, APPS
before = json.loads((STATE / 'active.json').read_text())
s = Stack(before['active'])
s.check()
action = sys.argv[1]
if action == 'verify':
    require(r.schema(s) == before['schema'] == 'contract0007', 'Unexpected baseline')
    r.healthy(s)
    r.drained(s)
    restic(s, 'cat', 'config')
elif action == 'freeze':
    r.quiesce(s)
    sid = snapshot(s)
    sys.path.insert(0, '/opt/docpilot/deploy/cloud/tests')
    from restore_probe import restore_probe
    restore_probe(s, sid)
    atomic(STATE / 'verified-020.json', json.dumps({'snapshot': sid, 'prior': s.release}))
    r.resume(s)
elif action == 'resume':
    r.resume(s)
    r.up(s, *APPS, replace=True)
    r.healthy(s)
    r.store(s, s.release, None, json.loads((STATE/'backup.json').read_text())['id'])
else:
    raise ValueError('Unknown legacy operation')
"""


def previous(action):
    run(sys.executable, "-EsB", "-c", LEGACY, action, timeout=3600, cwd=OLD)


def validate(old, new):
    from ops import protected
    require(old["revision"] == PRIOR and old["config"] == CONFIG and old["version"] == "v0.1.0"
            and new.release["version"] == "v0.2.0" and new.access == "ssh", "Unexpected upgrade pair")
    protected(OLD)
    require(json.loads((PRIVATE / "approved-020.json").read_text()) == new.release, "Review all five digests")
    require(not (STATE / "verified-020.json").exists(), "Review the prior upgrade attempt")


def unwind(s):
    # Called only under the original closed gate. Never undo writes or downgrade a schema.
    require((STATE / "gate/maintenance").is_file(), "Expected maintenance gate")
    s.compose("stop", "-t", "120", "uploads", "api", "upload-worker", "upload-relay",
              "document-worker", "contract-queue-metrics", timeout=400)
    if sql(s, "SELECT to_regnamespace('uploads') IS NOT NULL") == "t":
        flow.empty(s)
        mode, owner, imports, documents = flow.position(s).split("|")
        for source, current in (("document", documents), ("import", imports)):
            if current != "legacy":
                flow.change(s, source, "legacy")
        if owner == "go":
            flow.handoff(s, reverse=True)
        elif owner == "paused":
            sql(s, "UPDATE uploads.flow SET document_owner='python' WHERE singleton AND document_owner='paused'")
        if mode != "legacy":
            flow.change(s, "mode", "legacy")
        require(flow.position(s) == "legacy|python|legacy|legacy", "Reverse handoff incomplete")
    release.up(s, *MONITORING, replace=True)
    previous("resume")
    release.reopen(s)


def apply(old, s):
    require(release.image_head(s) == "contract0008", "Candidate migration head mismatch")
    previous("verify")
    release.gate(s, "upgrade-020", previous=old, candidate=s.release)
    try:
        previous("freeze")
        proof = json.loads((STATE / "verified-020.json").read_text())
        sid = json.loads((STATE / "backup.json").read_text())["id"]
        require(proof == {"snapshot": sid, "prior": old}, "Missing independent recovery proof")
        # Disable any independent restart of the old publisher before enabling the new owner.
        cid = run("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + s.project,
                  "--filter", "label=com.docker.compose.service=outbox-relay")
        require(cid and run("docker", "inspect", "-f", "{{.State.Running}}", cid) == "false",
                "Expected a stopped Python publisher")
        run("docker", "update", "--restart=no", cid)
        release.once(s, "staging-init")
        flow.broker(s)
        release.once(s, "migrate")
        flow.install(s)
        flow.enable(s)
        release.up(s, *MONITORING, replace=True)
        release.up(s, *APPS, replace=True)
        release.healthy(s)
        release.drained(s)
        release.store(s, s.release, None, sid)
    except Exception:
        atomic(STATE / "failed-020.json", (STATE / "transaction.json").read_text())
        unwind(s)
        raise
    release.reopen(s)
