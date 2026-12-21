from __future__ import annotations

import stat
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from loopx.control_plane.todos.machine_section_projection import (
    TodoSectionProjectionError,
    inspect_todo_section_projection,
    render_canonical_todo_sections,
)
from loopx.control_plane.todos.completion_validation_projection import (
    completion_validation_declaration_sha256,
)
from loopx.cli import build_parser
from loopx.cli_commands import todo as todo_command
from loopx.control_plane.todos import provider_projection
from loopx.control_plane.runtime import document_io
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from canonical_authority_fixture import initialize_canonical_authority


SOURCE = """---
status: active
---

# Goal

Human rationale stays here.

## User Todo / Owner Review Reading Queue

- [ ] stale user text
  <!-- loopx:todo todo_id=todo_stale status=open -->

## Notes

Do not rewrite this paragraph.

## Agent Todo

- [ ] stale agent text
  <!-- loopx:todo todo_id=todo_old status=open -->

## Next Action

- Continue the approved migration.
"""


def _records() -> list[dict[str, object]]:
    return [
        {
            "schema_version": "todo_item_v0",
            "todo_id": "todo_agent",
            "role": "agent",
            "status": "open",
            "done": False,
            "text": "[P0] Move one complete transaction.",
            "archive_state": "active",
            "source_section": "Agent Todo",
            "index": 1,
            "priority": "P0",
            "title": "Move one complete transaction.",
            "task_class": "advancement_task",
            "action_kind": "migrate_transaction",
            "required_capabilities": ["filesystem_write"],
            "claimed_by": "codex-worker",
            "updated_at": "2026-09-05T00:00:00Z",
        },
        {
            "schema_version": "todo_item_v0",
            "todo_id": "todo_user",
            "role": "user",
            "status": "blocked",
            "done": False,
            "text": "Approve the bounded cutover.",
            "archive_state": "active",
            "source_section": "User Todo / Owner Review Reading Queue",
            "index": 1,
            "task_class": "user_gate",
            "decision_scope": {
                "schema_version": "decision_scope_v0",
                "kind": "direction",
                "granularity": "action",
                "scope_key": "authority_cutover",
            },
            "global_gate": True,
        },
    ]


def _confirmed_payload(payload, request):
    if payload is None or "projection_readback" not in request:
        return payload
    witness = request["projection_readback"]
    return {**payload, "projection_readback": {
        "provider_revision": witness["provider_revision"],
        "observed_provider_revision": payload["provider_revision"],
        "status": "delivered" if witness["changed"] else "current",
        "next_action": "finish",
    }}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_projection_replaces_only_machine_sections_and_is_idempotent(newline: str) -> None:
    projected = render_canonical_todo_sections(
        SOURCE.replace("\n", newline),
        _records(),
        provider_revision="sha256:abc123",
    )

    assert projected.changed is True
    assert "Human rationale stays here." in projected.markdown
    assert "Do not rewrite this paragraph." in projected.markdown
    assert "Continue the approved migration." in projected.markdown
    assert "stale user text" not in projected.markdown
    assert "todo_agent" in projected.markdown
    assert "todo_user" in projected.markdown
    markers = inspect_todo_section_projection(projected.markdown)
    assert markers["section_count"] == 2
    assert {item["revision"] for item in markers["sections"]} == {"sha256:abc123"}

    replay = render_canonical_todo_sections(
        projected.markdown,
        _records(),
        provider_revision="sha256:abc123",
    )
    assert replay.changed is False
    assert replay.markdown == projected.markdown
    assert replay.rendered_sha256 == projected.rendered_sha256


def test_projection_creates_missing_machine_owned_role_section() -> None:
    source = "# Goal\n\nHuman introduction.\n\n## Agent Todo\n\n- [ ] old\n\n## Next Action\n\n- Continue.\n"
    projected = render_canonical_todo_sections(
        source,
        [_records()[0]],
        provider_revision="rev-9",
    )
    assert projected.changed is True
    assert "## User Todo / Owner Review Reading Queue" in projected.markdown
    assert "Human introduction." in projected.markdown
    assert "## Next Action\n\n- Continue." in projected.markdown
    assert {item["role"] for item in inspect_todo_section_projection(
        projected.markdown
    )["sections"]} == {"user", "agent"}
    replay = render_canonical_todo_sections(
        projected.markdown,
        [_records()[0]],
        provider_revision="rev-9",
    )
    assert replay.changed is False
    assert replay.markdown == projected.markdown


def test_projection_assigns_display_only_provenance_to_native_records() -> None:
    records = _records()
    for record in records:
        record["schema_version"] = "todo_domain_record_v0"
        del record["source_section"]
        del record["index"]
    projected = render_canonical_todo_sections(
        SOURCE,
        records,
        provider_revision="rev-native",
    )
    assert projected.changed is True
    assert projected.todo_count == 2
    assert {item["revision"] for item in inspect_todo_section_projection(
        projected.markdown
    )["sections"]} == {"rev-native"}
    assert all("source_section" not in record and "index" not in record for record in records)


