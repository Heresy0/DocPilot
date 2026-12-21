"""Disposable Linux integration tests. Never accepts a project, volume, port or credential."""
import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stack import APPS, ROOT, Failure, Stack, manifest, prepare, require, run  # noqa: E402


def synthetic_models(private):
    config = private / "cloud.env"
    config.write_text(config.read_text().replace("BAILIAN_WORKSPACE_ID=", "BAILIAN_WORKSPACE_ID=ws-synthetic"))
    # Only the disconnected test containers see this dummy value.
    key = private / "bailian.key"
    key.write_text("synthetic-model-fixture")
    key.chmod(0o444)


@contextmanager
def isolated(*, tunnel=False, workload=False):
    name = "docpilot-drill-" + secrets.token_hex(7)
    with tempfile.TemporaryDirectory(prefix=name) as folder:
        base = Path(folder)
        private, state = base / "private", base / "state"
        if tunnel:
            prepare(private, state, ssh_host="192.0.2.18")
        else:
            prepare(private, state, "app.example.test", "auth.example.test")
        synthetic_models(private)
        s = Stack(manifest("c"*40, "sha256:"+"a"*64, "sha256:"+"b"*64, *(["sha256:"+"d"*64]*3)),
                  private=private, state=state, project=name)
        s.check()
        model = s.config()
        # Change only images, test CA and host bindings. Block all external network access.
        overlay = base / "isolated.yaml"
        api = os.getenv("DRILL_API", "docpilot-drill:api")
        ui = os.getenv("DRILL_FRONTEND", "docpilot-drill:frontend")
        lines = ["networks:", *(f"  {net}: {{internal: true}}" for net in model["networks"]),
                 "services:", "  edge:", "    ports: !reset []",
                 "    networks: !override", "      public: {}", "      web: {}",
                 "      login: {aliases: [app.example.test, auth.example.test]}",
                 "    volumes:", f"      - {base}/Caddyfile:/etc/caddy/Caddyfile:ro",
                 "  contract-grafana:", "    ports: !reset []",
                 "  fixture:", f"    image: {json.dumps(api)}", "    networks: [models]",
                 "    command: [python, /fixture.py]", "    mem_limit: 64m",
                 f"    volumes: ['{ROOT}/deploy/docker/model_fixture.py:/fixture.py:ro']"]
        binaries = {"upload-cleaner": "api", "uploads": "api", "upload-worker": "import-worker", "upload-relay": "relay"}
        for service in (*APPS, "upload-cleaner", "outbox-relay", "migrate", "vector-init"):
            image = "dp021-local:" + binaries[service] if service in binaries else ui if service == "frontend" else api
            lines += [f"  {service}:", "    pull_policy: never", "    image: " + json.dumps(image)]
            if workload and service in ("api", "document-worker"):
                lines += ["    environment:", "      CONTRACT_EMBEDDING_BASE_URL: http://fixture:8080/v1",
                          "      CONTRACT_EMBEDDING_MODEL: fixture-1024"]
                if service == "api":
                    lines += ["      CONTRACT_ANALYSIS_PROVIDER: local",
                              "      CONTRACT_RERANK_URL: http://fixture:8080/rerank",
                              "      CONTRACT_RERANK_MODEL: fixture-rerank"]
            if tunnel and not workload and service == "api":
                # Serve the two public bootstrap responses without starting a real model, worker or application.
                static = base / "static"
                for path, data in (("health/ready", {"status": "ready"}), ("ui/config", {
                        "issuer": model["services"]["api"]["environment"]["CONTRACT_OIDC_ISSUER"],
                        "client_id": "contract-workspace", "base_path": "", "max_upload_bytes": 1024,
                        "analysis_provider": None})):
                    (static / path).parent.mkdir(parents=True)
                    (static / path).write_text(json.dumps(data))
                lines += ["    command: [python, -m, http.server, '8000', --directory, /probe]",
                          "    mem_limit: 96m", f"    volumes: ['{static}:/probe:ro']"]
        overlay.write_text("\n".join(lines) + "\n")
        caddy = (ROOT / "deploy/cloud" / ("Caddyfile.ssh" if tunnel else "Caddyfile")).read_text()
        (base / "Caddyfile").write_text(caddy if tunnel else caddy.replace("admin off", "admin off\n    local_certs"))
        s.cmd.extend(["-f", str(overlay)])
        model = s.config()
        require(model["name"] == name and not s.compose("ps", "-aq"), "Drill project conflict")
        for kind in ("volume", "network"):
            require(all(not item.get("external") and item["name"].startswith(name + "_")
                        for item in model[kind+"s"].values()), "Unexpected resource sharing")
            require(not run("docker", kind, "ls", "-q", "--filter", "name=" + name), "Resources already exist")
        require(all(net["internal"] for net in model["networks"].values()), "Drill must be offline")
        require(all(not spec.get("ports") and not spec.get("build")
                    for spec in model["services"].values()), "Unexpected port or build")
        print("Isolated project", name, flush=True)
        try:
            yield s
        except Exception:
            print(s.compose("ps", "-a", "--format", "{{.Service}} {{.State}} {{.Health}} {{.ExitCode}}"))
            raise
        finally:
            s.compose("--profile", "legacy-relay", "down", "-v", "--timeout", "20", timeout=180)


