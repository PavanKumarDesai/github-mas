from __future__ import annotations

import ast
import json
from pathlib import Path

from mas.agents.llm import invoke_structured, strip_code_fences
from mas.config import AgentModelConfig
from mas.sandbox.runner import SandboxRunner
from mas.state import FileEdit, MasState, QAResult
from mas.tools.git_tools import get_changed_files, get_git_diff
from mas.tools.repo_tools import RepoTools
from mas.tracking.artifacts import ArtifactWriter
from mas.tracking.store import TrackingStore
from pydantic import BaseModel, ConfigDict, Field

MIN_QA_TESTS = 1
MAX_QA_TESTS = 5

SYSTEM_PROMPT = """You are the QA Agent in a multi-agent engineering team.
Your job:
1. Write between 1 and 5 focused, synchronous pytest test cases (`def test_...`) validating the acceptance criteria.
2. NEVER write FastAPI routes, Pydantic models, or production code. ONLY write pytest test functions.
3. Put your NEW tests in `tests/test_mas_qa.py`. Do NOT overwrite existing test files.
4. Always import `TestClient` and reuse the `client` fixture from `tests/conftest.py`. Seed any test data via `client.post(...)` before asserting.
5. Keep the test file concise (under 50 lines). Properly escape newlines and quotes inside JSON strings.

Example `tests/test_mas_qa.py`:
```python
from fastapi.testclient import TestClient


def test_list_items_search(client: TestClient):
    client.post("/items", json={"name": "Widget", "price_cents": 100})
    res = client.get("/items", params={"q": "wid"})
    assert res.status_code == 200
    assert [i["name"] for i in res.json()] == ["Widget"]
```"""


class _QATestDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = ""
    test_edits: list[FileEdit] = Field(default_factory=list)
    notes: str = ""


def count_test_functions(source: str, filename: str = "<test>") -> int:
    """Parse Python source and count top-level or class-level `test_*` functions."""
    tree = ast.parse(source, filename=filename)
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    )


