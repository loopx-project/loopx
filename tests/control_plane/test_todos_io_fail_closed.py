"""Adversarial fail-closed regular-file I/O tests for control_plane.todos."""

from __future__ import annotations

import errno
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.todos import (
    active_state_todos,
    completion_result,
    completion_validation,
    completion_validation_store,
    durable_completion,
    goal_todo_projection,
    handoff_mode,
    path_resolution,
    provider_projection,
    todos_regular_file_io,
)
from loopx.control_plane.todos.completion_validation_projection import (
    completion_validation_declaration,
    completion_validation_declaration_sha256,
)

POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symlink/FIFO/permission semantics",
)


def _write_minimal_registry(tmp_path: Path, state_file: Path, *, goal_id: str = "demo-goal") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": goal_id,
                        "repo": str(repo),
                        "state_file": str(state_file),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return registry


def _sample_active_state_markdown(todo_id: str = "todo_deadbeef0000111122223333") -> str:
    return (
        "---\n"
        "handoff_mode: soft_claim\n"
        "objective: Secret Regular Objective\n"
        "---\n"
        "\n"
        "## Next Action\n"
        "- Follow regular state file\n"
        "\n"
        "## Agent Todo\n"
        "- [ ] [P1] Sample task\n"
        f"  <!-- loopx:todo todo_id={todo_id} status=open task_class=advancement_task -->\n"
    )


def test_todos_regular_file_io_reads_regular_and_preserves_crlf(tmp_path: Path) -> None:
    target = tmp_path / "state.md"
    raw = "line1\r\nline2\nline3\r\n"
    target.write_bytes(raw.encode("utf-8"))

    assert todos_regular_file_io.read_regular_bytes(target) == raw.encode("utf-8")
    assert todos_regular_file_io.read_regular_text(target) == raw


def test_todos_regular_file_io_rejects_oversized_directory_and_bad_json(tmp_path: Path) -> None:
    target = tmp_path / "oversized.txt"
    target.write_bytes(b"a" * 33)
    with pytest.raises(OSError) as exc_info:
        todos_regular_file_io.read_regular_bytes(target, max_bytes=32)
    assert exc_info.value.errno == errno.EFBIG

    with pytest.raises(ValueError, match="non-negative"):
        todos_regular_file_io.read_regular_bytes(target, max_bytes=-1)

    directory = tmp_path / "subdir"
    directory.mkdir()
    with pytest.raises(OSError) as dir_exc:
        todos_regular_file_io.read_regular_text(directory)
    assert dir_exc.value.errno == errno.EINVAL

    arr_json = tmp_path / "list.json"
    arr_json.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON root must be an object"):
        todos_regular_file_io.read_regular_json_object(arr_json)

    with pytest.raises(FileNotFoundError):
        todos_regular_file_io.read_regular_text(tmp_path / "missing.md")