def start(s, *services):
    s.compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "300",
              *services, timeout=360)


def once(s, service, *args):
    result = subprocess.run([*s.cmd, "run", "--rm", "--no-deps", "-T", service, *args],
                            env=s.env, capture_output=True, timeout=240)
    if result.returncode:
        for line in result.stderr.decode(errors="replace").splitlines():
            if line.startswith(("  File ", "RuntimeError:", "ModuleNotFoundError:", "AssertionError",
                                "backend.app.", "unknown flag:", "PermissionError:")):
                print(line[:240])
        raise Failure(f"Drill service {service} failed with exit {result.returncode}")
    return result.stdout.decode().strip()


def grafana(s):
    """Require genuine database readiness on a fresh volume and on container replacement."""
    from release import up
    config = ROOT / "deploy/cloud"
    tool = s.config()["services"]["contract-prometheus"]["image"]
    run("docker", "run", "--rm", "--network=none", "--pull=never", "--entrypoint", "promtool",
        "-v", str(config) + ":/rules:ro", "-w", "/rules/tests", tool, "test", "rules", "alerts-test.yml")
    service = "contract-grafana"
    previous = None
    volume = None
    for phase in ("empty-volume", "recreate"):
        started = time.monotonic()
        up(s, service, replace=previous is not None)
        cid = s.compose("ps", "-q", service)
        info = json.loads(run("docker", "inspect", cid))[0]
        limits = info["HostConfig"]
        require(cid != previous and not limits["PortBindings"], "Unexpected Grafana instance or ports")
        require(limits["Memory"] == limits["MemorySwap"] == 768 * 1024**2, "Grafana memory drift")
        require(info["State"]["Health"]["Status"] == "healthy" and not info["State"]["OOMKilled"]
                and not info["RestartCount"], "Grafana failed startup")
        data = [m["Name"] for m in info["Mounts"] if m["Destination"] == "/var/lib/grafana"]
        require(data == [s.project + "_contract-dashboard"] and (volume is None or data == volume),
                "Wrong dashboard volume")
        response = s.compose("exec", "-T", service, "curl", "-fsS", "--max-time", "5",
                             "http://127.0.0.1:3000/api/health")
        require(json.loads(response)["database"] == "ok", "Dashboard database unavailable")
        print(f"Grafana {phase} healthy in {time.monotonic()-started:.1f}s, 768 MiB, no restarts", flush=True)
        dashboard = s.compose("exec", "-T", service, "sh", "-ec",
                              'curl -fsS -u "admin:$(cat /run/secrets/dashboard_password)" '
                              'http://127.0.0.1:3000/api/dashboards/uid/docpilot-host')
        panels = json.loads(dashboard)["dashboard"]["panels"]
        require(len(panels) >= 12 and any("docpilot_upload_usage_ratio" in t["expr"]
                                         for p in panels for t in p["targets"]), "Missing quota panels")
        previous, volume = cid, data


def identity(s):
    start(s, "keycloak", "redis", "contract-cache", "rabbitmq")
    result = s.compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-Atc",
                       "SELECT count(*) FROM pg_roles WHERE rolname IN ('identity','contracts') AND NOT rolsuper")
    require(result == "2", "Expected two non-admin database users")
    require(s.compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "identity", "-Atc",
                      "SELECT count(*) FROM realm WHERE name='contracts'") == "1", "Realm missing")
    for cache in ("redis", "contract-cache"):
        require("NOAUTH" in s.compose("exec", "-T", cache, "redis-cli", "ping"), "Open Redis")
    print("Production Keycloak, PostgreSQL roles, Redis and RabbitMQ OK", flush=True)


