"""Create a new loopback-only contract demo. Does not select or modify an existing deployment."""
import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from scripts.operations.service_secrets import create
from scripts.paths import ARTIFACT_WORKER, COMPOSE_DIR, MONITORING_DIR, ORIGINALS_POLICY, REALM_TEMPLATE, ROOT

FILES = ("compose.yaml", "compose.options.yaml", "compose.services.yaml", "compose.artifacts.yaml", "compose.monitoring.yaml")
PORTS = (18012, 18182, 18312)


def prepare(target, ports, image=None, frontend_image=None):
    if len(ports) != 3 or len(set(ports)) != 3 or any(not 1024 <= port <= 65535 for port in ports):
        raise ValueError("请指定三个不同的非特权端口")
    for tag in (image, frontend_image):
        if tag and not re.fullmatch(r"[a-z0-9][a-z0-9._/-]*:[a-zA-Z0-9_.-]+", tag):
            raise ValueError("请使用已存在的本机镜像标签")
    if bool(image) != bool(frontend_image) or (image and image == frontend_image):
        raise ValueError("离线运行需指定不同的应用镜像和前端镜像")
    if any(c in str(target) for c in '$"\r\n'):
        raise ValueError("请选择不含特殊字符的目录")
    target.mkdir(parents=True, exist_ok=False, mode=0o700)
    create(target / "keys")
    project = "contract-lab-" + secrets.token_hex(6)
    account = {"id": str(uuid4()), "username": "contract-demo", "enabled": True,
               "firstName": "Contract", "lastName": "Demo", "emailVerified": True,
               "email": "contract-demo@example.invalid",
               "credentials": [{"type": "password", "value": secrets.token_hex(16), "temporary": False}]}
    realm = json.loads(REALM_TEMPLATE.read_text("utf8"))
    realm["users"] = [account]
    template = (COMPOSE_DIR / ".env.example").read_text("utf8")
    replacements = {"POSTGRES_PASSWORD": secrets.token_hex(24), "RABBITMQ_PASSWORD": secrets.token_hex(24),
                    "KEYCLOAK_ADMIN_PASSWORD": secrets.token_hex(24), "OCR_ENABLED": "true",
                    "PORT": ports[0], "KEYCLOAK_PORT": ports[1], "REDIS_URL": "redis://redis:6379/0"}
    for key, value in replacements.items():
        template, count = re.subn(rf"^CONTRACT_{key}=.*$", f"CONTRACT_{key}={value}", template, flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f"模板字段异常 {key}")
    tag = image or f"enterprise-contract-platform:{project}"
    ui_tag = frontend_image or f"docpilot-frontend:{project}"
    template += f"\nCONTRACT_IMAGE={tag}\nCONTRACT_FRONTEND_IMAGE={ui_tag}\nCONTRACT_DASHBOARD_PORT={ports[2]}\n"
    overlay = {"services": {
        "keycloak": {"volumes": [{"type": "bind", "source": (target / "realm.json").as_posix(),
                                  "target": "/opt/keycloak/data/import/contracts-realm.json", "read_only": True}],
                     "environment": {"JAVA_OPTS_KC_HEAP": "-Xms64m -Xmx224m",
                                     "JAVA_OPTS_APPEND": "-XX:ActiveProcessorCount=2"}, "mem_limit": "680m"},
        "contract-grafana": {"mem_limit": "384m"},
        "contract-originals": {"mem_limit": "256m"},
        "contract-prometheus": {"mem_limit": "256m"},
    }}
    manifest = {"project": project, "ports": list(ports), "subject": account["id"],
                "image": tag, "frontend_image": ui_tag, "offline": bool(image)}
    for name, content in {"realm.json": json.dumps(realm, ensure_ascii=False),
                          "overlay.json": json.dumps(overlay), "run.json": json.dumps(manifest),
                          "lab.env": template, "login.txt": account["username"] + "\n" + account["credentials"][0]["value"] + "\n"}.items():
        path = target / name
        path.write_text(content, "utf8", newline="\n")
        path.chmod(0o444 if name == "realm.json" else 0o600)
    return manifest


def compose(target, config):
    cmd = ["docker", "compose", "--project-name", config["project"], "--project-directory", str(COMPOSE_DIR),
           "--env-file", str(target / "lab.env"), "--env-file", str(target / "keys/services.env")]
    for path in [*(COMPOSE_DIR / name for name in FILES), target / "overlay.json"]:
        cmd.extend(["-f", str(path)])
    return cmd + ["--profile", "local-oidc", "--profile", "local-redis"]


