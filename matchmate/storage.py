"""Atomic, versioned state stored outside the installed plugin directory."""

from __future__ import annotations

import json
from pathlib import Path

from .models import Watch


class StateStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict[str, Watch]:
        if not self.path.exists():
            return {}
        # Fail visibly on corruption; never overwrite an unreadable state file.
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if payload.get("version") != 1 or not isinstance(payload.get("watches"), list):
            raise ValueError("Unsupported MatchMate state format; restore state.json from backup")
        watches = [Watch.from_dict(item) for item in payload["watches"]]
        return {watch.id: watch for watch in watches}

    def save(self, watches: dict[str, Watch]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"version": 1, "watches": [watch.to_dict() for watch in watches.values()]},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.path)
