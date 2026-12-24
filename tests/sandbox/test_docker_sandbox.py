"""The Docker sandbox for real (needs Docker; CI's database job has it).

Locally on Windows with Docker inside WSL, set
``SENTINELAI_SANDBOX_DOCKER="wsl.exe -d Ubuntu-24.04 -- docker"``.
"""

from __future__ import annotations

import io
import os
import shlex
import subprocess
import tarfile

import pytest

from sentinelai.adapters.sandbox.docker import DockerSandbox
from sentinelai.config.target import PYTHON_SETUP

pytestmark = pytest.mark.sandbox
DOCKER = os.environ.get("SENTINELAI_SANDBOX_DOCKER", "docker")
# Optional: a separate Docker host and/or gVisor, exactly as production configures them.
DOCKER_HOST = os.environ.get("SENTINELAI_SANDBOX_DOCKER_HOST") or None
RUNTIME = os.environ.get("SENTINELAI_SANDBOX_RUNTIME") or None
IMAGE = "python:3.12-slim"
BUGGY = b"def normalize(note):\n    return note.strip()\n"
FIXED = (
    b"def normalize(note):\n    if note is None:\n        return None\n    return note.strip()\n"
)
TEST = (
    b"from app.orders import normalize\n\n\ndef test_none():\n    assert normalize(None) is None\n"
)


def _docker_available() -> bool:
    try:
        result = subprocess.run(  # noqa: S603 - the docker command from the environment
            [*shlex.split(DOCKER), *(["-H", DOCKER_HOST] if DOCKER_HOST else []), "info"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _archive() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in {"app/__init__.py": b"", "app/orders.py": BUGGY,
                           "tests/__init__.py": b"", "conftest.py": b""}.items():  # fmt: skip
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture(scope="module")
def sandbox() -> tuple[DockerSandbox, str]:
    if not _docker_available():
        pytest.skip("docker is not available (set SENTINELAI_SANDBOX_DOCKER)")
    box = DockerSandbox.from_command(
        IMAGE, DOCKER, memory="1g", cpus="1", docker_host=DOCKER_HOST, runtime=RUNTIME
    )
    return box, box.prepare("f" * 40, _archive(), PYTHON_SETUP)


def test_reproduces_then_verifies_a_fix(sandbox: tuple[DockerSandbox, str]) -> None:
    box, env = sandbox
    command = "python -m pytest -x -q -p no:cacheprovider tests/test_repro.py"
    failing = box.run(env, {"tests/test_repro.py": TEST}, command, timeout_s=120)
    assert failing.exit_code != 0, failing.output
    assert "AttributeError" in failing.output
    assert "normalize" in failing.output
    passing = box.run(env, {"tests/test_repro.py": TEST, "app/orders.py": FIXED}, command,
                      timeout_s=120)  # fmt: skip
    assert passing.exit_code == 0, passing.output
    # Every run starts clean: the fix from the last run is gone.
    again = box.run(env, {"tests/test_repro.py": TEST}, command, timeout_s=120)
    assert again.exit_code != 0


def test_has_no_network_and_runs_unprivileged(sandbox: tuple[DockerSandbox, str]) -> None:
    box, env = sandbox
    probe = ("python -c \"import socket; s=socket.socket(); s.settimeout(3); "
             "s.connect(('1.1.1.1', 53))\"")  # fmt: skip
    result = box.run(env, {}, probe, timeout_s=60)
    assert result.exit_code != 0
    caps = box.run(env, {}, "grep CapEff /proc/self/status", timeout_s=60)
    assert caps.output.split()[-1] == "0000000000000000"  # no capabilities at all


def test_timeout_kills_the_container(sandbox: tuple[DockerSandbox, str]) -> None:
    box, env = sandbox
    result = box.run(env, {}, "sleep 60", timeout_s=5)
    assert result.timed_out
    assert result.seconds < 40


def test_prepare_is_cached_per_revision(sandbox: tuple[DockerSandbox, str]) -> None:
    box, env = sandbox
    assert box.prepare("f" * 40, _archive(), PYTHON_SETUP) == env


@pytest.mark.gvisor
@pytest.mark.skipif(RUNTIME != "runsc", reason="only when the gVisor runtime is selected")
def test_gvisor_is_the_kernel(sandbox: tuple[DockerSandbox, str]) -> None:
    box, env = sandbox
    result = box.run(env, {}, "dmesg 2>/dev/null | head -3; cat /proc/version", timeout_s=60)
    assert "gVisor" in result.output, result.output