@pytest.mark.parametrize("schema", ["todo_item_v0", "todo_domain_record_v0"])
def test_priority_text_has_a_lossless_display_without_persisted_derived_fields(schema):
    record = deepcopy(_records()[0])
    record.update(schema_version=schema, text="[P2] Observe a public target.")
    record.pop("priority", None)
    record.pop("title", None)
    if schema == "todo_domain_record_v0":
        record.pop("source_section", None)
        record.pop("index", None)
    original = deepcopy(record)
    result = render_canonical_todo_sections(SOURCE, [record], provider_revision="priority-display")
    assert "[P2] Observe a public target." in result.markdown
    assert record == original
    assert not render_canonical_todo_sections(result.markdown, [record], provider_revision="priority-display").changed
    with pytest.raises(ValueError, match="parity mismatch"):
        render_canonical_todo_sections(SOURCE, [{**record, "priority": "P0"}], provider_revision="priority-conflict")


def test_projection_rejects_unknown_fields_but_allows_known_read_model_fields() -> None:
    unknown = deepcopy(_records())
    unknown[0]["future_field"] = "must-not-disappear"
    with pytest.raises(ValueError, match="unversioned fields: future_field"):
        render_canonical_todo_sections(SOURCE, unknown, provider_revision="rev-1")

    derived = deepcopy(_records())
    derived[0]["resume_ready"] = True
    projected = render_canonical_todo_sections(
        SOURCE,
        derived,
        provider_revision="rev-1",
    )
    assert projected.changed is True
    assert "resume_ready" not in projected.markdown


def test_projection_keeps_validation_revision_receipts_provider_only() -> None:
    record = deepcopy(_records()[0])
    declaration = {
        "validation_command": "python3 -c 'raise SystemExit(0)'",
        "validation_command_argv": None,
        "validation_label": "revised validator",
        "validation_timeout_seconds": 5,
    }
    declaration_sha256 = completion_validation_declaration_sha256(declaration)
    record.update(
        completion_validation_required=True,
        completion_validation_sha256=declaration_sha256,
        completion_validation_revision=1,
        completion_validation_revision_history=[
            {
                "schema_version": "loopx_todo_completion_validation_revision_receipt_v0",
                "revision": 1,
                "operation_id": "revise-validator-1",
                "actor_agent_id": "codex-worker",
                "previous_declaration_sha256": "b" * 64,
                "declaration_sha256": declaration_sha256,
                "observed_at": "2026-09-20T00:00:00Z",
            }
        ],
    )
    projected = render_canonical_todo_sections(
        SOURCE,
        [record],
        provider_revision="validation-revision",
        private_validation_declarations={"todo_agent": declaration},
    )

    assert "completion_validation_revision" not in projected.markdown
    replay = render_canonical_todo_sections(
        projected.markdown,
        [record],
        provider_revision="validation-revision",
    )
    assert replay.changed is False


def test_projection_converges_stale_markdown_after_validator_revision() -> None:
    old_declaration = {
        "validation_command": None,
        "validation_command_argv": [
            "python",
            "-m",
            "pytest",
            "-q",
            "tests/test_goal_topic_runtime.py",
        ],
        "validation_label": "manager route reconciliation tests",
        "validation_timeout_seconds": None,
    }
    new_declaration = {
        **old_declaration,
        "validation_command_argv": [
            "python",
            "-m",
            "pytest",
            "-q",
            "tests/extensions/test_lark_goal_topic_runtime.py",
        ],
    }
    record = deepcopy(_records()[0])
    record.update(
        completion_validation_required=True,
        completion_validation_sha256=completion_validation_declaration_sha256(
            old_declaration
        ),
    )
    old_projection = render_canonical_todo_sections(
        SOURCE,
        [record],
        provider_revision="validation-before-revision",
        private_validation_declarations={"todo_agent": old_declaration},
    )

    record.update(
        completion_validation_sha256=completion_validation_declaration_sha256(
            new_declaration
        ),
        completion_validation_revision=1,
    )
    revised = render_canonical_todo_sections(
        old_projection.markdown,
        [record],
        provider_revision="validation-after-revision",
        private_validation_declarations={"todo_agent": new_declaration},
    )

    assert revised.changed is True
    assert "tests%2Fextensions%2Ftest_lark_goal_topic_runtime.py" in revised.markdown
    assert "tests%2Ftest_goal_topic_runtime.py" not in revised.markdown
    replay = render_canonical_todo_sections(
        revised.markdown,
        [record],
        provider_revision="validation-after-revision",
    )
    assert replay.changed is False


def test_projection_rejects_divergent_sidecar_not_selected_by_authority() -> None:
    authority_declaration = {
        "validation_command": "python3 -c 'raise SystemExit(0)'",
        "validation_command_argv": None,
        "validation_label": "authority validator",
        "validation_timeout_seconds": 5,
    }
    divergent_declaration = {
        **authority_declaration,
        "validation_command": "python3 -c 'raise SystemExit(1)'",
    }
    record = deepcopy(_records()[0])
    record.update(
        completion_validation_required=True,
        completion_validation_sha256=completion_validation_declaration_sha256(
            authority_declaration
        ),
    )
    authority_projection = render_canonical_todo_sections(
        SOURCE,
        [record],
        provider_revision="validation-authority",
        private_validation_declarations={"todo_agent": authority_declaration},
    )

    with pytest.raises(
        TodoSectionProjectionError,
        match="divergent private validation declarations",
    ):
        render_canonical_todo_sections(
            authority_projection.markdown,
            [record],
            provider_revision="validation-authority",
            private_validation_declarations={"todo_agent": divergent_declaration},
        )


