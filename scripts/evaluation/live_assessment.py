"""Isolated local-model assessment. No existing project or API URL is accepted."""
import argparse
import json
import os
import re
import secrets
import subprocess as sp
import time
from ipaddress import IPv4Network
from pathlib import Path

import requests

from scripts.evaluation import hybrid_smoke as smoke
from scripts.evaluation.mixed_corpus import materialize
from scripts.evaluation.mixed_eval import Assessment, expect, save
from scripts.operations.service_secrets import create
from scripts.paths import COMPOSE_DIR

OBS = r"""
import httpx,json
with httpx.Client(timeout=5,trust_env=False) as c:
    prom='http://contract-prometheus:9090/api/v1'
    targets=c.get(prom+'/targets').json()['data']['activeTargets']
    rules=c.get(prom+'/rules').json()['data']['groups']
    alerts=c.get('http://contract-alertmanager:9093/api/v2/alerts').json()
    values=c.get(prom+'/query',params={'query':'contract_broker_up'}).json()['data']['result']
    print(json.dumps({'targets':{i['labels']['job']:i['health'] for i in targets},
                      'rules':sum(len(g['rules']) for g in rules), 'alerts':[a['labels']['alertname'] for a in alerts],
                      'broker_up':bool(values) and float(values[0]['value'][1])==1}))
"""

TIMING = r"""
import json
from sqlalchemy import text
from backend.app.core.config import database_url
from backend.app.db.session import create_database_engine
with create_database_engine(database_url()).connect() as db:
    results=db.execute(text('''SELECT stage, status, count(*), avg(extract(epoch from finished_at-started_at)),
        percentile_cont(0.95) within group (order by extract(epoch from finished_at-started_at)),
        percentile_cont(0.99) within group (order by extract(epoch from finished_at-started_at))
        FROM contract_stage_runs GROUP BY stage,status''')).all()
    print(json.dumps({stage+'_'+status:{'count':n,'mean_s':float(mean),'p95_s':float(p95),'p99_s':float(p99)}
        for stage,status,n,mean,p95,p99 in results}))
"""


