from pathlib import Path

from mas.tracking.artifacts import ArtifactWriter
from mas.tracking.store import TrackingStore


def test_tracking_store_and_artifacts(tmp_path: Path):
    db_path = tmp_path / "mas_tracking.db"
    store = TrackingStore(db_path)
    store.create_run("abc123", "bug", "Fix 500 error", "/repo", "mas/abc123-fix")

    store.record_step(
        "abc123",
        "planner",
        1,
        "qwen2.5-coder:14b",
        verdict="produced",
        prompt_tokens=100,
        completion_tokens=50,
        duration_ms=250,
        output={"summary": "Fix null check"},
    )
    store.record_tool_call(
        "abc123",
        "qa",
        "sandbox:docker",
        {"command": "pytest -q"},
        exit_code=0,
        duration_ms=400,
        stdout="4 passed",
    )

    writer = ArtifactWriter(tmp_path, "abc123", store)
    writer.write_text("plan.md", "# Plan\n")
    writer.append_event("planner_completed", {"attempt": 1})

    store.finish_run("abc123", "approved", qa_retries=0, plan_retries=0)

    run = store.get_run("abc123")
    assert run is not None
    assert run["status"] == "approved"
    assert run["total_prompt_tokens"] == 100
    assert run["total_completion_tokens"] == 50
    assert len(run["steps"]) == 1
    assert len(run["tool_calls"]) == 1
    assert len(run["artifacts"]) == 1
    assert (tmp_path / "abc123" / "events.jsonl").exists()
