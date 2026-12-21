"""Trusted Compose inputs. No implicit project, environment, build, or pull."""
import hashlib
import ipaddress
import json
import os
import re
import secrets
import subprocess
from pathlib import Path

from mirrors import images

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = Path("/etc/docpilot")
STATE = Path("/var/lib/docpilot")
PROJECT = "docpilot-prod"
TUNNEL_ORIGIN = "http://127.0.0.1:18112"
BAILIAN_FILE = "/run/secrets/bailian"
BAILIAN_GROUP = 18912
ACCESS = {"ssh": "compose.ssh.yaml", "https": "compose.https.yaml"}
FILES = ("compose/compose.yaml", "compose/compose.services.yaml",
         "compose/compose.monitoring.yaml", "cloud/compose.yaml", "cloud/compose.go.yaml")
PACKAGES = {"api": "ghcr.io/heresy0/docpilot-api", "frontend": "ghcr.io/heresy0/docpilot-frontend"}
GO = {"uploads": "uploads", "upload-worker": "importer", "upload-relay": "relay"}
PACKAGES.update({k: "ghcr.io/heresy0/docpilot-" + k for k in GO.values()})


def component(service):
    if service == "upload-cleaner":
        return "uploads"
    return GO.get(service, "frontend" if service == "frontend" else "api")


APPS = ("api", "frontend", *GO, "document-worker", "contract-queue-metrics", "host-metrics")
INFRA = {
    "staging-init": "minio",
    "edge": "caddy", "postgres": "postgres", "keycloak": "keycloak", "rabbitmq": "rabbitmq",
    "redis": "redis", "contract-cache": "redis", "contract-etcd": "etcd",
    "contract-originals": "minio", "contract-originals-init": "minio", "contract-minio": "minio",
    "contract-milvus": "milvus", "contract-milvus-init": "milvus",
    "contract-prometheus": "prometheus", "contract-grafana": "grafana", "contract-alertmanager": "alertmanager",
}
DOMAIN = r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
HEX = r"[0-9a-f]"
VERSION = (ROOT / "deploy/cloud/VERSION").read_text("ascii").strip()


class Failure(RuntimeError):
    """Only fixed, secret-free diagnostic messages leave this module."""


def require(condition, message):
    if not condition:
        raise Failure(message)


def workspace_id(value):
    require(re.fullmatch(r"ws-[a-z0-9][a-z0-9-]{0,57}[a-z0-9]", value), "Expected Beijing workspace ID")
    return value


def valid_key(value):
    require(re.fullmatch(r"[A-Za-z0-9._-]{12,256}", value), "Invalid Bailian key format")
    return value


def read_key(private):
    path = private / "bailian.key"
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1, "Missing private model key")
    if os.name == "posix":
        st = path.stat()
        require(st.st_mode & 0o7777 == 0o440 and st.st_uid == os.geteuid()
                and st.st_gid == (BAILIAN_GROUP if os.geteuid() == 0 else os.getegid()),
                "Unsafe model key owner or permissions")
    try:
        return valid_key(path.read_text("ascii").removesuffix("\n"))
    except (OSError, UnicodeError):
        raise Failure("Cannot read Bailian key") from None


