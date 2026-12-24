from __future__ import annotations

from typing import Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

TaskType = Literal["feature", "bug"]
Verdict = Literal["approved", "rejected"]
RunStatus = Literal["running", "approved", "published", "escalated", "failed"]


class FileEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="Relative path inside the target repository")
    content: str = Field(description="Full updated file content")


class PlanArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    task_type: TaskType
    dependencies: list[str] = Field(default_factory=list)
    reproduction_steps: list[str] = Field(default_factory=list)
    impacted_files: list[str] = Field(default_factory=list)
    proposed_solution: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)


class ImplementationArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = ""
    edits: list[FileEdit] = Field(default_factory=list)
    notes: str = ""


class QAResult(BaseModel):
    verdict: Verdict
    summary: str
    test_edits: list[FileEdit] = Field(default_factory=list)
    command_run: str = "pytest -q"
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    issues: list[str] = Field(default_factory=list)


class VerifierResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Verdict
    summary: str = ""
    plan_correct: bool
    tests_correct: bool
    implementation_correct: bool
    risk_flags: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    pr_review_comment: str = ""


class MasState(TypedDict, total=False):
    run_id: str
    request: str
    task_type: TaskType
    repo_path: str
    git_root_path: str
    workspace_path: str
    base_branch: str
    branch_name: str
    dry_run: bool

    # Retry & safety counters
    qa_retries: int
    qa_test_fix_retries: int
    plan_retries: int
    total_steps: int
    max_retries: int
    max_total_steps: int

    # Structured artifacts passed between agents
    plan: dict
    implementation: dict
    git_diff: str
    changed_files: list[str]
    qa_tests_written: bool
    qa_test_files: list[str]
    qa_failure_kind: Literal["none", "test_error", "assertion_failure"]
    qa_result: dict
    verifier_result: dict

    # Feedback strings for loops
    qa_feedback: str
    qa_test_feedback: str
    verifier_feedback: str

    # Final output
    status: RunStatus
    pr_url: str
    error: str
