from __future__ import annotations

import json
from pathlib import Path

from mas.agents.llm import invoke_structured
from mas.config import AgentModelConfig
from mas.sandbox.runner import SandboxRunner
from mas.state import MasState, VerifierResult
from mas.tools.git_tools import get_changed_files, get_git_diff
from mas.tools.repo_tools import detect_risk_flags
from mas.tracking.artifacts import ArtifactWriter
from mas.tracking.store import TrackingStore

SYSTEM_PROMPT = """You are the Verifier Agent (final reviewer) in a multi-agent engineering team.
Your job:
1. Check whether the Plan correctly addresses the original request/bug.
2. Check whether the QA tests meaningfully verify the acceptance criteria.
3. Check whether the Implementation diff is minimal, correct, and passes all tests.
4. Set `verdict` to "approved" ONLY if plan_correct, tests_correct, implementation_correct are all true AND tests passed.
5. Produce a concise, clear `pr_review_comment` in Markdown for the human who will merge the PR."""


def run_verifier(
    state: MasState,
    cfg: AgentModelConfig,
    sandbox: SandboxRunner,
    store: TrackingStore,
    artifacts: ArtifactWriter,
) -> dict:
    workspace = Path(state["workspace_path"])
    diff = get_git_diff(workspace)
    changed_files = get_changed_files(workspace)
    risk_flags = detect_risk_flags(changed_files)
    attempt = state.get("plan_retries", 0) + 1

    # Independently re-run the test suite inside the isolated sandbox.
    print(f"[verifier] running independent pytest in {sandbox.config.enabled and 'docker' or 'local'}...", flush=True)
    exec_result = sandbox.run_command(workspace, ["pytest", "-q"])
    print(f"[verifier] pytest done (exit={exec_result.exit_code}, {exec_result.duration_ms}ms); reviewing via {cfg.model}...", flush=True)
    store.record_tool_call(
        state["run_id"],
        "verifier",
        f"sandbox:{exec_result.mode}",
        {"command": exec_result.command},
        exit_code=exec_result.exit_code,
        duration_ms=exec_result.duration_ms,
        stdout=exec_result.stdout,
        stderr=exec_result.stderr,
    )

    user_prompt = (
        f"Original request:\n{state['request']}\n\n"
        f"Plan:\n{json.dumps(state.get('plan', {}), indent=2)}\n\n"
        f"QA Result:\n{json.dumps(state.get('qa_result', {}), indent=2)}\n\n"
        f"Independent Verifier pytest run: exit_code={exec_result.exit_code}\n"
        f"STDOUT:\n{exec_result.stdout}\nSTDERR:\n{exec_result.stderr}\n\n"
        f"Changed files: {changed_files}\n"
        f"Detected risk flags: {risk_flags}\n\n"
        f"Git diff:\n```diff\n{diff}\n```"
    )

    result, meta = invoke_structured(
        cfg,
        VerifierResult,
        SYSTEM_PROMPT,
        user_prompt,
        raw_output_path=artifacts.run_dir / f"raw_verifier_attempt_{attempt}.txt",
    )

    # Hard guards: never approve if tests failed, no prod code changed, or no QA tests exist.
    has_prod_changes = any(
        not f.startswith("tests/") and "/tests/" not in f for f in changed_files
    )
    qa_test_files = state.get("qa_test_files", [])
    if exec_result.exit_code != 0:
        result.verdict = "rejected"
        result.implementation_correct = False
        result.issues.append(f"Verifier pytest run failed (exit code {exec_result.exit_code}).")
    if not has_prod_changes:
        result.verdict = "rejected"
        result.implementation_correct = False
        result.issues.append("No production (non-test) files were modified.")
    if not qa_test_files:
        result.verdict = "rejected"
        result.tests_correct = False
        result.issues.append("No locked QA test files were produced for this plan.")

    # Merge deterministic risk flags with model-identified ones.
    merged_flags = list(dict.fromkeys([*risk_flags, *result.risk_flags]))
    result.risk_flags = merged_flags

    if not result.pr_review_comment:
        result.pr_review_comment = _format_review_comment(state, result)

    result_dict = result.model_dump()
    artifacts.write_text(f"verifier_report_attempt_{attempt}.md", result.pr_review_comment)
    artifacts.write_text("verifier_report.md", result.pr_review_comment)
    artifacts.append_event(
        "verifier_completed",
        {"attempt": attempt, "model": cfg.model, "verdict": result.verdict, **meta},
    )

    store.record_step(
        state["run_id"],
        "verifier",
        attempt,
        cfg.model,
        verdict=result.verdict,
        output=result_dict,
        **meta,
    )

    updates: dict = {
        "verifier_result": result_dict,
        "git_diff": diff,
        "changed_files": changed_files,
        "total_steps": state.get("total_steps", 0) + 1,
    }
    if result.verdict == "approved":
        updates["verifier_feedback"] = ""
    else:
        updates["plan_retries"] = state.get("plan_retries", 0) + 1
        updates["verifier_feedback"] = "\n".join(result.issues) or result.summary
    return updates


def _format_review_comment(state: MasState, result: VerifierResult) -> str:
    icon = "APPROVED" if result.verdict == "approved" else "CHANGES REQUESTED"
    lines = [
        f"## Multi-Agent Verifier Review — **{icon}**",
        "",
        f"**Run ID:** `{state['run_id']}`",
        f"**Summary:** {result.summary}",
        "",
        "### Checks",
        f"- Plan addresses request: {'PASS' if result.plan_correct else 'FAIL'}",
        f"- Tests validate criteria: {'PASS' if result.tests_correct else 'FAIL'}",
        f"- Implementation & pytest: {'PASS' if result.implementation_correct else 'FAIL'}",
        f"- Retries used: QA={state.get('qa_retries', 0)}, Plan={state.get('plan_retries', 0)}",
    ]
    if result.risk_flags:
        lines.extend(["", "### Risk Flags for Human Reviewer", *[f"- {f}" for f in result.risk_flags]])
    if result.issues:
        lines.extend(["", "### Issues", *[f"- {i}" for i in result.issues]])
    lines.extend(["", "_Note: Final merge into the base branch must be performed by a human reviewer._"])
    return "\n".join(lines)