def test_projection_renders_native_archive_with_role_and_replays() -> None:
    source = SOURCE + "\n## Completed Work Archive\n\n- [x] stale archive\n"
    records = _records()
    for record in records:
        record["schema_version"] = "todo_domain_record_v0"
        record.pop("source_section")
        record.pop("index")
    records.append(
        {
            "schema_version": "todo_domain_record_v0",
            "todo_id": "todo_archived",
            "role": "agent",
            "status": "done",
            "done": True,
            "text": "Completed provider-owned work.",
            "archive_state": "archive",
            "task_class": "advancement_task",
            "created_by": "codex-worker",
            "created_at": "2026-09-05T00:00:00.123Z",
            "last_actor_agent_id": "codex-worker",
        }
    )

    projected = render_canonical_todo_sections(
        source,
        records,
        provider_revision="rev-archive",
    )

    assert "stale archive" not in projected.markdown
    assert "Completed provider-owned work." in projected.markdown
    assert "role=agent" in projected.markdown
    markers = inspect_todo_section_projection(projected.markdown)
    assert {item["role"] for item in markers["sections"]} == {
        "user",
        "agent",
        "archive",
    }
    replay = render_canonical_todo_sections(
        projected.markdown,
        records,
        provider_revision="rev-archive",
    )
    assert replay.changed is False


def test_projection_creates_archive_region_for_archived_records() -> None:
    archived = {
        "schema_version": "todo_domain_record_v0",
        "todo_id": "todo_archived",
        "role": "agent",
        "status": "done",
        "done": True,
        "text": "Completed provider-owned work.",
        "archive_state": "archive",
    }
    projected = render_canonical_todo_sections(
        SOURCE,
        [archived],
        provider_revision="rev-archive",
    )
    assert "## Completed Work Archive" in projected.markdown
    assert "Completed provider-owned work." in projected.markdown
    assert {item["role"] for item in inspect_todo_section_projection(
        projected.markdown
    )["sections"]} == {"user", "agent", "archive"}
    replay = render_canonical_todo_sections(
        projected.markdown,
        [archived],
        provider_revision="rev-archive",
    )
    assert replay.changed is False


@pytest.mark.parametrize("corrupt_scope", [False, True])
def test_optional_scope_version_is_display_only_not_permission_to_change_scope(monkeypatch, corrupt_scope):
    from loopx.control_plane.todos import machine_section_projection as module

    records = _records()
    records[1]["decision_scope"].pop("schema_version")
    before = deepcopy(records)
    original = module._render_record

    def render(record, **kwargs):
        if corrupt_scope and record.get("decision_scope"):
            record = {**record, "decision_scope": {**record["decision_scope"], "scope_key": "different_scope"}}
        return original(record, **kwargs)

    monkeypatch.setattr(module, "_render_record", render)
    if corrupt_scope:
        with pytest.raises(TodoSectionProjectionError, match="parity mismatch"):
            render_canonical_todo_sections(SOURCE, records, provider_revision="scope-version")
    else:
        rendered = render_canonical_todo_sections(SOURCE, records, provider_revision="scope-version")
        assert "direction:action:authority_cutover" in rendered.markdown
    assert records == before


@pytest.mark.parametrize("schema_version", ["decision_scope_v1", "", None, 7])
def test_projection_rejects_explicit_invalid_scope_version_without_mutation(
    schema_version: object,
) -> None:
    records = _records()
    records[1]["decision_scope"]["schema_version"] = schema_version
    before = deepcopy(records)

    with pytest.raises(
        TodoSectionProjectionError,
        match=r"decision_scope\.schema_version must be 'decision_scope_v0'",
    ):
        render_canonical_todo_sections(
            SOURCE,
            records,
            provider_revision="scope-version",
        )

    assert records == before


@pytest.mark.parametrize(
    ("decision_id", "message"),
    [
        ("todo_bad!", "must be a public-safe Todo id"),
        ("", "must be a public-safe Todo id"),
        (None, "must be a public-safe Todo id"),
        (7, "must be a public-safe Todo id"),
        ("todo_decision", "cannot be represented by the current Markdown projection"),
    ],
)
def test_projection_rejects_unrepresentable_decision_id_without_mutation(
    decision_id: object,
    message: str,
) -> None:
    records = _records()
    records[1]["decision_scope"]["decision_id"] = decision_id
    before = deepcopy(records)

    with pytest.raises(TodoSectionProjectionError, match=message):
        render_canonical_todo_sections(
            SOURCE,
            records,
            provider_revision="scope-decision-id",
        )

    assert records == before


def test_projection_rejects_non_object_or_unknown_scope_shape() -> None:
    for value, message in (
        ("direction:action:authority_cutover", "must be an object"),
        (
            {**_records()[1]["decision_scope"], "future_field": "value"},
            "unsupported fields",
        ),
    ):
        records = _records()
        records[1]["decision_scope"] = value
        before = deepcopy(records)

        with pytest.raises(TodoSectionProjectionError, match=message):
            render_canonical_todo_sections(
                SOURCE,
                records,
                provider_revision="scope-shape",
            )

        assert records == before


