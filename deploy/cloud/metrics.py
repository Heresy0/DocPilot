"""Linux host sampler. No monitoring container needs access to the Docker socket."""
import json
import re
import shutil
import time
from pathlib import Path

from backup import atomic, sql
from stack import require, run


def as_bytes(value):
    number, unit = re.fullmatch(r"([0-9.]+)\s*([KMGT]?i?B)", value).groups()
    exponent = ["B", "K", "M", "G", "T"].index(unit[0])
    return round(float(number) * (1024 if "i" in unit else 1000)**exponent)


def collect(s):
    sample = int(time.time())
    memory = Path("/proc/meminfo").read_text()
    available = int(re.search(r"MemAvailable:\s+(\d+)", memory)[1]) * 1024
    mount = run("docker", "info", "--format", "{{.DockerRootDir}}")
    disk = shutil.disk_usage(mount)
    rows = [f"docpilot_sample_seconds {sample}", f"docpilot_host_available_bytes {available}",
            f"docpilot_disk_free_bytes {disk.free}", f"docpilot_disk_total_bytes {disk.total}"]
    backup = s.state / "backup.json"
    if backup.exists():
        rows.append(f'docpilot_last_backup_seconds {int(json.loads(backup.read_text())["time"])}')
    model = s.config()["services"]
    from cleanup import samples
    rows.extend(samples(s, model["uploads"], sample))
    targets = {k for k, spec in model.items() if spec.get("restart") == "unless-stopped"}
    ids = {}
    for line in s.compose("ps", "--format", "{{.ID}} {{.Service}} {{.State}}").splitlines():
        cid, service, state = line.split()
        if service in targets and state == "running":
            require(re.fullmatch("[0-9a-f]{12,64}", cid), "Unexpected container ID")
            ids[cid[:12]] = service
    for service in sorted(targets):
        rows.append(f'docpilot_container_running{{service="{service}"}} {int(service in ids.values())}')
    if ids:
        stats = run("docker", "stats", "--no-stream", "--format", "{{json .}}", *ids, timeout=20)
        for line in stats.splitlines():
            data = json.loads(line)
            cid = data["ID"][:12]
            labels = f'service="{ids[cid]}",container="{cid}"'
            cpu = float(data["CPUPerc"].rstrip("%"))
            mem = as_bytes(data["MemUsage"].split("/")[0].strip())
            rows.append(f"docpilot_container_cpu_percent{{{labels}}} {cpu}")
            rows.append(f"docpilot_container_memory_bytes{{{labels}}} {mem}")
    from async_stack import position
    expected = position(s) == "async|go|shared|shared" and not s.compose("ps", "-q", "outbox-relay")
    rows.append(f"docpilot_async_owner_ok {int(expected)}")
    result = sql(s, "SELECT kind,state,sum(total),max(oldest_seconds) FROM uploads.event_backlog GROUP BY kind,state")
    for line in result.splitlines():
        kind, state, total, seconds = line.split("|")
        require(re.fullmatch("[a-z]+", kind) and re.fullmatch("[a-z]+", state), "Unexpected event label")
        labels = f'kind="{kind}",state="{state}"'
        rows.append(f"docpilot_events{{{labels}}} {int(total)}")
        rows.append(f"docpilot_event_age_seconds{{{labels}}} {float(seconds or 0)}")
    queues = s.compose("exec", "-T", "rabbitmq", "rabbitmqctl", "-q", "list_queues", "-p", "contracts",
                       "--no-table-headers", "name", "messages", "consumers", timeout=25)
    stats = {r.split()[0]: r.split()[1:] for r in queues.splitlines() if len(r.split()) == 3}
    for lane in ("single", "batch"):
        name = "contract.import." + lane
        pending, consumers = stats.get(name, ("0", "0"))
        rows.append(f'docpilot_import_consumers{{lane="{lane}"}} {int(consumers)}')
        rows.append(f'docpilot_import_pending{{lane="{lane}"}} {int(pending)}')
        rows.append(f'docpilot_import_dead{{lane="{lane}"}} {int(stats.get(name+".dead", ["0"])[0])}')
    atomic(s.state / "metrics/metrics", "\n".join(rows) + "\n", mode=0o644)
