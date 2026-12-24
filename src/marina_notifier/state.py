"""Persistent state tracking and anti-spam transition logic."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Literal

from .config import NotificationConfig
from .scidoo_client import CategoryAvailability


TransitionKind = Literal["became_available", "became_sold_out"]


@dataclass(frozen=True)
class TransitionEvent:
    """A state change that may trigger a user notification."""

    kind: TransitionKind
    availability: CategoryAvailability


@dataclass
class CategoryStatusRecord:
    """Last observed status for one (period, category) pair."""

    available: bool
    rooms_available: int
    min_price: float | None
    updated_at: str


@dataclass
class MonitorState:
    """Persisted monitor state across GitHub Actions runs."""

    statuses: dict[str, CategoryStatusRecord] = field(default_factory=dict)
    consecutive_errors: int = 0
    error_alert_sent: bool = False
    last_error: str | None = None
    app_version: str | None = None

    @classmethod
    def load(cls, path: Path) -> MonitorState:
        """Load state from disk, resetting cleanly if missing or corrupted."""
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()

        statuses: dict[str, CategoryStatusRecord] = {}
        raw_statuses = raw.get("statuses")
        if isinstance(raw_statuses, dict):
            for key, val in raw_statuses.items():
                if not isinstance(val, dict):
                    continue
                statuses[str(key)] = CategoryStatusRecord(
                    available=bool(val.get("available", False)),
                    rooms_available=int(val.get("rooms_available") or 0),
                    min_price=float(val["min_price"]) if val.get("min_price") is not None else None,
                    updated_at=str(val.get("updated_at") or ""),
                )

        return cls(
            statuses=statuses,
            consecutive_errors=int(raw.get("consecutive_errors") or 0),
            error_alert_sent=bool(raw.get("error_alert_sent", False)),
            last_error=str(raw["last_error"]) if raw.get("last_error") is not None else None,
            app_version=str(raw["app_version"]).strip() if raw.get("app_version") else None,
        )

    def save(self, path: Path) -> None:
        """Persist state atomically to disk."""
        path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "statuses": {
                key: {
                    "available": rec.available,
                    "rooms_available": rec.rooms_available,
                    "min_price": rec.min_price,
                    "updated_at": rec.updated_at,
                }
                for key, rec in sorted(self.statuses.items())
            },
            "consecutive_errors": self.consecutive_errors,
            "error_alert_sent": self.error_alert_sent,
            "last_error": self.last_error,
            "app_version": self.app_version,
        }
        tmp_path = path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp_path.replace(path)


def make_status_key(item: CategoryAvailability) -> str:
    """Build a unique state key for one period + category."""
    return f"{item.period.key}::{item.category_name.casefold()}"


def evaluate_transitions(
    state: MonitorState,
    observations: list[CategoryAvailability],
    notifications: NotificationConfig,
    now: datetime | None = None,
) -> list[TransitionEvent]:
    """Compare current observations against stored state and update state in-place."""
    timestamp = (now or datetime.now(timezone.utc)).isoformat()
    events: list[TransitionEvent] = []

    for item in observations:
        key = make_status_key(item)
        prev = state.statuses.get(key)

        if prev is None:
            # First observation: notify if already available, stay silent if sold out.
            if item.available and notifications.notify_on_available:
                events.append(TransitionEvent(kind="became_available", availability=item))
        elif not prev.available and item.available:
            if notifications.notify_on_available:
                events.append(TransitionEvent(kind="became_available", availability=item))
        elif prev.available and not item.available:
            if notifications.notify_on_sold_out:
                events.append(TransitionEvent(kind="became_sold_out", availability=item))

        state.statuses[key] = CategoryStatusRecord(
            available=item.available,
            rooms_available=item.rooms_available,
            min_price=item.min_price,
            updated_at=timestamp,
        )

    return events