@POSIX_ONLY
def test_todos_regular_file_io_rejects_symlinks_dangling_hardlinks_and_fifo(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("do-not-read", encoding="utf-8")

    link = tmp_path / "link.txt"
    link.symlink_to(secret)
    with pytest.raises(OSError) as link_exc:
        todos_regular_file_io.read_regular_text(link)
    assert link_exc.value.errno == errno.ELOOP

    dangling = tmp_path / "dangling.txt"
    dangling.symlink_to(tmp_path / "nonexistent.txt")
    with pytest.raises(OSError) as dangling_exc:
        todos_regular_file_io.read_regular_text(dangling)
    assert dangling_exc.value.errno == errno.ELOOP

    hard = tmp_path / "hard.txt"
    os.link(secret, hard)
    with pytest.raises(OSError) as hard_exc:
        todos_regular_file_io.read_regular_text(hard, require_single_link=True)
    assert hard_exc.value.errno == errno.EMLINK

    fifo = tmp_path / "pipe.fifo"
    os.mkfifo(fifo)
    with pytest.raises(OSError) as fifo_exc:
        todos_regular_file_io.read_regular_text(fifo)
    assert fifo_exc.value.errno == errno.EINVAL


@POSIX_ONLY
def test_open_exclusive_regular_write_enforces_exclusive_regular_semantics(tmp_path: Path) -> None:
    target = tmp_path / "facts.json"
    with todos_regular_file_io.open_exclusive_regular_write(target, mode=0o600) as handle:
        handle.write(b'{"ok":true}')
    assert target.read_bytes() == b'{"ok":true}'
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    with pytest.raises(FileExistsError):
        todos_regular_file_io.open_exclusive_regular_write(target, mode=0o600)

    outside = tmp_path / "outside.json"
    outside.write_text("untouched", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(outside)
    with pytest.raises(OSError) as link_exc:
        todos_regular_file_io.open_exclusive_regular_write(link, mode=0o600)
    assert link_exc.value.errno == errno.ELOOP
    assert outside.read_text(encoding="utf-8") == "untouched"

    dangling = tmp_path / "dangling.json"
    dangling_target = tmp_path / "dangling-target.json"
    dangling.symlink_to(dangling_target)
    with pytest.raises(OSError) as dangling_exc:
        todos_regular_file_io.open_exclusive_regular_write(dangling, mode=0o600)
    assert dangling_exc.value.errno == errno.ELOOP
    assert not dangling_target.exists()


@POSIX_ONLY
def test_active_state_todos_ignores_symlink_and_fifo_without_leaking_or_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text(_sample_active_state_markdown(), encoding="utf-8")
    link = tmp_path / "ACTIVE_GOAL_STATE.md"
    link.symlink_to(secret)
    fifo = tmp_path / "pipe.md"
    os.mkfifo(fifo)
    regular = tmp_path / "regular.md"
    regular.write_text(_sample_active_state_markdown(), encoding="utf-8")

    canonical_payload = {
        "schema_version": "canonical_todo_read_v0",
        "handoff_mode": "soft_claim",
        "todos": [],
        "user_todos": {"items": [], "open_count": 0},
        "agent_todos": {"items": [], "open_count": 0},
    }
    monkeypatch.setattr(
        active_state_todos,
        "read_canonical_todos_if_promoted",
        lambda **_kwargs: dict(canonical_payload),
    )
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.replan_successor_publication.project_settled_unpublished_replan_todo_fields",
        lambda **kwargs: {
            "user_todos": {"items": [], "open_count": 0},
            "agent_todos": {"items": [], "open_count": 0},
        },
    )
    monkeypatch.setattr(
        goal_todo_projection,
        "observe_todo_acceptance",
        lambda fields, *_args, **_kwargs: fields,
    )

    def _run(state_path: Path) -> dict[str, Any]:
        return active_state_todos.active_state_todo_fields(
            {"id": "demo-goal", "state_file": str(state_path)},
            runtime_root=tmp_path / "runtime",
            resolve_goal_local_path=lambda *_a, **_k: state_path,
            active_state_next_action_entries=lambda text, limit=3: (
                ["Follow regular state file"] if "Follow regular state file" in text else []
            ),
            load_rollout_events=lambda *_a, **_k: [],
            rollout_event_log_path=lambda root, gid: root / f"{gid}.jsonl",
            max_todo_index_rollout_events_per_goal=10,
            parse_issue_meta_surface=lambda _text: None,
            backlog_hygiene_warning=lambda *_a, **_k: None,
            completed_todo_archive_warning=lambda *_a, **_k: None,
            state_projection_gap_warning=lambda *_a, **_k: None,
        )

    regular_fields = _run(regular)
    assert regular_fields["goal_objective"] == "Secret Regular Objective"
    assert regular_fields["active_state_next_action"] == "Follow regular state file"

    link_fields = _run(link)
    assert link_fields["goal_objective"] is None
    assert "active_state_next_action" not in link_fields

    fifo_fields = _run(fifo)
    assert fifo_fields["goal_objective"] is None
    assert "active_state_next_action" not in fifo_fields


@POSIX_ONLY
def test_completion_validation_and_durable_completion_fail_closed(tmp_path: Path) -> None:
    todo_id = "todo_deadbeef0000111122223333"
    regular = tmp_path / "regular.md"
    regular.write_text(_sample_active_state_markdown(todo_id), encoding="utf-8")

    link = tmp_path / "link.md"
    link.symlink_to(regular)
    dangling = tmp_path / "dangling.md"
    dangling.symlink_to(tmp_path / "missing.md")
    fifo = tmp_path / "pipe.md"
    os.mkfifo(fifo)

    item = completion_validation._materialized_todo_item(
        state_file=regular, todo_id=todo_id, role="agent"
    )
    assert item is not None and item["todo_id"] == todo_id
    assert (
        completion_validation._materialized_todo_item(
            state_file=tmp_path / "absent.md", todo_id=todo_id, role="agent"
        )
        is None
    )

    for bad_path, expected_errno in (
        (link, errno.ELOOP),
        (dangling, errno.ELOOP),
        (fifo, errno.EINVAL),
    ):
        with pytest.raises(OSError) as cv_exc:
            completion_validation._materialized_todo_item(
                state_file=bad_path, todo_id=todo_id, role="agent"
            )
        assert cv_exc.value.errno == expected_errno

        with pytest.raises(OSError) as dc_exc:
            durable_completion._read_legacy_todo_record(bad_path, todo_id=todo_id)
        assert dc_exc.value.errno == expected_errno

    block, existing_ids, source = durable_completion._read_legacy_todo_record(
        regular, todo_id=todo_id
    )
    assert block["todo_id"] == todo_id
    assert todo_id in existing_ids
    assert source == "materialized"


@POSIX_ONLY
def test_handoff_mode_and_path_resolution_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    regular = tmp_path / "regular.md"
    regular.write_text(_sample_active_state_markdown(), encoding="utf-8")
    link = tmp_path / "link.md"
    link.symlink_to(regular)
    fifo = tmp_path / "pipe.md"
    os.mkfifo(fifo)

    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_handoff_mode.read_canonical_handoff_mode",
        lambda **_kwargs: None,
    )

    regular_registry = _write_minimal_registry(tmp_path, regular)
    shown = handoff_mode.show_goal_handoff_mode(
        registry_path=regular_registry,
        goal_id="demo-goal",
        runtime_root_arg=str(tmp_path / "runtime"),
    )
    assert shown["handoff_mode"] == "soft_claim"
    assert shown["source"] == "frontmatter"

    _, _, original, lines = path_resolution.resolve_todo_state(
        registry_path=regular_registry,
        goal_id="demo-goal",
    )
    assert "handoff_mode: soft_claim" in original
    assert lines[0] == "---"

    for bad_path, expected_errno in ((link, errno.ELOOP), (fifo, errno.EINVAL)):
        bad_registry = _write_minimal_registry(tmp_path, bad_path)
        with pytest.raises(OSError) as hm_exc:
            handoff_mode.show_goal_handoff_mode(
                registry_path=bad_registry,
                goal_id="demo-goal",
                runtime_root_arg=str(tmp_path / "runtime"),
            )
        assert hm_exc.value.errno == expected_errno

        with pytest.raises(OSError) as pr_exc:
            path_resolution.resolve_todo_state(
                registry_path=bad_registry,
                goal_id="demo-goal",
            )
        assert pr_exc.value.errno == expected_errno


