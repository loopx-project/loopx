"""Qualify the unfinished Linux cases from one frozen diagnostic run."""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import sys

import pytest

SOURCE = "d402bc22b761aad7d1e59d189b847e053b819ce3"
ORIGINAL_RUN = 47184913271
COLLECTED = 44_321
COMPLETED = 41_061
DURATION_DIGESTS = (
    "1ad656ee45f7f7807a013a0dc4a646a9fd9317e877454849ba6b55b9346c02d0",
    "dcddc56727c5f7b2ff4b4e839d67fd50db1fe08fde93afb98b141f31bb452813",
    "071c8e6caf8616fb224eae48ed2ce0163af8228d9583ca2a8b98a35013de136a",
    "da236c4d592ee86f2a35e19a137aed7335b3a979d60e9199d6333357826f2173",
    "9fa9da42c57b19f8955ba299be6b5958a224bd7ba28867c47bfd5474e0dc1c56",
    "10f5505f72e3af4caa2f404724f72797a3ca65bf84f4d2da42addc480a00ecf4",
)


def digest_node_ids(ids: set[str]) -> str:
    return sha256(json.dumps(sorted(ids), separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def previous_cases(scratch: Path) -> set[str]:
    completed: set[str] = set()
    for shard, expected_digest in enumerate(DURATION_DIGESTS, start=1):
        path = scratch / "prior" / f"python-durations-shard-{shard}" / ".test_durations.shard"
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != expected_digest:
            raise ValueError(f"Historical duration artifact changed for shard {shard}")
        cases = json.loads(raw)
        if not isinstance(cases, dict) or completed.intersection(cases):
            raise ValueError(f"Invalid or overlapping historical cases for shard {shard}")
        completed.update(cases)
    if len(completed) != COMPLETED:
        raise ValueError("Historical case count differs from the frozen run")
    return completed


def outstanding(node_ids: list[str], completed: set[str]) -> set[str]:
    collected = set(node_ids)
    if len(collected) != COLLECTED or len(collected) != len(node_ids):
        raise ValueError("Native collection count differs from the frozen run")
    if not completed <= collected:
        raise ValueError("At least one historical result is outside the native collection")
    return collected - completed


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]):
    result = yield
    scratch = Path(os.environ["RFC_NATIVE_COMPLETION_DIR"])
    completed = previous_cases(scratch)
    pending = outstanding([item.nodeid for item in items], completed)
    worker = getattr(config, "workerinput", {}).get("workerid")
    if worker in (None, "gw0"):
        (scratch / "selection.json").write_text(json.dumps(sorted(pending)), encoding="utf-8")
        print(f"Frozen complement: {len(pending)} cases, {digest_node_ids(pending)}", flush=True)
    deselected = [item for item in items if item.nodeid not in pending]
    config.hook.pytest_deselected(items=deselected)
    items[:] = [item for item in items if item.nodeid in pending]
    return result


def finalize(scratch: Path, pytest_exit: int) -> bool:
    completed = previous_cases(scratch)
    selection_path = scratch / "selection.json"
    result_path = scratch / "completion-durations.json"
    selected = set(json.loads(selection_path.read_text())) if selection_path.is_file() else set()
    reported = set(json.loads(result_path.read_text())) if result_path.is_file() else set()
    qualified = (
        pytest_exit == 0
        and len(selected) == COLLECTED - COMPLETED
        and selected.isdisjoint(completed)
        and selected == reported
    )
    result = {
        "source_revision": SOURCE,
        "original_run": ORIGINAL_RUN,
        "native_platform": platform.system(),
        "native_architecture": platform.machine(),
        "python": platform.python_version(),
        "original_completed": len(completed),
        "supplement_selected": len(selected),
        "supplement_reported": len(reported),
        "overlap": len(reported & completed),
        "unobserved": COLLECTED - len(completed | reported),
        "selection_digest": digest_node_ids(selected),
        "reported_digest": digest_node_ids(reported),
        "pytest_exit": pytest_exit,
        "frozen_source_qualified": qualified,
    }
    content = json.dumps(result, indent=2) + "\n"
    (scratch / "completion-summary.json").write_text(content, encoding="utf-8")
    print(content, end="")
    return qualified


if __name__ == "__main__":
    scratch_dir = Path(os.environ["RFC_NATIVE_COMPLETION_DIR"])
    sys.exit(0 if finalize(scratch_dir, int(sys.argv[1])) else 1)
