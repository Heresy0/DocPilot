"""Image-only releases on one enrolled Linux host. Never runs code supplied over SSH."""
import async_stack
import json
import re
import tempfile
import time

from backup import atomic, restic, snapshot, sql
from stack import APPS, component, TUNNEL_ORIGIN, Failure, require, run, validate

COLD = ("rabbitmq", "contract-etcd", "contract-minio", "contract-originals", "keycloak")
VECTOR = "contract-milvus"
CHECK = """
import os, requests
from backend.app.retrieval.vectors import ContractVectors
def fetch(url):
    r = requests.get(url, timeout=15, allow_redirects=False)
    r.raise_for_status()
    return r
base = 'http://127.0.0.1:8000'
assert fetch(base + '/health/dependencies').json()['status'] == 'ready'
assert requests.get(base + '/api/contracts', timeout=5).status_code == 401
config = fetch(base + '/ui/config').json()
assert config['issuer'] == os.environ['CONTRACT_OIDC_ISSUER'] and config['analysis_provider'] == 'qwen'
assert 'enterprise_model_calls_total' in fetch(base + '/metrics').text
assert 'enterprise_model_calls_total' in fetch('http://document-worker:9468/metrics').text
assert fetch('http://frontend:8080/health/ready').json()['status'] == 'ready'
for path in ('/api/uploads', '/api/imports'):
    assert requests.get('http://frontend:8080' + path, timeout=4).status_code == 401
for path in ('/metrics', '/health/dependencies', '/internal/v1/authorize'):
    assert requests.get('http://frontend:8080' + path, timeout=4).status_code == 404
fetch("http://contract-prometheus:9090/-/ready")
fetch("http://contract-alertmanager:9093/-/ready")
assert fetch("http://contract-grafana:3000/api/health").json()["database"] == "ok"
assert 'contract_broker_up 1.0' in fetch('http://contract-queue-metrics:9467/metrics').text
ContractVectors.from_environment().vector_store.verify()
"""


def read_request(raw):
    def unique(pairs):
        require(len(pairs) == len(dict(pairs)), "Duplicate fields")
        return dict(pairs)
    require(0 < len(raw) <= 8192, "Invalid request size")
    payload = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(payload, dict) and set(payload) == {"release", "actor", "token", "target"},
            "Invalid release request")
    validate(payload["release"])
    for name, pattern in (("actor", r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?:\[bot\])?"),
                          ("token", r"[A-Za-z0-9_.-]{20,2048}"), ("target", r"[a-z0-9.-]{3,253}")):
        require(isinstance(payload[name], str) and re.fullmatch(pattern, payload[name]), "Invalid release input")
    return payload


def pull(s, actor, token, *, first=False):
    with tempfile.TemporaryDirectory(dir="/run", prefix="docpilot-auth-") as folder:
        env = dict(s.env, DOCKER_CONFIG=folder)
        run("docker", "login", "ghcr.io", "--username", actor, "--password-stdin",
            data=token.encode(), env=env, timeout=40)
        for ref in s.images.values():
            run("docker", "pull", "--platform", "linux/amd64", ref, env=env, timeout=600)
        if first:
            # The short-lived, read-only registry login is removed when this block exits.
            for image in s.infrastructure.values():
                image.pull(env)


def image_head(s):
    for ref in s.images.values():
        label = run("docker", "image", "inspect", "--format",
                    '{{.Os}}/{{.Architecture}} {{index .Config.Labels "org.opencontainers.image.revision"}}', ref)
        require(label == "linux/amd64 " + s.release["revision"], "Wrong platform or image revision")
    head = run("docker", "run", "--pull=never", "--rm", "--network=none", "--read-only", "--memory=192m",
               "--entrypoint", "python", s.images["api"], "-c",
               "from alembic.script import ScriptDirectory; "
               "print(ScriptDirectory('/app/backend/migrations').get_current_head())")
    require(re.fullmatch("contract[0-9]{4}", head), "Unknown migration head")
    return head


def once(s, service, *args):
    s.compose("run", "--no-deps", "--rm", "-T", service, *args, timeout=600)


def up(s, *services, replace=False):
    s.compose("up", "-d", "--no-deps", "--no-build", "--pull", "never",
              "--force-recreate" if replace else "--no-recreate",
              "--wait", "--wait-timeout", "300", *services, timeout=480)


def retry(fn, seconds=90):
    deadline = time.monotonic() + seconds
    while True:
        try:
            fn()
            return
        except Failure:
            if time.monotonic() >= deadline:
                raise
            time.sleep(3)


