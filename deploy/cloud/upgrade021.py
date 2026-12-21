"""One reviewed v0.2.0 -> v0.2.1 change. No Relay handoff or destructive downgrade."""
import json
import sys
from pathlib import Path

import async_stack
import release
from backup import atomic
from stack import APPS, PRIVATE, STATE, require, run

OLD = Path("/opt/docpilot-v020/deploy/cloud")
PRIOR = "f3c70677435d2a0000595fac511a2736e78640bc"
CONFIG = "6c6ea5462c0db7da66e9c4a05ce65afd32fb1ae3b200d420eac962c662d0170d"
MONITORING = ("contract-prometheus", "contract-grafana")
# Validate old Compose and images in a separate interpreter. Use the new ACL-aware
# backup code for the last snapshot of the old deployment, including cold volumes.
LEGACY = """
import json, sys
sys.path.insert(0, '/opt/docpilot-v020/deploy/cloud')
from stack import Stack, STATE, require, APPS
sys.path.insert(0, '/opt/docpilot/deploy/cloud')
from backup import snapshot, restic, atomic
sys.path.pop(0)
import release as r
before = json.loads((STATE/'transaction.json').read_text())['previous'] if sys.argv[1]=='resume' else json.loads((STATE/'active.json').read_text())['active']
s = Stack(before)
s.check()
if sys.argv[1]=='verify':
    require(r.schema(s)=='contract0008', 'Unexpected baseline')
    r.healthy(s)
    r.drained(s)
    restic(s, 'cat', 'config')
elif sys.argv[1]=='freeze':
    r.quiesce(s)
    sid = snapshot(s)
    sys.path.insert(0, '/opt/docpilot/deploy/cloud/tests')
    from restore_probe import restore_probe
    restore_probe(s, sid)
    atomic(STATE/'verified-021.json', json.dumps(dict(snapshot=sid, prior=before)))
    r.resume(s)
elif sys.argv[1]=='resume':
    r.resume(s)
    r.drained(s)
    r.up(s,'contract-prometheus','contract-grafana',replace=True)
    r.up(s,*APPS,replace=True)
    r.healthy(s)
    r.store(s,before,None,json.loads((STATE/'backup.json').read_text())['id'])
else:
    raise RuntimeError('Unknown action')
"""


def previous(action):
    run(sys.executable, "-EsB", "-c", LEGACY, action, timeout=3600, cwd=OLD)


def validate(old, new):
    from ops import protected
    require(old["revision"] == PRIOR and old["config"] == CONFIG and old["version"] == "v0.2.0"
            and new.release["version"] == "v0.2.1" and new.access == "ssh", "Unexpected upgrade pair")
    protected(OLD)
    require(json.loads((PRIVATE / "approved-021.json").read_text()) == new.release, "Review all five digests")
    require(not (STATE / "verified-021.json").exists() and not (STATE / "cleanup-enabled").exists(),
            "Review prior attempts and disable cleanup")
    async_stack.secret(new, "pg_cleanup")


def unwind(s):
    require((STATE / "gate/maintenance").is_file(), "Expected closed gate")
    s.compose("stop", "-t", "120", *APPS, timeout=400)
    previous("resume")
    release.reopen(s)


def apply(old, s):
    require(release.image_head(s) == "contract0008", "Unexpected migration head")
    previous("verify")
    release.gate(s, "upgrade-021", previous=old, candidate=s.release)
    try:
        previous("freeze")
        proof = json.loads((STATE / "verified-021.json").read_text())
        sid = json.loads((STATE / "backup.json").read_text())["id"]
        require(proof == {"snapshot": sid, "prior": old}, "Missing independent recovery proof")
        async_stack.install_cleanup(s)
        # Preview only. A human reviews the totals before enabling the timer.
        preview = s.compose("run", "--rm", "--no-deps", "-T", "upload-cleaner", "clean", timeout=280)
        atomic(STATE / "preview-021.json", json.dumps(json.loads(preview)))
        release.up(s, *MONITORING, replace=True)
        release.up(s, *APPS, replace=True)
        release.healthy(s)
        release.drained(s)
        release.store(s, s.release, None, sid)
    except Exception:
        atomic(STATE / "failed-021.json", (STATE / "transaction.json").read_text())
        unwind(s)
        raise
    release.reopen(s)


def rollback(s):
    from ops import protected
    protected(OLD)
    prior = json.loads((STATE / "verified-021.json").read_text())["prior"]
    require(prior["revision"] == PRIOR and prior["config"] == CONFIG
            and s.release["version"] == "v0.2.1"
            and json.loads((PRIVATE / "approved-021.json").read_text()) == s.release,
            "Unexpected rollback pair")
    require(not (PRIVATE / "enabled").exists(), "Close deployment entry first")
    require(run("systemctl", "show", "--value", "-p", "ActiveState", "docpilot-cleanup.timer")
            == "inactive", "Stop cleanup timer first")
    (STATE / "cleanup-enabled").unlink(missing_ok=True)
    release.gate(s, "rollback-021", previous=prior, candidate=s.release)
    # No snapshot rewind. Any outstanding lease or task holds the gate closed.
    s.compose("stop", "-t", "110", "uploads", "api", timeout=260)
    release.retry(lambda: release.drained(s), 240)
    unwind(s)
