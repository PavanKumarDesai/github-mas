from __future__ import annotations

from pathlib import Path

IGNORED_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules"}
MAX_FILE_BYTES = 100_000


class PathSecurityError(ValueError):
    """Raised when a path escapes the allowed workspace root."""


class RepoTools:
    """Path-guarded file access scoped strictly to a run's workspace directory."""

    def __init__(self, workspace_root: Path) -> None:
        self.root = workspace_root.resolve()

    def resolve_safe(self, relative_path: str) -> Path:
        candidate = Path(relative_path)
        if candidate.is_absolute():
            raise PathSecurityError(f"Absolute paths are not allowed: {relative_path}")
        resolved = (self.root / candidate).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise PathSecurityError(f"Path escapes workspace root: {relative_path}") from exc
        if ".git" in resolved.relative_to(self.root).parts:
            raise PathSecurityError(f"Access to .git is not allowed: {relative_path}")
        return resolved

    def list_files(self) -> list[str]:
        files: list[str] = []
        for path in sorted(self.root.rglob("*")):
            rel = path.relative_to(self.root)
            if any(part in IGNORED_DIRS for part in rel.parts):
                continue
            if path.is_file():
                files.append(rel.as_posix())
        return files

    def read_file(self, relative_path: str) -> str:
        target = self.resolve_safe(relative_path)
        data = target.read_bytes()
        if len(data) > MAX_FILE_BYTES:
            return data[:MAX_FILE_BYTES].decode("utf-8", errors="replace") + "\n... [truncated]"
        return data.decode("utf-8", errors="replace")

    def write_file(self, relative_path: str, content: str) -> None:
        target = self.resolve_safe(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def build_context_snapshot(self, max_files: int = 30, max_total_chars: int = 30_000) -> str:
        files = self.list_files()
        chunks = ["Repository file tree:", *[f"- {f}" for f in files], ""]
        total_chars = sum(len(c) for c in chunks)

        for rel_path in files[:max_files]:
            if not rel_path.endswith((".py", ".toml", ".yml", ".yaml", "Dockerfile")):
                continue
            content = self.read_file(rel_path)
            section = f"### File: {rel_path}\n```\n{content}\n```\n"
            if total_chars + len(section) > max_total_chars:
                chunks.append(f"... [omitted remaining files to stay under {max_total_chars} chars]")
                break
            chunks.append(section)
            total_chars += len(section)
        return "\n".join(chunks)


RISKY_PATH_PATTERNS = (
    "pyproject.toml",
    "requirements",
    "Dockerfile",
    "docker-compose",
    "alembic",
    "migrations",
    ".github/workflows",
)


def detect_risk_flags(changed_files: list[str]) -> list[str]:
    flags: list[str] = []
    for path in changed_files:
        lower = path.lower()
        for pattern in RISKY_PATH_PATTERNS:
            if pattern.lower() in lower:
                flags.append(f"Touches sensitive/infra file: `{path}`")
                break
    return flags