def setup(args):
    where = args.output.resolve()
    where.mkdir(exist_ok=False, parents=True, mode=0o700)
    materials = args.reranker_dir.resolve()
    if not all((materials / name).is_file() for name in ("model_quint8_avx2.onnx", "tokenizer.json")):
        raise ValueError("Local reranker assets are required")
    name = "contracts-real-" + secrets.token_hex(6)
    for key in tuple(os.environ):
        if key.startswith(("COMPOSE_", "CONTRACT_")):
            del os.environ[key]
    files = create(where / ".secrets")
    primary = (COMPOSE_DIR / ".env.example").read_text("utf-8")
    models = (COMPOSE_DIR / ".env.local-models.example").read_text("utf-8")
    overrides = {
        "POSTGRES_PASSWORD": secrets.token_hex(20), "RABBITMQ_PASSWORD": secrets.token_hex(20),
        "KEYCLOAK_ADMIN_PASSWORD": secrets.token_hex(20), "VECTOR_OBJECT_PASSWORD": secrets.token_hex(20),
        "RERANK_API_KEY": secrets.token_hex(20), "RERANK_IMAGE": args.reranker_image,
        "RERANK_ASSET_DIR": '"' + materials.as_posix() + '"', "MILVUS_COLLECTION": name.replace("-", "_"),
        "MODEL_NETWORK_SUBNET": str(args.model_subnet), "OCR_ENABLED": "true",
        "PORT": str(args.port), "KEYCLOAK_PORT": str(args.port + 1),
    }
    for key, val in overrides.items():
        match = "^CONTRACT_" + key + "=.*$"
        target = "CONTRACT_" + key + "=" + val
        primary = re.sub(match, lambda m: target, primary, flags=re.M)
        models = re.sub(match, lambda m: target, models, flags=re.M)
    primary += f"\nCONTRACT_DASHBOARD_PORT={args.port + 2}\nCONTRACT_IMAGE={args.image}\n"
    env, local, limit = where / ".env", where / "local.private.env", where / "resources.yaml"
    env.write_text(primary, "utf8")
    local.write_text(models, "utf8")
    # Apply limits only to the isolated assessment project. Stagger memory-heavy
    # steps so collection DDL, OCR, ranking and Grafana never all run together.
    limits = {
        "postgres": 180, "rabbitmq": 246, "keycloak": 576, "contract-etcd": 132,
        "contract-minio": 180, "contract-milvus": 640, "contract-reranker": 680,
        "contract-cache": 128, "contract-originals": 180, "contract-prometheus": 184,
        "contract-alertmanager": 96, "contract-grafana": 352, "contract-queue-metrics": 184,
        "api": 544, "index-worker": 452, "document-worker": 480, "outbox-relay": 218, "migrate": 280,
    }
    services = {name: {"mem_limit": f"{mb}m", "memswap_limit": f"{mb}m", "cpus": 1.75, "restart": "no"}
                for name, mb in limits.items()}
    # This private assessment reads internal metrics and never launches the UI.
    # Keep the temporary loopback probe scoped to this one-off project.
    services["frontend"] = {"profiles": ["unused-ui"]}
    services["api"]["ports"] = [f"127.0.0.1:{args.port}:8000"]
    services["keycloak"]["environment"] = {"JAVA_OPTS_KC_HEAP": "-Xms64m -Xmx224m",
                                           "JAVA_OPTS_APPEND": "-XX:ActiveProcessorCount=2"}
    services["contract-milvus"]["environment"] = {"GOMAXPROCS": "2", "OMP_NUM_THREADS": "2"}
    for service_name in ("api", "document-worker", "index-worker", "outbox-relay"):
        services[service_name]["environment"] = {"MALLOC_ARENA_MAX": "2", "OPENBLAS_NUM_THREADS": "1"}
    network = {"default": {"ipam": {"config": [{"subnet": str(args.subnet)}]}}}
    save(limit, {"networks": network, "services": services})
    cmd = ["docker", "compose", "--project-name", name, "--env-file", str(env), "--env-file", str(local),
           "--env-file", str(files)]
    for filename in ("compose.yaml", "compose.options.yaml", "compose.local-models.yaml", "compose.services.yaml",
                     "compose.services.local.yaml", "compose.monitoring.yaml"):
        cmd += ["-f", str(COMPOSE_DIR / filename)]
    cmd += ["-f", str(limit), "--profile", "local-oidc"]
    config = json.loads(sp.check_output([*cmd, "config", "--format", "json"]))
    expect(re.fullmatch(r"contracts-real-[a-f0-9]{12}", name) and config["name"] == name and
           not sp.check_output([*cmd, "ps", "-a", "-q"]).strip(), "Not a fresh stack")
    for kind in ("volume", "network"):
        expect(not sp.check_output(["docker", kind, "ls", "-q", "--filter", "label=com.docker.compose.project=" + name]),
               "Existing project objects")
        expect(all(not v.get("external") and v["name"].startswith(name + "_") for v in config[kind + "s"].values()),
               "Not isolated")
    host_ports = [(s["host_ip"], int(s["published"])) for cfg in config["services"].values() for s in cfg.get("ports", [])]
    expect(sorted(host_ports) == [("127.0.0.1", args.port + i) for i in range(3)], "Only temporary loopback ports allowed")
    for image in {item["image"] for item in config["services"].values()}:
        sp.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image])
    app = config["services"]["api"]["environment"]
    expect(app["CONTRACT_EMBEDDING_BASE_URL"] == smoke.LOCAL_EMBEDDING and
           app["CONTRACT_RERANK_URL"] == "http://contract-reranker:8080/rerank" and
           app["CONTRACT_SUMMARY_STRATEGY"] == "rerank" and not app.get("CONTRACT_SUMMARY_BASE_URL"),
           "Only local inference is allowed")
    save(where / "run.json", {"project": name, "image": args.image, "embedding": app["CONTRACT_EMBEDDING_MODEL"],
                             "reranker": app["CONTRACT_RERANK_MODEL"], "analysis": app["CONTRACT_LOCAL_ANALYSIS_MODEL"]})
    return cmd, config


def eventually(check, timeout, condition):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = check()
            if condition(last):
                return last
        except (requests.RequestException, sp.CalledProcessError):
            pass
        time.sleep(4)
    raise RuntimeError(f"Service check timeout; last status: {str(last)[:320]}")


def ready_observation(data):
    return (data["targets"] == {"contract-api": "up", "contract-broker": "up"} and
            data["broker_up"] and data["rules"] >= 8 and "ContractServiceUnavailable" not in data["alerts"])


