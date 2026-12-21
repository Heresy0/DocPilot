"""Local disposable lab. No inherited application environment or default compose project."""

import json
import os
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "deploy/compose"
LAB = ROOT / "tmp/go-reg-lab"
PROJECT = "dp-async-f6b8572"
KC = "http://127.0.0.1:31843"
WEB = "http://127.0.0.1:31842"


def initialize():
    LAB.mkdir(parents=True, exist_ok=False)
    (LAB / "bin").mkdir()
    realm = json.loads(
        (ROOT / "deploy/keycloak/contracts-realm.json").read_text("utf8")
    )
    realm["clients"][0]["directAccessGrantsEnabled"] = True
    realm["accessTokenLifespan"] = 1200
    realm["users"] = [
        {
            "username": name,
            "id": str(uuid.uuid4()),
            "enabled": True,
            "emailVerified": True,
            "email": name + "@example.invalid",
            "firstName": "Synthetic",
            "lastName": "Test",
            "credentials": [
                {"type": "password", "temporary": False, "value": secrets.token_hex(18)}
            ],
        }
        for name in ("writer", "peer", "outside", "reader", "none")
    ]
    (LAB / "realm.json").write_text(json.dumps(realm))
    for name in (
        "admin",
        "password",
        "access",
        "secret",
        "archive",
        "writer",
        "cleaner",
        "auditor",
        "pg",
        "pg_front",
        "pg_worker",
        "pg_relay",
        "pg_cleanup",
        "pg_audit",
    ):
        (LAB / name).write_text(secrets.token_hex(20))
    (LAB / "cache").write_text(secrets.token_hex(32))
    pg, mq = secrets.token_hex(20), secrets.token_hex(20)
    (LAB / "amqp").write_text(f"amqp://contracts:{mq}@rabbitmq/contracts")
    values = {
        "IMAGE": "docpilot-split-test:api-20261214-r1",
        "POSTGRES_PASSWORD": pg,
        "DATABASE_URL": f"postgresql+psycopg://contracts:{pg}@postgres/contracts",
        "RABBITMQ_PASSWORD": mq,
        "AMQP_URL": f"amqp://contracts:{mq}@rabbitmq/contracts",
        "PORT": 31842,
        "KEYCLOAK_PORT": 31843,
        "KEYCLOAK_PUBLIC_ORIGIN": KC,
        "BROWSER_ORIGIN": WEB,
        "KEYCLOAK_ADMIN_PASSWORD": secrets.token_hex(20),
        "OIDC_ISSUER": KC + "/realms/contracts",
        "OIDC_JWKS_URL": "http://keycloak:8080/realms/contracts/protocol/openid-connect/certs",
        "VECTOR_MODE": "milvus",
        "MILVUS_URI": "http://contract-milvus:19530",
        "MILVUS_COLLECTION": "contract_hybrid_upload",
        "EMBEDDING_BASE_URL": "http://contract-model-fixture:8080/v1",
        "EMBEDDING_API_KEY": "fixture",
        "EMBEDDING_MODEL": "fixture-embedding",
        "RERANK_URL": "http://contract-model-fixture:8080/rerank",
        "RERANK_API_KEY": "fixture",
        "RERANK_MODEL": "fixture-rerank",
        "REDIS_URL": "redis://redis:6379/0",
        "CACHE_KEY_FILE": (LAB / "cache").as_posix(),
    }
    for key in ("admin", "password", "access", "secret"):
        values["OBJECT_" + key.upper() + "_FILE"] = (LAB / key).as_posix()
    (LAB / "lab.env").write_text(
        "".join(f"CONTRACT_{k}={v}\n" for k, v in values.items())
    )


