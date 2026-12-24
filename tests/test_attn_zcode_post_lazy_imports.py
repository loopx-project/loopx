from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.status.goal_attention_projection",
        [
            "loopx.operator_gate",
            "loopx.control_plane.handoff.handoff_runs",
            "loopx.control_plane.runtime.session_runtime",
            "loopx.control_plane.work_items.attention_item",
            "loopx.control_plane.work_items.attention_routing",
            "loopx.control_plane.status.lifecycle_projection",
        ],
        "goal_attention",
    ),
    (
        "loopx.hosts.zcode_goal_mode.bridge",
        [
            "loopx.agent_registry",
            "loopx.host_loop_activation",
            "loopx.registry",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.goals.acceptance",
            "loopx.control_plane.runtime.goal_project_route",
        ],
        "zcode_goal_operation",
    ),
    (
        "loopx.refresh_state.post_commit",
        [
            "loopx.file_lock",
            "loopx.global_registry",
            "loopx.control_plane.goals.checkpoint_context_io",
            "loopx.control_plane.quota.codex_session_usage",
            "loopx.control_plane.quota.usage_collector",
            "loopx.control_plane.runtime.shared_runtime_refresh_projection",
        ],
        "sync_refresh_global_and_shared_projection",
    ),
]


def test_attn_zcode_post_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {attr_name!r})),
    "leaked": [item for item in {forbidden!r} if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
}}))
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["callable"] is True
        assert data["leaked"] == [], f"{module_name} eagerly loaded {data['leaked']}"
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_attn_zcode_post_lazy_getattr_exports_resolve() -> None:
    from loopx.control_plane.status import goal_attention_projection
    from loopx.hosts.zcode_goal_mode import bridge
    from loopx.refresh_state import post_commit

    assert callable(goal_attention_projection.latest_run)
    assert callable(bridge.load_goal_from_registry)
    assert callable(post_commit.sync_project_registry_to_global)


def test_post_commit_usage_booking_honors_falsy_injected_callables_and_none_defaults(
    tmp_path: Path, monkeypatch,
) -> None:
    from contextlib import ExitStack
    from loopx.refresh_state import post_commit

    class FalsyRecorder(list):
        def __call__(self, *args, **kwargs):
            self.append((args, kwargs))

    default_calls: list[tuple[str, tuple, dict]] = []
    monkeypatch.setattr(
        post_commit,
        "book_codex_session_usage",
        lambda *a, **kw: default_calls.append(("book", a, kw)),
    )
    monkeypatch.setattr(
        post_commit,
        "ingest_usage_into_run_record",
        lambda *a, **kw: default_calls.append(("ingest", a, kw)),
    )

    # Falsy (empty-list subclass) callables must be invoked rather than falling back to defaults.
    falsy_book = FalsyRecorder()
    assert not bool(falsy_book)
    with ExitStack() as stack:
        post_commit.attach_refresh_usage_to_projections(
            usage_booking_guard=stack,
            runs_dir=tmp_path,
            record={},
            index_record={},
            payload={},
            index_path=tmp_path / "index.jsonl",
            normalized_agent_id="agent-a",
            dry_run=True,
            usage_codex_session=tmp_path / "session.jsonl",
            usage_measurement=None,
            book_codex_session_usage_fn=falsy_book,
        )
    assert len(falsy_book) == 1
    assert default_calls == []

    falsy_ingest = FalsyRecorder()
    assert not bool(falsy_ingest)
    with ExitStack() as stack:
        post_commit.attach_refresh_usage_to_projections(
            usage_booking_guard=stack,
            runs_dir=tmp_path,
            record={},
            index_record={},
            payload={},
            index_path=tmp_path / "index.jsonl",
            normalized_agent_id="agent-a",
            dry_run=True,
            usage_codex_session=None,
            usage_measurement={"input_tokens": 10},
            ingest_usage_into_run_record_fn=falsy_ingest,
        )
    assert len(falsy_ingest) == 1
    assert default_calls == []

    # Omitted (None) callables still fall back to the resolved module defaults.
    with ExitStack() as stack:
        post_commit.attach_refresh_usage_to_projections(
            usage_booking_guard=stack,
            runs_dir=tmp_path,
            record={},
            index_record={},
            payload={},
            index_path=tmp_path / "index.jsonl",
            normalized_agent_id="agent-a",
            dry_run=True,
            usage_codex_session=tmp_path / "session.jsonl",
            usage_measurement=None,
        )
    with ExitStack() as stack:
        post_commit.attach_refresh_usage_to_projections(
            usage_booking_guard=stack,
            runs_dir=tmp_path,
            record={},
            index_record={},
            payload={},
            index_path=tmp_path / "index.jsonl",
            normalized_agent_id="agent-a",
            dry_run=True,
            usage_codex_session=None,
            usage_measurement={"input_tokens": 10},
        )
    assert [kind for kind, _, _ in default_calls] == ["book", "ingest"]