def validate(config, manifest, directory):
    if config["name"] != manifest["project"] or not re.fullmatch(r"contract-lab-[0-9a-f]{12}", config["name"]):
        raise ValueError("演示项目名异常")
    services = config["services"]
    exposed = [(k, p.get("host_ip"), int(p["published"])) for k, s in services.items() for p in s.get("ports", [])]
    expected = [(name, "127.0.0.1", value) for name, value in
                zip(("frontend", "keycloak", "contract-grafana"), manifest["ports"], strict=True)]
    if sorted(exposed) != sorted(expected):
        raise ValueError("仅允许三个回环端口")
    for section in ("volumes", "networks"):
        if any(info.get("external") or not info["name"].startswith(config["name"] + "_")
               for info in config[section].values()):
            raise ValueError("拒绝复用外部资源")
    for name in ("api", "document-worker", "index-worker", "outbox-relay", "contract-artifacts",
                 "contract-queue-metrics", "migrate"):
        if services[name]["image"] != manifest["image"]:
            raise ValueError("镜像设置不一致")
    if services["frontend"]["image"] != manifest["frontend_image"]:
        raise ValueError("前端镜像设置不一致")
    for item in services.values():
        for volume in item.get("volumes", []):
            if volume["type"] != "bind":
                continue
            source = Path(volume["source"]).resolve()
            known_source = (
                source.is_relative_to(directory)
                or source.is_relative_to(MONITORING_DIR)
                or source in {ORIGINALS_POLICY, ARTIFACT_WORKER, REALM_TEMPLATE}
            )
            if not volume.get("read_only") or not known_source:
                raise ValueError("拒绝未知文件挂载")
    if services["api"]["environment"]["CONTRACT_VECTOR_MODE"] != "lexical":
        raise ValueError("演示部署仅允许本地词法模式")


def await_ready(url):
    opener = build_opener(ProxyHandler({}))
    for _ in range(90):
        try:
            with opener.open(url, timeout=3) as result:
                if result.status == 200:
                    return
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError("演示服务启动超时，请检查本机 Docker 资源")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="demo", help="同一台机器上每个部署使用不同名称")
    parser.add_argument("--ports", type=int, nargs=3, default=PORTS, metavar=("APP", "LOGIN", "GRAFANA"))
    parser.add_argument("--offline-image", help="本地已有后端镜像，同时禁止拉取其他镜像")
    parser.add_argument("--offline-frontend-image", help="离线运行使用的本地前端镜像")
    parser.add_argument("--action", choices=("create", "prepare", "start", "stop", "status"), default="create")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", args.name):
        parser.error("名称仅允许小写英文、数字和短横线")
    directory = ROOT / ".secrets" / ("lab-" + args.name)
    if args.action in {"create", "prepare"}:
        if directory.exists():
            parser.error("该演示目录已存在，恢复已准备的部署请加 --action start")
        manifest = prepare(directory, args.ports, args.offline_image, args.offline_frontend_image)
    else:
        manifest = json.loads((directory / "run.json").read_text("utf8"))
    if "frontend_image" not in manifest:
        parser.error("旧演示环境仍使用单镜像，请用创建它的旧版脚本操作，或换名创建独立的双镜像演示。")
    cmd = compose(directory, manifest)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("CONTRACT_", "COMPOSE_"))}

    def run(*parts, capture=False):
        result = subprocess.run([*cmd, *parts], env=env, cwd=ROOT, check=True,
                                stdout=subprocess.PIPE if capture else None)
        return result.stdout

    validate(json.loads(run("config", "--format", "json", capture=True)), manifest, directory)
    print(f"本机演示项目 {manifest['project']}", flush=True)
    if args.action == "prepare":
        return
    if args.action == "stop":
        run("stop")
        return
    if args.action == "status":
        run("ps", "-a")
        return
    api, oidc, grafana = manifest["ports"]
    if args.action == "create":
        for port in (api, oidc, grafana):
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", port))
    if not manifest["offline"] and args.action == "create":
        run("build", "api", "frontend")
    if not manifest["offline"] and args.action == "start":
        for service, key in (("api", "image"), ("frontend", "frontend_image")):
            found = subprocess.run(["docker", "image", "inspect", manifest[key]], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if found.returncode:
                run("build", service)
    run("up", "--no-build", "--pull", "never" if manifest["offline"] else "missing", "-d", "--wait", "--wait-timeout", "240")
    await_ready(f"http://127.0.0.1:{oidc}/realms/contracts/.well-known/openid-configuration")
    await_ready(f"http://127.0.0.1:{api}/health/ready")
    if not (directory / "bootstrapped").exists():
        run("exec", "-T", "api", "python", "-m", "backend.app.contracts", "bootstrap", "--subject", manifest["subject"])
        (directory / "bootstrapped").touch(exist_ok=False)
    print(f"合同工作台 http://127.0.0.1:{api}/\n演示账号文件 {directory / 'login.txt'}")
    print(f"监控面板 http://127.0.0.1:{grafana}/d/contract-ops\n管理员密码文件 {directory / 'keys/dashboard_password.key'}")


if __name__ == "__main__":
    main()
