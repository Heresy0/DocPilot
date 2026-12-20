"""Use the lab network for the existing CI test's temporary DB schema and queue."""

import os
import shutil
from pathlib import Path

import pytest
from lab import LAB, run


def check():
    target = LAB / "pytest"
    target.mkdir(exist_ok=True)
    packages = Path(pytest.__file__).parent.parent
    for name in ("pytest", "_pytest", "pluggy", "iniconfig", "pygments", "packaging"):
        shutil.copytree(
            packages / name,
            target / name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    shutil.copy2(packages / "py.py", target / "py.py")
    env = dict(
        line.split("=", 1) for line in (LAB / "lab.env").read_text().splitlines()
    )
    os.environ.update(
        CONTRACT_TEST_DATABASE_URL=env["CONTRACT_DATABASE_URL"],
        CONTRACT_TEST_AMQP_URL=env["CONTRACT_AMQP_URL"],
    )
    # The test itself creates a unique schema and queue and drops only those.
    run(
        [
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "-e",
            "CONTRACT_TEST_DATABASE_URL",
            "-e",
            "CONTRACT_TEST_AMQP_URL",
            "-e",
            "PYTHONPATH=/test-tools:/app",
            "-e",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
            "-v",
            f"{target.as_posix()}:/test-tools:ro",
            "api",
            "python",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "backend/tests/integration/test_broker_delivery.py",
            "--tb=short",
        ]
    )


if __name__ == "__main__":
    check()
