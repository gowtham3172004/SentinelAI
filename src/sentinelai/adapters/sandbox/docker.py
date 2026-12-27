"""Docker sandbox for reproduction tests and fix verification (opt-in; docs/guides/sandbox.md).

Two phases:
- **prepare** (once per revision and setup command, cached as an image): copies the deployed
  revision into ``/work`` and runs the setup command (installing dependencies). This phase
  has network access, because dependencies must be downloaded.
- **run** (every test): a fresh container from that image, with **no network**, all Linux
  capabilities dropped, no privilege escalation, and process, memory and CPU limits. The
  files to test (reproduction test, patched files) are written on top, then the command
  runs. The container is removed afterwards and killed on timeout.

Isolation options:
- ``SENTINELAI_SANDBOX_RUNTIME=runsc`` runs containers under gVisor.
- ``SENTINELAI_SANDBOX_DOCKER_HOST`` points at a separate Docker host, such as a throwaway VM
  (``ssh://user@sandbox-vm``), so repository code never runs next to Sentinel itself.
"""

from __future__ import annotations

import hashlib
import io
import os
import shlex
import subprocess  # nosec B404 - fixed docker argv, no shell on the host
import tarfile
import time
import uuid
from collections.abc import Mapping, Sequence

from sentinelai.domain.remediation import SandboxError, SandboxResult

MAX_OUTPUT_CHARS = 64 * 1024
WORKDIR = "work"


def _retar(archive: bytes) -> bytes:
    """Re-root a ``git archive`` tar under ``work/`` so it can be copied to ``/``."""
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(archive)) as src,
        tarfile.open(fileobj=out, mode="w") as dst,
    ):
        for member in src.getmembers():
            if member.issym() or member.islnk():
                target = member.linkname
                if target.startswith("/") or ".." in target.split("/"):
                    continue  # never follow links out of the tree
            data = src.extractfile(member) if member.isfile() else None
            member.name = f"{WORKDIR}/{member.name}"
            dst.addfile(member, data)
    return out.getvalue()


def _files_tar(files: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for path, content in files.items():
            info = tarfile.TarInfo(f"{WORKDIR}/{path}")
            info.size = len(content)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


class DockerSandbox:
    def __init__(
        self,
        image: str,
        *,
        docker: Sequence[str] = ("docker",),
        docker_host: str | None = None,
        runtime: str | None = None,
        memory: str = "2g",
        cpus: str = "2",
        pids: int = 512,
        prepare_timeout_s: float = 900.0,
    ) -> None:
        self._image = image
        self._docker = list(docker)
        self._env = {**os.environ, **({"DOCKER_HOST": docker_host} if docker_host else {})}
        self._limits = [
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            str(pids),
            "--memory",
            memory,
            "--cpus",
            cpus,
        ]
        if runtime:
            self._limits += ["--runtime", runtime]
        self._prepare_timeout_s = prepare_timeout_s

    @classmethod
    def from_command(cls, image: str, docker_command: str, **kwargs: object) -> DockerSandbox:
        return cls(image, docker=shlex.split(docker_command), **kwargs)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ phases

    def prepare(self, revision: str, archive: bytes, setup: str) -> str:
        key = hashlib.sha256(f"{self._image}\n{setup}".encode()).hexdigest()[:12]
        tag = f"sentinel-sandbox:{revision[:12]}-{key}"
        if self._docker_ok("image", "inspect", tag):
            return tag
        name = f"sentinel-prep-{uuid.uuid4().hex[:12]}"
        try:
            self._docker_run(
                [
                    "create",
                    "--name",
                    name,
                    *self._limits,
                    "-w",
                    f"/{WORKDIR}",
                    "--entrypoint",
                    "sh",
                    self._image,
                    "-c",
                    setup,
                ]
            )
            self._docker_run(["cp", "-", f"{name}:/"], data=_retar(archive))
            code, output, timed_out = self._attached(
                ["start", "-a", name], self._prepare_timeout_s, name
            )
            if timed_out or code != 0:
                why = "timed out" if timed_out else f"exited with {code}"
                raise SandboxError(f"setup {why}: {output[-1500:]}")
            self._docker_run(["commit", name, tag])
        finally:
            self._docker_ok("rm", "-f", name)
        return tag

    def run(
        self, environment: str, files: Mapping[str, bytes], command: str, *, timeout_s: float
    ) -> SandboxResult:
        name = f"sentinel-run-{uuid.uuid4().hex[:12]}"
        script = f"tar -xf - -C / && cd /{WORKDIR} && {command}"
        args = [
            "run",
            "--rm",
            "-i",
            "--name",
            name,
            "--network",
            "none",
            *self._limits,
            "-w",
            f"/{WORKDIR}",
            "--entrypoint",
            "sh",
            environment,
            "-c",
            script,
        ]
        started = time.monotonic()
        code, output, timed_out = self._attached(args, timeout_s, name, data=_files_tar(files))
        return SandboxResult(code, output, timed_out, time.monotonic() - started)

    # ------------------------------------------------------------------ plumbing

    def _docker_ok(self, *args: str) -> bool:
        try:
            return (
                subprocess.run(  # noqa: S603  # nosec B603 - fixed argv
                    [*self._docker, *args],
                    capture_output=True,
                    env=self._env,
                    timeout=60,
                    check=False,
                ).returncode
                == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _docker_run(self, args: list[str], data: bytes | None = None) -> str:
        try:
            result = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv
                [*self._docker, *args],
                input=data,
                capture_output=True,
                env=self._env,
                timeout=300,
                check=False,
            )
        except FileNotFoundError:
            raise SandboxError("docker is not installed or not on PATH") from None
        except subprocess.TimeoutExpired:
            raise SandboxError(f"docker {args[0]} timed out") from None
        if result.returncode != 0:
            raise SandboxError(
                f"docker {args[0]} failed: {result.stderr.decode('utf-8', 'replace')[-500:]}"
            )
        return result.stdout.decode("utf-8", "replace")

    def _attached(
        self, args: list[str], timeout_s: float, name: str, data: bytes | None = None
    ) -> tuple[int, str, bool]:
        try:
            result = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv
                [*self._docker, *args],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=self._env,
                timeout=timeout_s,
                check=False,
            )
        except FileNotFoundError:
            raise SandboxError("docker is not installed or not on PATH") from None
        except subprocess.TimeoutExpired as exc:
            self._docker_ok("kill", name)
            partial = (exc.stdout or b"").decode("utf-8", "replace")
            return 124, partial[-MAX_OUTPUT_CHARS:], True
        return (
            result.returncode,
            result.stdout.decode("utf-8", "replace")[-MAX_OUTPUT_CHARS:],
            False,
        )
