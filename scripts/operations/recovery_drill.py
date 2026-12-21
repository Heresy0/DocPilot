"""Opt-in, isolated RabbitMQ/PostgreSQL recovery drill with the actual two worker processes.

Creates a fresh random project, never accepts a target project name, does not
start the web application or expose a port. Uses a private synthetic corpus.
"""
import argparse
import json
import os
import re
import secrets
import subprocess as sp
import time
from contextlib import contextmanager
from ipaddress import IPv4Network
from pathlib import Path

from scripts.operations.service_secrets import create
from scripts.paths import COMPOSE_DIR

SEED = r"""
from backend.app.storage.objects import Originals
from backend.app.db.contracts import Contract, ContractVersion, ContractTask, utcnow
from backend.app.workers.outbox import enqueue
from backend.app.core.config import database_url, storage_root
from backend.app.storage.local import store_original
from backend.app.db.models import Tenant, KnowledgeBase
from backend.app.db.session import create_database_engine, create_session_factory
from datetime import timedelta
from io import BytesIO
from sqlalchemy import select
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import json, sys
from uuid import uuid4

make = create_session_factory(create_database_engine(database_url()))
objects = Originals.from_environment()
start, count, copies = json.load(sys.stdin)
with make.begin() as db:
    if start == 1:
        home = Tenant(name="Worker drill tenant")
        db.add(home)
        db.flush()
        library = KnowledgeBase(tenant_id=home.id, name="Isolated drill")
        db.add(library)
        db.flush()
        record = Contract(tenant_id=home.id, knowledge_base_id=library.id,
                          title="Synthetic order", kind="procurement", number="DRILL-001")
        db.add(record)
        db.flush()
    else:
        record = db.scalars(select(Contract)).one()
    assert record.latest_version_no == start - 1
    for number in range(start, start + count):
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/Fi"): font})})
        content = DecodedStreamObject()
        content.set_data(f"BT /Fi 14 Tf 60 700 Td (The buyer shall pay within {number+10} days.) Tj ET".encode())
        page.replace_contents(content)
        file = BytesIO()
        writer.write(file)
        file.seek(0)
        key, digest, size = store_original(storage_root(),file,1024*1024,file_format="pdf")
        version = ContractVersion(id=uuid4(), tenant_id=record.tenant_id, knowledge_base_id=record.knowledge_base_id,
                                  contract_id=record.id, filename="Synthetic.pdf", file_format="pdf", number=number,
                                  object_key=key, sha256=digest, size_bytes=size)
        objects.store(version,storage_root())
        db.add(version)
        db.flush()
        task = ContractTask(version_id=version.id)
        db.add(task)
        db.flush()
        for _ in range(copies):
            enqueue(db, task.id, available_at=utcnow()+timedelta(hours=2))
        record.latest_version_no=number
print(count)
"""


def require(value, message):
    if not value:
        raise RuntimeError(message)


