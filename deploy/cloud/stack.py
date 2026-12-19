"""Trusted Compose inputs. No implicit project, environment, build, or pull."""
import hashlib
import json
import os
import re
import secrets
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from mirrors import images

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = Path("/etc/docpilot")
STATE = Path("/var/lib/docpilot")
PROJECT = "docpilot-prod"
FILES = ("compose/compose.yaml", "compose/compose.services.yaml",
         "compose/compose.monitoring.yaml", "cloud/compose.yaml")
PACKAGES = {"api": "ghcr.io/heresy0/docpilot-api", "frontend": "ghcr.io/heresy0/docpilot-frontend"}
APPS = ("api", "frontend", "outbox-relay", "document-worker", "contract-queue-metrics", "host-metrics")
INFRA = {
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


def prepare(private, state, app, auth):
    """Create a new private directory exclusively. Never rotate credentials on repeat."""
    require(re.fullmatch(DOMAIN, app) and re.fullmatch(DOMAIN, auth) and app != auth,
            "Expected two different DNS names")
    for directory in (private, state):
        require(not directory.exists(), "Refusing to replace deployment data")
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
        "APP_HOST": app, "AUTH_HOST": auth,
        "CLOUD_PRIVATE": private.as_posix(), "CLOUD_STATE": state.as_posix(),
        "CONTRACT_DATABASE_URL": "postgresql+psycopg://contracts:${CONTRACT_POSTGRES_PASSWORD}@postgres:5432/contracts",
        "CONTRACT_AMQP_URL": "amqp://contracts:${CONTRACT_RABBITMQ_PASSWORD}@rabbitmq:5672/contracts",
        "CONTRACT_REDIS_URL": "redis://:${LIMITS_PASSWORD}@redis:6379/0",
        "CONTRACT_OIDC_ISSUER": f"https://{auth}/realms/contracts",
        "CONTRACT_OIDC_JWKS_URL": "http://keycloak:8080/realms/contracts/protocol/openid-connect/certs",
        "CONTRACT_EMBEDDING_BASE_URL": "",
        "CONTRACT_EMBEDDING_API_KEY": "",
        "CONTRACT_EMBEDDING_MODEL": "",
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
    env = private / "cloud.env"
    env.write_text("".join(f"{k}={v}\n" for k, v in values.items()), "utf-8", newline="\n")
    env.chmod(0o600)


def fingerprint():
    """Refuse application-only deploys across an unreviewed host configuration change."""
    files = [*FILES, "keycloak/contracts-realm.json", "docker/originals-policy.json"]
    for directory in ("cloud", "monitoring"):
        for path in (ROOT / "deploy" / directory).iterdir():
            if path.is_file() and (path.suffix in (".json", ".yml", ".yaml", ".sh", ".py") or path.name == "Caddyfile"):
                files.append(path.relative_to(ROOT / "deploy").as_posix())
    digest = hashlib.sha256()
    for name in sorted(set(files)):
        digest.update(name.encode() + b"\0" + (ROOT / "deploy" / name).read_bytes() + b"\0")
    return digest.hexdigest()


def manifest(revision, api, frontend, version=VERSION):
    data = dict(revision=revision, api=api, frontend=frontend, version=version, config=fingerprint())
    validate(data)
    return data


def validate(data):
    require(isinstance(data, dict) and set(data) == {"version", "revision", "api", "frontend", "config"}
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
        # Public CI drills do not need access to private GHCR packages.
        self.infrastructure = images()
        self.env.update({f"MIRROR_{key.upper()}": image.target if project == PROJECT else image.source
                         for key, image in self.infrastructure.items()})
        self.cmd = ["docker", "compose", "-p", project, "--env-file", str(private / "cloud.env")]
        for path in FILES:
            self.cmd.extend(["-f", str(ROOT / "deploy" / path)])

    def compose(self, *args, **kwargs):
        return run(*self.cmd, *args, env=self.env, **kwargs)

    def config(self):
        return json.loads(self.compose("config", "--format", "json"))

    def check(self):
        model = self.config()
        services = model["services"]
        require(model["name"] == self.project and set(services) == set(INFRA) | set(APPS) | {"migrate", "vector-init"},
                "Unexpected project/profile")
        for kind in ("volumes", "networks"):
            require(all(not v.get("external") and v["name"].startswith(self.project + "_")
                        for v in model[kind].values()), "Shared Docker resources prohibited")
        for name, spec in services.items():
            require(not spec.get("build") and "@sha256:" in spec["image"] and spec.get("mem_limit")
                    and not spec.get("privileged") and spec.get("network_mode") != "host",
                    f"Unexpected runtime configuration for {name}")
            if name in (*APPS, "migrate", "vector-init"):
                expected = self.images["frontend" if name == "frontend" else "api"]
                require(spec["image"] == expected, f"Unapproved image for {name}")
            else:
                image = self.infrastructure[INFRA[name]]
                expected = image.target if self.project == PROJECT else image.source
                require(spec["image"] == expected, f"Unapproved infrastructure image for {name}")
            published = {(p.get("host_ip", ""), int(p["published"]), p["target"]) for p in spec.get("ports", [])}
            allowed = {"edge": {("", 80, 80), ("", 443, 443)},
                       "contract-grafana": {("127.0.0.1", 8312, 3000)}}
            require(published == allowed.get(name, set()), f"Unexpected port on {name}")
        for name in ("outbox-relay", "document-worker", "contract-queue-metrics"):
            require(services[name]["environment"]["CONTRACT_INDEX_QUEUE"] == "", "Queue mismatch")
        edge = services["edge"]["environment"]
        require(edge["APP_HOST"] != edge["AUTH_HOST"] and all(
            re.fullmatch(DOMAIN, edge[k]) for k in ("APP_HOST", "AUTH_HOST")), "Invalid HTTPS host")
        api = services["api"]["environment"]
        require(api["CONTRACT_OIDC_ISSUER"] == f'https://{edge["AUTH_HOST"]}/realms/contracts'
                and api["CONTRACT_OIDC_JWKS_URL"] ==
                "http://keycloak:8080/realms/contracts/protocol/openid-connect/certs", "Unexpected OIDC configuration")
        if self.project == PROJECT:
            for key in ("CONTRACT_EMBEDDING_BASE_URL", "CONTRACT_RERANK_URL"):
                if not api.get(key):
                    continue
                url = urlsplit(api[key])
                require(url.scheme == "https" and url.hostname and not url.username and not url.password
                        and not url.fragment and not url.query, "Configure a private model endpoint over HTTPS")
            require(not api.get("CONTRACT_SUMMARY_BASE_URL") and not api.get("CONTRACT_SUMMARY_API_KEY"),
                    "Cloud release does not enable external generation")
            require(any(bind.get("target") == "/gate" and bind.get("source") == str(self.state / "gate")
                        and bind.get("read_only") for bind in services["edge"]["volumes"]),
                    "Wrong maintenance directory")
        return edge
