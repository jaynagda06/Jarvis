"""
TaskMemory — Local JSONL task log. Nothing leaves your machine.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional


class TaskMemory:
    def __init__(self, config: dict):
        self.config = config or {}
        mem_cfg = self.config.get("memory", {})
        log_path = mem_cfg.get("task_log_path", "logs/task_log.jsonl")
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, entry: Dict[str, Any]):
        """Append a JSON line to the local task log."""
        entry["timestamp"] = datetime.now().isoformat()
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as e:
            print(f"[Memory] Failed to write log: {e}")

    def get_recent(self, limit: int = 10) -> list:
        """Read the last N log entries."""
        if not self.log_path.exists():
            return []
        lines = self.log_path.read_text(encoding="utf-8").strip().splitlines()
        return [json.loads(line) for line in lines[-limit:] if line.strip()]
