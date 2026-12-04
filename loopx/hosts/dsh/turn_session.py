"""Native conversation selected for a governed DSH Turn."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DshSession:
    session_id: str | None = None
    confirm_resume: Callable[[], None] | None = None
    store_created: Callable[[str], None] | None = None

    def runner_options(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "resume_existing": self.confirm_resume is not None,
            "confirm_resume": self.confirm_resume,
            "store_created_session": self.store_created,
        }


DshSessionPreparer = Callable[
    [Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]], DshSession | None,
]
