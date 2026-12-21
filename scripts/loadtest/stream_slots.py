"""HTTP stream slots, separately per lane. All traffic stays inside the lab."""

import json
import subprocess
from base64 import b64encode
from contextlib import contextmanager
from uuid import uuid4

from async_checks import idle
from batch import confirm, make, manifest
from lab import PROJECT, fresh_library, run, sql
from probe import call, create, document, key, save, spec, token

CLIENT = """
import base64, hashlib, http.client, json, sys, time
trial=json.load(sys.stdin)
data=base64.b64decode(trial["content"])
def connect():
    return http.client.HTTPConnection(trial["host"],8080,timeout=8)

def path(uid):
    return "/api/uploads/"+uid

def state(uid):
    with_conn=connect()
    try:
        with_conn.request("GET",path(uid),headers={"Authorization":trial["bearer"]})
        r=with_conn.getresponse()
        assert r.status==200, r.status
        return json.load(r)["state"]
    finally:
        with_conn.close()

def start(uid):
    c=connect()
    c.putrequest("PUT",path(uid)+"/content")
    c.putheader("Authorization",trial["bearer"])
    c.putheader("Content-Length",str(len(data)))
    c.endheaders(data[:1])
    return c

def finish(c,code):
    try:
        c.send(data[1:])
        r=c.getresponse()
        assert r.status==code,(r.status,code)
        if code==429:
            assert r.getheader("Retry-After")=="2"
            r.read()
        else:
            assert json.load(r)["sha256"]==hashlib.sha256(data).hexdigest()
        return code
    finally:
        c.close()

deadline=time.monotonic()+15
while True:
    try:
        assert state(trial["batch"][0])=="waiting"
        break
    except OSError:
        if time.monotonic()>=deadline:
            raise
        time.sleep(.2)
active={}
report={}
# Hold all batch slots before taking any single slot.
try:
    for lane in ("batch","single"):
        ids=trial[lane]
        for uid in ids[:-1]:
            active[uid]=start(uid)
            deadline=time.monotonic()+5
            while state(uid)!="receiving":
                assert time.monotonic()<deadline
                time.sleep(.03)
        report[lane]={"busy":finish(start(ids[-1]),429)}
        assert state(ids[-1])=="waiting"
    assert len(active)==trial["limit"]*2
    assert all(state(uid)=="receiving" for uid in active)
    report["active"]=len(active)
    report["success"]=[finish(c,200) for c in active.values()]
finally:
    for c in active.values():
        c.close()
time.sleep(2)
for lane in ("single","batch"):
    uid=trial[lane][-1]
    report[lane]["retry"]=finish(start(uid),200)
print(json.dumps(report))
"""


@contextmanager
def instance(limit):
    # A one-off with its own DNS name, no port and no aliases. Keep the
    # normal API available for setup and cross-process receipt checks.
    assert limit in (1, 2) and PROJECT == "dp-async-f6b8572"
    name = f"{PROJECT}-slots-{uuid4().hex[:12]}"
    args = [
        "run",
        "-d",
        "--rm",
        "--no-deps",
        "-T",
        "--name",
        name,
        "-e",
        f"UPLOAD_STREAMS={limit}",
        "-e",
        f"UPLOAD_BATCH_STREAMS={limit}",
        "uploads",
    ]
    run(args, capture=True)
    docker = ["docker", "--context", "desktop-linux"]
    labels = '{{.Id}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{index .Config.Labels "com.docker.compose.oneoff"}}|{{.Name}}'
    info = (
        subprocess.check_output(
            [*docker, "inspect", "--format", labels, name], text=True
        )
        .strip()
        .split("|")
    )
    assert (
        info[1:3] == [PROJECT, "uploads"]
        and info[3].lower() == "true"
        and info[4] == "/" + name
    ), info[1:]
    try:
        yield name
    finally:
        subprocess.run(
            [*docker, "stop", "--time", "15", info[0]], check=True, timeout=30
        )


def trial(limit):
    idle(True)
    s = token("writer")
    lib = fresh_library()
    data = document(uuid4().hex)
    singles = [
        call(s, "uploads", "POST", headers=key(), json=spec(lib, create(s, lib), data))[
            "id"
        ]
        for _ in range(limit + 1)
    ]
    prefix = uuid4().hex
    path, batch = confirm(
        s, manifest(lib, [make(i + 1, prefix, data) for i in range(limit + 1)]), key()
    )
    rows = [row["upload_id"] for row in batch["items"]]
    with instance(limit) as host:
        job = {
            "host": host,
            "limit": limit,
            "batch": rows,
            "single": singles,
            "content": b64encode(data).decode(),
            "bearer": s.headers["Authorization"],
        }
        observed = json.loads(
            run(
                ["exec", "-T", "api", "python", "-c", CLIENT],
                stdin=json.dumps(job),
                capture=True,
            )
        )
    for uid in singles + rows:
        item = call(s, "uploads/" + uid)
        assert item["state"] == "staged" and not item.get("receipt")
    assert (
        sql(f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{lib}'")
        == "0"
    )
    for uid in singles:
        call(s, f"uploads/{uid}/cancel", "POST")
    call(s, path + "/cancel", "POST")
    save(
        "stream-slots",
        {"limit": limit, "singles": singles, "batch": rows, "observed": observed},
    )
    print(limit, observed, flush=True)


if __name__ == "__main__":
    trial(1)
    trial(2)