def models(s):
    """Load the selected credentials and adapters without making a provider call."""
    probe = """
import os
from pathlib import Path
from backend.app.core.environment import model_api_key
from backend.app.retrieval.vectors import ContractVectors
p = Path('/run/secrets/bailian')
assert os.geteuid() != 0 and 18912 in os.getgroups()
assert not any(k.endswith('_API_KEY') and v for k,v in os.environ.items())
assert model_api_key('CONTRACT_EMBEDDING_API_KEY') == 'synthetic-model-fixture'
assert any(line.split()[4] == str(p) and 'ro' in line.split()[5].split(',')
           for line in Path('/proc/self/mountinfo').read_text().splitlines())
"""
    once(s, "api", "python", "-c", probe + """
from backend.app.analysis.synthesis import configured_synthesis
from backend.app.core.config import rerank_options
assert configured_synthesis(None).model == 'qwen3.7-flash'
assert rerank_options()['model'] == 'qwen3-rerank'
assert ContractVectors.from_environment()
""")
    once(s, "document-worker", "python", "-c", probe + """
import requests, shutil
from backend.app.observability.telemetry import start_worker_model_metrics
assert ContractVectors.from_environment(milvus_access='write')
assert not os.getenv('CONTRACT_QWEN_BASE_URL') and not os.getenv('CONTRACT_RERANK_URL')
assert shutil.which('tesseract')
start_worker_model_metrics()
assert 'enterprise_model_calls_total' in requests.get('http://127.0.0.1:9468/metrics',timeout=4).text
""")
    once(s, "vector-init", "python", "-c", "import os; assert not os.path.exists('/run/secrets/bailian')")
    print("Read-only model mounts, worker metrics and key-free vector init OK", flush=True)


def vectors(s):
    start(s, "contract-milvus")
    once(s, "vector-init")
    once(s, "vector-init")
    once(s, "document-worker", "python", "-c", """
from backend.app.retrieval.vectors import ContractVectors
v = ContractVectors.from_environment(milvus_access='write').vector_store
v._call('entities/upsert', data=[dict(id='drill', chunk_id='1', tenant_id='1', knowledge_base_id='1',
    document_id='1', generation='1', created_at=1, embedding=[0.25]*1024)])
""")
    once(s, "api", "python", "-c", """
import os, requests
from backend.app.retrieval.vectors import ContractVectors
from backend.app.retrieval.milvus_store import VectorStoreUnavailable
v = ContractVectors.from_environment().vector_store
v.verify()
assert v.count('') == 1
url = v.uri + '/v2/vectordb/collections/list'
r = requests.post(url, json={}, timeout=10)
assert r.status_code in (401, 403) or r.json().get('code') != 0
try:
    v._call('entities/delete', filter='id == "drill"')
except VectorStoreUnavailable:
    pass
else:
    raise RuntimeError("Read-only credentials accepted a write")
""")
    print("Authenticated Milvus, idempotent bootstrap and reader permissions OK", flush=True)



