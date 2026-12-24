from __future__ import annotations

from pathlib import Path
from typing import Literal

from langgraph.graph import END, StateGraph

from mas.agents.implementor import run_implementor
from mas.agents.planner import run_planner
from mas.agents.qa import run_qa
from mas.agents.verifier import run_verifier
from mas.config import MasConfig
from mas.sandbox.runner import SandboxRunner
from mas.state import MasState
from mas.tools.git_tools import commit_all, push_branch
from mas.tools.github_tools import create_pull_request, post_pr_comment
from mas.tracking.artifacts import ArtifactWriter
from mas.tracking.store import TrackingStore


def route_after_qa(state: MasState) -> Literal["verifier", "implementor", "qa", "escalate_human"]:
    if state.get("total_steps", 0) >= state.get("max_total_steps", 20):
        return "escalate_human"
    verdict = state.get("qa_result", {}).get("verdict")
    if verdict == "approved":
        return "verifier"
    if state.get("qa_failure_kind") == "test_error":
        if state.get("qa_test_fix_retries", 0) >= state.get("max_retries", 3):
            return "escalate_human"
        return "qa"
    if state.get("qa_retries", 0) >= state.get("max_retries", 3):
        return "escalate_human"
    return "implementor"


def route_after_verifier(state: MasState) -> Literal["publish_pr", "planner", "escalate_human"]:
    if state.get("total_steps", 0) >= state.get("max_total_steps", 20):
        return "escalate_human"
    verdict = state.get("verifier_result", {}).get("verdict")
    if verdict == "approved":
        return "publish_pr"
    if state.get("plan_retries", 0) >= state.get("max_retries", 3):
        return "escalate_human"
    return "planner"


def build_graph(
    config: MasConfig,
    sandbox: SandboxRunner,
    store: TrackingStore,
    artifacts: ArtifactWriter,
):
    graph = StateGraph(MasState)

    def planner_node(state: MasState) -> dict:
        attempt = state.get("plan_retries", 0) + 1
        print(f"[planner] starting (attempt {attempt}, model={config.agents.planner.model})...", flush=True)
        out = run_planner(state, config.agents.planner, store, artifacts)
        print(f"[planner] done: {out['plan'].get('summary', '')}", flush=True)
        return out

    def implementor_node(state: MasState) -> dict:
        attempt = state.get("qa_retries", 0) + 1
        print(f"[implementor] starting (attempt {attempt}, model={config.agents.implementor.model})...", flush=True)
        out = run_implementor(state, config.agents.implementor, store, artifacts)
        print(f"[implementor] done: changed_files={out.get('changed_files', [])}", flush=True)
        return out

    def qa_node(state: MasState) -> dict:
        attempt = state.get("qa_retries", 0) + 1
        print(f"[qa] starting (attempt {attempt}, model={config.agents.qa.model})...", flush=True)
        out = run_qa(state, config.agents.qa, sandbox, store, artifacts)
        verdict = out.get("qa_result", {}).get("verdict", "unknown")
        exit_code = out.get("qa_result", {}).get("exit_code", -1)
        print(f"[qa] done: verdict={verdict}, pytest_exit={exit_code}", flush=True)
        return out

    def verifier_node(state: MasState) -> dict:
        attempt = state.get("plan_retries", 0) + 1
        print(f"[verifier] starting (attempt {attempt}, model={config.agents.verifier.model})...", flush=True)
        out = run_verifier(state, config.agents.verifier, sandbox, store, artifacts)
        verdict = out.get("verifier_result", {}).get("verdict", "unknown")
        print(f"[verifier] done: verdict={verdict}", flush=True)
        return out

    def publish_pr_node(state: MasState) -> dict:
        git_root = Path(state.get("git_root_path") or state["workspace_path"])
        comment = state.get("verifier_result", {}).get("pr_review_comment", "")
        branch = state["branch_name"]
        commit_msg = f"[{state['task_type']}] {state['plan'].get('summary', state['request'][:60])}"

        if state.get("dry_run", True):
            artifacts.write_text("pr_review_comment.md", comment)
            artifacts.append_event("dry_run_approved", {"branch": branch})
            store.finish_run(
                state["run_id"],
                "approved",
                qa_retries=state.get("qa_retries", 0),
                plan_retries=state.get("plan_retries", 0),
            )
            return {"status": "approved", "pr_url": ""}

        commit_all(git_root, commit_msg)
        push_branch(git_root, branch)
        pr_url, pr_number = create_pull_request(
            title=commit_msg[:72],
            body=f"Automated multi-agent run `{state['run_id']}`.\n\n{state['request']}",
            head=branch,
            base=state["base_branch"],
        )
        post_pr_comment(pr_number, comment)
        artifacts.write_text("pr_review_comment.md", comment)
        artifacts.append_event("pr_published", {"branch": branch, "pr_url": pr_url})
        store.finish_run(
            state["run_id"],
            "published",
            qa_retries=state.get("qa_retries", 0),
            plan_retries=state.get("plan_retries", 0),
            pr_url=pr_url,
        )
        return {"status": "published", "pr_url": pr_url}

    def escalate_node(state: MasState) -> dict:
        reason = (
            f"Escalated to human after qa_retries={state.get('qa_retries', 0)}, "
            f"plan_retries={state.get('plan_retries', 0)}, "
            f"total_steps={state.get('total_steps', 0)}."
        )
        artifacts.write_text("escalation.md", f"# Human Escalation Required\n\n{reason}\n")
        artifacts.append_event("escalated", {"reason": reason})
        store.finish_run(
            state["run_id"],
            "escalated",
            qa_retries=state.get("qa_retries", 0),
            plan_retries=state.get("plan_retries", 0),
            error=reason,
        )
        return {"status": "escalated", "error": reason}

    graph.add_node("planner", planner_node)
    graph.add_node("implementor", implementor_node)
    graph.add_node("qa", qa_node)
    graph.add_node("verifier", verifier_node)
    graph.add_node("publish_pr", publish_pr_node)
    graph.add_node("escalate_human", escalate_node)

    graph.set_entry_point("planner")
    graph.add_edge("planner", "implementor")
    graph.add_edge("implementor", "qa")
    graph.add_conditional_edges(
        "qa",
        route_after_qa,
        {
            "verifier": "verifier",
            "implementor": "implementor",
            "qa": "qa",
            "escalate_human": "escalate_human",
        },
    )
    graph.add_conditional_edges(
        "verifier",
        route_after_verifier,
        {
            "publish_pr": "publish_pr",
            "planner": "planner",
            "escalate_human": "escalate_human",
        },
    )
    graph.add_edge("publish_pr", END)
    graph.add_edge("escalate_human", END)

    return graph.compile()