def verify_apps(s):
    require(async_stack.position(s) == "async|go|shared|shared", "Unexpected routing")
    async_stack.queues(s, idle=False)
    require(not s.compose("ps", "-q", "outbox-relay"), "Duplicate publisher")
    for service in APPS:
        ref = s.images[component(service)]
        image = run("docker", "image", "inspect", "--format", "{{.Id}}", ref)
        ids = s.compose("ps", "-q", service).splitlines()
        require(ids, f"{service} missing")
        for cid in ids:
            actual = run("docker", "inspect", "--format", "{{.State.Running}} {{.Image}} {{.Config.Image}}", cid)
            require(actual == f"true {image} {ref}", f"{service} image or process mismatch")
    s.compose("exec", "-T", "api", "python", "-c", CHECK, timeout=45)


def verify_entry(hosts):
    mode = hosts["ACCESS_MODE"]
    require(mode in ("ssh", "https"), "Unknown ingress mode")

    def get(key, path):
        base = ("curl", "--disable", "--noproxy", "*", "--silent", "--fail", "--max-time", "10")
        if mode == "ssh":
            return run(*base, TUNNEL_ORIGIN + path, timeout=15)
        host = hosts[key]
        return run(*base, "--resolve", f"{host}:443:127.0.0.1", "https://" + host + path, timeout=15)

    issuer = (TUNNEL_ORIGIN if mode == "ssh" else "https://" + hosts["AUTH_HOST"]) + "/realms/contracts"
    require("<html" in get("APP_HOST", "/").lower(), "Homepage unavailable")
    require(json.loads(get("APP_HOST", "/health/ready"))["status"] == "ready", "API unavailable")
    require(json.loads(get("APP_HOST", "/ui/config"))["issuer"] == issuer, "Wrong issuer")
    discovery = json.loads(get("AUTH_HOST", "/realms/contracts/.well-known/openid-configuration"))
    require(discovery["issuer"] == issuer and all(
        discovery[field] == issuer + "/protocol/openid-connect/" + suffix
        for field, suffix in (("authorization_endpoint", "auth"), ("token_endpoint", "token"),
                              ("jwks_uri", "certs"))), "Unexpected Keycloak issuer or endpoints")


def healthy(s):
    hosts = s.check()
    retry(lambda: verify_apps(s))
    retry(lambda: verify_entry(hosts))


def drained(s):
    async_stack.empty(s)
    pending = sql(s, """SELECT (SELECT count(*) FROM contract_tasks WHERE status IN ('running','queued'))
                      + (SELECT count(*) FROM contract_outbox WHERE published_at IS NULL)""")
    require(pending == "0", "Tasks or Outbox have not drained")
    rows = s.compose("exec", "-T", "rabbitmq", "rabbitmqctl", "-q", "list_queues", "-p", "contracts",
                     "--no-table-headers", "name", "messages_ready", "messages_unacknowledged", timeout=30)
    require(any(row.split() == ["contract.documents", "0", "0"] for row in rows.splitlines()),
            "Document queue missing or busy")
    for row in rows.splitlines():
        if row.startswith("contract.import."):
            require(row.split()[1:] == ["0", "0"], "Pending imports")


def quiesce(s):
    s.compose("stop", "-t", "110", "uploads", "api")
    retry(lambda: drained(s), 240)
    s.compose("stop", "-t", "120", "upload-relay", "upload-worker", "document-worker", "contract-queue-metrics",
              "keycloak", timeout=300)
    drained(s)
    once(s, "api", "python", "-m", "backend.app.contracts", "originals", "--mode", "check")
    s.compose("stop", "-t", "90", VECTOR)
    s.compose("stop", "-t", "90", *COLD[:-1], timeout=300)


def resume(s):
    up(s, *COLD)
    up(s, VECTOR)


def resume_apps(s, services=APPS):
    """An existing frontend stays unhealthy until its next API-backed probe."""
    backend = [service for service in services if service != "frontend"]
    if backend:
        up(s, *backend, replace=False)
    if "frontend" in services:
        # Compose --wait can fail immediately on a pre-existing unhealthy state.
        # Recheck this service only, after API readiness, without replacing it.
        retry(lambda: up(s, "frontend", replace=False), seconds=45)


def schema(s):
    return sql(s, "SELECT version_num FROM contract_schema_version")


