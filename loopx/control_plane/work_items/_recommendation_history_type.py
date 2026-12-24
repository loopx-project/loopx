"""Zero-dependency RecommendationHistory type shared by cold control-plane paths."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..runtime.run_index_source import RunIndexSourceRevision


@dataclass(frozen=True, slots=True)
class RecommendationHistory:
    """Latest lane receipts from this status request's complete, strict index."""

    path: Path
    revision: RunIndexSourceRevision
    digest: str
    steps: list[dict[str, object]]

    def current(self, path: Path) -> bool:
        from ..runtime.run_index_source import run_index_source_revision

        if path != self.path or run_index_source_revision(path) != self.revision:
            return False
        try:
            with path.open("rb") as stream:
                digest = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
            return digest == self.digest and run_index_source_revision(path) == self.revision
        except FileNotFoundError:
            return False
