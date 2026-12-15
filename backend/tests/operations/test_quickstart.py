import json
from pathlib import Path

import pytest

from scripts.development.quickstart import PORTS, compose, prepare, validate
from scripts.paths import ARTIFACT_WORKER, MONITORING_DIR, ORIGINALS_POLICY, REALM_TEMPLATE


def test_demo_secrets_and_isolation(tmp_path):
    target = tmp_path / "demo path"
    manifest = prepare(target, PORTS)
    with pytest.raises(FileExistsError):
        prepare(target, PORTS)
    assert "REPLACE_WITH" not in (target / "lab.env").read_text("utf8")
    identity = json.loads((target / "realm.json").read_text("utf8"))
    assert identity["users"][0]["id"] == manifest["subject"]
    assert identity["clients"][0]["attributes"]["pkce.code.challenge.method"] == "S256"
    assert (target / "login.txt").read_text("utf8").splitlines()[1] not in str(compose(target, manifest))
    assert len({p.read_bytes() for p in (target / "keys").glob("*.key")}) == 6
    command = compose(target, manifest)
    assert "--project-name" in command
    for index, part in enumerate(command):
        if part in {"--env-file", "-f"}:
            assert Path(command[index + 1]).is_file()
    assert manifest["project"] in manifest["image"]
    services = {key: {"image": manifest["image"]} for key in (
        "api", "document-worker", "index-worker", "outbox-relay", "contract-artifacts",
        "contract-queue-metrics", "migrate", "keycloak", "contract-grafana")}
    services["api"]["environment"] = {"CONTRACT_VECTOR_MODE": "lexical"}
    services["frontend"] = {"image": manifest["frontend_image"]}
    for i, key in enumerate(("frontend", "keycloak", "contract-grafana")):
        services[key]["ports"] = [{"host_ip": "127.0.0.1", "published": PORTS[i]}]
    config = {"name": manifest["project"], "services": services, "volumes": {}, "networks": {}}
    mounts = [ARTIFACT_WORKER, REALM_TEMPLATE, ORIGINALS_POLICY, MONITORING_DIR / "prometheus.yml"]
    assert all(path.is_file() for path in mounts)
    bindings = [{"type": "bind", "source": str(path), "read_only": True} for path in mounts]
    services["contract-artifacts"]["volumes"] = bindings
    validate(config, manifest, target)
    bindings[0]["read_only"] = False
    with pytest.raises(ValueError):
        validate(config, manifest, target)
    bindings[0].update(read_only=True, source=str(ARTIFACT_WORKER.with_name("service_secrets.py")))
    with pytest.raises(ValueError):
        validate(config, manifest, target)
    del services["contract-artifacts"]["volumes"]
    config["volumes"]["database"] = {"external": True}
    with pytest.raises(ValueError):
        validate(config, manifest, target)
    config["volumes"].clear()
    services["api"]["ports"] = services["frontend"]["ports"]
    with pytest.raises(ValueError):
        validate(config, manifest, target)
    del services["api"]["ports"]
    services["frontend"]["ports"][0]["host_ip"] = "0.0.0.0"
    with pytest.raises(ValueError):
        validate(config, manifest, target)


def test_invalid_ports_or_image_do_not_generate_secrets(tmp_path):
    for ports, image in [((0, 1, 2), None), ((18012, 18012, 18013), None), (PORTS, "a:lab\nOTHER=1")]:
        with pytest.raises(ValueError):
            prepare(tmp_path / "bad", ports, image)
        assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize(("api", "ui"), [
    ("platform:lab", None), (None, "frontend:lab"), ("shared:lab", "shared:lab"),
    ("platform:lab", "bad:one\nBAD=two"),
])
def test_offline_requires_distinct_application_and_frontend_tags(tmp_path, api, ui):
    with pytest.raises(ValueError):
        prepare(tmp_path / "bad", PORTS, api, ui)
    assert not (tmp_path / "bad").exists()


def test_offline_tags_belong_to_the_correct_services(tmp_path):
    target = tmp_path / "offline"
    manifest = prepare(target, PORTS, "platform:lab", "frontend:lab")
    assert manifest["offline"]
    values = (target / "lab.env").read_text("utf8").splitlines()
    assert "CONTRACT_IMAGE=platform:lab" in values
    assert "CONTRACT_FRONTEND_IMAGE=frontend:lab" in values