def run(args, *, capture=False, stdin=None):
    if args == ["init"]:
        initialize()
        return
    if args == ["db-shared"]:
        cmd = (ROOT / "services/go/shared.sql").read_text("utf8")
        # The lab already mounts this worktree's migrations read-only.
        run(
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "-X",
                "-U",
                "contracts",
                "-d",
                "contracts",
            ],
            stdin=cmd.replace(r"\ir migrations/008.sql", r"\i /migrations/008.sql"),
        )
        return
    if (
        len(args) == 3
        and args[0] == "destination"
        and args[1] in ("import", "document")
        and args[2] in ("legacy", "paused", "shared")
    ):
        return run(
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-v",
                "source=" + args[1],
                "-v",
                "target=" + args[2],
                "-U",
                "contracts",
                "-d",
                "contracts",
            ],
            stdin=(ROOT / "services/go/destination.sql").read_text("utf8"),
            capture=capture,
        )
    if args == ["db"]:
        run(
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "-X",
                "-U",
                "contracts",
                "-d",
                "contracts",
            ],
            stdin=(ROOT / "scripts/loadtest/db.sql").read_text("utf8"),
        )
        return
    if (
        args[:1] == ["mode"]
        and len(args) == 2
        and args[1] in {"go", "legacy", "paused", "async"}
    ):
        run(
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-v",
                "target=" + args[1],
                "-U",
                "contracts",
                "-d",
                "contracts",
            ],
            stdin=(ROOT / "services/go/switch.sql").read_text("utf8"),
        )
        return
    if args == ["seed"]:
        for user in json.loads((LAB / "realm.json").read_text())["users"][:3]:
            run(
                [
                    "exec",
                    "-T",
                    "api",
                    "python",
                    "-m",
                    "backend.app.contracts",
                    "bootstrap",
                    "--subject",
                    user["id"],
                    "--user",
                    user["username"],
                    "--tenant",
                    "Other" if user["username"] == "outside" else "Lab",
                ]
            )
        return
    compose = [
        "docker",
        "--context",
        "desktop-linux",
        "compose",
        "-p",
        PROJECT,
        "--env-file",
        str(LAB / "lab.env"),
        "--profile",
        "local-oidc",
        "--profile",
        "local-redis",
        "--profile",
        "hybrid-fixture",
    ]
    for name in (
        "compose.yaml",
        "compose.services.yaml",
        "compose.hybrid.yaml",
        "compose.upload-lab.yaml",
    ):
        compose.extend(["-f", str(BASE / name)])
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CONTRACT_", "COMPOSE_", "DOCKER_HOST", "DOCKER_CONTEXT"))
    }
    if "-e" in args:
        for key in ("CONTRACT_TEST_DATABASE_URL", "CONTRACT_TEST_AMQP_URL"):
            if key in args and key in os.environ:
                env[key] = os.environ[key]
    return subprocess.run(
        compose + args,
        cwd=ROOT,
        env=env,
        check=True,
        input=stdin,
        stdout=subprocess.PIPE if capture else None,
        text=True,
        encoding="utf8",
    ).stdout


def wait_uploads():
    import time

    import requests

    with requests.Session() as c:
        c.trust_env = False
        for _ in range(60):
            try:
                if c.get(WEB + "/api/uploads/clock", timeout=3).status_code == 401:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.25)
    raise TimeoutError("lab uploads not ready")


def sql(statement):
    return run(
        [
            "exec",
            "-T",
            "postgres",
            "psql",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "contracts",
            "-d",
            "contracts",
        ],
        capture=True,
        stdin=statement,
    ).strip()


def query(statement):
    return json.loads(sql(f"SELECT COALESCE(json_agg(r),'[]') FROM ({statement}) r;"))


def fresh_library():
    """Reserve an empty restricted namespace for a single immutable run."""
    new = str(uuid.uuid4())
    sql(f"""BEGIN;
      INSERT INTO knowledge_bases(id,tenant_id,name,visibility,status,publication_mode,created_at,updated_at)
      SELECT '{new}',id,'Synthetic-{new}','restricted','active','manual',now(),now() FROM tenants WHERE name='Lab';
      INSERT INTO knowledge_base_user_grants(tenant_id,knowledge_base_id,user_id,permission,created_at,updated_at)
      SELECT u.tenant_id,'{new}',u.id,'admin',now(),now() FROM users u JOIN tenants t ON t.id=u.tenant_id
      WHERE t.name='Lab' AND u.name IN ('writer','peer');
      COMMIT;""")
    assert sql(f"SELECT count(*) FROM contracts WHERE knowledge_base_id='{new}'") == "0"
    return new


if __name__ == "__main__":
    run(sys.argv[1:])
