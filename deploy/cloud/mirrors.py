"""Content-pinned, linux/amd64-only mirrors. Sync requires an explicit CLI command."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REGISTRY = "ghcr.io/heresy0/docpilot-mirror-"
LOCK = Path(__file__).with_name("mirrors.json")
DIGEST = r"sha256:[0-9a-f]{64}"
ORIGINS = {
    "caddy": "docker.io/library", "postgres": "docker.io/library",
    "rabbitmq": "docker.io/library", "redis": "docker.io/library",
    "keycloak": "quay.io/keycloak", "etcd": "quay.io/coreos",
    "minio": "docker.io/milvusdb", "milvus": "docker.io/milvusdb",
    "prometheus": "docker.io/prom", "alertmanager": "docker.io/prom",
    "grafana": "docker.io/grafana",
}


class MirrorError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise MirrorError(message)


@dataclass(frozen=True)
class Image:
    name: str
    source: str
    amd64: str
    config: str

    @property
    def repo(self):
        return f"{ORIGINS[self.name]}/{self.name}"

    @property
    def target(self):
        return f"{REGISTRY}{self.name}@{self.amd64}"

    @property
    def tag(self):
        version = self.source.split("@")[0].split(":")[-1]
        return f"{REGISTRY}{self.name}:{version}-amd64-{self.amd64[7:23]}"

    def verify_source(self):
        index = manifest(self.source)
        if "manifests" in index:
            selected = [m["digest"] for m in index["manifests"]
                        if m.get("platform", {}).get("os") == "linux"
                        and m["platform"].get("architecture") == "amd64"]
            require(selected == [self.amd64], f"{self.name}: unexpected amd64 descriptor")
            child = manifest(self.repo + "@" + self.amd64)
        else:
            require(self.source.endswith("@" + self.amd64), f"{self.name}: unexpected manifest")
            child = index
        require(child["config"]["digest"] == self.config, f"{self.name}: unexpected config")

    def verify_target(self):
        require(manifest(self.target)["config"]["digest"] == self.config,
                f"{self.name}: incorrect GHCR config")

    def sync(self):
        self.verify_source()
        try:
            tagged = command("crane", "digest", self.tag)
        except MirrorError:
            # GHCR can return 403 for a private repository that does not yet exist.
            command("crane", "copy", "--no-clobber", "--jobs", "2",
                    self.repo + "@" + self.amd64, self.tag, timeout=1800)
            tagged = command("crane", "digest", self.tag)
        require(tagged.decode().strip() == self.amd64,
                f"{self.name}: GHCR tag mismatch, refusing replacement")
        self.verify_target()

    def verify_local(self, env=None):
        raw = command("docker", "image", "inspect", "--format",
                      "{{.Os}}/{{.Architecture}} {{.Id}} {{json .RepoDigests}}", self.target, env=env)
        platform, config, aliases = raw.decode().strip().split(" ", 2)
        # Classic Docker reports the config ID. Docker with the containerd store may use
        # the manifest itself as ID. The exact repository digest is mandatory for both.
        require(platform == "linux/amd64" and config in (self.config, self.amd64)
                and self.target in json.loads(aliases),
                f"{self.name}: incorrect Docker platform, image ID or manifest digest")

    def pull(self, env=None):
        command("docker", "pull", "--platform", "linux/amd64", self.target, env=env, timeout=1200)
        self.verify_local(env)


def images(path=LOCK):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "Duplicate image lock field")
        return dict(pairs)
    entries = json.loads(path.read_text(encoding="ascii"), object_pairs_hook=unique)
    require(set(entries) == set(ORIGINS), "Expected exactly the approved infrastructure images")
    result = {}
    for name in ORIGINS:
        doc = entries[name]
        require(isinstance(doc, dict) and set(doc) == {"source", "amd64", "config"}
                and all(isinstance(v, str) for v in doc.values()), f"{name}: invalid image fields")
        image = Image(name, **doc)
        require(re.fullmatch(re.escape(image.repo) + r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,96}@" + DIGEST, image.source)
                and re.fullmatch(DIGEST, image.amd64) and re.fullmatch(DIGEST, image.config),
                f"{name}: invalid repository, tag or digest")
        result[name] = image
    return result


def command(*args, env=None, timeout=120):
    try:
        p = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, check=False, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise MirrorError(f"{args[0]} unavailable or timed out") from None
    if p.returncode:
        # Registry errors may contain signed blob URLs or credential helper diagnostics.
        safe = ("unauthorized", "denied", "forbidden", "401", "403", "404", "429",
                "timeout", "tls", "not found", "connection reset", "unexpected eof", "too many requests")
        codes = ", ".join(x for x in safe if x.encode() in p.stderr.lower())
        raise MirrorError(f"{args[0]} {args[1]} failed (exit {p.returncode}, {codes or 'no public detail'})")
    return p.stdout


def manifest(ref):
    raw = command("docker", "buildx", "imagetools", "inspect", "--raw", ref)
    expected = ref.split("@")[-1]
    require("sha256:" + hashlib.sha256(raw).hexdigest() == expected, "Manifest digest mismatch")
    return json.loads(raw)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("list", "verify-source", "sync", "verify", "pull", "verify-local"))
    cli.add_argument("--only", choices=sorted(ORIGINS))
    args = cli.parse_args()
    locked = images()
    failures = 0
    for name, image in locked.items():
        if args.only and name != args.only:
            continue
        if args.action == "list":
            print(image.target)
            continue
        try:
            print(args.action, image.name, flush=True)
            {"verify-source": image.verify_source, "sync": image.sync, "verify": image.verify_target,
             "pull": image.pull, "verify-local": image.verify_local}[args.action]()
            print("OK", image.target, flush=True)
        except (MirrorError, KeyError, ValueError) as err:
            detail = str(err) if isinstance(err, MirrorError) else "invalid manifest"
            print(f"{name}: {detail}", file=sys.stderr, flush=True)
            failures += 1
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