def test_projection_rejects_duplicate_sections_and_unsafe_revision() -> None:
    duplicate = SOURCE + "\n## Agent Todo\n\n- [ ] duplicate\n"
    with pytest.raises(TodoSectionProjectionError, match="multiple agent"):
        render_canonical_todo_sections(duplicate, _records(), provider_revision="rev-1")
    with pytest.raises(TodoSectionProjectionError, match="public-safe token"):
        render_canonical_todo_sections(SOURCE, _records(), provider_revision="rev 1")


def test_project_markdown_cli_requires_promoted_exact_revision(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_path.write_text(SOURCE, encoding="utf-8")
    parser = build_parser()

    def run(
        extra: list[str], payload: dict[str, object] | None
    ) -> tuple[int, dict[str, object]]:
        captured: dict[str, object] = {}
        monkeypatch.setattr(
            todo_command,
            "load_registry",
            lambda _path: {"common_runtime_root": str(tmp_path / "runtime")},
        )
        monkeypatch.setattr(
            provider_projection,
            "read_canonical_todos_if_promoted",
            lambda **kwargs: _confirmed_payload(payload, kwargs),
        )
        monkeypatch.setattr(
            provider_projection,
            "resolve_goal_state",
            lambda **_kwargs: (object(), tmp_path, state_path),
        )
        result = todo_command.handle_todo_command(
            parser.parse_args(
                [
                    "todo",
                    "project-markdown",
                    "--goal-id",
                    "goal-a",
                    "--provider-revision",
                    "rev-1",
                    *extra,
                ]
            ),
            registry_path=tmp_path / "registry.json",
            runtime_root_arg=None,
            print_payload=lambda value, *_args: captured.update(value),
            append_cli_rollout_event=lambda *_args, **_kwargs: None,
        )
        return result, captured

    failed, failure = run([], None)
    assert failed == 1
    assert "requires promoted canonical authority" in str(failure["error"])
    assert state_path.read_text(encoding="utf-8") == SOURCE

    canonical_payload = {
        "todos": _records(),
        "source_authority": "file_v0",
        "provider_revision": "rev-1",
        "cursor": "7",
    }
    preview_result, preview = run([], canonical_payload)
    assert preview_result == 0
    assert preview["dry_run"] is True
    assert preview["parse_render_parity"] is True
    assert state_path.read_text(encoding="utf-8") == SOURCE

    mismatch_result, mismatch = run(
        [], {**canonical_payload, "provider_revision": "rev-2"}
    )
    assert mismatch_result == 1
    assert "does not match" in str(mismatch["error"])
    assert state_path.read_text(encoding="utf-8") == SOURCE

    write_result, written = run(["--execute"], canonical_payload)
    assert write_result == 0
    assert written["executed"] is True
    assert written["narrative_preserved"] is True
    assert "todo_agent" in state_path.read_text(encoding="utf-8")


def test_project_markdown_cli_uses_raw_provider_records(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_path.write_text(SOURCE, encoding="utf-8")
    raw_records = _records()
    monkeypatch.setattr(
        todo_command,
        "load_registry",
        lambda _path: {"common_runtime_root": str(tmp_path / "runtime")},
    )
    monkeypatch.setattr(
        provider_projection,
        "read_canonical_todos_if_promoted",
        lambda **_kwargs: {
            "todos": raw_records,
            "source_authority": "file_v0",
            "provider_revision": "rev-1",
        },
    )
    monkeypatch.setattr(
        todo_command,
        "list_goal_todos",
        lambda **_kwargs: pytest.fail("projection must not consume the enriched list view"),
    )
    monkeypatch.setattr(
        provider_projection,
        "resolve_goal_state",
        lambda **_kwargs: (object(), tmp_path, state_path),
    )
    captured: dict[str, object] = {}

    result = todo_command.handle_todo_command(
        build_parser().parse_args(
            [
                "todo",
                "project-markdown",
                "--goal-id",
                "goal-a",
                "--provider-revision",
                "rev-1",
            ]
        ),
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=None,
        print_payload=lambda value, *_args: captured.update(value),
        append_cli_rollout_event=lambda *_args, **_kwargs: None,
    )

    assert result == 0
    assert captured["todo_count"] == len(raw_records)


def test_project_markdown_cli_publishes_with_atomic_replace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_path.write_text(SOURCE, encoding="utf-8")
    state_path.chmod(0o640)
    original_mode = stat.S_IMODE(state_path.stat().st_mode)
    parent_syncs: list[object] = []
    monkeypatch.setattr(
        document_io,
        "fsync_state_directory",
        lambda path: parent_syncs.append(path),
    )
    monkeypatch.setattr(
        todo_command,
        "load_registry",
        lambda _path: {"common_runtime_root": str(tmp_path / "runtime")},
    )
    monkeypatch.setattr(
        provider_projection,
        "read_canonical_todos_if_promoted",
        lambda **kwargs: _confirmed_payload({
            "todos": _records(),
            "source_authority": "file_v0",
            "provider_revision": "rev-1",
        }, kwargs),
    )
    monkeypatch.setattr(
        provider_projection,
        "resolve_goal_state",
        lambda **_kwargs: (object(), tmp_path, state_path),
    )
    replacements: list[tuple[object, object]] = []
    real_replace = document_io.os.replace

    def record_replace(source, target) -> None:
        if Path(target) == state_path:
            replacements.append((source, target))
        real_replace(source, target)

    monkeypatch.setattr(document_io.os, "replace", record_replace)

    result = todo_command.handle_todo_command(
        build_parser().parse_args(
            [
                "todo",
                "project-markdown",
                "--goal-id",
                "goal-a",
                "--provider-revision",
                "rev-1",
                "--execute",
            ]
        ),
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=None,
        print_payload=lambda *_args: None,
        append_cli_rollout_event=lambda *_args, **_kwargs: None,
    )

    assert result == 0
    assert len(replacements) == 1
    temporary, target = replacements[0]
    assert target == state_path
    assert temporary != target
    assert "todo_agent" in state_path.read_text(encoding="utf-8")
    assert stat.S_IMODE(state_path.stat().st_mode) == original_mode
    assert parent_syncs == [state_path]


@pytest.mark.parametrize("operation", ["chmod", "fsync", "replace"])
def test_atomic_projection_failure_preserves_original(monkeypatch, tmp_path, operation):
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_path.write_bytes(b"original\r\n")
    opened = []
    real_fdopen = document_io.os.fdopen

    def capture_handle(*args, **kwargs):
        handle = real_fdopen(*args, **kwargs)
        opened.append(handle)
        return handle

    def fail(*_args, **_kwargs):
        raise OSError("injected pre-publication failure")

    monkeypatch.setattr(document_io.os, "fdopen", capture_handle)
    monkeypatch.setattr(document_io.os, operation, fail)
    with pytest.raises(OSError, match="injected pre-publication failure"):
        document_io.atomic_write_state_text(state_path, "replacement\n")
    assert state_path.read_bytes() == b"original\r\n"
    assert opened and all(handle.closed for handle in opened)
    assert list(tmp_path.iterdir()) == [state_path]


@pytest.mark.parametrize(
    "heading",
    ["## Next Action", "# Next Action", "Next Action\n===========",
     "Next Action\n-----------", "   # Next Action", "  ## Next Action"],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_project_markdown_cli_preserves_narrative_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    heading: str,
    newline: str,
) -> None:
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    source_bytes = SOURCE.replace("## Next Action", heading).replace("\n", newline).encode("utf-8")
    state_path.write_bytes(source_bytes)
    monkeypatch.setattr(
        todo_command,
        "load_registry",
        lambda _path: {"common_runtime_root": str(tmp_path / "runtime")},
    )
    monkeypatch.setattr(
        provider_projection,
        "read_canonical_todos_if_promoted",
        lambda **kwargs: _confirmed_payload({
            "todos": _records(),
            "source_authority": "file_v0",
            "provider_revision": "rev-1",
        }, kwargs),
    )
    monkeypatch.setattr(
        provider_projection,
        "resolve_goal_state",
        lambda **_kwargs: (object(), tmp_path, state_path),
    )

    captured: dict[str, object] = {}
    result = todo_command.handle_todo_command(
        build_parser().parse_args(
            [
                "todo",
                "project-markdown",
                "--goal-id",
                "goal-a",
                "--provider-revision",
                "rev-1",
                "--execute",
            ]
        ),
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=None,
        print_payload=lambda value, *_args: captured.update(value),
        append_cli_rollout_event=lambda *_args, **_kwargs: None,
    )

    projected = state_path.read_bytes()
    assert result == 0
    assert captured["narrative_preserved"] is True
    assert "Human rationale stays here.".encode() in projected
    assert "Do not rewrite this paragraph.".encode() in projected
    assert (heading.replace("\n", newline) + newline + newline + "- Continue the approved migration." + newline).encode() in projected
    if newline == "\r\n":
        assert b"\n" not in projected.replace(b"\r\n", b"")


def test_real_promoted_provider_to_cli_projection(tmp_path: Path) -> None:
    """Real file authority, TS bridge, CLI process and publication; no live Goal."""
    runtime = tmp_path / "runtime"
    state = tmp_path / "ACTIVE_GOAL_STATE.md"
    source = SOURCE.replace("\n", "\r\n").encode()
    state.write_bytes(source)
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({
        "schema_version": 1,
        "common_runtime_root": str(runtime),
        "goals": [{"id": "goal-a", "status": "active", "repo": str(tmp_path),
                   "state_file": state.name}],
    }))

    def run(revision: str, *extra: str) -> tuple[int, dict]:
        process = subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--registry", str(registry),
             "--runtime-root", str(runtime), "--format", "json", "todo",
             "project-markdown", "--goal-id", "goal-a", "--provider-revision",
             revision, *extra],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True, text=True, timeout=60, check=False,
        )
        return process.returncode, json.loads(process.stdout)

    code, result = run("unpromoted", "--execute")
    assert code == 1
    assert result["error_code"] == "canonical_authority_required"
    assert state.read_bytes() == source

    projection = build_todo_runtime_shadow_projection(goal_id="goal-a", todos=_records())
    initialize_canonical_authority(runtime, "goal-a", projection, state_path=state)
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
    revision = before["provider_revision"]
    code, preview = run(revision)
    assert code == 0 and preview["dry_run"] is True
    assert state.read_bytes() == source
    code, mismatch = run("stale-revision", "--execute")
    assert code == 1 and "does not match" in mismatch["error"]
    assert state.read_bytes() == source

    for heading in ("# Next Action", "Next Action\n===========", "Next Action\n-----------"):
        variant = SOURCE.replace("## Next Action", heading).replace("\n", "\r\n").encode()
        state.write_bytes(variant)
        code, preserved = run(revision, "--execute")
        assert code == 0 and preserved["narrative_preserved"] is True
        suffix = (heading + "\n\n- Continue the approved migration.\n").replace("\n", "\r\n").encode()
        assert state.read_bytes().endswith(suffix)

    state.write_bytes(source)
    code, written = run(revision, "--execute")
    assert code == 0 and written["changed"] is True
    published = state.read_bytes()
    assert b"todo_agent" in published and b"todo_user" in published
    assert published.endswith(b"## Next Action\r\n\r\n- Continue the approved migration.\r\n")
    assert b"\n" not in published.replace(b"\r\n", b"")
    code, replay = run(revision, "--execute")
    assert code == 0 and replay["changed"] is False
    assert state.read_bytes() == published
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == before


