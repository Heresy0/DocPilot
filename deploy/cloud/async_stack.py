"""Only operate on a quiescent primary during an approved upgrade or an isolated drill."""
from datetime import datetime
import base64
import json
import re
import secrets

from backup import sql
from stack import ROOT, require

SOURCE = ROOT / "services/go"
USERS = ("front", "worker", "relay")
ROLES = (*USERS, "migrator", "registrar", "cleanup", "audit", "app")


def provision(private):
    folder = private / "async"
    folder.mkdir(mode=0o700)
    for key in ("writer", "archive", "cleaner", "auditor", "python",
                "pg_cleanup", "pg_front", "pg_worker", "pg_relay", "mq_worker", "mq_relay"):
        value = secrets.token_hex(24)
        if key.startswith("mq_"):
            value = f"amqp://upload_{key[3:]}:{value}@rabbitmq:5672/contracts"
        path = folder / key
        with path.open("x") as out:
            out.write(value)
        # Parent is 0700. Bind-mounted individual secrets need non-root read access.
        path.chmod(0o400 if key == "python" else 0o444)


def secret(s, name):
    value = (s.private / "async" / name).read_text()
    require(re.fullmatch("[0-9a-f]{48}", value), "Invalid service password")
    return value


def execute(s, text, **variables):
    opts = [arg for k, v in variables.items() for arg in ("-v", k + "=" + v)]
    return s.compose("exec", "-T", "postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
                     "-U", "postgres", "-d", "contracts", *opts, data=text.encode(), timeout=100)


def cleaner_role(s):
    password = secret(s, "pg_cleanup")
    return f"""
CREATE ROLE upload_sweeper LOGIN CONNECTION LIMIT 2 PASSWORD '{password}';
GRANT CONNECT ON DATABASE contracts TO upload_sweeper;
GRANT USAGE ON SCHEMA uploads TO upload_sweeper;
GRANT SELECT ON uploads.cleanup_candidates TO upload_sweeper;
GRANT EXECUTE ON FUNCTION uploads.cleanup_step(uuid,bigint,timestamptz,text,boolean) TO upload_sweeper;
"""


def install_cleanup(s):
    require(position(s) == "async|go|shared|shared", "Unexpected event ownership")
    migration = (SOURCE / "migrations/009.sql").read_text()
    execute(s, "BEGIN; SET LOCAL lock_timeout='10s';\n" + migration + "\n" + cleaner_role(s) + "\nCOMMIT;")


def install(s):
    require(sql(s, "SELECT version_num FROM contract_schema_version") == "contract0008", "Wrong primary")
    require(sql(s, "SELECT to_regnamespace('uploads') IS NULL") == "t", "Existing upload schema")
    body = ["BEGIN;", "SET LOCAL lock_timeout='10s';"]
    for role in ROLES:
        clause = "LOGIN PASSWORD '" + secret(s, "pg_" + role) + "'" if role in USERS else "NOLOGIN"
        body.append(f"CREATE ROLE upload_{role} {clause};")
    body.append("CREATE ROLE document_service LOGIN PASSWORD '" + secret(s, "python") + "';")
    body.append("""
GRANT CONNECT ON DATABASE contracts TO document_service,upload_front,upload_worker,upload_relay;
GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO document_service;
REVOKE ALL ON public.contract_schema_version FROM document_service;
GRANT SELECT ON public.contract_schema_version TO document_service;
GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO document_service;
GRANT CREATE ON DATABASE contracts TO upload_migrator;
GRANT SELECT, UPDATE(status) ON public.tenants,public.users,public.departments,public.knowledge_bases TO upload_migrator;
GRANT SELECT, UPDATE(permission) ON public.knowledge_base_user_grants,public.knowledge_base_department_grants TO upload_migrator;
GRANT SELECT, UPDATE(role) ON public.department_memberships TO upload_migrator;
SET LOCAL ROLE upload_migrator;
""")
    body.extend((SOURCE / f"migrations/{i:03}.sql").read_text() for i in range(1, 8))
    body.append("RESET ROLE;\nREVOKE CREATE ON DATABASE contracts FROM upload_migrator;")
    body.extend((SOURCE / name).read_text() for name in ("roles.sql", "async_roles.sql"))
    shared = (SOURCE / "shared.sql").read_text().replace(
        r"\ir migrations/008.sql", (SOURCE / "migrations/008.sql").read_text())
    shared = shared.replace(r"\ir migrations/009.sql", (SOURCE / "migrations/009.sql").read_text())
    require(shared.count("BEGIN;") == 1 and shared.count("COMMIT;") == 1, "Check SQL boundaries")
    body.append(shared.replace("BEGIN;", "").replace("COMMIT;", ""))
    body.append(cleaner_role(s))
    body.append("""
GRANT upload_document_writer TO document_service;
GRANT USAGE ON SCHEMA uploads TO contracts;
GRANT EXECUTE ON FUNCTION uploads.flow_gate() TO contracts;
GRANT EXECUTE ON FUNCTION uploads.writer_mode(boolean),uploads.flow_gate() TO document_service;
REVOKE INSERT,DELETE,UPDATE ON public.contract_outbox FROM document_service;
COMMIT;
""")
    execute(s, "\n".join(body))
    require(position(s) == "legacy|python|legacy|legacy", "Unexpected initial selectors")