def check_bailian(model, private):
    """Match the exact origin and read-only consumer set before any production operation."""
    config = (private / "cloud.env").read_text("utf-8").splitlines()
    ids = [line.partition("=")[2] for line in config if line.startswith("BAILIAN_WORKSPACE_ID=")]
    require(len(ids) == 1 and not any(re.match(r"\s*(export\s+)?CONTRACT_(EMBEDDING|RERANK|QWEN|SUMMARY)_",
                                                line) for line in config), "Remove legacy model settings")
    host = "https://" + workspace_id(ids[0]) + ".cn-beijing.maas.aliyuncs.com"
    base = host + "/compatible-mode/v1"
    shared = dict(CONTRACT_VECTOR_MODE="milvus", CONTRACT_EMBEDDING_BASE_URL=base,
                  CONTRACT_EMBEDDING_MODEL="text-embedding-v4", CONTRACT_EMBEDDING_API_KEY_FILE=BAILIAN_FILE)
    expected = {
        "api": dict(shared, CONTRACT_ANALYSIS_PROVIDER="qwen", CONTRACT_QWEN_BASE_URL=base,
                    CONTRACT_QWEN_API_KEY_FILE=BAILIAN_FILE, CONTRACT_RERANK_MODEL="qwen3-rerank",
                    CONTRACT_RERANK_URL=host + "/compatible-api/v1/reranks", CONTRACT_RERANK_API_KEY_FILE=BAILIAN_FILE),
        "document-worker": dict(shared, CONTRACT_OCR_ENABLED="true", CONTRACT_WORKER_MODEL_METRICS="1"),
    }
    source = str(private / "bailian.key")
    require(model["secrets"]["bailian"].get("file") == source, "Unexpected model key source")
    require(not any(obj.get("file") == source for n, obj in model["secrets"].items() if n != "bailian"),
            "Duplicate model key mount")
    for name, service in model["services"].items():
        env = service.get("environment", {})
        mounts = [m for m in service.get("secrets", []) if m["source"] == "bailian"]
        require(not any(v.get("source") == source for v in service.get("volumes", []))
                and not any(k.endswith("_API_KEY") and value for k, value in env.items()),
                "Plaintext model credentials forbidden")
        require(len(mounts) == int(name in expected), "Unexpected model key consumer")
        if name in expected:
            require(mounts[0].get("target", "bailian") in ("bailian", BAILIAN_FILE)
                    and service.get("group_add") == [str(BAILIAN_GROUP)], "Invalid model secret access")
            require(all(env.get(k) == v for k, v in expected[name].items()), "Unexpected Beijing model configuration")
    read_key(private)


