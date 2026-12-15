"""Resolve checked-in test resources independently of the pytest working directory."""

from pathlib import Path

TESTS = Path(__file__).resolve().parent
FIXTURES = TESTS / "fixtures"
APP = TESTS.parent / "app"
MIGRATIONS = TESTS.parent / "migrations"
FRONTEND_PLAN = TESTS.parents[1] / "docs" / "design" / "frontend.md"
