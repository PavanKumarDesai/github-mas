from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mas.tracking.store import TrackingStore


class ArtifactWriter:
    """Writes human-readable artifacts and JSONL event logs per run."""

    def __init__(self, runs_dir: Path, run_id: str, store: TrackingStore) -> None:
        self.run_dir = runs_dir / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.store = store
        self.events_path = self.run_dir / "events.jsonl"

    def write_text(self, name: str, content: str) -> Path:
        target = self.run_dir / name
        target.write_text(content, encoding="utf-8")
        self.store.record_artifact(self.run_id, name, str(target))
        return target

    def write_json(self, name: str, payload: Any) -> Path:
        return self.write_text(name, json.dumps(payload, indent=2, default=str))

    def append_event(self, event_type: str, payload: dict[str, Any]) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "type": event_type,
            **payload,
        }
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