class Drill:
    def __init__(self, directory, image, subnet):
        self.directory = directory.resolve()
        self.project = "contracts-drill-" + secrets.token_hex(6)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "CONTRACT_"))}
        self.directory.mkdir(parents=True, exist_ok=False, mode=0o700)
        key_env = create(self.directory / ".secrets")
        settings = (COMPOSE_DIR / ".env.example").read_text("utf-8")
        for password in ("POSTGRES_PASSWORD", "RABBITMQ_PASSWORD", "KEYCLOAK_ADMIN_PASSWORD"):
            settings = re.sub("^CONTRACT_" + password + "=.*$", "CONTRACT_" + password + "=" + secrets.token_hex(20),
                              settings, flags=re.MULTILINE)
        env = self.directory / ".env"
        env.write_text(settings + "\nCONTRACT_TASK_LEASE_SECONDS=18\nCONTRACT_IMAGE=" + image + "\n", "utf-8")
        net = self.directory / "network.yaml"
        net.write_text("networks:\n  default:\n    ipam:\n      config:\n        - subnet: " + str(subnet) + "\n", "ascii")
        self.cmd = ["docker", "compose", "--project-name", self.project, "--env-file", str(env),
                    "--env-file", str(key_env), "-f", str(COMPOSE_DIR / "compose.yaml"), "-f", str(COMPOSE_DIR / "compose.options.yaml"),
                    "-f", str(COMPOSE_DIR / "compose.services.yaml"), "-f", str(net)]
        self.psql = ["exec", "-T", "postgres", "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
                     "-U", "contracts", "-d", "contracts"]
        self.report = {"project": self.project, "image": image}

    def call(self, *args, data=None, timeout=120, binary=False):
        proc = sp.run(args, env=self.env, input=data, capture_output=True, check=False, timeout=timeout)
        if proc.returncode:
            # Keep details local. The caller's console never receives database connection strings or credentials.
            (self.directory / "error.log").write_bytes(proc.stderr)
            raise RuntimeError(f"Disposable test command exited {proc.returncode}. See private error.log.")
        return proc.stdout if binary else proc.stdout.decode("utf-8").strip()

    def compose(self, *args, **kwargs):
        return self.call(*self.cmd, *args, **kwargs)

    def sql(self, statement):
        return self.compose(*self.psql, "-c", statement, timeout=15)

    def check(self):
        config = json.loads(self.compose("config", "--format", "json"))
        require(config["name"] == self.project and not self.compose("ps", "-aq"), "Project not empty")
        for kind in ("volume", "network"):
            require(not self.call("docker", kind, "ls", "-q", "--filter", "label=com.docker.compose.project=" + self.project),
                    "Unexpected existing Docker objects")
            require(all(not v.get("external") and v["name"].startswith(self.project + "_")
                        for v in config[kind + "s"].values()), "Only dedicated volumes and networks are allowed")
        require(all(not config["services"][s].get("ports") for s in config["services"] if s != "frontend"),
                "No test service should publish a port")
        self.digest = self.call("docker", "image", "inspect", "--format", "{{.Id}}", self.report["image"])
        self.report["digest"] = self.digest

    def seed(self, start, count=1, copies=1):
        n = self.compose("exec", "-T", "document-worker", "python", "-c", SEED,
                         data=json.dumps([start, count, copies]).encode())
        require(n.splitlines()[-1] == str(count), "Seed mismatch")

    def release(self):
        tasks = """SELECT t.id FROM contract_tasks t JOIN contract_versions v ON v.id=t.version_id
                   JOIN contracts c ON c.id=v.contract_id WHERE c.number='DRILL-001'"""
        statements = [f"UPDATE contract_outbox SET available_at=now() WHERE published_at IS NULL AND task_id IN ({tasks})"]
        if self.sql("SELECT to_regclass('public.outbox_events') IS NOT NULL") == "t":
            statements.append(f"""UPDATE public.outbox_events SET available_at=now() WHERE event_type='document'
                AND published_at IS NULL AND isolated_at IS NULL AND lease_until IS NULL AND subject_id IN ({tasks})""")
        self.sql(";".join(statements))

    def pending_documents(self):
        if self.sql("SELECT to_regclass('public.outbox_events') IS NOT NULL") == "t":
            return "SELECT count(*) FROM uploads.document_events WHERE published_at IS NULL"
        return "SELECT count(*) FROM contract_outbox WHERE published_at IS NULL"

    def until(self, query, expected, timeout=100):
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            if self.sql(query) == expected:
                return round(time.monotonic() - start, 3)
            time.sleep(0.55)
        raise RuntimeError(f"Timeout waiting for {query}, expected {expected}")

    @contextmanager
    def pause_publication(self):
        # Hold the final pointer update after the checkpoint, in this new database only.
        pipe = sp.Popen([*self.cmd, *self.psql], env=self.env, stdin=sp.PIPE, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        try:
            pipe.stdin.write(b"BEGIN;\nLOCK TABLE contracts IN SHARE MODE;\n")
            pipe.stdin.flush()
            self.until("SELECT count(*) FROM pg_locks WHERE relation='contracts'::regclass AND mode='ShareLock'", "1", 15)
            yield
        finally:
            try:
                pipe.communicate(input=b"ROLLBACK;\n", timeout=10)
            except (BrokenPipeError, OSError):
                pipe.wait(timeout=10)

    def exercise_failure(self, version, cause):
        self.seed(version, copies=3)
        with self.pause_publication():
            self.release()
            self.until("SELECT count(*) FROM pg_locks WHERE relation='contracts'::regclass AND NOT granted", "1", 40)
            require(self.sql("SELECT current_version_no FROM contracts") == str(version - 1), "Pointer advanced early")
            require(self.sql("SELECT count(*) FROM contract_tasks WHERE stage='index' AND status='running'") == "1",
                    "Index task was not running")
            start = time.monotonic()
            if cause == "worker_kill":
                cid = self.compose("ps", "-q", "index-worker")
                require(re.fullmatch("[0-9a-f]{64}", cid), "Expected a single index worker")
                details = json.loads(self.call("docker", "inspect", cid))[0]
                labels = details["Config"]["Labels"]
                require(labels["com.docker.compose.project"] == self.project
                        and labels["com.docker.compose.service"] == "index-worker" and details["Image"] == self.digest,
                        "Refusing to signal another container")
                self.call("docker", "kill", "--signal", "KILL", cid)
            else:
                self.compose("stop", "--timeout", "8", "postgres")
        if cause == "worker_kill":
            self.compose("start", "index-worker")
        else:
            self.compose("up", "-d", "--wait", "--wait-timeout", "65", "--pull", "never", "--no-build", "postgres")
        self.until("SELECT current_version_no FROM contracts", str(version))
        runs = self.sql("SELECT r.stage,r.status FROM contract_stage_runs r JOIN contract_tasks t ON t.id=r.task_id "
                        "JOIN contract_versions v ON t.version_id=v.id WHERE v.number=" + str(version) + " ORDER BY r.attempt")
        require(runs.splitlines().count("parse|succeeded") == 1 and "index|failed" in runs and runs.endswith("index|succeeded"),
                "The same parsed checkpoint was not recovered")
        self.report[cause] = {"recovery_seconds": round(time.monotonic()-start, 3), "attempts": runs.splitlines(),
                              "old_pointer_preserved": True}
        print(cause, self.report[cause], flush=True)

    def run(self, batch):
        self.check()
        print("Isolated drill", self.project, flush=True)
        try:
            workers = ["document-worker", "index-worker", "outbox-relay"]
            self.compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "120", *workers, timeout=160)
            self.seed(1)
            self.release()
            self.until("SELECT current_version_no FROM contracts", "1")
            self.exercise_failure(2, "worker_kill")
            self.exercise_failure(3, "database_stop")
            self.compose("up", "-d", "--no-build", "--pull", "never", "--no-deps", "--scale",
                         "document-worker=2", "--scale", "index-worker=2", *workers[:2])
            require(all(len(self.compose("ps", "-q", svc).splitlines()) == 2 for svc in workers[:2]), "Scale failed")
            self.seed(4, batch, 3)
            total = batch + 3
            start = time.monotonic()
            self.release()
            self.until("SELECT count(*) FROM contract_tasks WHERE status='succeeded'", str(total), 240)
            seconds = time.monotonic() - start
            self.until(self.pending_documents(), "0")
            for table in ("contract_versions", "contract_tasks", "contract_chunks", "contract_extractions"):
                require(self.sql("SELECT count(*) FROM " + table) == str(total), "Duplicate or incomplete rows in " + table)
            require(self.sql("SELECT current_version_no FROM contracts") == str(total), "Out-of-order pointer")
            require(self.sql("SELECT count(*) FROM contract_stage_runs WHERE status='succeeded'") == str(2 * total),
                    "Duplicate success")
            self.report["parallel"] = {"document_workers": 2, "index_workers": 2, "batch": batch,
                                       "initial_outbox_events_per_version": 3, "seconds": round(seconds, 3),
                                       "published_per_second": round(batch / seconds, 3), "total_versions": total,
                                       "pointer": total, "success_stages": 2 * total, "duplicate_business_results": 0}
        finally:
            self.compose("stop", "--timeout", "12")
        require(not self.compose("ps", "-q"), "Disposable services still running")
        print(json.dumps(self.report), flush=True)
        (self.directory / "result.json").write_text(json.dumps(self.report, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True, help="A new private directory")
    parser.add_argument("--subnet", type=IPv4Network, required=True)
    parser.add_argument("--batch", type=int, default=12)
    args = parser.parse_args()
    if (not re.fullmatch(r"[a-z0-9_.:/-]+", args.image) or args.subnet.prefixlen != 27
            or not args.subnet.is_private or args.subnet.is_loopback or not 4 <= args.batch <= 100):
        parser.error("Use a local image, private isolated /27 and 4–100 versions.")
    Drill(args.output, args.image, args.subnet).run(args.batch)
