from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

AgentName = Literal["planner", "implementor", "qa", "verifier"]


class AgentModelConfig(BaseModel):
    model: str = "qwen2.5-coder:14b"
    base_url: str = Field(default_factory=lambda: os.getenv("LLM_BASE_URL", "http://localhost:11434/v1"))
    api_key_env: str = "LLM_API_KEY"
    temperature: float = 0.0
    max_tokens: int = 4096

    def resolve_api_key(self) -> str:
        return os.getenv(self.api_key_env, "ollama")


class SandboxConfig(BaseModel):
    enabled: bool = True
    image: str = "sample-service-sandbox:latest"
    postgres_image: str = "postgres:16-alpine"
    command_timeout_seconds: int = 120
    memory_limit: str = "1g"
    cpus: str = "1.0"
    pids_limit: int = 128


class AgentsConfig(BaseModel):
    planner: AgentModelConfig = Field(default_factory=AgentModelConfig)
    implementor: AgentModelConfig = Field(default_factory=AgentModelConfig)
    qa: AgentModelConfig = Field(default_factory=lambda: AgentModelConfig(model="qwen2.5-coder:7b"))
    verifier: AgentModelConfig = Field(default_factory=lambda: AgentModelConfig(model="llama3.1:8b"))

    def for_agent(self, name: AgentName) -> AgentModelConfig:
        return getattr(self, name)


class MasConfig(BaseModel):
    repo_path: str = "../sample_service"
    target_subdir: str = ""
    base_branch: str = "main"
    runs_dir: str = Field(default_factory=lambda: os.getenv("MAS_RUNS_DIR", "../runs"))
    max_retries: int = Field(default=3, ge=0, le=10)
    max_total_steps: int = Field(default=20, ge=4, le=100)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)

    @classmethod
    def load(cls, path: Path | None = None) -> MasConfig:
        if path is None:
            return cls()
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate(raw)