def run(args):
    where = args.output.resolve()
    command, config = setup(args)
    materialize(where / "corpus", args.font)
    env = dict(os.environ)
    print("Starting isolated assessment", config["name"], flush=True)

    def compose(*parts):
        with (where / "services.log").open("ab") as log:
            sp.run([*command, *parts], check=True, stdout=log, stderr=sp.STDOUT, timeout=300)

    def observe():
        return smoke._inside_api(command, env, OBS)

    def start(*names):
        compose("up", "--wait", "--wait-timeout", "210", "--no-build", "--pull", "never", *names)

    try:
        start("contract-milvus", "index-worker")
        compose("exec", "-T", "index-worker", "python", "-m", "backend.app.contracts", "initialize-vectors")
        start("contract-grafana")
        dashboard = smoke._origin("contract-grafana", "3000", command)
        with requests.Session() as graph:
            graph.trust_env = False
            dashboard_password = (where / ".secrets" / "dashboard_password.key").read_text("ascii")
            panels = eventually(lambda: len(graph.get(dashboard + "/api/dashboards/uid/contract-ops",
                                                       auth=("admin", dashboard_password), timeout=10).json()
                                            .get("dashboard", {}).get("panels", [])), 90, lambda n: n >= 12)
        compose("stop", "--timeout", "10", "contract-grafana")
        start("api", "document-worker", "outbox-relay", "keycloak", "contract-cache")
        issuer = smoke._origin("keycloak", "8080", command)
        api = smoke._origin("api", "8000", command)
        credentials = config["services"]["keycloak"]["environment"]
        with requests.Session() as client:
            client.trust_env = False
            smoke._wait_keycloak(client, issuer)
            smoke._snapshot(command, env, {})
            with smoke._authenticated_fixture(client, api + "/api", issuer, command,
                                              credentials["KC_BOOTSTRAP_ADMIN_USERNAME"],
                                              credentials["KC_BOOTSTRAP_ADMIN_PASSWORD"]) as authenticate:
                def refresh():
                    authenticate()
                    smoke._wait_token(command, env, client, args.token_age)

                smoke._wait_token(command, env, client, args.token_age)
                assessment = Assessment(where, client, api + "/api", refresh)
                assessment.ingest()
                compose("stop", "--timeout", "12", "document-worker", "index-worker", "outbox-relay")
                start("contract-reranker", "contract-queue-metrics", "contract-prometheus", "contract-alertmanager")
                health = eventually(lambda: client.get(api + "/health/dependencies", timeout=15).json(), 120,
                                    lambda b: b.get("status") == "ready" and len(b["services"]) >= 7)
                print("Internal service probes", health, flush=True)
                monitoring = {"dashboard_panels": panels, "health": health,
                              "before": eventually(observe, 120, ready_observation)}
                save(where / "monitoring.json", monitoring)
                # Only the test exporter is interrupted. Workers already completed all writes.
                compose("stop", "--timeout", "6", "contract-queue-metrics")
                assessment.verify_fields()
                versions = smoke._snapshot(command, env, assessment.versions)
                expect(len(versions) == len(assessment.samples) and all(v["vector_records"] for v in versions),
                       "Incomplete real model index")
                for item in versions:
                    code = assessment.origins[item["version_id"]]["number"]
                    expect(item["current_version_id"] == assessment.current_ids[code], "Wrong current version")
                assessment.report["vector_records"] = sum(v["vector_records"] for v in versions)
                assessment.report["stages"] = smoke._inside_api(command, env, TIMING)
                assessment.verify_queries()
                monitoring["firing"] = eventually(observe, 140, lambda d: "ContractServiceUnavailable" in d["alerts"])
                compose("start", "contract-queue-metrics")
                assessment.portfolios()
                monitoring["recovered"] = eventually(observe, 150, ready_observation)
                save(where / "monitoring.json", monitoring)
                compose("stop", "--timeout", "8", "contract-prometheus", "contract-alertmanager", "contract-queue-metrics")
                assessment.speed()
                assessment.generation()
                metrics = client.get(api + "/metrics", timeout=15)
                metrics.raise_for_status()
                (where / "metrics.txt").write_text(metrics.text, "utf8")
                assessment.report["complete"] = True
                assessment.save()
                print("Completed mixed assessment", flush=True)
    finally:
        compose("stop", "--timeout", "15")
    expect(not sp.check_output([*command, "ps", "-q"]).strip(), "Isolated services still running")
    (where / "complete").write_text("stopped\n", "ascii")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--image", required=True)
    cli.add_argument("--reranker-image", required=True)
    cli.add_argument("--reranker-dir", type=Path, required=True)
    cli.add_argument("--font", type=Path, required=True, help="An installed CJK font used for synthetic scans")
    cli.add_argument("--subnet", type=IPv4Network, required=True)
    cli.add_argument("--model-subnet", type=IPv4Network, required=True)
    cli.add_argument("--port", type=int, required=True)
    cli.add_argument("--token-age", type=int, default=0)
    settings = cli.parse_args()
    if not all(net.is_private and not net.is_loopback and net.prefixlen in (26, 27)
               for net in (settings.subnet, settings.model_subnet)) or settings.subnet.overlaps(settings.model_subnet):
        cli.error("Two dedicated private subnets are required")
    if (not 10000 <= settings.port <= 64000 or not 0 <= settings.token_age <= 20 or
            not all(re.fullmatch(r"[a-z0-9_.:/-]+", x) for x in (settings.image, settings.reranker_image))):
        cli.error("Choose isolated high ports and local images")
    run(settings)