def ssh_target(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return str(ip) == value and not (ip.is_loopback or ip.is_multicast or ip.is_link_local
                                     or ip.is_unspecified or ip.is_reserved)


def prepare(private, state, app=None, auth=None, *, ssh_host=None):
    """Create a new private directory exclusively. Never rotate credentials on repeat."""
    tunnel = ssh_host is not None
    if tunnel:
        require(app is None and auth is None and ssh_target(ssh_host), "Expected the approved SSH host IPv4")
        app = auth = "127.0.0.1"
        browser_origin = login_origin = TUNNEL_ORIGIN
    else:
        require(re.fullmatch(DOMAIN, app or "") and re.fullmatch(DOMAIN, auth or "") and app != auth,
                "Expected two different DNS names")
        browser_origin, login_origin = f"https://{app}", f"https://{auth}"
    for directory in (private, state):
        require(not directory.exists() and not directory.is_symlink(), "Refusing to replace deployment data")
    private.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    for name in ("gate", "metrics"):
        (state / name).mkdir()
        (state / name).chmod(0o755)
    (state / "gate/maintenance").touch()

    def write(name, value):
        dest = private / name
        dest.write_text(value, encoding="utf-8", newline="\n")
        # File bind mounts need to work for several different non-root UIDs.
        # Only root can traverse the containing directory on the host.
        dest.chmod(0o444)
        return dest.as_posix()

    def password():
        return secrets.token_hex(20)

    values = {key: password() for key in (
        "PG_ADMIN_PASSWORD", "CONTRACT_POSTGRES_PASSWORD", "IDENTITY_DB_PASSWORD",
        "CONTRACT_KEYCLOAK_ADMIN_PASSWORD", "CONTRACT_RABBITMQ_PASSWORD",
        "CACHE_PASSWORD", "LIMITS_PASSWORD", "VECTOR_STORE_PASSWORD")}
    values.update({
        "APP_HOST": app, "AUTH_HOST": auth, "DEPLOY_TARGET": ssh_host if tunnel else app,
        "CONTRACT_BROWSER_ORIGIN": browser_origin, "CONTRACT_LOGIN_ORIGIN": login_origin,
        "CLOUD_PRIVATE": private.as_posix(), "CLOUD_STATE": state.as_posix(),
        "CONTRACT_DATABASE_URL": "postgresql+psycopg://contracts:${CONTRACT_POSTGRES_PASSWORD}@postgres:5432/contracts",
        "CONTRACT_AMQP_URL": "amqp://contracts:${CONTRACT_RABBITMQ_PASSWORD}@rabbitmq:5672/contracts",
        "CONTRACT_REDIS_URL": "redis://:${LIMITS_PASSWORD}@redis:6379/0",
        "CONTRACT_OIDC_ISSUER": login_origin + "/realms/contracts",
        "CONTRACT_OIDC_JWKS_URL": "http://keycloak:8080/realms/contracts/protocol/openid-connect/certs",
        "BAILIAN_WORKSPACE_ID": "",
    })
    for key, size in (("OBJECT_ADMIN", 9), ("OBJECT_PASSWORD", 24), ("OBJECT_ACCESS", 9),
                      ("OBJECT_SECRET", 24), ("CACHE_KEY", 32), ("DASHBOARD_PASSWORD", 22)):
        values[f"CONTRACT_{key}_FILE"] = write(key.lower() + ".key", secrets.token_hex(size))
    for kind, maximum, policy in (("limits", 48, "noeviction"), ("cache", 96, "allkeys-lru")):
        write(kind + ".conf", 'save ""\nappendonly no\n'
              f'maxmemory {maximum}mb\nmaxmemory-policy {policy}\nrequirepass {values[kind.upper()+"_PASSWORD"]}\n')
    admin = password()
    write("vector_admin.key", "root:" + admin)
    for role in ("read", "write"):
        write(f"vector_{role}.key", f"docpilot_{role}:" + password())
    write("milvus.yaml", f'common:\n  security:\n    authorizationEnabled: true\n    defaultRootPassword: "{admin}"\n')
    realm = json.loads((ROOT / "deploy/keycloak/contracts-realm.json").read_text("utf-8"))
    realm["sslRequired"] = "external"
    write("realm.json", json.dumps(realm))
    from async_stack import provision
    provision(private)
    env = private / "cloud.env"
    env.write_text("".join(f"{k}={v}\n" for k, v in values.items()), "utf-8", newline="\n")
    env.chmod(0o600)
    mode = private / "ingress"
    mode.write_text("ssh\n" if tunnel else "https\n", encoding="ascii", newline="\n")
    mode.chmod(0o600)


def fingerprint():
    """Refuse application-only deploys across an unreviewed host configuration change."""
    files = [*FILES, "keycloak/contracts-realm.json", "docker/originals-policy.json"]
    files.extend("docker/" + p.name for p in (ROOT / "deploy/docker").glob("staging*") if p.is_file())
    files.extend("../" + p.relative_to(ROOT).as_posix() for p in (ROOT / "services/go").rglob("*.sql"))
    for directory in ("cloud", "monitoring"):
        for path in (ROOT / "deploy" / directory).iterdir():
            if path.is_file() and (path.suffix in (".sql", ".json", ".yml", ".yaml", ".sh", ".py")
                                   or path.name in ("Caddyfile", "Caddyfile.ssh")):
                files.append(path.relative_to(ROOT / "deploy").as_posix())
    files.append("cloud/tests/restore_probe.py")
    files.extend("cloud/systemd/" + p.name for p in (ROOT / "deploy/cloud/systemd").glob("docpilot-cleanup.*"))
    digest = hashlib.sha256()
    for name in sorted(set(files)):
        digest.update(name.encode() + b"\0" + (ROOT / "deploy" / name).read_bytes() + b"\0")
    return digest.hexdigest()


def manifest(revision, api, frontend, uploads, importer, relay, version=VERSION):
    data = dict(revision=revision, api=api, frontend=frontend, uploads=uploads, importer=importer, relay=relay, version=version, config=fingerprint())
    validate(data)
    return data


def validate(data):
    require(isinstance(data, dict) and set(data) == {"version", "revision", *PACKAGES, "config"}
            and all(isinstance(v, str) for v in data.values()), "Invalid release fields")
    require(re.fullmatch(r"v(?:0|[1-9]\d{0,5})(?:\.(?:0|[1-9]\d{0,5})){2}", data["version"], re.ASCII)
            and re.fullmatch(HEX + "{40}", data["revision"]), "Invalid release version or revision")
    for key in PACKAGES:
        require(re.fullmatch("sha256:" + HEX + "{64}", data[key]), "Expected immutable image digest")
    require(data["config"] == fingerprint(), "Host configuration differs from the approved release")


def refs(data):
    validate(data)
    return {k: f"{package}@{data[k]}" for k, package in PACKAGES.items()}


def run(*args, data=None, timeout=180, env=None, cwd=None, output=subprocess.PIPE):
    try:
        result = subprocess.run(args, input=data, env=env, cwd=cwd, stdout=output, stderr=subprocess.PIPE,
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Failure(f"{args[0]} unavailable or timed out") from None
    require(result.returncode == 0, f"{args[0]} command failed (exit {result.returncode})")
    return (result.stdout or b"").decode().strip()


class Stack:
    def __init__(self, release, *, private=PRIVATE, state=STATE, project=PROJECT):
        self.release, self.private, self.state, self.project = release, private, state, project
        self.images = refs(release)
        self.env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "PROGRAMFILES", "PROGRAMDATA")}
        self.env.update(CONTRACT_IMAGE=self.images["api"], CONTRACT_FRONTEND_IMAGE=self.images["frontend"])
        self.env.update(UPLOAD_IMAGE=self.images["uploads"], IMPORT_IMAGE=self.images["importer"],
                        RELAY_IMAGE=self.images["relay"])
        runtime = private / "async/python"
        if runtime.is_file():
            self.env["DOCUMENT_PASSWORD"] = runtime.read_text()
        # Public CI drills do not need access to private GHCR packages.
        self.infrastructure = images()
        self.env.update({f"MIRROR_{key.upper()}": image.target if project == PROJECT else image.source
                         for key, image in self.infrastructure.items()})
        self.cmd = ["docker", "compose", "-p", project, "--env-file", str(private / "cloud.env")]
        for path in FILES:
            self.cmd.extend(["-f", str(ROOT / "deploy" / path)])
        marker = private / "ingress"
        self.access = marker.read_text("ascii").strip() if marker.is_file() and not marker.is_symlink() else ""
        if self.access in ACCESS:
            self.cmd.extend(["-f", str(ROOT / "deploy/cloud" / ACCESS[self.access])])

    def compose(self, *args, **kwargs):
        require(self.access in ACCESS, "Missing or invalid host ingress mode")
        return run(*self.cmd, *args, env=self.env, **kwargs)

    def config(self):
        return json.loads(self.compose("config", "--format", "json"))

    def check(self):
        model = self.config()
        services = model["services"]
        require(model["name"] == self.project and set(services) == set(INFRA) | set(APPS) | {"migrate", "vector-init", "upload-cleaner"},
                "Unexpected project/profile")
        for kind in ("volumes", "networks"):
            require(all(not v.get("external") and v["name"].startswith(self.project + "_")
                        for v in model[kind].values()), "Shared Docker resources prohibited")
        edge = services["edge"]["environment"]
        require(self.access in ACCESS and edge["ACCESS_MODE"] == self.access, "Unexpected ingress mode")
        if self.access == "ssh":
            require(ssh_target(edge["DEPLOY_TARGET"]) and edge["APP_HOST"] == edge["AUTH_HOST"] == "127.0.0.1",
                    "Tunnel access needs a separate SSH target and loopback hosts")
            browser_origin = login_origin = TUNNEL_ORIGIN
            ports = {("127.0.0.1", 18112, 18112)}
            caddyfile = "Caddyfile.ssh"
        else:
            require(edge["DEPLOY_TARGET"] == edge["APP_HOST"] != edge["AUTH_HOST"] and all(
                re.fullmatch(DOMAIN, edge[k]) for k in ("APP_HOST", "AUTH_HOST")), "Invalid HTTPS host")
            browser_origin, login_origin = "https://" + edge["APP_HOST"], "https://" + edge["AUTH_HOST"]
            ports = {("", 80, 80), ("", 443, 443)}
            caddyfile = "Caddyfile"
        for name, spec in services.items():
            require(not spec.get("build") and "@sha256:" in spec["image"] and spec.get("mem_limit")
                    and not spec.get("privileged") and spec.get("network_mode") != "host",
                    f"Unexpected runtime configuration for {name}")
            if name in (*APPS, "migrate", "vector-init", "upload-cleaner"):
                expected = self.images[component(name)]
                require(spec["image"] == expected, f"Unapproved image for {name}")
            else:
                image = self.infrastructure[INFRA[name]]
                expected = image.target if self.project == PROJECT else image.source
                require(spec["image"] == expected, f"Unapproved infrastructure image for {name}")
            published = {(p.get("host_ip", ""), int(p["published"]), p["target"]) for p in spec.get("ports", [])}
            allowed = {"edge": ports, "contract-grafana": {("127.0.0.1", 8312, 3000)}}
            require(published == allowed.get(name, set()), f"Unexpected port on {name}")
        for name in ("upload-relay", "document-worker", "contract-queue-metrics"):
            require(services[name]["environment"]["CONTRACT_INDEX_QUEUE"] == "", "Queue mismatch")
        api = services["api"]["environment"]
        require(services["frontend"]["environment"]["UPLOAD_UPSTREAM"] == "uploads:8080"
                and api["CONTRACT_UPLOAD_MANAGED"] == "1", "Upload routing mismatch")
        require(services["upload-cleaner"].get("restart") == "no"
                and services["upload-cleaner"]["command"] == ["clean"], "Unsafe cleanup defaults")
        for name, keys in {"upload-cleaner": {"cleaner", "pg_cleanup"}, "uploads": {"writer", "pg_front"}, "upload-worker": {"archive", "pg_worker", "mq_worker"},
                           "upload-relay": {"pg_relay", "mq_relay"}}.items():
            spec = services[name]
            require({item["source"] for item in spec["secrets"]} == keys and spec["read_only"]
                    and bool(spec.get("volumes")) == (name == "upload-worker"), "Upload privilege mismatch")
        identity = services["keycloak"]["environment"]
        require(identity["KC_HOSTNAME"] == login_origin and identity["CONTRACT_BROWSER_ORIGIN"] == browser_origin
                and services["frontend"]["environment"]["CONTRACT_OIDC_ISSUER"] == api["CONTRACT_OIDC_ISSUER"]
                and api["CONTRACT_OIDC_ISSUER"] == login_origin + "/realms/contracts"
                and api["CONTRACT_OIDC_JWKS_URL"] ==
                "http://keycloak:8080/realms/contracts/protocol/openid-connect/certs", "Unexpected OIDC configuration")
        if self.project == PROJECT:
            require(any(bind.get("target") == "/etc/caddy/Caddyfile"
                        and Path(bind["source"]) == ROOT / "deploy/cloud" / caddyfile
                        and bind.get("read_only") for bind in services["edge"]["volumes"]),
                    "Wrong ingress configuration")
            check_bailian(model, self.private)
            require(not any(api.get("CONTRACT_SUMMARY_" + k) for k in ("BASE_URL", "API_KEY", "MODEL"))
                    and api.get("CONTRACT_SUMMARY_STRATEGY") == "chat",
                    "Alternate summary path is disabled")
            require(any(bind.get("target") == "/gate" and bind.get("source") == str(self.state / "gate")
                        and bind.get("read_only") for bind in services["edge"]["volumes"]),
                    "Wrong maintenance directory")
        return edge