@pytest.mark.parametrize('generation', [0, 1, 12])
@pytest.mark.parametrize('native', [False, True])
def test_archived_monitor_retains_numeric_material_generation(generation, native):
    record = {**_records()[0], 'status': 'done', 'done': True,
        'archive_state': 'archive', 'source_section': 'Completed Work Archive',
        'task_class': 'continuous_monitor', 'material_change_generation': generation}
    if native:
        record['schema_version'] = 'todo_domain_record_v0'
        record.pop('index')
        record.pop('source_section')
    before = deepcopy(record)
    rendered = render_canonical_todo_sections(SOURCE, [record], provider_revision='revision:monitor')
    from loopx.control_plane.todos.machine_section_projection import _parsed_archive_records
    assert _parsed_archive_records(rendered.markdown)[0]['material_change_generation'] == generation
    assert record == before
    assert render_canonical_todo_sections(rendered.markdown, [record], provider_revision='revision:monitor').changed is False


def test_projection_document_reexport_identity_parity() -> None:
    from loopx.control_plane.todos import (
        machine_section_projection as msp,
        projection_document as doc,
    )

    moved_symbols = (
        "BOUNDED_ACTIVE_VIEW_MAX_ACTIVE_NOTE_CHARS",
        "BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS",
        "BOUNDED_ACTIVE_VIEW_MAX_SCOPE_CHARS",
        "BOUNDED_ACTIVE_VIEW_OMITTED_PROSE_FIELDS",
        "BOUNDED_ACTIVE_VIEW_TEXT_LIMIT",
        "SQLITE_ARCHIVE_POINTER_COMMENT",
        "TODO_SECTION_PROJECTION_SCHEMA_VERSION",
        "TodoProjectionDocument",
        "TodoSectionProjectionError",
        "TodoSectionProjectionResult",
        "_ACTIVE_OMISSION_POINTER_PATTERN",
        "_MARKER_PATTERN",
        "_SQLITE_ARCHIVE_OMITTABLE_FIELDS",
        "_SQLITE_ARCHIVE_POINTER_PREFIX",
        "_active_referenced_todo_ids",
        "_compact_record_for_bounded_active_view",
        "_compact_record_for_bounded_active_view_with_omissions",
        "_extract_frontmatter_goal_id",
        "_select_bounded_active_role_records",
        "format_sqlite_active_omission_pointer_comment",
        "format_sqlite_archive_pointer_comment",
        "inspect_todo_section_projection",
        "is_sqlite_archive_summary_pointer",
    )
    for name in moved_symbols:
        assert getattr(msp, name) is getattr(doc, name), name


