from __future__ import annotations

from pathlib import Path

from mas.agents.llm import invoke_structured
from mas.config import AgentModelConfig
from mas.state import MasState, PlanArtifact
from mas.tools.repo_tools import RepoTools
from mas.tracking.artifacts import ArtifactWriter
from mas.tracking.store import TrackingStore

SYSTEM_PROMPT = """You are the Plan/Design Agent in a multi-agent engineering team.
Your job:
1. Analyze the feature request or bug report against the provided Python backend repository.
2. Document dependencies, impacted files, and edge cases.
3. If the task is a bug, document exact reproduction steps.
4. Propose a minimal, clear implementation plan and concrete acceptance criteria for QA.
Do NOT write production code; produce the design artifact only."""


def run_planner(
    state: MasState,
    cfg: AgentModelConfig,
    store: TrackingStore,
    artifacts: ArtifactWriter,
) -> dict:
    repo = RepoTools(Path(state["workspace_path"]))
    snapshot = repo.build_context_snapshot()
    feedback = state.get("verifier_feedback", "").strip()
    attempt = state.get("plan_retries", 0) + 1

    user_prompt = (
        f"Task type: {state['task_type']}\n"
        f"Request:\n{state['request']}\n\n"
    )
    if feedback:
        user_prompt += (
            f"Previous plan/implementation was REJECTED by the Verifier (attempt {attempt}).\n"
            f"Address this feedback completely:\n{feedback}\n\n"
        )
    user_prompt += f"Repository snapshot:\n{snapshot}"

    plan, meta = invoke_structured(
        cfg,
        PlanArtifact,
        SYSTEM_PROMPT,
        user_prompt,
        raw_output_path=artifacts.run_dir / f"raw_planner_attempt_{attempt}.txt",
    )
    plan_dict = plan.model_dump()

    plan_md = "\n".join(
        [
            f"# Plan (attempt {attempt})",
            f"**Summary:** {plan.summary}",
            f"**Task type:** {plan.task_type}",
            "",
            "## Dependencies",
            *([f"- {d}" for d in plan.dependencies] or ["- None"]),
            "",
            "## Reproduction Steps",
            *([f"- {s}" for s in plan.reproduction_steps] or ["- N/A (feature request)"]),
            "",
            "## Impacted Files",
            *([f"- `{f}`" for f in plan.impacted_files] or ["- None listed"]),
            "",
            "## Proposed Solution",
            plan.proposed_solution,
            "",
            "## Acceptance Criteria",
            *([f"- {c}" for c in plan.acceptance_criteria] or ["- None listed"]),
            "",
            "## Risks",
            *([f"- {r}" for r in plan.risks] or ["- None identified"]),
        ]
    )
    artifacts.write_text(f"plan_attempt_{attempt}.md", plan_md)
    artifacts.write_text("plan.md", plan_md)
    artifacts.append_event("planner_completed", {"attempt": attempt, "model": cfg.model, **meta})

    store.record_step(
        state["run_id"],
        "planner",
        attempt,
        cfg.model,
        verdict="produced",
        output=plan_dict,
        **meta,
    )

    return {
        "plan": plan_dict,
        "qa_retries": 0,  # Fresh implementation/QA cycle for the revised plan.
        "qa_test_fix_retries": 0,
        "qa_tests_written": False,  # New plan allows QA to regenerate tests.
        "qa_test_files": [],
        "qa_failure_kind": "none",
        "qa_feedback": "",
        "qa_test_feedback": "",
        "verifier_feedback": "",
        "total_steps": state.get("total_steps", 0) + 1,
    }