def append_new_tests(existing_source: str, new_source: str) -> str:
    """Append new `test_*` functions from `new_source` into `existing_source`.

    Pre-existing test functions are never deleted or modified, and duplicate
    import lines are skipped.
    """
    existing_tree = ast.parse(existing_source)
    new_tree = ast.parse(new_source)

    existing_lines = existing_source.splitlines()
    new_lines = new_source.splitlines()

    existing_imports = {
        ast.get_source_segment(existing_source, node).strip()
        for node in existing_tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
    }
    existing_test_names = {
        node.name
        for node in existing_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    missing_imports: list[str] = []
    new_functions: list[str] = []
    for node in new_tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            stmt = (ast.get_source_segment(new_source, node) or "").strip()
            if stmt and stmt not in existing_imports:
                missing_imports.append(stmt)
                existing_imports.add(stmt)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            if node.name not in existing_test_names:
                func_src = "\n".join(new_lines[node.lineno - 1 : node.end_lineno])
                new_functions.append(func_src)
                existing_test_names.add(node.name)

    parts: list[str] = []
    if missing_imports:
        parts.extend(missing_imports)
        parts.append("")
    parts.append("\n".join(existing_lines).rstrip())
    for func_src in new_functions:
        parts.append("")
        parts.append("")
        parts.append(func_src)
    return "\n".join(parts) + "\n"


def is_qa_test_error(stdout: str, stderr: str, qa_test_files: list[str]) -> bool:
    """Detect pytest collection/setup/fixture errors inside QA's own test files.

    Returns True when the failure is a test-code bug (QA should fix its own test),
    and False for normal assertion failures (Implementor should fix production code).
    """
    combined = f"{stdout}\n{stderr}"
    if not qa_test_files:
        return True
    mentions_qa_file = any(path in combined for path in qa_test_files)
    if not mentions_qa_file:
        return False
    error_markers = (
        "ERROR collecting",
        "ERROR at setup of",
        "requested an async fixture",
        "SyntaxError:",
        "IndentationError:",
        "fixture '",
    )
    return any(marker in combined for marker in error_markers)


def run_qa(
    state: MasState,
    cfg: AgentModelConfig,
    sandbox: SandboxRunner,
    store: TrackingStore,
    artifacts: ArtifactWriter,
) -> dict:
    workspace = Path(state["workspace_path"])
    repo = RepoTools(workspace)
    attempt = state.get("qa_retries", 0) + 1
    qa_tests_written = state.get("qa_tests_written", False)
    qa_test_files = list(state.get("qa_test_files", []))

    meta = {"prompt_tokens": 0, "completion_tokens": 0, "duration_ms": 0}
    applied_edits: list[FileEdit] = []
    syntax_issues: list[str] = []
    summary = "Re-ran locked QA test suite against updated implementation."

    if not qa_tests_written:
        # Write tests once per plan cycle, strictly from the plan, and APPEND them to
        # an existing test file so pre-existing tests are never deleted or overwritten.
        existing_tests = sorted(
            p
            for p in repo.list_files()
            if p.startswith("tests/") and p.endswith(".py") and Path(p).name != "conftest.py"
        )
        default_target = existing_tests[0] if existing_tests else "tests/test_items.py"
        user_prompt = (
            f"Request:\n{state['request']}\n\n"
            f"Plan summary: {state.get('plan', {}).get('summary', '')}\n"
            f"Proposed solution: {state.get('plan', {}).get('proposed_solution', '')}\n"
            f"Acceptance criteria:\n{json.dumps(state.get('plan', {}).get('acceptance_criteria', []), indent=2)}\n\n"
            f"Target test file: `{default_target}` (new tests will be appended automatically — return ONLY your new `def test_*` functions and needed imports)."
        )
        qa_test_feedback = state.get("qa_test_feedback", "").strip()
        if qa_test_feedback:
            user_prompt += (
                f"\n\nYour previous tests had a TEST-CODE error (not a production bug). "
                f"Fix them:\n{qa_test_feedback}"
            )

        print(f"[qa] drafting locked tests from plan via {cfg.model}...", flush=True)
        qa_raw_attempt = state.get("qa_test_fix_retries", 0) + 1
        draft, meta = invoke_structured(
            cfg,
            _QATestDraft,
            SYSTEM_PROMPT,
            user_prompt,
            raw_output_path=artifacts.run_dir / f"raw_qa_attempt_{attempt}_fix_{qa_raw_attempt}.txt",
        )
        summary = draft.summary

        for edit in draft.test_edits:
            target_path = edit.path if edit.path in existing_tests else default_target
            cleaned = strip_code_fences(edit.content)
            try:
                num_tests = count_test_functions(cleaned, filename=target_path)
            except SyntaxError as exc:
                syntax_issues.append(f"QA generated invalid syntax in {target_path} (line {exc.lineno}: {exc.msg})")
                continue
            if num_tests < MIN_QA_TESTS:
                syntax_issues.append(
                    f"QA generated {target_path} with {num_tests} `def test_*` functions (minimum is {MIN_QA_TESTS})."
                )
                continue
            if num_tests > MAX_QA_TESTS:
                syntax_issues.append(
                    f"QA generated {target_path} with {num_tests} `def test_*` functions (maximum is {MAX_QA_TESTS})."
                )
                continue
            # Append into existing test file so older tests are never removed.
            if (workspace / target_path).exists():
                existing_src = repo.read_file(target_path)
                final_src = append_new_tests(existing_src, cleaned)
            else:
                final_src = cleaned
            repo.write_file(target_path, final_src)
            applied_edits.append(FileEdit(path=target_path, content=final_src))
            if target_path not in qa_test_files:
                qa_test_files.append(target_path)
            store.record_tool_call(
                state["run_id"],
                "qa",
                "append_test_file",
                {"path": target_path, "added_tests": num_tests, "bytes": len(final_src.encode("utf-8"))},
                exit_code=0,
            )

        if applied_edits:
            qa_tests_written = True
            print(f"[qa] locked test files={qa_test_files} ({meta['duration_ms']}ms)", flush=True)
        else:
            print(f"[qa] warning: no valid test file written ({syntax_issues})", flush=True)
    else:
        print(f"[qa] reusing locked tests {qa_test_files} (skipping regeneration on retry)", flush=True)

    print(f"[qa] running pytest in {sandbox.config.enabled and 'docker' or 'local'}...", flush=True)
    exec_result = sandbox.run_command(workspace, ["pytest", "-q"])
    store.record_tool_call(
        state["run_id"],
        "qa",
        f"sandbox:{exec_result.mode}",
        {"command": exec_result.command},
        exit_code=exec_result.exit_code,
        duration_ms=exec_result.duration_ms,
        stdout=exec_result.stdout,
        stderr=exec_result.stderr,
    )

    passed = exec_result.exit_code == 0 and not syntax_issues
    verdict = "approved" if passed else "rejected"
    issues = list(syntax_issues)
    if exec_result.exit_code != 0:
        issues.append(f"pytest failed (exit {exec_result.exit_code})")
        issues.append(exec_result.stdout.strip() or exec_result.stderr.strip())

    qa_result = QAResult(
        verdict=verdict,
        summary=summary if passed else f"Tests failed (exit code {exec_result.exit_code})",
        test_edits=applied_edits,
        command_run=exec_result.command,
        exit_code=exec_result.exit_code,
        stdout=exec_result.stdout,
        stderr=exec_result.stderr,
        issues=issues,
    )
    qa_dict = qa_result.model_dump()

    report_text = (
        f"# QA Report (attempt {attempt})\n"
        f"Verdict: {verdict}\n"
        f"Tests locked: {qa_tests_written} ({qa_test_files})\n"
        f"Mode: {exec_result.mode}\n"
        f"Command: `{exec_result.command}`\n"
        f"Exit code: {exec_result.exit_code}\n\n"
        f"## Summary\n{qa_result.summary}\n\n"
        f"## STDOUT\n```\n{exec_result.stdout}\n```\n\n"
        f"## STDERR\n```\n{exec_result.stderr}\n```\n"
    )
    artifacts.write_text(f"test_report_attempt_{attempt}.md", report_text)
    artifacts.write_text("test_report.md", report_text)
    artifacts.append_event(
        "qa_completed",
        {
            "attempt": attempt,
            "model": cfg.model,
            "verdict": verdict,
            "exit_code": exec_result.exit_code,
            "tests_locked": qa_tests_written,
            **meta,
        },
    )

    store.record_step(
        state["run_id"],
        "qa",
        attempt,
        cfg.model,
        verdict=verdict,
        output=qa_dict,
        **meta,
    )

    updates: dict = {
        "qa_result": qa_dict,
        "qa_tests_written": qa_tests_written,
        "qa_test_files": qa_test_files,
        "git_diff": get_git_diff(workspace),
        "changed_files": get_changed_files(workspace),
        "total_steps": state.get("total_steps", 0) + 1,
    }
    if passed:
        updates["qa_failure_kind"] = "none"
        updates["qa_feedback"] = ""
        updates["qa_test_feedback"] = ""
    elif syntax_issues or is_qa_test_error(exec_result.stdout, exec_result.stderr, qa_test_files):
        # Test-code bug (collection/setup/fixture/syntax error): unlock ONLY for QA to self-fix.
        updates["qa_failure_kind"] = "test_error"
        updates["qa_tests_written"] = False
        updates["qa_test_fix_retries"] = state.get("qa_test_fix_retries", 0) + 1
        updates["qa_test_feedback"] = "\n".join(issues)
    else:
        # Real assertion failure: keep QA tests locked and route back to Implementor.
        updates["qa_failure_kind"] = "assertion_failure"
        updates["qa_retries"] = state.get("qa_retries", 0) + 1
        updates["qa_feedback"] = "\n".join(issues)
        updates["qa_test_feedback"] = ""
    return updates