def store(s, current, previous, sid):
    record = {"active": current, "previous": previous, "schema": schema(s),
              "snapshot": sid, "time": int(time.time())}
    encoded = json.dumps(record, sort_keys=True)
    directory = s.state / "releases"
    directory.mkdir(mode=0o700, exist_ok=True)
    atomic(directory / f"{time.time_ns()}.json", encoded)
    atomic(s.state / "active.json", encoded)


def gate(s, operation, **fields):
    require(not (s.state / "transaction.json").exists(), "Unfinished operation. Inspect before recovery")
    atomic(s.state / "transaction.json", json.dumps({"operation": operation, "time": int(time.time()), **fields}))
    atomic(s.state / "gate/maintenance", "maintenance\n", mode=0o644)


def reopen(s):
    (s.state / "gate/maintenance").unlink(missing_ok=True)
    (s.state / "transaction.json").unlink()


def compatibility(s, old, new, prior):
    if old == new:
        return
    path = s.private / "compatible.json"
    expected = {"from": old, "to": new, "revision": s.release["revision"], "prior": prior,
                "previous_image_tested": True}
    require(path.is_file() and json.loads(path.read_text()) == expected,
            "Migration requires a rehearsed host-side compatibility approval")


def maintain(old, candidate=None, *, rollback=False):
    """Keep the previous pointer until candidate probes pass. Never downgrade SQL or copy back data."""
    before = schema(old)
    current = json.loads((old.state / "active.json").read_text())
    require(current["schema"] == before and current["active"] == old.release, "Database or release drift")
    old.check()
    image_head(old)
    if candidate:
        candidate.check()
        head = image_head(candidate)
        if not rollback:
            compatibility(candidate, before, head, old.release["revision"])
        else:
            require(candidate.release == current["previous"], "Only the last known good release is allowed")
    if not rollback:
        healthy(old)
    restic(old, "cat", "config")
    gate(old, "rollback" if rollback else ("deploy" if candidate else "backup"),
         candidate=candidate.release if candidate else None, previous=old.release)
    switching = False
    sid = None
    try:
        quiesce(old)
        sid = snapshot(old)
        resume(old)
        if candidate:
            if not rollback and head != before:
                once(candidate, "migrate")
                require(schema(old) == head, "Unexpected database version after migration")
            switching = True
            up(candidate, *APPS, replace=True)
            healthy(candidate)
            store(candidate, candidate.release, old.release, sid)
        else:
            resume_apps(old)
            healthy(old)
    except Exception:
        # No SQL reversal. An interrupted or failed recovery leaves the gate closed.
        resume(old)
        after = schema(old)
        require(after == before or (candidate and not rollback and after == head), "Unexpected schema")
        if switching:
            up(old, *APPS, replace=True)
        else:
            resume_apps(old)
        healthy(old)
        if after != before:
            store(old, old.release, None, sid)
        reopen(old)
        raise
    reopen(old)
    return sid


def bootstrap(s, *, retry_install=False):
    """First install only. Normal CD never creates or replaces infrastructure."""
    require(not (s.state / "active.json").exists(), "Host already initialized")
    s.check()
    head = image_head(s)
    restic(s, "cat", "config")
    if retry_install:
        transaction = json.loads((s.state / "transaction.json").read_text())
        require(transaction["operation"] == "bootstrap" and transaction["candidate"] == s.release,
                "Wrong first-install journal")
    else:
        for kind in ("network", "volume"):
            require(not run("docker", kind, "ls", "-q", "--filter", "name=" + s.project + "_"),
                    "Pre-existing Docker resources")
        require(not s.compose("ps", "-aq"), "Pre-existing containers")
    # A resumed install must use the same local digests. Never fall back to an upstream tag.
    for image in s.infrastructure.values():
        image.verify_local(s.env)
    if not retry_install:
        gate(s, "bootstrap", candidate=s.release)
    up(s, "postgres", "redis", "contract-cache", *COLD[:-1])
    once(s, "contract-milvus-init")
    up(s, VECTOR)
    once(s, "contract-originals-init")
    once(s, "vector-init")
    once(s, "migrate")
    require(schema(s) == head, "Migration failed")
    once(s, "staging-init")
    async_stack.install(s)
    async_stack.broker(s)
    async_stack.enable(s)
    up(s, "keycloak")
    up(s, *APPS, "edge", "contract-prometheus", "contract-grafana", "contract-alertmanager")
    healthy(s)
    store(s, s.release, None, None)
    reopen(s)
