from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TrackingStore:
    """SQLite store tracking runs, agent steps, tool calls, and artifacts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    task_type TEXT NOT NULL,
                    request TEXT NOT NULL,
                    repo_path TEXT NOT NULL,
                    branch_name TEXT,
                    pr_url TEXT,
                    status TEXT NOT NULL,
                    qa_retries INTEGER NOT NULL DEFAULT 0,
                    plan_retries INTEGER NOT NULL DEFAULT 0,
                    total_prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    total_completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_duration_ms INTEGER NOT NULL DEFAULT 0,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS steps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    verdict TEXT,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    output_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES runs(run_id)
                );

                CREATE TABLE IF NOT EXISTS tool_calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    args_json TEXT,
                    exit_code INTEGER,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    stdout_preview TEXT,
                    stderr_preview TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES runs(run_id)
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES runs(run_id)
                );
                """
            )

    def create_run(
        self,
        run_id: str,
        task_type: str,
        request: str,
        repo_path: str,
        branch_name: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (run_id, task_type, request, repo_path, branch_name, status, started_at)
                VALUES (?, ?, ?, ?, ?, 'running', ?)
                """,
                (run_id, task_type, request, repo_path, branch_name, _utc_now()),
            )

    def record_step(
        self,
        run_id: str,
        agent: str,
        attempt: int,
        model: str,
        *,
        verdict: str | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        duration_ms: int = 0,
        output: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO steps (
                    run_id, agent, attempt, model, verdict,
                    prompt_tokens, completion_tokens, duration_ms,
                    output_json, error, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    agent,
                    attempt,
                    model,
                    verdict,
                    prompt_tokens,
                    completion_tokens,
                    duration_ms,
                    json.dumps(output, default=str) if output is not None else None,
                    error,
                    _utc_now(),
                ),
            )
            conn.execute(
                """
                UPDATE runs
                SET total_prompt_tokens = total_prompt_tokens + ?,
                    total_completion_tokens = total_completion_tokens + ?,
                    total_duration_ms = total_duration_ms + ?
                WHERE run_id = ?
                """,
                (prompt_tokens, completion_tokens, duration_ms, run_id),
            )

    def record_tool_call(
        self,
        run_id: str,
        agent: str,
        tool_name: str,
        args: dict[str, Any],
        *,
        exit_code: int | None = None,
        duration_ms: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tool_calls (
                    run_id, agent, tool_name, args_json, exit_code,
                    duration_ms, stdout_preview, stderr_preview, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    agent,
                    tool_name,
                    json.dumps(args, default=str)[:2000],
                    exit_code,
                    duration_ms,
                    stdout[:2000],
                    stderr[:2000],
                    _utc_now(),
                ),
            )

    def record_artifact(self, run_id: str, name: str, path: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO artifacts (run_id, name, path, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (run_id, name, path, _utc_now()),
            )

    def finish_run(
        self,
        run_id: str,
        status: str,
        *,
        qa_retries: int = 0,
        plan_retries: int = 0,
        pr_url: str = "",
        error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    qa_retries = ?,
                    plan_retries = ?,
                    pr_url = ?,
                    error = ?,
                    finished_at = ?
                WHERE run_id = ?
                """,
                (status, qa_retries, plan_retries, pr_url or None, error, _utc_now(), run_id),
            )

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            data = dict(row)
            data["steps"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM steps WHERE run_id = ? ORDER BY id ASC", (run_id,)
                ).fetchall()
            ]
            data["tool_calls"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM tool_calls WHERE run_id = ? ORDER BY id ASC", (run_id,)
                ).fetchall()
            ]
            data["artifacts"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM artifacts WHERE run_id = ? ORDER BY id ASC", (run_id,)
                ).fetchall()
            ]
            return data