@POSIX_ONLY
def test_provider_projection_read_exact_and_dangling_symlink_do_not_recover(
    tmp_path: Path,
) -> None:
    regular = tmp_path / "regular.md"
    content = "Header\r\nBody\n"
    regular.write_bytes(content.encode("utf-8"))
    assert provider_projection._read_text_exact(regular) == content

    link = tmp_path / "link.md"
    link.symlink_to(regular)
    dangling_target = tmp_path / "should-not-be-created.md"
    dangling = tmp_path / "dangling.md"
    dangling.symlink_to(dangling_target)
    fifo = tmp_path / "pipe.md"
    os.mkfifo(fifo)

    for bad_path, expected_errno in (
        (link, errno.ELOOP),
        (dangling, errno.ELOOP),
        (fifo, errno.EINVAL),
    ):
        with pytest.raises(OSError) as exc_info:
            provider_projection._read_text_exact(bad_path)
        assert exc_info.value.errno == expected_errno

    registry = _write_minimal_registry(tmp_path, dangling)
    with pytest.raises(OSError) as proj_exc:
        provider_projection.project_current_canonical_todos(
            registry_path=registry,
            runtime_root=tmp_path / "runtime",
            goal_id="demo-goal",
            execute=True,
            canonical_snapshot={
                "source_authority": "sqlite_v0",
                "provider_revision": "sqlite:demo:1",
                "todos": [],
            },
        )
    assert proj_exc.value.errno == errno.ELOOP
    assert not dangling_target.exists()
    assert dangling.is_symlink()