def storage(s):
    from backup import INVENTORY, restic, restore_copy, snapshot, sql
    from release import drained, retry, up
    import hashlib
    import tarfile

    start(s, "keycloak", "rabbitmq", "contract-originals")
    s.compose("stop", "keycloak")
    once(s, "contract-originals-init")
    once(s, "staging-init")
    once(s, "migrate")
    import async_stack
    async_stack.install(s)
    once(s, "api", "python", "-m", "backend.app.contracts", "bootstrap", "--subject", "synthetic-subject")
    # Generate a real PDF and mirror it through the actual object adapter.
    once(s, "api", "python", "-c", """
from io import BytesIO
from pypdf import PdfWriter
from backend.app.core.config import database_url, storage_root
from backend.app.db.contracts import Contract, ContractVersion
from backend.app.db.models import KnowledgeBase
from backend.app.db.session import create_database_engine, create_session_factory
from backend.app.storage.local import store_original
from backend.app.storage.objects import Originals
from sqlalchemy import select
make = create_session_factory(create_database_engine(database_url()))
with make.begin() as db:
    lib = db.scalars(select(KnowledgeBase)).first()
    doc = Contract(tenant_id=lib.tenant_id, knowledge_base_id=lib.id, number='BACKUP-1',
                   title='Synthetic', kind='procurement')
    db.add(doc)
    db.flush()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    stream = BytesIO()
    writer.write(stream)
    stream.seek(0)
    key, digest, size = store_original(storage_root(), stream, 1024*1024, file_format="pdf")
    version = ContractVersion(tenant_id=lib.tenant_id, knowledge_base_id=lib.id, contract_id=doc.id,
                              filename="fixture.pdf", file_format="pdf", number=1,
                              object_key=key, sha256=digest, size_bytes=size)
    db.add(version)
    db.flush()
    Originals.from_environment().store(version, storage_root())
    doc.latest_version_no = 1
""")
    once(s, "api", "python", "-m", "backend.app.contracts", "originals", "--mode", "check")
    up(s, "outbox-relay")
    retry(lambda: drained(s))
    s.compose("stop", "outbox-relay", "keycloak", "rabbitmq", "contract-originals")
    # Vector storage itself is exercised separately.
    # The isolated project already owns all declared named volumes after the first up.
    for name in ("vector-data", "vector-objects", "vector-etcd"):
        volume = s.project + "_" + name
        require(run("docker", "volume", "inspect", "--format",
                    '{{index .Labels "com.docker.compose.project"}}', volume) == s.project, "Unexpected test volume")
    key = s.private / "test.key"
    key.write_text(secrets.token_hex(32))
    env = s.private / "restic.env"
    env.write_text(f"RESTIC_PASSWORD_FILE={key}\nRESTIC_REPOSITORY={s.private}/test-repo\n")
    env.chmod(0o600)
    restic(s, "init")
    sid = snapshot(s)
    copy = s.state / "restored"
    meta = restore_copy(s, sid, copy)
    restic(s, "check", "--read-data")
    from restore_probe import restore_probe
    restore_probe(s, sid)
    for db, inventory in INVENTORY.items():
        target = db + "_copy"
        sql(s, f"CREATE DATABASE {target} OWNER {db}", "postgres")
        s.compose("exec", "-T", "postgres", "pg_restore", "--no-owner", "--no-acl", "--exit-on-error",
                  "-U", db, "-d", target, data=(copy / (db + ".dump")).read_bytes())
        require(sql(s, inventory, target) == meta["inventory"][db], "Database restore mismatch")
    require(sql(s, "SELECT external_subject FROM users", "contracts_copy") == "synthetic-subject",
            "Identity binding mismatch")
    original, digest = sql(s, "SELECT object_key,sha256 FROM contract_versions", "contracts_copy").split("|")
    with tarfile.open(copy / "originals.tar") as archive:
        stream = archive.extractfile("./" + original)
        require(hashlib.file_digest(stream, "sha256").hexdigest() == digest, "Wrong restored original")
    require((copy / "contract-object-data.tar").stat().st_size > 10240, "Missing object storage")
    print("Encrypted snapshot, both PostgreSQL restores, subject and original digest OK", flush=True)


