from __future__ import annotations

import re
import uuid
from pathlib import Path

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from mas.config import MasConfig
from mas.graph import build_graph
from mas.sandbox.runner import SandboxRunner
from mas.tools.git_tools import prepare_workspace
from mas.tracking.artifacts import ArtifactWriter
from mas.tracking.store import TrackingStore

app = typer.Typer(name="mas", help="Multi-Agent GitHub Workflow CLI (LangGraph)")
runs_app = typer.Typer(help="Inspect tracked multi-agent runs")
app.add_typer(runs_app, name="runs")
console = Console()


def _slugify(text: str, max_len: int = 28) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len] or "task"


def _store_for(config: MasConfig) -> TrackingStore:
    runs_dir = Path(config.runs_dir).resolve()
    return TrackingStore(runs_dir / "mas_tracking.db")


@app.command("run")
def run_task(
    request: str = typer.Option(..., "--request", "-r", help="Feature request or bug description"),
    task_type: str = typer.Option("feature", "--type", "-t", help="Task type: feature or bug"),
    repo: Path | None = typer.Option(None, "--repo", help="Override target repository path"),
    config_path: Path | None = typer.Option(None, "--config", "-c", help="Path to config.yaml"),
    dry_run: bool = typer.Option(True, "--dry-run/--publish", help="Skip pushing & opening a GitHub PR"),
    no_sandbox: bool = typer.Option(False, "--no-sandbox", help="Run tests locally instead of Docker sandbox"),
) -> None:
    """Run Planner -> Implementor -> QA -> Verifier on a feature request or bug fix."""
    load_dotenv()
    if task_type not in {"feature", "bug"}:
        raise typer.BadParameter("--type must be 'feature' or 'bug'")

    cfg = MasConfig.load(config_path)
    if no_sandbox:
        cfg.sandbox.enabled = False
    target_repo = (repo or Path(cfg.repo_path)).resolve()
    if not target_repo.exists():
        raise typer.BadParameter(f"Target repository not found: {target_repo}")

    run_id = uuid.uuid4().hex[:12]
    branch_name = f"mas/{run_id}-{_slugify(request)}"
    runs_dir = Path(cfg.runs_dir).resolve()
    store = _store_for(cfg)
    artifacts = ArtifactWriter(runs_dir, run_id, store)
    git_root_path = runs_dir / run_id / "repo"
    workspace_path = git_root_path / cfg.target_subdir if cfg.target_subdir else git_root_path

    console.print(f"[bold]Starting run[/bold] `{run_id}` on branch `{branch_name}`")
    prepare_workspace(target_repo, git_root_path, branch_name)
    if not workspace_path.exists():
        raise typer.BadParameter(f"target_subdir not found in repo: {workspace_path}")
    store.create_run(run_id, task_type, request, str(target_repo), branch_name)
    artifacts.append_event("run_started", {"task_type": task_type, "branch": branch_name, "dry_run": dry_run})

    sandbox = SandboxRunner(cfg.sandbox)
    workflow = build_graph(cfg, sandbox, store, artifacts)

    initial_state = {
        "run_id": run_id,
        "request": request,
        "task_type": task_type,
        "repo_path": str(target_repo),
        "git_root_path": str(git_root_path),
        "workspace_path": str(workspace_path),
        "base_branch": cfg.base_branch,
        "branch_name": branch_name,
        "dry_run": dry_run,
        "qa_retries": 0,
        "qa_test_fix_retries": 0,
        "plan_retries": 0,
        "total_steps": 0,
        "max_retries": cfg.max_retries,
        "max_total_steps": cfg.max_total_steps,
    }

    try:
        final_state = workflow.invoke(initial_state)
    except Exception as exc:
        store.finish_run(run_id, "failed", error=str(exc))
        artifacts.append_event("run_failed", {"error": str(exc)})
        console.print(f"[red]Run failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    status = final_state.get("status", "unknown")
    console.print(f"[bold]Finished:[/bold] status={status} | artifacts={artifacts.run_dir}")
    if final_state.get("pr_url"):
        console.print(f"[green]PR:[/green] {final_state['pr_url']}")


@runs_app.command("list")
def list_runs(
    config_path: Path | None = typer.Option(None, "--config", "-c", help="Path to config.yaml"),
    limit: int = typer.Option(20, "--limit", "-n"),
) -> None:
    """List recent multi-agent runs."""
    cfg = MasConfig.load(config_path)
    store = _store_for(cfg)
    rows = store.list_runs(limit=limit)

    table = Table(title="Multi-Agent Runs")
    table.add_column("Run ID")
    table.add_column("Type")
    table.add_column("Status")
    table.add_column("QA Retries")
    table.add_column("Plan Retries")
    table.add_column("Tokens (in/out)")
    table.add_column("Duration (ms)")
    table.add_column("Request")

    for r in rows:
        table.add_row(
            r["run_id"],
            r["task_type"],
            r["status"],
            str(r["qa_retries"]),
            str(r["plan_retries"]),
            f"{r['total_prompt_tokens']}/{r['total_completion_tokens']}",
            str(r["total_duration_ms"]),
            r["request"][:45],
        )
    console.print(table)


@runs_app.command("show")
def show_run(
    run_id: str = typer.Argument(..., help="Run ID to inspect"),
    config_path: Path | None = typer.Option(None, "--config", "-c", help="Path to config.yaml"),
) -> None:
    """Show detailed steps, tool calls, and artifacts for a run."""
    cfg = MasConfig.load(config_path)
    store = _store_for(cfg)
    data = store.get_run(run_id)
    if data is None:
        console.print(f"[red]Run not found:[/red] {run_id}")
        raise typer.Exit(code=1)

    console.print(f"[bold]Run {run_id}[/bold] | status={data['status']} | branch={data['branch_name']}")
    console.print(f"Request: {data['request']}")

    step_table = Table(title="Steps")
    step_table.add_column("Agent")
    step_table.add_column("Attempt")
    step_table.add_column("Model")
    step_table.add_column("Verdict")
    step_table.add_column("Tokens")
    step_table.add_column("Duration (ms)")
    for s in data["steps"]:
        step_table.add_row(
            s["agent"],
            str(s["attempt"]),
            s["model"],
            s["verdict"] or "-",
            f"{s['prompt_tokens']}/{s['completion_tokens']}",
            str(s["duration_ms"]),
        )
    console.print(step_table)

    console.print(f"Tool calls recorded: {len(data['tool_calls'])}")
    console.print("Artifacts:")
    for a in data["artifacts"]:
        console.print(f"  - {a['name']}: {a['path']}")


if __name__ == "__main__":
    app()