def broker(s):
    def ctl(*args, data=None):
        return s.compose("exec", "-T", "rabbitmq", "rabbitmqctl", "-q", *args, data=data, timeout=45)
    for role in ("worker", "relay"):
        user = "upload_" + role
        url = (s.private / "async" / ("mq_" + role)).read_text()
        password = re.fullmatch(f"amqp://{user}:([0-9a-f]{{48}})@rabbitmq:5672/contracts", url)
        require(password, "Unexpected broker URI")
        ctl("add_user", user, data=(password[1] + "\n").encode())
        names = r"import\.(single|batch)" if role == "worker" else r"(import\.(single|batch)|documents)"
        queues = rf"^contract\.{names}(\.dead)?$"
        ctl("set_permissions", "-p", "contracts", user, queues, "^amq.default$", queues)


def position(s):
    return sql(s, "SELECT mode,document_owner,import_writer,document_writer "
               "FROM uploads.writer CROSS JOIN uploads.flow CROSS JOIN uploads.event_sources")


def empty(s):
    require(sql(s, """SELECT NOT EXISTS (SELECT FROM uploads.event_backlog)
        AND NOT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory' AND objid=428191 AND granted)
        AND NOT EXISTS (SELECT FROM uploads.dispatches WHERE state NOT IN ('accepted','stopped'))
        AND NOT EXISTS (SELECT FROM uploads.sessions WHERE state IN
        ('receiving','submitting','unknown','legacy_pending','queued','retry','blocked'))
        AND NOT EXISTS (SELECT FROM contract_tasks WHERE status IN ('queued','running'))
        AND NOT EXISTS (SELECT FROM outbox_events WHERE lease_until IS NOT NULL)""") == "t",
            "Pending or isolated events, tasks, leases or registrations")


def change(s, source, target):
    empty(s)
    script = "switch.sql" if source == "mode" else "destination.sql"
    states = position(s).split("|")
    index = {"mode": 0, "import": 2, "document": 3}[source]
    for step in ("paused", target):
        execute(s, (SOURCE / script).read_text(), source=source, target=step)
        states[index] = step
        require(position(s).split("|") == states, "Selector drift")
        empty(s)


def handoff(s, *, reverse=False):
    empty(s)
    before, after = ("go", "python") if reverse else ("python", "go")
    require(position(s) == "async|" + before + "|legacy|legacy", "Unexpected handoff state")
    # The old binary does not respect the database fence. It must already be stopped.
    require(not s.compose("ps", "-q", "outbox-relay") and not s.compose("ps", "-q", "upload-relay"),
            "Stop both publishers before handoff")
    rows = s.compose("run", "--rm", "--no-deps", "-T", "upload-relay", "compare").splitlines()
    count = int(sql(s, "SELECT count(*) FROM contract_outbox"))
    require(len(rows) == count + (5 if count else 0), "Compare coverage")
    for line in rows:
        row = json.loads(line)
        msg = row["Combined"]
        require((row["Fixture"] or row["Published"]) and row["Eligible"] == (
                    row["Published"] is None and datetime.fromisoformat(row["Due"]) <= datetime.fromisoformat(row["Now"])) and msg["ID"] == row["ID"]
                and msg["RoutingKey"] == "contract.documents" + (".dead" if row["Kind"] == "failed" else "")
                and json.loads(base64.b64decode(msg["Body"])) == {"task_id": row["Task"], "kind": row["Kind"]},
                "Document route mismatch")
    for previous, target in ((before, "paused"), ("paused", after)):
        require(sql(s, f"UPDATE uploads.flow SET document_owner='{target}' "
                    f"WHERE singleton AND document_owner='{previous}' RETURNING document_owner") == target,
                "Publisher handoff lost")
        empty(s)


def enable(s):
    change(s, "mode", "async")
    handoff(s)
    change(s, "import", "shared")
    change(s, "document", "shared")


def revert(s):
    change(s, "document", "legacy")
    change(s, "import", "legacy")
    handoff(s, reverse=True)
    change(s, "mode", "legacy")


def queues(s, *, idle=True):
    rows = s.compose("exec", "-T", "rabbitmq", "rabbitmqctl", "-q", "list_queues", "-p", "contracts",
                     "--no-table-headers", "name", "messages", "consumers", timeout=30)
    info = {row.split()[0]: row.split()[1:] for row in rows.splitlines() if len(row.split()) == 3}
    for lane in ("single", "batch"):
        name = "contract.import." + lane
        require(name in info and info[name][1] == "1" and (not idle or info[name][0] == "0")
                and info.get(name + ".dead") == ["0", "0"], "Import consumer or backlog mismatch")
    require("contract.documents" in info, "Document queue missing")
