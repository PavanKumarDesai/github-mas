# GitHub Multi-Agent System (`github-mas`)

A CLI-driven **LangGraph** multi-agent system that collaborates on feature requests and bug fixes for a Python backend service (`sample_service/`, FastAPI + SQLAlchemy + PostgreSQL).

## Workflow

1. **Plan/Design (`planner`)** — Documents requirements, dependencies, bug repro steps, impacted files, and acceptance criteria.
2. **Implementor (`implementor`)** — Writes minimal code changes on an isolated feature branch copy.
3. **QA (`qa`)** — Writes `pytest` tests and runs them in an isolated Docker sandbox with an ephemeral PostgreSQL sidecar.
   - On failure (`qa_retries < 3`) → routes back to **Implementor**.
4. **Verifier (`verifier`)** — Independently re-runs `pytest`, reviews the plan/tests/diff, flags risky changes, and writes a PR review comment.
   - On rejection (`plan_retries < 3`) → routes back to **Planner**.
   - On approval → pushes the feature branch, opens a PR, and posts the review comment for a human to merge (or saves everything locally with `--dry-run`).

## Safety & Security

- The orchestrator runs **outside** the sandbox; GitHub tokens and LLM keys are **never** mounted into test containers.
- Each sandbox command uses an **internal-only Docker network** (`--internal`) with an ephemeral PostgreSQL container, blocking outbound internet access.
- Containers run with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, read-only root FS, resource limits, and command timeouts.
- File tools guard against path traversal and `.git` access. Git tools refuse to push to `main`/`master`.

## Setup

### 1. Build the sandbox image (for `sample_service`)
```bash
docker build -t sample-service-sandbox:latest ./sample_service
```

### 2. Install the orchestrator (Python 3.11+)
```bash
cd orchestrator
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
cp config.yaml.example config.yaml
```

### 3. Pull open-source models in Ollama (example)
```bash
ollama serve
ollama pull qwen2.5-coder:14b
ollama pull qwen2.5-coder:7b
ollama pull llama3.1:8b
```

## Usage

```bash
# Dry-run locally (no GitHub push/PR)
mas run --type feature --request "Add case-insensitive search query param ?q= to GET /items" --config config.yaml --dry-run

# Publish branch + PR + review comment (requires GITHUB_TOKEN and GITHUB_REPO in .env)
mas run --type bug --request "Fix negative price validation edge case" --config config.yaml --publish

# Inspect tracked runs, steps, tool calls, tokens, and artifacts
mas runs list --config config.yaml
mas runs show <run_id> --config config.yaml
```

## Run Unit Tests

```bash
pytest orchestrator/tests
pytest sample_service/tests
```