def test_sqlite_archive_pointer_comment_positive_and_negative_cases() -> None:
    from loopx.control_plane.todos import projection_document as doc

    assert doc.is_sqlite_archive_summary_pointer(
        doc.SQLITE_ARCHIVE_POINTER_COMMENT,
        goal_id="goal-a",
    )
    assert doc.is_sqlite_archive_summary_pointer(
        doc.SQLITE_ARCHIVE_POINTER_COMMENT.replace(" --goal-id <goal-id>", ""),
        goal_id="goal-a",
    )

    scoped = doc.format_sqlite_archive_pointer_comment(
        archived_count=4,
        active_done_omitted=2,
        active_fields_omitted=1,
        omitted_fields=("text", "note"),
        omitted_todo_ids=("todo_alpha",),
        goal_id="goal-a",
    )
    assert doc.is_sqlite_archive_summary_pointer(scoped + "\r\n", goal_id="goal-a")
    assert not doc.is_sqlite_archive_summary_pointer(scoped, goal_id="goal-other")

    legacy_unscoped = doc.format_sqlite_archive_pointer_comment(
        archived_count=3,
        active_done_omitted=1,
    )
    assert doc.is_sqlite_archive_summary_pointer(legacy_unscoped, goal_id="goal-a")
    assert doc.is_sqlite_archive_summary_pointer(
        legacy_unscoped.replace(" --goal-id <goal-id>", ""),
        goal_id="goal-a",
    )

    # Negative cases: malformed prefix/suffix, negative counts, mismatched counts,
    # invalid todo id, and out-of-order omitted fields.
    assert not doc.is_sqlite_archive_summary_pointer("not a pointer", goal_id="goal-a")
    assert not doc.is_sqlite_archive_summary_pointer(
        doc.format_sqlite_archive_pointer_comment(archived_count=-1),
        goal_id="goal-a",
    )
    assert not doc.is_sqlite_archive_summary_pointer(
        doc.format_sqlite_archive_pointer_comment(
            archived_count=1,
            active_done_omitted=0,
            active_fields_omitted=2,
            omitted_fields=("note",),
            omitted_todo_ids=("todo_alpha",),
            goal_id="goal-a",
        ),
        goal_id="goal-a",
    )
    assert not doc.is_sqlite_archive_summary_pointer(
        doc.format_sqlite_archive_pointer_comment(
            archived_count=1,
            active_done_omitted=0,
            active_fields_omitted=1,
            omitted_fields=("note", "text"),
            omitted_todo_ids=("todo_alpha",),
            goal_id="goal-a",
        ),
        goal_id="goal-a",
    )
    assert not doc.is_sqlite_archive_summary_pointer(
        doc.format_sqlite_archive_pointer_comment(
            archived_count=1,
            active_done_omitted=0,
            active_fields_omitted=1,
            omitted_fields=("note",),
            omitted_todo_ids=("INVALID ID!",),
            goal_id="goal-a",
        ),
        goal_id="goal-a",
    )


