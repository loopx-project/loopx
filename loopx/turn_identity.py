"""Public-safe identity helpers shared by LoopX turn entrypoints."""

from __future__ import annotations

import re
import secrets


TURN_INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# Reserve the managed prefix and the longest derived suffix (also used
# for a selection cadence start). A two-stage retry at step 10 needs 103.
_MANAGED_OPERATION_LIMIT = 128 - len("managed-session.") - len(".replan")
MANAGED_OPERATION_ID_RE = re.compile(rf"[A-Za-z0-9._:-]{{1,{_MANAGED_OPERATION_LIMIT}}}")


def normalize_turn_instance_id(value: str | None) -> str | None:
    normalized = str(value).strip() if value is not None else None
    if normalized is not None and not TURN_INSTANCE_ID_RE.fullmatch(normalized):
        raise ValueError(
            "turn_instance_id must be 1-128 public-safe letters, numbers, or ._:-"
        )
    return normalized


def mint_turn_instance_id(*, prefix: str) -> str:
    """Create a public-safe opaque identity for a newly admitted Turn."""

    normalized_prefix = normalize_turn_instance_id(prefix)
    if not normalized_prefix:
        raise ValueError("turn_instance_id prefix must be non-empty")
    minted = normalize_turn_instance_id(
        f"{normalized_prefix}:{secrets.token_hex(16)}"
    )
    if minted is None:  # pragma: no cover - the constructed value is non-empty
        raise RuntimeError("failed to mint turn_instance_id")
    return minted
