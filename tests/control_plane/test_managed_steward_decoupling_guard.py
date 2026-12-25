"""Architecture guard locking Managed LoopX <-> Steward decoupling boundaries."""
from __future__ import annotations

import ast
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_COLLAB_DIR = REPO_ROOT / "loopx" / "control_plane" / "collaboration"
PY_CHAT_CAP_DIR = REPO_ROOT / "loopx" / "capabilities" / "native_chat"

# Shrink-only allowlist of remaining managed_*.py -> steward_* reverse imports
# to be eliminated in Phases 2-4. New reverse dependencies are rejected.
_ALLOWED_MANAGED_TO_STEWARD_IMPORTS: dict[str, frozenset[str]] = {
    "managed_blocker_digest.py": frozenset({"steward_commands", "steward_managed_mode", "steward_monitor_turns"}),
    "managed_goal_continuation.py": frozenset({"steward_commands", "steward_managed_mode", "steward_monitor_turns"}),
    "managed_handoff.py": frozenset({"steward_commands", "steward_managed_mode"}),
    "managed_history.py": frozenset({"steward_monitor_turns"}),
    "managed_inbox_read.py": frozenset({"steward_turn_common"}),
    "managed_material_review_recovery.py": frozenset({"steward_commands", "steward_monitor_turns"}),
    "managed_progress.py": frozenset({"steward_commands", "steward_followup_reconcile", "steward_managed_mode", "steward_turn_common"}),
    "managed_retry.py": frozenset({"steward_commands", "steward_followup_reconcile", "steward_managed_mode", "steward_monitor_turns", "steward_turn_common"}),
    "managed_session_poll.py": frozenset({"steward_managed_mode"}),
    "managed_session_scheduler.py": frozenset({"steward_commands", "steward_managed_mode", "steward_monitor_turns", "steward_reports"}),
    "managed_task_lease.py": frozenset({"steward_commands", "steward_turn_common"}),
    "managed_watch.py": frozenset({"steward_followup_reconcile", "steward_monitor_turns"}),
    "managed_worktree.py": frozenset({"steward_commands", "steward_managed_mode"}),
}


def test_ts_managed_session_admission_does_not_depend_on_steward_binding_or_signals() -> None:
    text = (TS_COLLAB_DIR / "managed_session_admission.ts").read_text(encoding="utf-8")
    imports = re.findall(r"""from\s+["']([^"']+)["']""", text)
    forbidden = [
        target for target in imports
        if any(
            name in target
            for name in ("steward_managed_mode", "steward_signal_monitor", "steward_monitor_presets")
        )
    ]
    assert forbidden == [], f"managed_session_admission.ts must not depend on Steward binding/signal modules: {forbidden}"


def test_ts_steward_managed_mode_stays_decomposed_below_line_ceiling() -> None:
    lines = (TS_COLLAB_DIR / "steward_managed_mode.ts").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 550, f"steward_managed_mode.ts regrew to {len(lines)} lines; keep managed/signal logic split"


def test_steward_monitor_pump_stays_decomposed_without_managed_session_scheduler_body() -> None:
    lines = (PY_CHAT_CAP_DIR / "steward_monitor_pump.py").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 350, f"steward_monitor_pump.py regrew to {len(lines)} lines; keep managed scheduling in managed_session_scheduler.py"
    assert not any(line.startswith("def _process_managed_session(") for line in lines)
    assert not any(line.startswith("def pump_managed_session_monitors(") for line in lines)


def test_managed_progress_does_not_instantiate_steward_turn_host() -> None:
    text = (PY_CHAT_CAP_DIR / "managed_progress.py").read_text(encoding="utf-8")
    assert "StewardTurnHost" not in text
    tree = ast.parse(text, filename="managed_progress.py")
    imported_leaves = {
        node.module.rsplit(".", 1)[-1]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "steward_turn" not in imported_leaves


def test_managed_python_modules_do_not_add_new_steward_reverse_imports() -> None:
    for path in sorted(PY_CHAT_CAP_DIR.glob("managed_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        steward_targets: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                leaf = node.module.rsplit(".", 1)[-1]
                if leaf.startswith("steward_"):
                    steward_targets.add(leaf)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    leaf = alias.name.rsplit(".", 1)[-1]
                    if leaf.startswith("steward_"):
                        steward_targets.add(leaf)
        allowed = _ALLOWED_MANAGED_TO_STEWARD_IMPORTS.get(path.name, frozenset())
        extra = sorted(steward_targets - allowed)
        assert not extra, (
            f"{path.name} introduced new managed -> steward import(s): {extra}. "
            "Extract shared primitives instead of deepening Steward coupling."
        )