@POSIX_ONLY
def test_completion_result_rejects_symlink_fifo_and_oversized(tmp_path: Path) -> None:
    regular = tmp_path / "result.md"
    regular.write_text("# Valid result\n", encoding="utf-8")

    link = tmp_path / "link.md"
    link.symlink_to(regular)
    with pytest.raises(OSError) as link_exc:
        completion_result.store_completion_result(
            source=link, runtime_root=tmp_path / "runtime", goal_id="goal"
        )
    assert link_exc.value.errno == errno.ELOOP

    fifo = tmp_path / "pipe.md"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="regular file"):
        completion_result.store_completion_result(
            source=fifo, runtime_root=tmp_path / "runtime", goal_id="goal"
        )

    oversized = tmp_path / "oversized.md"
    oversized.write_bytes(b"x" * (completion_result.MAX_RESULT_BYTES + 1))
    with pytest.raises(ValueError, match="1\\.\\.128000 bytes"):
        completion_result.store_completion_result(
            source=oversized, runtime_root=tmp_path / "runtime", goal_id="goal"
        )


@POSIX_ONLY
def test_completion_validation_store_rejects_symlink_dangling_and_fifo(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    goal_id = "demo-goal"
    todo_id = "todo_deadbeef0000111122223333"
    raw_declaration = {"validation_command_argv": [sys.executable, "-c", "print('ok')"]}
    declaration = completion_validation_declaration(raw_declaration)
    assert declaration is not None
    digest = completion_validation_declaration_sha256(declaration)

    blob_path = (
        completion_validation_store.completion_validation_declaration_path(
            runtime_root=runtime_root, goal_id=goal_id, todo_id="blobs"
        ).parent
        / "blobs"
        / f"{digest}.json"
    )
    blob_path.parent.mkdir(parents=True, exist_ok=True)
    dangling_target = tmp_path / "outside-blob.json"
    blob_path.symlink_to(dangling_target)

    with pytest.raises(OSError) as prep_exc:
        completion_validation_store.prepare_completion_validation_declaration(
            runtime_root=runtime_root,
            goal_id=goal_id,
            declaration=declaration,
        )
    assert prep_exc.value.errno == errno.ELOOP
    assert not dangling_target.exists()

    with pytest.raises(OSError) as read_blob_exc:
        completion_validation_store.read_completion_validation_declaration(
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
            expected_digest=digest,
        )
    assert read_blob_exc.value.errno == errno.ELOOP

    blob_path.unlink()
    os.mkfifo(blob_path)
    with pytest.raises(OSError) as fifo_exc:
        completion_validation_store.read_completion_validation_declaration(
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
            expected_digest=digest,
        )
    assert fifo_exc.value.errno == errno.EINVAL

    blob_path.unlink()
    sidecar = completion_validation_store.completion_validation_declaration_path(
        runtime_root=runtime_root, goal_id=goal_id, todo_id=todo_id
    )
    outside = tmp_path / "outside-sidecar.json"
    outside.write_text("{}", encoding="utf-8")
    sidecar.symlink_to(outside)
    with pytest.raises(OSError) as sidecar_exc:
        completion_validation_store.read_completion_validation_declaration(
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
        )
    assert sidecar_exc.value.errno == errno.ELOOP

    sidecar.unlink()
    stored_digest = completion_validation_store.persist_completion_validation_declaration(
        runtime_root=runtime_root,
        goal_id=goal_id,
        todo_id=todo_id,
        declaration=declaration,
    )
    assert stored_digest == digest
    loaded = completion_validation_store.read_completion_validation_declaration(
        runtime_root=runtime_root,
        goal_id=goal_id,
        todo_id=todo_id,
        expected_digest=digest,
    )
    assert loaded == declaration


def test_goal_todo_projection_offload_uses_exclusive_regular_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime

    monkeypatch.setattr(effect_runtime, "MAX_LOCAL_SNAPSHOT_BYTES", 4200)
    observed: dict[str, Any] = {}

    def fake_effect_runtime_result(
        method: str,
        request: dict[str, Any],
        **_kwargs: Any,
    ) -> dict[str, Any]:
        observed["method"] = method
        facts_ref = request.get("facts_ref")
        assert isinstance(facts_ref, dict)
        facts_path = Path(str(facts_ref["path"]))
        observed["is_file"] = facts_path.is_file()
        observed["is_symlink"] = facts_path.is_symlink()
        observed["byte_count"] = facts_ref["byte_count"]
        observed["payload_len"] = len(facts_path.read_bytes())
        return {
            "schema_version": "todo_read_result_v0",
            "result": {"ok": True},
        }

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", fake_effect_runtime_result)
    result = goal_todo_projection.project_todo_read(
        {"kind": "custom_probe", "padding": "x" * 500}
    )
    assert result["schema_version"] == "todo_read_result_v0"
    assert observed["method"] == "todo.read"
    assert observed["is_file"] is True
    assert observed["is_symlink"] is False
    assert observed["byte_count"] == observed["payload_len"]
