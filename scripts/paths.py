"""Paths shared by the local lab, recovery drills and disposable CI stacks."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
COMPOSE_DIR = DEPLOY / "compose"
REALM_TEMPLATE = DEPLOY / "keycloak" / "contracts-realm.json"
MONITORING_DIR = DEPLOY / "monitoring"
ORIGINALS_POLICY = DEPLOY / "docker" / "originals-policy.json"
ARTIFACT_WORKER = ROOT / "scripts" / "operations" / "artifacts.py"