def edge(s):
    from release import retry, up
    start(s, "keycloak", "contract-originals", "redis", "contract-cache")
    once(s, "contract-originals-init")
    once(s, "staging-init")
    once(s, "migrate")
    import async_stack
    async_stack.install(s)
    # Reproduce a stale frontend health state during cold backup without waiting two minutes.
    probe_file = s.private.parent / "edge-health.yaml"
    probe_file.write_text("services:\n  frontend:\n    healthcheck:\n      interval: 2s\n      retries: 2\n")
    s.cmd.extend(["-f", str(probe_file)])
    up(s, "api", "frontend", "edge")
    def probe(closed):
        ca = s.compose("exec", "-T", "edge", "cat", "/data/caddy/pki/authorities/local/root.crt")
        s.compose("exec", "-T", "api", "python", "-c", """
import sys, tempfile, requests
with tempfile.NamedTemporaryFile() as f:
    f.write(sys.stdin.buffer.read())
    f.flush()
    def get(host, path, code=200):
        response = requests.get('https://' + host + '.example.test' + path, verify=f.name,
                                timeout=8, allow_redirects=False)
        assert response.status_code == code, (path, response.status_code)
        return response
    assert requests.get('http://app.example.test/', allow_redirects=False, timeout=5).status_code == 308
    assert '<html' in get('app', '/').text.lower()
    issuer = get('app', '/ui/config').json()['issuer']
    assert issuer == 'https://auth.example.test/realms/contracts'
    assert get('auth', '/realms/contracts/.well-known/openid-configuration').json()['issuer'] == issuer
    get('auth', '/admin/', 404)
    get('auth', '/realms/master/', 404)
    get('app', '/health/ready')
    maintenance = sys.argv[1] == 'closed'
    get('app', '/api/contracts', 503 if maintenance else 401)
    for path in ('/metrics', '/health/dependencies', '/internal/v1/authorize'):
        get('app', path, 503 if maintenance else 404)
""", "closed" if closed else "open", data=(ca+"\n").encode())
    retry(lambda: probe(True), 45)
    from release import resume_apps
    frontend = s.compose("ps", "-q", "frontend")
    s.compose("stop", "api")
    def stale():
        state = run("docker", "inspect", "--format", "{{.State.Health.Status}}", frontend)
        require(state == "unhealthy", "Expected frontend probe to see the stopped API")
    retry(stale, 30)
    resume_apps(s, ("api", "frontend"))
    require(s.compose("ps", "-q", "frontend") == frontend, "Frontend unexpectedly replaced")
    probe(True)
    (s.state / "gate/maintenance").unlink()
    probe(False)
    print("Internal test CA, HTTPS, OIDC, maintenance, private paths and anonymous rejection OK", flush=True)


def synthetic_identity(s):
    # Only the disposable, network-isolated realm receives a synthetic login.
    realm_path = s.private / "realm.json"
    realm = json.loads(realm_path.read_text())
    require(not realm.get("users"), "Nonempty realm")
    password = secrets.token_hex(24)
    realm["users"] = [dict(username="probe", enabled=True, firstName="Test", lastName="Only",
                           email="probe@example.invalid", emailVerified=True,
                           credentials=[dict(type="password", value=password, temporary=False)])]
    realm_path.chmod(0o600)
    realm_path.write_text(json.dumps(realm))
    realm_path.chmod(0o444)
    return password


def tunnel_login(s):
    from release import up
    password = synthetic_identity(s)
    start(s, "keycloak")
    up(s, "api", "frontend", "edge")
    code = Path(__file__).with_name("tunnel_probe.py").read_text()
    for status in ("closed", "open"):
        if status == "open":
            (s.state / "gate/maintenance").unlink()
        result = subprocess.run([*s.cmd, "exec", "-T", "api", "python", "-c", code, status],
                                input=password.encode(), env=s.env, capture_output=True, timeout=75)
        if result.returncode:
            for line in result.stderr.decode(errors="replace").splitlines():
                if line.startswith('  File "<string>", line'):
                    print(line[:184])
            raise Failure("Isolated tunnel probe failed: " + status)
    print("Loopback login, PKCE, origin, maintenance and access boundaries OK", flush=True)


