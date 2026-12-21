"""Local operator commands. Forced SSH has only the receive subcommand."""
import argparse
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from backup import restic, restore_copy
from bailian import configure, rotate
from metrics import collect
from mirrors import MirrorError
from release import (bootstrap, healthy, image_head, maintain, pull, read_request, reopen,
                     resume, schema, up)
from stack import APPS, PRIVATE, PROJECT, ROOT, STATE, Failure, Stack, manifest, prepare, require


def protected(directory):
    for path in (directory, *directory.parents):
        st = path.lstat()
        require(path.is_dir() and not path.is_symlink() and st.st_uid == 0 and not st.st_mode & 0o022,
                "Host deployment paths must be root-owned and protected")


@contextmanager
def exclusive():
    import fcntl
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("Another maintenance operation holds the lock") from None
        yield


def active():
    return json.loads((STATE / "active.json").read_text())


def accept(payload):
    new = Stack(payload["release"])
    target = new.check()["DEPLOY_TARGET"]
    require(target == payload["target"], "Host does not match the approved target")
    first = not (STATE / "active.json").exists()
    allowed = (PRIVATE / "enabled").read_text().strip()
    expected = ("bootstrap " + new.release["revision"]) if first else "deploy"
    if not first and allowed == "upgrade-021 " + new.release["revision"]:
        import upgrade021 as upgrade
        require(not (STATE / "transaction.json").exists(), "Previous operation incomplete")
        old = active()["active"]
        upgrade.validate(old, new)
        pull(new, payload["actor"], payload.pop("token"))
        upgrade.apply(old, new)
        print("Healthy upgrade", new.release["revision"])
        return
    require(allowed == expected, "Release not enabled on this host")
    require(not (STATE / "transaction.json").exists(), "Previous operation incomplete")
    if not first:
        existing = active()
        old = Stack(existing["active"])
        require(old.release["revision"] != new.release["revision"], "Revision already deployed")
        require(tuple(map(int, new.release["version"][1:].split("."))) >=
                tuple(map(int, old.release["version"][1:].split("."))), "Use local rollback to downgrade")
    pull(new, payload["actor"], payload.pop("token"), first=first)
    if first:
        bootstrap(new)
    else:
        maintain(old, new)
    print("Healthy release", new.release["version"], new.release["revision"])


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("prepare")
    init.add_argument("app_host")
    init.add_argument("auth_host")
    tunnel = sub.add_parser("prepare-tunnel")
    tunnel.add_argument("ssh_host")
    for name in ("configure-bailian", "migrate-bailian-key"):
        sub.add_parser(name).add_argument("--workspace")
    for name in ("candidate", "request", "receive", "backup", "rollback", "verify", "rotate-bailian-key",
                 "rollback-021", "cleanup-preview", "cleanup-apply", "cleanup-scheduled",
                 "metrics", "check-repository", "retention-preview", "recover", "resume-bootstrap"):
        sub.add_parser(name)
    restore = sub.add_parser("restore-copy")
    restore.add_argument("snapshot")
    action = parser.parse_args()
    if action.action in ("candidate", "request"):
        release = manifest(os.environ["GITHUB_SHA"], os.environ["API_DIGEST"], os.environ["FRONTEND_DIGEST"],
                           os.environ["UPLOADS_DIGEST"], os.environ["IMPORTER_DIGEST"], os.environ["RELAY_DIGEST"])
        if action.action == "candidate":
            print(json.dumps(release, sort_keys=True))
        else:
            payload = json.dumps(dict(release=release, actor=os.environ["GITHUB_ACTOR"],
                                      token=os.environ["GH_TOKEN"], target=os.environ["APP_HOST"]))
            read_request(payload.encode())
            require(not sys.stdout.isatty(), "A release request may only be piped to SSH")
            print(payload)
        return

    require(os.geteuid() == 0 and ROOT == Path("/opt/docpilot"), "Use the dedicated Linux installation")
    os.umask(0o077)
    protected(ROOT / "deploy/cloud")
    if action.action == "prepare":
        prepare(PRIVATE, STATE, action.app_host, action.auth_host)
        return
    if action.action == "prepare-tunnel":
        prepare(PRIVATE, STATE, ssh_host=action.ssh_host)
        return
    for directory in (STATE, PRIVATE):
        protected(directory)
        require(not directory.stat().st_mode & 0o077, "Private host directories must have mode 0700")
    if action.action == "metrics":
        collect(Stack(active()["active"]))
        return
    with exclusive():
        if action.action in ("configure-bailian", "migrate-bailian-key"):
            configure(PRIVATE, STATE, action.workspace, migrate=action.action == "migrate-bailian-key")
            print("Bailian file provisioned. No model request was made.")
            return
        if action.action == "rotate-bailian-key":
            current = Stack(active()["active"]) if (STATE / "active.json").exists() else None
            rotate(PRIVATE, STATE, current)
            print("Credential rotated. Verify provider access before revoking the old key.")
            return
        if action.action == "receive":
            accept(read_request(sys.stdin.buffer.read(8193)))
            return
        if action.action == "resume-bootstrap":
            journal = json.loads((STATE / "transaction.json").read_text())
            require(journal["operation"] == "bootstrap", "Not a first install")
            bootstrap(Stack(journal["candidate"]), retry_install=True)
            return
        # A disaster recovery host can verify a cold copy before it has any running instance.
        repo = SimpleNamespace(private=PRIVATE, project=PROJECT, env={"HOME": "/root", "PATH": os.environ["PATH"]})
        if action.action == "restore-copy":
            restore_copy(repo, action.snapshot, STATE / ("recovery-" + action.snapshot))
            print("Restored and verified a separate copy")
            return
        if action.action == "check-repository":
            restic(repo, "check", "--read-data-subset=5%")
            return
        if action.action == "retention-preview":
            print(restic(repo, "forget", "--dry-run", "--host", PROJECT, "--tag", PROJECT,
                         "--group-by", "host,tags", "--keep-daily", "7", "--keep-weekly", "4",
                         "--keep-monthly", "3"))
            return
        record = active()
        current = Stack(record["active"])
        if action.action.startswith("cleanup-"):
            from cleanup import run_cleanup
            current.check()
            run_cleanup(current, apply=action.action != "cleanup-preview",
                        scheduled=action.action == "cleanup-scheduled")
        elif action.action == "verify":
            healthy(current)
            require(schema(current) == record["schema"], "Schema drift")
            print("Healthy", record["active"]["revision"])
        elif action.action == "backup":
            print("Verified snapshot", maintain(current))
        elif action.action == "rollback-021":
            import upgrade021
            upgrade021.rollback(current)
        elif action.action == "rollback":
            require(record["previous"], "No previous release")
            maintain(current, Stack(record["previous"]), rollback=True)
            print("Restored previous application images")
        elif action.action == "recover":
            require((STATE / "transaction.json").exists(), "No interrupted operation")
            require(json.loads((STATE / "transaction.json").read_text())["operation"] not in ("upgrade-020", "upgrade-021", "rollback-021"),
                    "Review the migration journal before recovery")
            require(schema(current) == record["schema"], "Review SQL changes before recovery")
            current.check()
            image_head(current)
            resume(current)
            up(current, *APPS, replace=True)
            healthy(current)
            reopen(current)



if __name__ == "__main__":
    try:
        main()
    except (Failure, MirrorError) as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Operation failed: " + type(exc).__name__)
