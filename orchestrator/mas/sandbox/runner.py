from __future__ import annotations

import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from mas.config import SandboxConfig


@dataclass
class SandboxExecResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    mode: str  # "docker" or "local"


class SandboxRunner:
    """Runs commands against a workspace inside an isolated, secret-free Docker sandbox.

    When enabled, each run can spin up an internal-only Docker network (`--internal`)
    with an ephemeral PostgreSQL sidecar container. Neither GitHub tokens nor LLM
    credentials are ever passed into the execution container.
    """

    def __init__(self, config: SandboxConfig) -> None:
        self.config = config

    def run_command(self, workspace_path: Path, command: list[str]) -> SandboxExecResult:
        if not self.config.enabled:
            return self._run_local(workspace_path, command)
        return self._run_in_docker(workspace_path, command)

    def _run_local(self, workspace_path: Path, command: list[str]) -> SandboxExecResult:
        start = time.monotonic()
        try:
            proc = subprocess.run(
                command,
                cwd=workspace_path,
                capture_output=True,
                text=True,
                timeout=self.config.command_timeout_seconds,
            )
            exit_code = proc.returncode
            stdout = proc.stdout
            stderr = proc.stderr
        except subprocess.TimeoutExpired as exc:
            exit_code = 124
            stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            stderr = f"Command timed out after {self.config.command_timeout_seconds}s"
        duration_ms = int((time.monotonic() - start) * 1000)
        return SandboxExecResult(
            command=" ".join(command),
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            mode="local",
        )

    def _run_in_docker(self, workspace_path: Path, command: list[str]) -> SandboxExecResult:
        run_tag = uuid.uuid4().hex[:10]
        network_name = f"mas-net-{run_tag}"
        db_name = f"mas-db-{run_tag}"
        db_password = uuid.uuid4().hex
        start = time.monotonic()

        try:
            # 1. Internal-only network: blocks all outbound internet access from tests.
            subprocess.run(
                ["docker", "network", "create", "--internal", network_name],
                check=True,
                capture_output=True,
                text=True,
            )

            # 2. Ephemeral Postgres sidecar on the isolated network.
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--rm",
                    "--name",
                    db_name,
                    "--network",
                    network_name,
                    "--network-alias",
                    "db",
                    "-e",
                    "POSTGRES_USER=app",
                    "-e",
                    f"POSTGRES_PASSWORD={db_password}",
                    "-e",
                    "POSTGRES_DB=testdb",
                    "--memory",
                    "512m",
                    "--pids-limit",
                    "128",
                    self.config.postgres_image,
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            self._wait_for_postgres(db_name)

            # 3. Hardened execution container with NO secrets mounted.
            docker_cmd = [
                "docker",
                "run",
                "--rm",
                "--network",
                network_name,
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=128m",
                "--memory",
                self.config.memory_limit,
                "--cpus",
                self.config.cpus,
                "--pids-limit",
                str(self.config.pids_limit),
                "-v",
                f"{workspace_path.resolve()}:/workspace:rw",
                "-w",
                "/workspace",
                "-e",
                f"DATABASE_URL=postgresql+psycopg://app:{db_password}@db:5432/testdb",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                self.config.image,
                *command,
            ]
            proc = subprocess.run(
                docker_cmd,
                capture_output=True,
                text=True,
                timeout=self.config.command_timeout_seconds,
            )
            exit_code = proc.returncode
            stdout = proc.stdout
            stderr = proc.stderr
        except subprocess.TimeoutExpired as exc:
            exit_code = 124
            stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            stderr = f"Sandbox command timed out after {self.config.command_timeout_seconds}s"
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            exit_code = 1
            stdout = getattr(exc, "stdout", "") or ""
            stderr = getattr(exc, "stderr", "") or str(exc)
        finally:
            # Always tear down the ephemeral DB container and isolated network.
            subprocess.run(["docker", "rm", "-f", db_name], capture_output=True, text=True)
            subprocess.run(["docker", "network", "rm", network_name], capture_output=True, text=True)

        duration_ms = int((time.monotonic() - start) * 1000)
        return SandboxExecResult(
            command=" ".join(command),
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            mode="docker",
        )

    def _wait_for_postgres(self, container_name: str, timeout_seconds: int = 30) -> None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            check = subprocess.run(
                ["docker", "exec", container_name, "pg_isready", "-U", "app", "-d", "testdb"],
                capture_output=True,
                text=True,
            )
            if check.returncode == 0:
                return
            time.sleep(0.5)
        raise RuntimeError(f"Ephemeral Postgres container {container_name} did not become ready")