def test_active_omission_pointer_and_inspection_role_scoping() -> None:
    from loopx.control_plane.todos import projection_document as doc

    default_goal_comment = doc.format_sqlite_active_omission_pointer_comment(
        goal_id="   ",
        role="agent",
        todo_id="todo_a",
        omitted_fields=("text", "note"),
    )
    assert "goal_id=<goal-id>" in default_goal_comment
    assert 'query="loopx todo list --goal-id <goal-id> --todo-id todo_a"' in default_goal_comment

    matching_comment = doc.format_sqlite_active_omission_pointer_comment(
        goal_id="goal-x",
        role="agent",
        todo_id="todo_a",
        omitted_fields=("text", "evidence"),
    )
    mismatched_role_comment = doc.format_sqlite_active_omission_pointer_comment(
        goal_id="goal-x",
        role="user",
        todo_id="todo_wrong_role",
        omitted_fields=("note",),
    )
    digest = "a" * 64
    markdown = (
        "## Agent Todo\n"
        "<!-- loopx:todo-region-v0 role=agent begin -->\n"
        f"<!-- loopx:todo-section-projection-v0 role=agent provider_revision=rev:1 records_sha256={digest} -->\n"
        f"<!-- loopx:todo-section-projection-v0 role=user provider_revision=rev:1 records_sha256={digest} -->\n"
        f"{matching_comment}\n"
        f"{mismatched_role_comment}\n"
        "\n"
        "- [ ] Active item\n"
        "  <!-- loopx:todo todo_id=todo_a status=open -->\n"
        "<!-- loopx:todo-region-v0 role=agent end -->\n"
    )
    inspected = doc.inspect_todo_section_projection(markdown)
    assert inspected["schema_version"] == doc.TODO_SECTION_PROJECTION_SCHEMA_VERSION
    assert inspected["section_count"] == 1
    assert inspected["active_fields_omitted"] == 1
    assert inspected["omitted_active_records"] == [
        {
            "todo_id": "todo_a",
            "role": "agent",
            "goal_id": "goal-x",
            "omitted_fields": ["text", "evidence"],
            "query": "loopx todo list --goal-id goal-x --todo-id todo_a",
        }
    ]


