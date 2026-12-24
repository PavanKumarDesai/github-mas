from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

PROTECTED_BRANCHES = {"main", "master"}


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


def prepare_workspace(source_repo: Path, target_dir: Path, branch_name: str) -> Path:
    """Copy the target repo into an isolated run workspace and check out a feature branch."""
    if branch_name in PROTECTED_BRANCHES:
        raise ValueError(f"Refusing to operate directly on protected branch: {branch_name}")

    if target_dir.exists():
        shutil.rmtree(target_dir)

    shutil.copytree(
        source_repo,
        target_dir,
        ignore=shutil.ignore_patterns(
            "venv",
            ".venv",
            "runs",
            ".env",
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            "*.db",
            "*.egg-info",
        ),
    )

    if not (target_dir / ".git").exists():
        _git(target_dir, "init", "-b", "main")
        _git(target_dir, "config", "user.name", "mas-bot")
        _git(target_dir, "config", "user.email", "mas-bot@local")
        _git(target_dir, "add", ".")
        _git(target_dir, "commit", "-m", "chore: baseline snapshot")

    _git(target_dir, "checkout", "-b", branch_name)
    return target_dir


def get_git_diff(workspace: Path) -> str:
    tracked = _git(workspace, "diff", check=False).stdout
    untracked_list = _git(workspace, "ls-files", "--others", "--exclude-standard", check=False).stdout.splitlines()
    parts = [tracked] if tracked.strip() else []
    for rel in untracked_list:
        file_path = workspace / rel
        if file_path.is_file():
            content = file_path.read_text(encoding="utf-8", errors="replace")
            parts.append(f"--- /dev/null\n+++ b/{rel}\n" + "\n".join(f"+{line}" for line in content.splitlines()))
    return "\n\n".join(parts)


def get_changed_files(workspace: Path) -> list[str]:
    proc = _git(workspace, "status", "--porcelain", check=False)
    files: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) > 3:
            files.append(line[3:].strip())
    return files


def commit_all(workspace: Path, message: str) -> None:
    _git(workspace, "add", "-A")
    status = _git(workspace, "status", "--porcelain", check=False).stdout.strip()
    if status:
        _git(workspace, "commit", "-m", message)


def push_branch(workspace: Path, branch_name: str, remote: str = "origin") -> None:
    if branch_name in PROTECTED_BRANCHES:
        raise ValueError(f"Refusing to push to protected branch: {branch_name}")
    _git(workspace, "push", "-u", remote, branch_name)
