"""Snapshot only the synthetic project's public topology and build identities."""

import json
import subprocess
from hashlib import sha256

from lab import LAB, PROJECT, ROOT, query, run
from measure import DOCKER
from probe import save


def output(command):
    return subprocess.check_output(command, cwd=ROOT, timeout=30, text=True).strip()


def inspect():
    # Select fields server-side. Never dump Config.Env, command lines, host
    # paths, credential mounts, generated compose files, or container logs.
    fmt = (
        '{{index .Config.Labels "com.docker.compose.service"}}|'
        '{{index .Config.Labels "com.docker.compose.project"}}|'
        "{{.Config.Image}}|{{.Image}}|{{.HostConfig.Memory}}|{{.HostConfig.NanoCpus}}|"
        "{{range $n,$v := .NetworkSettings.Networks}}{{$n}},{{end}}|"
        '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}},{{end}}{{end}}|'
        "{{json .NetworkSettings.Ports}}"
    )
    names = run(["ps", "--format", "{{.Name}}"], capture=True).splitlines()
    assert names and all(name.startswith(PROJECT + "-") for name in names)
    containers = output(
        [*DOCKER, "inspect", "--type", "container", "--format", fmt, *names]
    )
    services = {}
    exposed = {}
    internal = PROJECT + "_default"
    assert (
        output([*DOCKER, "network", "inspect", "--format", "{{.Internal}}", internal])
        == "true"
    )
    for line in containers.splitlines():
        name, project, image, ident, mem, cpu, net, mounts, ports = line.split("|")
        assert project == PROJECT and name not in services
        networks = sorted(filter(None, net.split(",")))
        if name not in {"frontend", "keycloak"}:
            assert networks == [internal], name
        for bindings in (json.loads(ports) or {}).values():
            for binding in bindings or []:
                assert binding["HostIp"] == "127.0.0.1" and name not in exposed
                exposed[name] = int(binding["HostPort"])
        services[name] = {
            "image": image,
            "image_id": ident,
            "memory_bytes": int(mem),
            "nano_cpus": int(cpu),
            "networks": networks,
            "volumes": sorted(filter(None, mounts.split(","))),
        }
    assert exposed == {"frontend": 31842, "keycloak": 31843}
    for service in ("api", "document-worker", "upload-worker"):
        assert PROJECT + "_originals" in services[service]["volumes"]
    for service in ("uploads", "upload-relay"):
        assert PROJECT + "_originals" not in services[service]["volumes"]
    for service in ("postgres", "contract-originals", "contract-milvus", "rabbitmq"):
        assert any(n.startswith(PROJECT + "_") for n in services[service]["volumes"])
    database = query("""SELECT current_database() AS name,current_setting('server_version') AS server,
       (SELECT version_num FROM public.contract_schema_version) AS revision,pg_is_in_recovery() AS standby,
       to_regclass('uploads.sessions') IS NOT NULL AND to_regclass('public.contract_versions') IS NOT NULL AS colocated""")[
        0
    ]
    assert (
        database["name"] == "contracts"
        and database["colocated"]
        and not database["standby"]
    )
    host = output(
        [*DOCKER, "info", "--format", "{{.ServerVersion}} {{.NCPU}} {{.MemTotal}}"]
    ).split()
    save(
        "lab-environment",
        {
            "project": PROJECT,
            "git_head": output(["git", "rev-parse", "HEAD"]),
            "upload_sha256": sha256((LAB / "upload").read_bytes()).hexdigest(),
            "docker": host[0],
            "vm_cpus": int(host[1]),
            "vm_bytes": int(host[2]),
            "services": services,
            "database": database,
            "loopback": exposed,
        },
    )
    print("verified isolated services", len(services), database, exposed)


if __name__ == "__main__":
    inspect()