def workload(s):
    """Run only in a new, disconnected Compose project with a synthetic realm."""
    import re
    from backup import sql
    from release import drained, retry, up
    require(re.fullmatch(r"docpilot-drill-[a-f0-9]{14}", s.project), "Isolated workloads only")
    model = s.config()
    services = model["services"]
    require(all(n["internal"] for n in model["networks"].values())
            and not any(v.get("ports") for v in services.values()), "Workload must be offline")
    for name in ("api", "document-worker"):
        env = services[name]["environment"]
        require(env["CONTRACT_EMBEDDING_BASE_URL"] == "http://fixture:8080/v1", "Not a fixture")
    api_env = services["api"]["environment"]
    require(api_env["CONTRACT_RERANK_URL"] == "http://fixture:8080/rerank"
            and api_env["CONTRACT_ANALYSIS_PROVIDER"] == "local", "Unexpected outbound provider")
    password = synthetic_identity(s)
    start(s, "contract-originals")
    once(s, "contract-originals-init")
    once(s, "staging-init")
    start(s, "keycloak", "rabbitmq", "contract-originals", "contract-milvus", "redis", "contract-cache", "fixture")
    once(s, "vector-init")
    once(s, "migrate")
    import async_stack
    async_stack.install(s)
    subject = sql(s, "SELECT u.id FROM user_entity u JOIN realm r ON r.id=u.realm_id "
                     "WHERE r.name='contracts' AND u.username='probe' AND u.enabled", "identity")
    require(re.fullmatch(r"[a-f0-9-]{36}", subject), "Missing synthetic subject")
    once(s, "api", "python", "-m", "backend.app.contracts", "bootstrap", "--subject", subject,
         "--tenant", "DocPilot synthetic", "--user", "Test Only")
    async_stack.broker(s)
    async_stack.enable(s)
    up(s, "api", "frontend", "edge", "uploads", "upload-relay", "upload-worker", "document-worker", "contract-queue-metrics")
    retry(lambda: async_stack.queues(s))
    (s.state / "gate/maintenance").unlink()
    code = Path(__file__).with_name("tunnel_probe.py").read_text().split('if __name__ == "__main__":')[0]
    code += Path(__file__).with_name("synthetic_load.py").read_text() + "\nexercise(login(), ORIGIN)\n"
    net = model["networks"]["web"]["name"]
    require(net == s.project + "_web", "Unexpected test network")
    result = subprocess.run(["docker", "run", "-i", "--rm", "--pull=never", "--read-only",
                             "--tmpfs", "/tmp:size=32m", "--memory=224m", "--network", net,
                             "--entrypoint", "python", services["api"]["image"], "-B", "-c", code],
                            input=password.encode(), capture_output=True, timeout=480, env=s.env)
    for line in result.stdout.decode().splitlines():
        if line.startswith(("sample ", "Completed ")):
            print(line, flush=True)
    if result.returncode:
        for line in result.stderr.decode(errors="replace").splitlines():
            if line.startswith(('  File "<string>", line', "RuntimeError: Synthetic",
                                "RuntimeError: Unexpected", "AssertionError", "ModuleNotFoundError:")):
                print(line[:150], flush=True)
        raise Failure("Synthetic workload failed")
    retry(lambda: drained(s))
    counts = json.loads(s.compose("exec", "-T", "api", "python", "-c",
                        "import requests; print(requests.get('http://fixture:8080/counts',timeout=4).text)"))
    require(counts["embeddings"] > 0 and counts["summary"] == 0, "Unexpected fixture usage")
    require(sql(s, "SELECT count(*) FROM contract_versions WHERE state='ready' "
                   "AND vector_indexed_at IS NOT NULL") == "17", "Missing indexes")
    print("Fixture requests", counts, flush=True)
    from cleanup_probe import business
    business(s)
    from cleanup_probe import quota_http
    quota_http(s, password, net, services["api"]["image"])


def pull_infrastructure():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        private, state = root / "private", root / "state"
        prepare(private, state, "app.example.test", "auth.example.test")
        synthetic_models(private)
        s = Stack(manifest("c"*40, "sha256:"+"a"*64, "sha256:"+"b"*64, *(["sha256:"+"d"*64]*3)),
                  private=private, state=state, project="docpilot-drill-pull")
        s.check()
        for image in sorted({spec["image"] for spec in s.config()["services"].values()} - set(s.images.values())):
            print("Pulling", image.split("@")[0], flush=True)
            run("docker", "pull", image, timeout=360)


def rollback(s):
    """Use real containers to prove that a failed switch restores the old frontend image."""
    import copy
    from unittest.mock import patch
    import release

    s.images["frontend"] = os.getenv("DRILL_FRONTEND", "docpilot-drill:frontend")
    candidate = copy.deepcopy(s)
    candidate.release = manifest("b"*40, "sha256:"+"a"*64, "sha256:"+"f"*64, *(["sha256:"+"d"*64]*3))
    candidate.images["frontend"] = s.config()["services"]["edge"]["image"]
    for stack, command in ((s, ""), (candidate, "    entrypoint: [sh, -c, 'exit 1']\n    restart: 'no'\n")):
        source = stack.private.parent / ("switch-" + stack.release["revision"][0] + ".yaml")
        source.write_text("services:\n  frontend:\n    image: " + stack.images["frontend"] + "\n"
                          "    healthcheck:\n      test: [CMD, wget, -qO-, http://127.0.0.1:8080/]\n"
                          "      interval: 2s\n      retries: 3\n" + command)
        stack.cmd.extend(["-f", str(source)])
    release.up(s, "frontend")
    def healthy(stack):
        cid = stack.compose("ps", "-q", "frontend")
        actual = run("docker", "inspect", "--format", "{{.State.Health.Status}} {{.Image}}", cid)
        expected = run("docker", "image", "inspect", "--format", "{{.Id}}", stack.images["frontend"])
        require(actual == "healthy " + expected, "Unexpected active frontend")
    original_id = s.compose("ps", "-q", "frontend")
    (s.state / "gate/maintenance").unlink()
    # The cold backup runs in the separate storage test. Isolate just the image transaction.
    with patch.object(release, "APPS", ("frontend",)), patch.object(Stack, "check"), \
            patch.object(release, "schema", return_value="contract0007"), \
            patch.object(release, "image_head", return_value="contract0007"), \
            patch.object(release, "healthy", side_effect=healthy), patch.object(release, "restic"), \
            patch.object(release, "quiesce"), patch.object(release, "resume"), \
            patch.object(release, "snapshot", return_value="a"*64):
        release.store(s, s.release, None, None)
        try:
            release.maintain(s, candidate)
        except Failure:
            pass
        else:
            raise Failure("Bad candidate accepted")
    healthy(s)
    require(s.compose("ps", "-q", "frontend") != original_id, "Missing replacement")
    require(not (s.state / "gate/maintenance").exists(), "Rollback incomplete")
    require(json.loads((s.state / "active.json").read_text())["active"] == s.release, "Release drift")
    print("Real frontend failure, recreation, previous image ID and readiness OK", flush=True)

