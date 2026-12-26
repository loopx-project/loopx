"""Read-only access to an original Turn decision without loading the executor."""

from pathlib import Path


def read_private_turn_decision(path: Path, digest: str, *, byte_budget: int) -> bytes:
    """Return the exact verified original, never a display projection."""
    from ..control_plane.turn_driver.decision_capture import read_context_capture_file

    if byte_budget is None:
        raise ValueError("capture byte budget must be a positive integer")
    if not path.is_absolute() or path.name != "decision.json":
        raise ValueError("retained decision requires an absolute original decision.json path")
    _, raw, _ = read_context_capture_file(str(path), digest, private=True, byte_budget=byte_budget)
    return raw
