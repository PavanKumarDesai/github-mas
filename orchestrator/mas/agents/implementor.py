from __future__ import annotations

import ast
import json
from pathlib import Path

from mas.agents.llm import invoke_structured, strip_code_fences
from mas.config import AgentModelConfig
from mas.state import ImplementationArtifact, MasState
from mas.tools.git_tools import get_changed_files, get_git_diff
from mas.tools.repo_tools import RepoTools
from mas.tracking.artifacts import ArtifactWriter
from mas.tracking.store import TrackingStore

SYSTEM_PROMPT = """You are the Implementor Agent in a multi-agent engineering team.
Your job:
1. Implement the approved plan strictly and minimally in the target Python repository.
2. Return full updated file contents for every file you create or modify under `edits`.
3. Do NOT modify test files unless explicitly required by the plan; QA owns test verification.
4. Keep changes clean, typed, and aligned with existing repository conventions."""


def run_implementor(
    state: MasState,
    cfg: AgentModelConfig,
    store: TrackingStore,
    artifacts: ArtifactWriter,
) -> dict:
    workspace = Path(state["workspace_path"])
    repo = RepoTools(workspace)
    snapshot = repo.build_context_snapshot()
    attempt = state.get("qa_retries", 0) + 1
    qa_feedback = state.get("qa_feedback", "").strip()

    user_prompt = (
        f"Request:\n{state['request']}\n\n"
        f"Plan:\n{json.dumps(state.get('plan', {}), indent=2)}\n\n"
    )
    if qa_feedback:
        user_prompt += (
            f"QA REJECTED your previous implementation (attempt {attempt}).\n"
            f"Fix all reported issues:\n{qa_feedback}\n\n"
        )
    user_prompt += f"Repository snapshot:\n{snapshot}"

    impl, meta = invoke_structured(
        cfg,
        ImplementationArtifact,
        SYSTEM_PROMPT,
        user_prompt,
        raw_output_path=artifacts.run_dir / f"raw_implementor_attempt_{attempt}.txt",
    )

    applied_paths: list[str] = []
    skipped_paths: list[str] = []
    for edit in impl.edits:
        # Enforce separation of duties: Implementor may never edit test files.
        if edit.path.startswith("tests/"):
            skipped_paths.append(edit.path)
            continue
        cleaned = strip_code_fences(edit.content)
        if edit.path.endswith(".py"):
            try:
                ast.parse(cleaned, filename=edit.path)
            except SyntaxError as exc:
                skipped_paths.append(f"{edit.path} (SyntaxError line {exc.lineno}: {exc.msg})")
                continue
        repo.write_file(edit.path, cleaned)
        applied_paths.append(edit.path)
        store.record_tool_call(
            state["run_id"],
            "implementor",
            "write_file",
            {"path": edit.path, "bytes": len(cleaned.encode("utf-8"))},
            exit_code=0,
        )
    if skipped_paths:
        print(f"[implementor] skipped disallowed/invalid edits: {skipped_paths}", flush=True)

    diff = get_git_diff(workspace)
    changed = get_changed_files(workspace)
    impl_dict = impl.model_dump()

    artifacts.write_text("diff.patch", diff)
    artifacts.write_json(f"implementation_attempt_{attempt}.json", impl_dict)
    artifacts.append_event(
        "implementor_completed",
        {"attempt": attempt, "model": cfg.model, "files": applied_paths, **meta},
    )

    store.record_step(
        state["run_id"],
        "implementor",
        attempt,
        cfg.model,
        verdict="produced",
        output=impl_dict,
        **meta,
    )

    return {
        "implementation": impl_dict,
        "git_diff": diff,
        "changed_files": changed,
        "total_steps": state.get("total_steps", 0) + 1,
    }