def async_drill(s):
    from release import up, retry
    import async_stack as flow
    from backup import sql
    start(s, "postgres", "rabbitmq", "contract-originals")
    once(s, "contract-originals-init")
    once(s, "staging-init")
    once(s, "migrate", "python", "-c", """
from alembic.config import Config
from alembic import command
from backend.app.core.config import database_url
from backend.app.db.session import create_database_engine
cfg=Config()
cfg.set_main_option("script_location","/app/backend/migrations")
with create_database_engine(database_url()).begin() as conn:
    cfg.attributes["connection"]=conn
    command.upgrade(cfg,"contract0007")
""")
    require(sql(s, "SELECT version_num FROM contract_schema_version") == "contract0007", "Baseline")
    once(s, "migrate")
    # Recreate the previous installation, then exercise only the additive upgrade.
    from unittest.mock import patch
    from shutil import copytree
    prior = s.state / "prior"
    copytree(flow.SOURCE, prior, ignore=lambda _, names: [n for n in names if not n.endswith(".sql") and n != "migrations"])
    shared = prior / "shared.sql"
    shared.write_text(shared.read_text().replace(r"\ir migrations/009.sql", ""))
    with patch.object(flow, "SOURCE", prior), patch.object(flow, "cleaner_role", return_value=""):
        flow.install(s)
    flow.broker(s)
    print("contract0007 -> contract0008 + uploads 001..008 and broker OK", flush=True)
    flow.enable(s)
    up(s, "uploads", "upload-worker", "upload-relay")
    retry(lambda: flow.queues(s))
    print("Go consumers and relay active", flush=True)
    s.compose("stop", "uploads", "upload-worker", "upload-relay")
    flow.revert(s)
    require(flow.position(s) == "legacy|python|legacy|legacy", "Reverse handoff failed")
    flow.enable(s)
    require(flow.position(s) == "async|go|shared|shared", "Second handoff failed")
    print("Rollback and repeated handoff OK", flush=True)
    require(sql(s, "SELECT to_regclass('uploads.cleanup_candidates') IS NULL") == "t", "Not 008")
    flow.install_cleanup(s)
    require(flow.position(s) == "async|go|shared|shared", "Unexpected selector change")
    print("008 -> 009 additive migration OK", flush=True)
    from cleanup_probe import faults
    (s.state / "gate/maintenance").unlink()
    faults(s)


def main():
    parser = argparse.ArgumentParser()
    groups = {"async": async_drill, "identity": identity, "vectors": vectors, "storage": storage, "edge": edge,
              "tunnel": tunnel_login, "models": models, "grafana": grafana, "rollback": rollback,
              "workload": workload}
    parser.add_argument("groups", nargs="+", choices=sorted(groups))
    parser.add_argument("--pull", action="store_true")
    args = parser.parse_args()
    if args.pull:
        pull_infrastructure()
    for group in args.groups:
        with isolated(tunnel=group in ("tunnel", "workload"), workload=group == "workload") as s:
            groups[group](s)


if __name__ == "__main__":
    main()
