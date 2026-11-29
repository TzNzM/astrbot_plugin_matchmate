"""Serializable domain models. This module does not depend on AstrBot."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


def parse_timestamp(value: Any) -> float | None:
    """Parse an upstream ISO timestamp without treating a naive date as local time."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


@dataclass
class Fixture:
    id: str
    source: str
    home: str
    away: str
    kickoff: float
    league: str = "all"
    url: str = ""

    @property
    def title(self) -> str:
        return f"{self.home} vs {self.away}"


@dataclass
class Incident:
    id: str
    source: str
    kind: str
    minute: int
    text: str
    side: str = ""
    player: str = ""
    occurred_at: float | None = None
    score: str = ""
    withdrawn: bool = False

    @property
    def key(self) -> str:
        return f"{self.source}:{self.id}"

    @property
    def fingerprint(self) -> str:
        return f"{self.kind}|{self.text}|{self.withdrawn}"

    def same_moment(self, other: Incident) -> bool:
        """Identify the same goal across providers, whose IDs and names differ."""
        if self.kind != other.kind:
            return False
        if self.kind == "goal" and self.score and other.score:
            return self.score == other.score
        if self.kind == "goal" and self.source != other.source:
            return abs(self.minute - other.minute) <= 1 and (
                not self.side or not other.side or self.side == other.side
            )
        return bool(
            self.side
            and self.side == other.side
            and abs(self.minute - other.minute) <= 1
            and self.kind in {"red_card", "penalty", "var"}
        )


@dataclass
class Snapshot:
    fixture: Fixture
    state: str
    minute: int
    incidents: list[Incident] = field(default_factory=list)
    score: str = ""
    article_id: str = ""
    report: list[tuple[int, str]] = field(default_factory=list)
    fetched_at: float = 0
    period: int = 0
    halftime_score: str = ""
    report_error: str = ""


@dataclass
class Pending:
    incident: Incident
    due_at: float
    attempts: int = 0
    retry_at: float = 0
    rendered_text: str = ""
    report_only: bool = False  # Legacy 0.1.4 flag: already-sent followups are discarded on load.
    report_until: float = 0


@dataclass
class Watch:
    id: str
    session: str
    owner: str
    fixture: Fixture
    started_at: float
    expires_at: float
    delay: int = 120
    dqd_id: str = ""
    alternate: Fixture | None = None
    seen: dict[str, str] = field(default_factory=dict)
    known: list[Incident] = field(default_factory=list)
    pending: dict[str, Pending] = field(default_factory=dict)
    next_poll: float = 0
    last_success: float = 0
    last_error: str = ""
    last_report_status: str = "尚无待查事件"
    last_delivery: float = 0
    last_minute: int = 0
    last_score: str = ""
    last_source: str = ""
    last_period: int = 0
    failures: int = 0
    finished_at: float = 0
    halftime_at: float = 0
    active: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Watch:
        value = dict(data)
        value["fixture"] = Fixture(**value["fixture"])
        if value.get("alternate"):
            value["alternate"] = Fixture(**value["alternate"])
        value["known"] = [Incident(**item) for item in value.get("known", [])]
        value["pending"] = {
            key: Pending(**{**item, "incident": Incident(**item["incident"])})
            for key, item in value.get("pending", {}).items()
        }
        return cls(**value)