def test_bounded_active_view_selection_compaction_and_frontmatter_helpers() -> None:
    from loopx.control_plane.todos import projection_document as doc

    referenced = doc._active_referenced_todo_ids(
        [
            {"todo_id": "t1", "resume_when": "todo_done:todo_old_1, pr_merged:9; todo_done:todo_old_2; todo_done:"},
            {"todo_id": "t2", "resume_when": None},
        ]
    )
    assert referenced == {"todo_old_1", "todo_old_2"}

    role_records: list[dict[str, object]] = [
        {"todo_id": "todo_open", "status": "open", "done": False},
        {"todo_id": "todo_old_1", "status": "done", "done": True},
        {"todo_id": "todo_old_drop", "status": "done", "done": True},
        {"todo_id": "todo_recent", "status": "done", "done": True},
    ]
    selected, omitted = doc._select_bounded_active_role_records(
        role_records,
        referenced_ids={"todo_old_1"},
        max_done_items=1,
    )
    assert [row["todo_id"] for row in selected] == ["todo_open", "todo_old_1", "todo_recent"]
    assert omitted == 1

    # Below threshold: no done items omitted.
    all_kept, zero_omitted = doc._select_bounded_active_role_records(
        role_records,
        referenced_ids=set(),
        max_done_items=5,
    )
    assert len(all_kept) == len(role_records) and zero_omitted == 0

    # Zero tail budget: keeps open + referenced done only.
    zero_tail, omitted_zero_tail = doc._select_bounded_active_role_records(
        role_records,
        referenced_ids={"todo_old_1"},
        max_done_items=0,
    )
    assert [row["todo_id"] for row in zero_tail] == ["todo_open", "todo_old_1"]
    assert omitted_zero_tail == 2

    # Compaction: short open note retained; oversized text/scopes and other prose omitted in canonical order.
    open_short_note = {
        "todo_id": "todo_c1",
        "status": "open",
        "done": False,
        "archive_state": "active",
        "text": "[P0] " + ("Long task detail " * 15),
        "note": "short active note",
        "evidence": "verbose evidence",
        "reason": "verbose reason",
        "completion_result": "verbose result",
        "required_write_scopes": [f"loopx/pkg_{i}/mod.py" for i in range(10)],
    }
    compacted, omitted_fields = doc._compact_record_for_bounded_active_view_with_omissions(open_short_note)
    assert compacted["note"] == "short active note"
    assert compacted["priority"] == "P0"
    assert str(compacted["text"]).endswith("...")
    assert len(str(compacted["text"])) <= doc.BOUNDED_ACTIVE_VIEW_TEXT_LIMIT
    assert "required_write_scopes" not in compacted
    assert omitted_fields == ("text", "evidence", "reason", "completion_result", "required_write_scopes")
    assert doc._compact_record_for_bounded_active_view(open_short_note) == compacted

    # Compaction on done record omits even a short note and clears priority/title when text has no priority.
    done_record = {
        "todo_id": "todo_c2",
        "status": "done",
        "done": True,
        "archive_state": "active",
        "text": "Plain long done summary " * 12,
        "priority": "P1",
        "title": "stale title",
        "note": "short done note",
    }
    compacted_done, done_omitted = doc._compact_record_for_bounded_active_view_with_omissions(done_record)
    assert "note" not in compacted_done
    assert "priority" not in compacted_done
    assert "title" not in compacted_done
    assert done_omitted == ("text", "note")

    # Frontmatter extraction: valid goal_id/adapter_id vs missing/invalid values.
    assert doc._extract_frontmatter_goal_id("---\ngoal_id: \"goal-1.2\"\n---\n# Body\n") == "goal-1.2"
    assert doc._extract_frontmatter_goal_id("---\nadapter_id: 'adapter_ok'\n---\n") == "adapter_ok"
    assert doc._extract_frontmatter_goal_id("# No frontmatter\ngoal_id: nope\n") is None
    assert doc._extract_frontmatter_goal_id("---\ngoal_id: invalid space\n---\n") is None
    assert doc._extract_frontmatter_goal_id("---\nstatus: active\n---\ngoal_id: after-fence\n") is None


def test_bounded_active_view_batches_role_compaction_with_o1_policy_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.todos import projection_document as doc

    calls: list[str] = []
    real_call_policy = doc._call_policy

    def spy_call_policy(operation: str, payload: dict) -> object:
        calls.append(operation)
        return real_call_policy(operation, payload)

    monkeypatch.setattr(doc, "_call_policy", spy_call_policy)
    base = _records()[0]
    counts_by_size: dict[int, list[str]] = {}
    for size in (2, 50, 200):
        calls.clear()
        records = [
            {
                **base,
                "todo_id": f"todo_open_{idx:03d}",
                "index": idx + 1,
                "status": "open",
                "done": False,
                "archive_state": "active",
                "priority": "P1",
                "title": (
                    f"Short task {idx}"
                    if idx % 2 == 0
                    else f"Long task {idx} " + ("detail " * 35)
                ).strip(),
                "text": (
                    f"[P1] Short task {idx}"
                    if idx % 2 == 0
                    else f"[P1] Long task {idx} " + ("detail " * 35)
                ),
                **({"evidence": f"evidence-{idx}"} if idx % 2 == 1 else {}),
            }
            for idx in range(size)
        ]
        rendered = render_canonical_todo_sections(
            SOURCE,
            records,
            provider_revision="test",
            bounded_active_view=True,
        )
        counts_by_size[size] = list(calls)
        assert "compact_record" not in calls
        assert "format_active_omission_pointer" not in calls
        assert calls.count("project_bounded_active_role") == 1
        assert rendered.active_fields_omitted == size // 2
        assert len(rendered.omitted_active_records) == size // 2
        assert [entry["todo_id"] for entry in rendered.omitted_active_records] == [
            f"todo_open_{idx:03d}" for idx in range(1, size, 2)
        ]
        assert f"todo_open_{size - 1:03d}" in rendered.markdown
    assert counts_by_size[2] == counts_by_size[50] == counts_by_size[200]


@pytest.mark.parametrize("sep", ["\n", "\u2028", "\u0085"])
def test_frontmatter_goal_id_handles_unicode_line_separators_in_bounded_view(
    sep: str,
) -> None:
    source = SOURCE.replace(
        "status: active",
        f"status: active{sep}goal_id: test-goal\nadapter_id: other-adapter",
        1,
    )
    record = {
        **_records()[0],
        "evidence": "long verification evidence to trigger bounded omission",
    }
    rendered = render_canonical_todo_sections(
        source,
        [record],
        provider_revision="test",
        bounded_active_view=True,
    )
    assert len(rendered.omitted_active_records) == 1
    assert "--goal-id test-goal" in rendered.omitted_active_records[0]["query"]
    assert "--goal-id other-adapter" not in rendered.omitted_active_records[0]["query"]
    assert "--goal-id test-goal" in rendered.markdown
    assert "--goal-id other-adapter" not in rendered.markdown
