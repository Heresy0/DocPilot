"""Run the lab's offline checks in their own import environment."""

import subprocess
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parents[3] / "scripts" / "loadtest"


def test_upload_probe_entrypoints():
    result = subprocess.run(
        [sys.executable, "-B", "async_checks.py", "--list"],
        cwd=LAB,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    names = result.stdout.splitlines()
    assert names and len(names) == len(set(names))
    # The runner handles these three integrations directly.
    for name in set(names) - {"minio", "amqp", "chrome"}:
        assert (LAB / f"{name}.py").is_file(), name


def test_offline_upload_measurements():
    subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "test_mixed", "async_analysis_test"],
        cwd=LAB,
        check=True,
        timeout=30,
    )
