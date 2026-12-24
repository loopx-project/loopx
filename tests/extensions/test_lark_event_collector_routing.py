from __future__ import annotations

import argparse
import json
import os
import subprocess
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_commands import lark_inbox
from loopx.extensions.lark import event_collector_routes
from loopx.extensions.lark.event_collector import (
    _jq_projection,
    load_lark_event_collector_config,
    plan_lark_event_collector,
)
from loopx.extensions.lark.event_collector_routes import (
    reconcile_lark_event_collector_route,
)
from loopx.extensions.lark.event_collector_runtime import (
    _is_profile_self_message,
    run_lark_event_collector,
)
from loopx.extensions.lark.event_inbox import inspect_lark_event_inbox
from loopx.extensions.lark.routed_inbox import (
    acknowledge_routed_lark_event_inbox,
    ingest_routed_lark_event_inbox,
    inspect_routed_lark_event_inbox,
    project_routed_lark_event_inbox_urgency,
    resolve_routed_lark_inbox_config,
    resolve_routed_lark_inbox_route,
)
from loopx.file_lock import LockAcquireTimeoutError, exclusive_file_lock


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    return project


def _write_inbox(
    project: Path,
    *,
    name: str,
    chat_id: str,
    profile: str = "shared-context-bot",
) -> str:
    relative = f".loopx/config/lark/{name}.json"
    path = project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": f".loopx/inbox/{name}",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "sender_profile": profile,
                    "sender_identity": "bot",
                    "bot_display_name": "Shared Context Bot",
                    "chat_id": chat_id,
                    "placement_policy": "source_context",
                    "editorial_style": "bullet_points_preferred",
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return relative


def _write_collector(
    project: Path,
    *,
    routes: list[dict[str, str]],
    schema_version: str = "lark_event_collector_config_v1",
) -> Path:
    path = project / ".loopx/config/lark/collector.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "schema_version": schema_version,
        "enabled": True,
        "service_name": "loopx-shared-context",
        "event_key": "im.message.receive_v1",
        "identity": "bot",
        "supervisor": "systemd",
        "consume_timeout": "30m",
        "lark_cli_bin": "lark-cli",
    }
    if schema_version == "lark_event_collector_config_v0":
        payload.update(routes[0])
    else:
        payload["routes"] = routes
    path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    return path


def _two_route_config(tmp_path: Path) -> tuple[Path, Path, str, str]:
    project = _project(tmp_path)
    first_chat = "oc_public_fixture_alpha"
    second_chat = "oc_public_fixture_beta"
    first = _write_inbox(
        project,
        name="requirements-alpha",
        chat_id=first_chat,
    )
    second = _write_inbox(
        project,
        name="requirements-beta",
        chat_id=second_chat,
    )
    collector = _write_collector(
        project,
        routes=[
            {
                "route_key": "requirements-alpha",
                "chat_id": first_chat,
                "event_inbox_config": first,
            },
            {
                "route_key": "requirements-beta",
                "chat_id": second_chat,
                "event_inbox_config": second,
            },
        ],
    )
    return project, collector, first_chat, second_chat


def test_non_git_project_accepts_private_collector_config(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    first_chat = "oc_public_fixture_alpha"
    inbox = _write_inbox(project, name="requirements-alpha", chat_id=first_chat)
    collector = _write_collector(
        project,
        routes=[
            {
                "route_key": "requirements-alpha",
                "chat_id": first_chat,
                "event_inbox_config": inbox,
            }
        ],
    )

    config = load_lark_event_collector_config(
        project=project,
        config_path=collector,
    )

    assert config["project"] == project.resolve()
    assert config["config_path"] == collector.resolve()


def test_non_git_project_rejects_collector_config_outside_private_root(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    collector = project / "collector.json"
    collector.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="under .loopx/config"):
        load_lark_event_collector_config(
            project=project,
            config_path=collector,
        )


def test_v1_plan_binds_one_profile_to_isolated_multi_chat_routes(
    tmp_path: Path,
) -> None:
    project, collector, first_chat, second_chat = _two_route_config(tmp_path)

    config = load_lark_event_collector_config(
        project=project,
        config_path=collector,
    )
    plan = plan_lark_event_collector(project=project, config_path=collector)

    assert config["schema_version"] == "lark_event_collector_config_v1"
    assert len(config["routes"]) == 2
    assert [route["route_key"] for route in config["routes"]] == [
        "requirements-alpha",
        "requirements-beta",
    ]
    assert config["profile"] == "shared-context-bot"
    assert config["profile_source"] == "event_inbox_reply"
    assert len({route["inbox"]["inbox_path"] for route in config["routes"]}) == 2
    assert plan["route_count"] == 2
    assert plan["multi_chat_routing"] is True
    assert plan["thread_complete"] is True
    assert plan["profile_returned"] is False
    assert plan["chat_id_returned"] is False
    serialized = json.dumps(plan)
    assert first_chat not in serialized
    assert second_chat not in serialized
    assert "shared-context-bot" not in serialized
    assert str(project) not in serialized


def test_collector_route_reconcile_previews_applies_and_replays_with_readback(
    tmp_path: Path,
) -> None:
    project, collector, first_chat, second_chat = _two_route_config(tmp_path)
    third_chat = "oc_public_fixture_gamma"
    third_inbox = _write_inbox(
        project,
        name="requirements-gamma",
        chat_id=third_chat,
    )
    collector.chmod(0o600)

    preview = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-gamma",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
    )

    assert preview["status"] == "preview_ready"
    assert preview["route_count_before"] == 2
    assert preview["route_count_after"] == 3
    assert preview["write_performed"] is False
    assert preview["runtime_reload_required"] is True
    assert preview["readback"] == {"verified": False, "route_state": "planned"}
    serialized = json.dumps(preview)
    assert first_chat not in serialized
    assert second_chat not in serialized
    assert third_chat not in serialized
    assert third_inbox not in serialized
    assert str(project) not in serialized

    applied = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-gamma",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=True,
    )
    replayed = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-gamma",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=True,
    )

    assert applied["status"] == "applied"
    assert applied["write_performed"] is True
    assert applied["runtime_reload_required"] is True
    assert applied["runtime_reload_performed"] is False
    assert applied["readback"] == {"verified": True, "route_state": "present"}
    assert replayed["status"] == "already_applied"
    assert replayed["write_performed"] is False
    assert replayed["runtime_reload_required"] is True
    assert replayed["runtime_readback_verified"] is False
    assert replayed["readback"] == {"verified": True, "route_state": "present"}
    assert collector.stat().st_mode & 0o777 == 0o600
    assert not list(collector.parent.glob(f".{collector.name}.*.tmp"))
    config = load_lark_event_collector_config(project=project, config_path=collector)
    assert [route["route_key"] for route in config["routes"]] == [
        "requirements-alpha",
        "requirements-beta",
        "requirements-gamma",
    ]


def test_collector_route_reconcile_rejects_binding_conflicts_without_writing(
    tmp_path: Path,
) -> None:
    project, collector, first_chat, _ = _two_route_config(tmp_path)
    before = collector.read_bytes()
    conflicting_inbox = _write_inbox(
        project,
        name="requirements-conflict",
        chat_id=first_chat,
    )

    with pytest.raises(ValueError, match="chat_id is already bound"):
        reconcile_lark_event_collector_route(
            project=project,
            config_path=collector,
            route_key="requirements-conflict",
            chat_id=first_chat,
            event_inbox_config=conflicting_inbox,
            execute=True,
        )

    assert collector.read_bytes() == before


def test_collector_route_reconcile_rejects_concurrent_writer_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)
    before = collector.read_bytes()
    chat_id = "oc_public_fixture_locked"
    inbox = _write_inbox(project, name="requirements-locked", chat_id=chat_id)
    original_lock = exclusive_file_lock

    def fail_fast_lock(
        path: Path, *, operation: str | None = None
    ) -> AbstractContextManager[Path]:
        return original_lock(path, timeout_seconds=0, operation=operation)

    monkeypatch.setattr(
        event_collector_routes,
        "exclusive_file_lock",
        fail_fast_lock,
    )

    with (
        exclusive_file_lock(collector, operation="test_lark_route_holder"),
        pytest.raises(LockAcquireTimeoutError),
    ):
        reconcile_lark_event_collector_route(
            project=project,
            config_path=collector,
            route_key="requirements-locked",
            chat_id=chat_id,
            event_inbox_config=inbox,
            execute=True,
        )

    assert collector.read_bytes() == before


def test_collector_route_reconcile_ignores_released_lock_file(
    tmp_path: Path,
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)
    chat_id = "oc_public_fixture_released_lock"
    inbox = _write_inbox(project, name="requirements-released-lock", chat_id=chat_id)
    with exclusive_file_lock(collector, operation="test_released_lark_route_lock"):
        pass

    receipt = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-released-lock",
        chat_id=chat_id,
        event_inbox_config=inbox,
        execute=True,
    )

    assert receipt["status"] == "applied"
    assert receipt["write_performed"] is True


def test_cli_collector_route_reconcile_preserves_typed_lock_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)
    chat_id = "oc_public_fixture_cli_locked"
    inbox = _write_inbox(project, name="requirements-cli-locked", chat_id=chat_id)
    monkeypatch.setattr(
        lark_inbox,
        "_resolve_lark_activation",
        lambda *_args, **_kwargs: {"enabled": True},
    )
    original_lock = exclusive_file_lock

    def fail_fast_lock(
        path: Path, *, operation: str | None = None
    ) -> AbstractContextManager[Path]:
        return original_lock(path, timeout_seconds=0, operation=operation)

    monkeypatch.setattr(
        event_collector_routes,
        "exclusive_file_lock",
        fail_fast_lock,
    )
    rendered: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="lark-inbox",
        lark_inbox_command="collector-route-reconcile",
        project=str(project),
        config=str(collector),
        route_key="requirements-cli-locked",
        chat_id=chat_id,
        event_inbox_config=inbox,
        execute=True,
    )

    with exclusive_file_lock(collector, operation="test_lark_route_cli_holder"):
        code = lark_inbox.handle_lark_inbox_command(
            args,
            registry_path=tmp_path / "registry.json",
            runtime_root_arg=None,
            output_format=lambda _args: "json",
            print_payload=lambda payload, *_args: rendered.append(payload),
        )

    assert code == 1
    assert rendered[0]["error_code"] == "lock_acquire_timeout"
    assert rendered[0]["incident_recorded"] is True
    serialized = json.dumps(rendered[0])
    assert chat_id not in serialized
    assert inbox not in serialized
    assert str(project) not in serialized


def test_collector_route_reconcile_rolls_back_unverified_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)
    before = json.loads(collector.read_text(encoding="utf-8"))
    chat_id = "oc_public_fixture_rollback"
    inbox = _write_inbox(project, name="requirements-rollback", chat_id=chat_id)
    original_load = event_collector_routes.load_lark_event_collector_config
    calls = 0

    def fail_apply_readback(**kwargs: object) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ValueError("synthetic readback failure")
        return original_load(**kwargs)

    monkeypatch.setattr(
        event_collector_routes,
        "load_lark_event_collector_config",
        fail_apply_readback,
    )

    with pytest.raises(ValueError, match="was rolled back"):
        reconcile_lark_event_collector_route(
            project=project,
            config_path=collector,
            route_key="requirements-rollback",
            chat_id=chat_id,
            event_inbox_config=inbox,
            execute=True,
        )

    assert json.loads(collector.read_text(encoding="utf-8")) == before
    assert not list(collector.parent.glob(f".{collector.name}.*.tmp"))


def test_cli_collector_route_reconcile_returns_only_redacted_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)
    chat_id = "oc_public_fixture_cli"
    inbox = _write_inbox(project, name="requirements-cli", chat_id=chat_id)
    monkeypatch.setattr(
        lark_inbox,
        "_resolve_lark_activation",
        lambda *_args, **_kwargs: {"enabled": True},
    )
    rendered: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="lark-inbox",
        lark_inbox_command="collector-route-reconcile",
        project=str(project),
        config=str(collector),
        route_key="requirements-cli",
        chat_id=chat_id,
        event_inbox_config=inbox,
        execute=False,
    )

    code = lark_inbox.handle_lark_inbox_command(
        args,
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=None,
        output_format=lambda _args: "json",
        print_payload=lambda payload, *_args: rendered.append(payload),
    )

    assert code == 0
    assert rendered[0]["status"] == "preview_ready"
    assert rendered[0]["extension_activation"] == {"enabled": True}
    serialized = json.dumps(rendered[0])
    assert chat_id not in serialized
    assert inbox not in serialized
    assert str(project) not in serialized


def test_top_level_outbound_route_requires_one_explicit_route_key(
    tmp_path: Path,
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)

    resolved = resolve_routed_lark_inbox_route(
        project=project,
        config_path=collector,
        route_key="requirements-beta",
    )

    assert resolved.endswith("requirements-beta.json")
    with pytest.raises(ValueError, match="exactly one configured route_key"):
        resolve_routed_lark_inbox_route(
            project=project,
            config_path=collector,
            route_key=None,
        )
    with pytest.raises(ValueError, match="exactly one configured route_key"):
        resolve_routed_lark_inbox_route(
            project=project,
            config_path=collector,
            route_key="missing-route",
        )


def test_v0_config_is_normalized_to_one_route(tmp_path: Path) -> None:
    project = _project(tmp_path)
    chat_id = "oc_public_fixture_single"
    inbox = _write_inbox(project, name="requirements-single", chat_id=chat_id)
    collector = _write_collector(
        project,
        schema_version="lark_event_collector_config_v0",
        routes=[{"chat_id": chat_id, "event_inbox_config": inbox}],
    )

    config = load_lark_event_collector_config(
        project=project,
        config_path=collector,
    )
    plan = plan_lark_event_collector(project=project, config_path=collector)

    assert len(config["routes"]) == 1
    assert config["routes"][0]["route_key"] == "default"
    assert config["routes"][0]["chat_id"] == chat_id
    assert plan["route_count"] == 1
    assert plan["multi_chat_routing"] is False


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("duplicate_chat", "unique chat ids"),
        ("missing_route_key", "public-safe token"),
        ("duplicate_route_key", "unique route keys"),
        ("unsafe_route_key", "public-safe token"),
        ("duplicate_inbox", "independent event inbox"),
        ("reply_chat_mismatch", "must match the inbox reply chat_id"),
        ("profile_mismatch", "must match one profile-bound event stream"),
    ],
)
def test_multi_chat_routes_fail_closed_on_ambiguous_bindings(
    tmp_path: Path,
    mutation: str,
    error: str,
) -> None:
    project, collector, first_chat, _ = _two_route_config(tmp_path)
    payload = json.loads(collector.read_text(encoding="utf-8"))
    if mutation == "duplicate_chat":
        payload["routes"][1]["chat_id"] = first_chat
    elif mutation == "missing_route_key":
        payload["routes"][0].pop("route_key")
    elif mutation == "duplicate_route_key":
        payload["routes"][1]["route_key"] = payload["routes"][0]["route_key"]
    elif mutation == "unsafe_route_key":
        payload["routes"][0]["route_key"] = "Private Requirement Group"
    elif mutation == "duplicate_inbox":
        payload["routes"][1]["event_inbox_config"] = payload["routes"][0][
            "event_inbox_config"
        ]
    elif mutation == "reply_chat_mismatch":
        first_inbox = project / payload["routes"][0]["event_inbox_config"]
        inbox_payload = json.loads(first_inbox.read_text(encoding="utf-8"))
        inbox_payload["reply"]["chat_id"] = "oc_public_fixture_other"
        first_inbox.write_text(json.dumps(inbox_payload), encoding="utf-8")
    else:
        second_inbox = project / payload["routes"][1]["event_inbox_config"]
        inbox_payload = json.loads(second_inbox.read_text(encoding="utf-8"))
        inbox_payload["reply"]["sender_profile"] = "different-context-bot"
        second_inbox.write_text(json.dumps(inbox_payload), encoding="utf-8")
    collector.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        load_lark_event_collector_config(
            project=project,
            config_path=collector,
        )


def test_jq_projection_filters_one_stream_to_all_configured_chats() -> None:
    projection = _jq_projection(["oc_public_fixture_alpha", "oc_public_fixture_beta"])

    assert '.chat_id == "oc_public_fixture_alpha"' in projection
    assert '.chat_id == "oc_public_fixture_beta"' in projection
    assert " or " in projection
    assert "chat_id:.chat_id" in projection
    assert "sender_type:(.sender_type // .sender.sender_type)" in projection
    assert "sender_id:(.sender_id // .sender.id // .sender.sender_id)" in projection


def test_self_message_match_requires_typed_app_and_exact_verified_identity() -> None:
    identity = "cli_public_fixture_bot"

    assert _is_profile_self_message(
        {"sender_type": "app", "sender_id": identity},
        profile_app_id=identity,
    )
    assert not _is_profile_self_message(
        {"sender_type": "user", "sender_id": identity},
        profile_app_id=identity,
    )
    assert not _is_profile_self_message(
        {"sender_type": "app", "sender_id": identity},
        profile_app_id=None,
    )
    assert not _is_profile_self_message(
        {"sender_type": "app", "sender_id": "cli_public_fixture_other"},
        profile_app_id=identity,
    )


def test_cli_drain_accepts_routed_collector_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, collector, first_chat, second_chat = _two_route_config(tmp_path)
    receipt = ingest_routed_lark_event_inbox(
        project=project,
        config_path=collector,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_public_alpha",
                "content": "alpha request",
                "chat_id": first_chat,
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_public_beta",
                "content": "beta request",
                "chat_id": second_chat,
            },
        ],
        execute=True,
    )
    monkeypatch.setattr(
        lark_inbox,
        "_resolve_lark_activation",
        lambda *_args, **_kwargs: {"enabled": True},
    )
    rendered: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="lark-inbox",
        lark_inbox_command="drain",
        project=str(project),
        config=str(collector),
        goal_id=None,
        agent_id=None,
        limit=20,
    )

    code = lark_inbox.handle_lark_inbox_command(
        args,
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=None,
        output_format=lambda _args: "json",
        print_payload=lambda payload, *_args: rendered.append(payload),
    )

    assert receipt["accepted_count"] == 2
    assert code == 0
    assert rendered[0]["route_count"] == 2
    assert rendered[0]["pending_count"] == 2
    assert [item["route_key"] for item in rendered[0]["items"]] == [
        "requirements-alpha",
        "requirements-beta",
    ]
    assert rendered[0]["extension_activation"] == {"enabled": True}

    # Only one route delegates its material queue. An ordinary drain still sees both.
    config = project / ".loopx/config/lark/requirements-beta.json"
    enabled = json.loads(config.read_text())
    enabled["material_review"] = {"enabled": True, "drain_limit": 1}
    config.write_text(json.dumps(enabled))
    urgency = project_routed_lark_event_inbox_urgency(project=project, config_path=collector)
    args.limit = 1
    args.expect_material_page = urgency["material_review_page_ref"]

    def bound_read() -> int:
        return lark_inbox.handle_lark_inbox_command(
            args, registry_path=tmp_path / "registry.json", runtime_root_arg=None,
            output_format=lambda _args: "json", print_payload=lambda payload, *_args: rendered.append(payload),
        )

    assert bound_read() == 0
    assert [row["message_id"] for row in rendered[-1]["items"]] == ["om_public_beta"]
    original_page = rendered[-1]

    args.expect_material_page = "sha256:" + "0" * 64
    assert bound_read() != 0
    assert "page changed" in rendered[-1]["error"]
    assert "items" not in rendered[-1]

    import io
    from loopx.extensions.lark.routed_inbox import settle_routed_lark_event_inbox_material_review

    args.lark_inbox_command = "material-verify"
    args.expect_material_page = urgency["material_review_page_ref"]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(original_page)))
    assert bound_read() == 1
    assert rendered[-1]["settled_count"] == 0
    assert settle_routed_lark_event_inbox_material_review(
        project=project, config_path=collector, message_id="om_public_beta",
        no_follow_up_reason="Reviewed in its original route.", execute=True,
    )["ok"]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(original_page)))
    assert bound_read() == 0
    assert rendered[-1]["settled_count"] == rendered[-1]["item_count"] == 1
    assert "items" not in rendered[-1]



def test_cli_send_resolves_route_and_forwards_safe_delivery_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)
    monkeypatch.setattr(
        lark_inbox,
        "_resolve_lark_activation",
        lambda *_args, **_kwargs: {"enabled": True},
    )
    calls: list[dict[str, object]] = []

    def fake_send(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return {
            "ok": True,
            "schema_version": "lark_outbound_message_v0",
            "status": "preview_ready",
            "external_write_performed": False,
        }

    monkeypatch.setattr(lark_inbox, "send_lark_inbox_message", fake_send)
    rendered: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="lark-inbox",
        lark_inbox_command="send",
        project=str(project),
        config=str(collector),
        goal_id=None,
        agent_id=None,
        route_key="requirements-beta",
        text='<at open_id="ou_fixture">Fixture Reviewer</at> please review',
        provider_preflight=True,
        execute=False,
    )

    code = lark_inbox.handle_lark_inbox_command(
        args,
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=None,
        output_format=lambda _args: "json",
        print_payload=lambda payload, *_args: rendered.append(payload),
    )

    assert code == 0
    assert len(calls) == 1
    assert str(calls[0]["config_path"]).endswith("requirements-beta.json")
    assert calls[0]["provider_preflight"] is True
    assert calls[0]["execute"] is False
    assert calls[0]["before_send"] is None
    assert rendered[0]["status"] == "preview_ready"
    assert rendered[0]["extension_activation"] == {"enabled": True}


def test_runtime_collector_captures_without_provider_acknowledgement(
    tmp_path: Path,
) -> None:
    project, collector, first_chat, second_chat = _two_route_config(tmp_path)
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt-alpha",
            "message_id": "om_public_alpha",
            "create_time": "2026-08-25T00:00:00Z",
            "content": "alpha request",
            "chat_id": first_chat,
            "mentioned": True,
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt-beta",
            "message_id": "om_public_beta",
            "create_time": "2026-08-25T00:01:00Z",
            "content": "beta request",
            "chat_id": second_chat,
            "mentioned": True,
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt-unconfigured",
            "message_id": "om_public_unconfigured",
            "create_time": "2026-08-25T00:02:00Z",
            "content": "unconfigured request",
            "chat_id": "oc_public_fixture_unconfigured",
            "mentioned": True,
        },
    ]
    runtime_cli = tmp_path / "runtime-lark-cli"
    runtime_cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        f"events = {events!r}\n"
        "args = sys.argv[1:]\n"
        "if args.count('consume') != 1:\n"
        "    raise SystemExit(2)\n"
        "projection = args[args.index('--jq') + 1]\n"
        f"if {first_chat!r} not in projection or {second_chat!r} not in projection:\n"
        "    raise SystemExit(3)\n"
        "for event in events:\n"
        "    print(json.dumps(event), flush=True)\n",
        encoding="utf-8",
    )
    runtime_cli.chmod(0o755)

    def unexpected_runner(
        argv: list[str], **_: object
    ) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"unexpected provider lookup: {argv}")

    result = run_lark_event_collector(
        project=project,
        config_path=collector,
        lark_cli_executable=str(runtime_cli),
        runner=unexpected_runner,
    )

    assert result == {
        "ok": True,
        "schema_version": "lark_event_collector_run_v1",
        "status": "completed",
        "captured_count": 2,
        "route_count": 2,
        "routed_route_count": 2,
        "multi_chat_routing": True,
        "reply_context_verified_count": 0,
        "reply_to_bot_count": 0,
        "received_reaction_count": 0,
        "received_reaction_failure_count": 0,
        "self_message_skipped_count": 0,
        "external_writes_performed": False,
        "profile_identity_checked": False,
        "profile_identity_verified": False,
        "chat_ids_returned": False,
        "local_paths_returned": False,
        "private_content_returned": False,
    }
    first = inspect_lark_event_inbox(
        project=project,
        config_path=".loopx/config/lark/requirements-alpha.json",
        limit=10,
    )
    second = inspect_lark_event_inbox(
        project=project,
        config_path=".loopx/config/lark/requirements-beta.json",
        limit=10,
    )
    assert [item["message_id"] for item in first["items"]] == ["om_public_alpha"]
    assert [item["message_id"] for item in second["items"]] == ["om_public_beta"]
    assert first["items"][0]["route_key"] == "requirements-alpha"
    assert second["items"][0]["route_key"] == "requirements-beta"
    aggregate = inspect_routed_lark_event_inbox(
        project=project,
        config_path=collector,
        limit=10,
    )
    assert aggregate["route_count"] == 2
    assert aggregate["routes_with_pending_count"] == 2
    assert aggregate["pending_count"] == 2
    assert [item["message_id"] for item in aggregate["items"]] == [
        "om_public_alpha",
        "om_public_beta",
    ]
    assert all("reply_guidance" in item for item in aggregate["items"])
    assert [item["route_key"] for item in aggregate["items"]] == [
        "requirements-alpha",
        "requirements-beta",
    ]
    assert aggregate["route_keys_returned"] is True
    urgency = project_routed_lark_event_inbox_urgency(
        project=project,
        config_path=collector,
    )
    assert urgency["route_count"] == 2
    assert urgency["routes_with_pending_count"] == 2
    assert urgency["pending_count"] == 2
    assert urgency["local_private_content_returned"] is False
    assert first_chat not in json.dumps(urgency)
    assert second_chat not in json.dumps(urgency)
    assert (
        resolve_routed_lark_inbox_config(
            project=project,
            config_path=collector,
            message_id="om_public_beta",
        )
        == ".loopx/config/lark/requirements-beta.json"
    )

    # A duplicate in the second route must not leave the first route partially acknowledged.
    with pytest.raises(ValueError, match="valid Lark message ids"):
        acknowledge_routed_lark_event_inbox(
            project=project, config_path=collector,
            message_ids=["om_public_alpha", "om_public_beta", "om_public_beta"], execute=True,
        )
    assert not list((project / ".loopx/inbox").rglob("processed.json"))
    acknowledged = acknowledge_routed_lark_event_inbox(
        project=project,
        config_path=collector,
        message_ids=["om_public_alpha"],
        execute=True,
    )
    assert acknowledged["new_count"] == 1
    assert (
        inspect_lark_event_inbox(
            project=project,
            config_path=".loopx/config/lark/requirements-alpha.json",
            limit=10,
        )["pending_count"]
        == 0
    )
    assert (
        inspect_lark_event_inbox(
            project=project,
            config_path=".loopx/config/lark/requirements-beta.json",
            limit=10,
        )["pending_count"]
        == 1
    )


@pytest.mark.parametrize("damage", ["ledger", "duplicate", "missing", "malformed"])
def test_batch_ack_validates_every_route_before_writing(tmp_path: Path, damage: str, monkeypatch) -> None:
    from loopx.extensions.lark import routed_inbox

    project, collector, alpha, beta = _two_route_config(tmp_path)
    scope = {"project": project, "config_path": collector}
    ids = ["om_first", "om_second"]
    ingest_routed_lark_event_inbox(**scope, events=[
        {"schema_version": "lark_event_inbox_event_v0", "chat_id": chat, "message_id": mid, "content": "test"}
        for chat, mid in zip([alpha, beta], ids, strict=True)
    ], execute=True)
    root = project / ".loopx/inbox"
    first = root / "requirements-alpha/processed.json"
    second = root / "requirements-beta/processed.json"
    invalid = list(ids)
    if damage == "ledger":
        second.write_text('{"schema_version":"lark_event_inbox_processed_v0","message_ids":null}')
    elif damage == "malformed":
        second.write_text("{")
    elif damage == "duplicate":
        invalid.append(ids[1])
    else:
        invalid.append("om_unknown")

    with pytest.raises(ValueError):
        acknowledge_routed_lark_event_inbox(**scope, message_ids=invalid, execute=True)
    assert not first.exists()
    if damage == "ledger":
        assert json.loads(second.read_text())["message_ids"] is None
        second.unlink()
    if damage == "malformed":
        assert second.read_text() == "{"
        second.unlink()
    assert not second.exists()

    reads = []
    load = routed_inbox.load_lark_event_collector_config

    def observe(**kwargs):
        reads.append(kwargs["config_path"])
        return load(**kwargs)

    monkeypatch.setattr(routed_inbox, "load_lark_event_collector_config", observe)
    preview = acknowledge_routed_lark_event_inbox(**scope, message_ids=ids)
    assert len(reads) == 1
    assert preview["new_count"] == 2 and not preview["write_performed"]
    assert not first.exists() and not second.exists()
    done = acknowledge_routed_lark_event_inbox(**scope, message_ids=ids[::-1], execute=True)
    assert done["new_count"] == 2 and done["write_performed"]
    assert done["message_ids"] == ids[::-1] and done["route_count"] == 2
    replay = acknowledge_routed_lark_event_inbox(**scope, message_ids=ids, execute=True)
    assert replay["already_acknowledged_count"] == 2 and not replay["write_performed"]
    assert len(reads) == 3  # Fresh for each operation, shared only within one batch.


def test_batch_ack_retries_interrupted_writes_in_reverse_order(tmp_path: Path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from functools import partial

    from loopx.extensions.lark import event_inbox

    project, collector, alpha, beta = _two_route_config(tmp_path)
    scope = {"project": project, "config_path": collector}
    ids = ["om_one", "om_two", "om_three", "om_four"]
    ingest_routed_lark_event_inbox(**scope, events=[
        {"schema_version": "lark_event_inbox_event_v0", "chat_id": chat, "message_id": mid, "content": "test"}
        for chat, mid in zip([alpha, beta, beta, alpha], ids, strict=True)
    ], execute=True)
    write = event_inbox.write_private_json_atomic

    def interrupt(path, payload):
        if path.parent.name == "requirements-beta":
            raise OSError("interrupted replacement")
        write(path, payload)

    def ack(batch):
        return acknowledge_routed_lark_event_inbox(**scope, message_ids=batch, execute=True)

    # A busy second route must not leave the first one acknowledged.
    root = project / ".loopx/inbox"
    with monkeypatch.context() as patch:
        patch.setattr(event_inbox, "exclusive_file_lock", partial(exclusive_file_lock, timeout_seconds=0))
        with exclusive_file_lock(root / "requirements-beta/.state/settlement"), pytest.raises(LockAcquireTimeoutError):
            ack(ids[:2])
    assert not list(root.rglob("processed.json"))

    with monkeypatch.context() as patch:
        patch.setattr(event_inbox, "write_private_json_atomic", interrupt)
        with pytest.raises(OSError, match="interrupted replacement"):
            ack(ids[:2])

    with ThreadPoolExecutor(max_workers=2) as pool:
        retry = pool.submit(ack, ids[:2])
        other = pool.submit(ack, ids[2:])
        assert retry.result(timeout=10)["new_count"] == 1
        assert other.result(timeout=10)["new_count"] == 2
    assert ack(ids)["already_acknowledged_count"] == 4


def test_runtime_excludes_only_verified_profile_self_messages(tmp_path: Path) -> None:
    project, collector, first_chat, _second_chat = _two_route_config(tmp_path)
    profile_app_id = "cli_public_fixture_bot"
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt-self",
            "message_id": "om_public_self",
            "create_time": "2026-08-25T00:00:00Z",
            "content": "Bot delivery status",
            "chat_id": first_chat,
            "sender_type": "app",
            "sender_id": profile_app_id,
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt-other-app",
            "message_id": "om_public_other_app",
            "create_time": "2026-08-25T00:01:00Z",
            "content": "@Shared Context Bot please review",
            "chat_id": first_chat,
            "sender_type": "app",
            "sender_id": "cli_public_fixture_other",
            "mentions": [{"name": "Shared Context Bot"}],
        },
    ]
    runtime_cli = tmp_path / "runtime-lark-cli-self-filter"
    runtime_cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        f"events = {events!r}\n"
        "for event in events:\n"
        "    print(json.dumps(event), flush=True)\n",
        encoding="utf-8",
    )
    runtime_cli.chmod(0o755)

    def identity_runner(
        argv: list[str], **_: object
    ) -> subprocess.CompletedProcess[str]:
        assert "whoami" in argv
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=json.dumps({"appId": profile_app_id}),
            stderr="",
        )

    result = run_lark_event_collector(
        project=project,
        config_path=collector,
        lark_cli_executable=str(runtime_cli),
        runner=identity_runner,
    )

    assert result["self_message_skipped_count"] == 1
    assert result["captured_count"] == 1
    assert result["profile_identity_checked"] is True
    assert result["profile_identity_verified"] is True
    inbox = project / ".loopx/inbox/requirements-alpha"
    assert not (inbox / "om_public_self.json").exists()
    assert (inbox / "om_public_other_app.json").is_file()


@pytest.mark.parametrize("tampered_route_key", [None, "requirements-beta"])
def test_routed_drain_fails_closed_on_missing_or_mismatched_persisted_route_key(
    tmp_path: Path,
    tampered_route_key: str | None,
) -> None:
    project, collector, first_chat, _ = _two_route_config(tmp_path)
    receipt = ingest_routed_lark_event_inbox(
        project=project,
        config_path=collector,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_public_alpha",
                "content": "alpha request",
                "chat_id": first_chat,
            }
        ],
        execute=True,
    )
    assert receipt["accepted_count"] == 1
    event_path = project / ".loopx/inbox/requirements-alpha/om_public_alpha.json"
    payload = json.loads(event_path.read_text(encoding="utf-8"))
    if tampered_route_key is None:
        payload.pop("route_key")
    else:
        payload["route_key"] = tampered_route_key
    event_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="route_key must match"):
        inspect_routed_lark_event_inbox(
            project=project,
            config_path=collector,
            limit=10,
        )


def test_disabled_route_inbox_message_resolution_fails_closed(
    tmp_path: Path,
) -> None:
    """A disabled route inbox has no message store; resolving a message id on a
    paused collector must fail closed with a clean error, not raise on a None
    inbox path.
    """

    project = _project(tmp_path)
    disabled_inbox = ".loopx/config/lark/disabled.json"
    path = project / disabled_inbox
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": False,
                "inbox_dir": ".loopx/inbox/disabled",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": False,
                    "sender_profile": "disabled-context-bot",
                    "sender_identity": "bot",
                    "bot_display_name": "Disabled Context Bot",
                    "chat_id": "oc_public_fixture_disabled",
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    collector = _write_collector(
        project,
        routes=[
            {
                "route_key": "requirements-disabled",
                "chat_id": "oc_public_fixture_disabled",
                "event_inbox_config": disabled_inbox,
            },
        ],
    )
    payload = json.loads(collector.read_text(encoding="utf-8"))
    payload["enabled"] = False
    collector.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    with pytest.raises(
        ValueError,
        match="must resolve to exactly one configured Lark inbox route",
    ):
        resolve_routed_lark_inbox_config(
            project=project,
            config_path=collector,
            message_id="om_public_fixture_disabled",
        )


@pytest.mark.parametrize("limit", [1, 2])
def test_material_recovery_requires_an_unambiguous_ack_even_outside_page(tmp_path, monkeypatch, limit):
    from types import SimpleNamespace

    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.extensions.lark import routed_inbox
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt

    project, collector, alpha, beta = _two_route_config(tmp_path)
    scope = {"project": project, "config_path": collector}
    for name in ("alpha", "beta"):
        path = collector.parent / f"requirements-{name}.json"
        config = json.loads(path.read_text())
        config["material_review"] = {"enabled": True, "drain_limit": 10}
        path.write_text(json.dumps(config))
    event = {"schema_version": "lark_event_inbox_event_v0", "message_id": "om_shared",
             "content": "fixture", "create_time": "1796000000000"}
    ingest_routed_lark_event_inbox(**scope, events=[
        dict(event, chat_id=alpha, event_id="evt_alpha"),
        dict(event, chat_id=beta, event_id="evt_beta", create_time="1796000000001"),
    ], execute=True)
    source = load_lark_event_inbox_config(project=project, config_path=collector.parent / "requirements-alpha.json")
    assert record_verified_reply_receipt(
        source, "om_shared", event_id="evt_alpha", provider_receipt="sha256:" + "a" * 64,
        reply_message_id="om_sent",
    )
    monkeypatch.setattr(lark_inbox, "resolve_goal_lark_inbox_scope", lambda **_: (project, collector))
    monkeypatch.setattr(continuation, "native_goal_source", lambda *_: (project / "registry.json", project))
    page = routed_inbox.material_review_page(**scope, limit=limit)
    assert len(page["items"]) == limit and page["items"][0]["event_id"] == "evt_alpha"
    ref = page["material_review_page_ref"]
    args = dict(registry_path=project / "registry.json", goal_id="demo", agent_id="agent", page_ref=ref, limit=limit)
    with pytest.raises(ValueError, match="exactly one"):
        acknowledge_routed_lark_event_inbox(**scope, message_ids=["om_shared"], execute=True)
    blocked = lark_inbox.capture_material_review_work_lane(**args)
    assert "error" in blocked and "recovery_note" not in blocked and "unacked" not in blocked
    assert "om_shared" not in blocked["error"] and "requirements-" not in blocked["error"]
    messages = []
    service = SimpleNamespace(
        store=SimpleNamespace(append_message=lambda _, **kw: messages.append(kw["text"])),
        controller=SimpleNamespace(registry_path=args["registry_path"]),
    )
    continuation._record_material_review_recovery_exhausted_notice(
        service, {"goal_id": "demo", "agent_id": "agent"}, session="demo", page_ref=ref, drain_limit=limit,
    )
    assert "--expect-material-page" in messages[0] and "lark-inbox ack" not in messages[0]
    assert "om_shared" not in messages[0]
    assert not list((project / ".loopx/inbox").rglob("processed.json"))

    # A malformed off-page capture is not proof the conflict is gone.
    shadow = project / ".loopx/inbox/requirements-beta/om_shared.json"
    other = shadow.read_bytes()
    shadow.write_text("{")
    single = routed_inbox.material_review_page(**scope, limit=1)
    with pytest.raises(ValueError, match="receipt"):
        routed_inbox.material_review_page_existing_receipts(**scope, page=single)
    shadow.unlink()
    invoke = routed_inbox.invoke_ts_module_export

    def concurrent_capture(*args):
        proof = invoke(*args)
        shadow.write_bytes(other)
        return proof

    with monkeypatch.context() as patch:
        patch.setattr(routed_inbox, "invoke_ts_module_export", concurrent_capture)
        with pytest.raises(ValueError, match="state changed"):
            routed_inbox.material_review_page_existing_receipts(**scope, page=single)
    shadow.unlink()
    recovered = lark_inbox.capture_material_review_work_lane(
        **dict(args, limit=1, page_ref=single["material_review_page_ref"]),
    )
    assert recovered["unacked"] == [{"message_id": "om_shared", "receipt_kind": "reply", "acknowledged": False}]
    assert "without re-sending" in recovered["recovery_note"]
    for expected in (1, 0):
        assert acknowledge_routed_lark_event_inbox(**scope, message_ids=["om_shared"], execute=True)["new_count"] == expected
    assert not (shadow.parent / "processed.json").exists()


def test_read_material_disposition_obeys_explicit_source_and_ambiguous_identity(tmp_path: Path) -> None:
    from loopx.extensions.lark.routed_inbox import read_routed_material_review

    project, config, alpha, beta = _two_route_config(tmp_path)
    event = {"schema_version": "lark_event_inbox_event_v0", "message_id": "om_shared", "content": "Example"}

    def lookup(route_key: str | None = None) -> dict:
        return read_routed_material_review(
            project=project, config_path=config, message_id="om_shared", route_key=route_key
        )

    assert lookup()["status"] == "not_captured"
    ingest_routed_lark_event_inbox(project=project, config_path=config, events=[{**event, "chat_id": alpha}], execute=True)
    assert lookup("requirements-beta")["status"] == "not_captured"
    assert lookup() == lookup("requirements-alpha")
    ingest_routed_lark_event_inbox(project=project, config_path=config, events=[{**event, "chat_id": beta}], execute=True)
    assert lookup()["status"] == "ambiguous_route"
    assert lookup("requirements-alpha")["status"] != "ambiguous_route"


def test_read_material_disposition_preserves_unavailable_status_across_paused_routes(tmp_path: Path) -> None:
    from loopx.extensions.lark.routed_inbox import (
        read_routed_material_review,
        settle_routed_lark_event_inbox_material_review,
    )

    project, config, alpha, _beta = _two_route_config(tmp_path)
    route_paths = [
        project / ".loopx/config/lark/requirements-alpha.json",
        project / ".loopx/config/lark/requirements-beta.json",
    ]
    for path in route_paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["material_review"] = {"enabled": True}
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    ingest_routed_lark_event_inbox(
        project=project,
        config_path=config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_paused_hist",
                "content": "Material: historical doc",
                "chat_id": alpha,
                "sender_type": "user",
            }
        ],
        execute=True,
    )
    settle_routed_lark_event_inbox_material_review(
        project=project,
        config_path=config,
        message_id="om_paused_hist",
        no_follow_up_reason="Recorded before pause.",
        execute=True,
    )

    def lookup(message_id: str = "om_paused_hist", route_key: str | None = None) -> dict[str, Any]:
        return read_routed_material_review(
            project=project, config_path=config, message_id=message_id, route_key=route_key
        )

    committed = lookup()
    assert committed["ok"] is True
    assert committed["status"] == "committed"
    assert lookup(route_key="requirements-alpha") == committed
    assert lookup("om_truly_missing")["status"] == "not_captured"

    inbox_root = project / ".loopx/inbox"
    saved_configs = [(path, path.read_text(encoding="utf-8")) for path in [config, *route_paths]]
    for path, raw in saved_configs:
        payload = json.loads(raw)
        payload["enabled"] = False
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    before_bytes = {p: p.read_bytes() for p in inbox_root.rglob("*") if p.is_file()}
    auto_paused = lookup()
    explicit_paused = lookup(route_key="requirements-alpha")
    after_bytes = {p: p.read_bytes() for p in inbox_root.rglob("*") if p.is_file()}
    assert before_bytes == after_bytes
    assert auto_paused == {
        "ok": False,
        "schema_version": "lark_material_review_readback_v0",
        "status": "inbox_unavailable",
        "write_performed": False,
    }
    assert explicit_paused == auto_paused

    for path, raw in saved_configs:
        path.write_text(raw, encoding="utf-8")

    assert lookup() == committed
    assert lookup(route_key="requirements-alpha") == committed
    assert lookup("om_truly_missing") == {
        "ok": True,
        "schema_version": "lark_material_review_readback_v0",
        "status": "not_captured",
        "write_performed": False,
    }


def test_read_material_disposition_raises_config_unavailable_when_bound_config_missing(
    tmp_path: Path,
) -> None:
    from loopx.extensions.lark.routed_inbox import (
        LarkInboxConfigUnavailableError,
        read_routed_material_review,
    )

    project, config, _alpha, _beta = _two_route_config(tmp_path)
    missing_route = project / ".loopx/config/lark/requirements-alpha.json"
    saved = missing_route.read_text(encoding="utf-8")
    missing_route.unlink()
    with pytest.raises(LarkInboxConfigUnavailableError):
        read_routed_material_review(
            project=project, config_path=config, message_id="om_valid_id"
        )
    missing_route.write_text(saved, encoding="utf-8")
    assert (
        read_routed_material_review(
            project=project, config_path=config, message_id="om_valid_id"
        )["status"]
        == "not_captured"
    )
    with pytest.raises(ValueError) as exc_info:
        read_routed_material_review(
            project=project, config_path=config, message_id="../bad id!"
        )
    assert type(exc_info.value) is ValueError


def test_read_material_disposition_fails_closed_when_enabled_route_unreadable(
    tmp_path: Path,
) -> None:
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.routed_inbox import (
        read_routed_material_review,
        resolve_routed_lark_inbox_config,
        settle_routed_lark_event_inbox_material_review,
    )

    project, config, alpha, beta = _two_route_config(tmp_path)
    beta_cfg_path = project / ".loopx/config/lark/requirements-beta.json"
    for path in (
        project / ".loopx/config/lark/requirements-alpha.json",
        beta_cfg_path,
    ):
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["material_review"] = {"enabled": True}
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    beta_inbox = load_lark_event_inbox_config(project=project, config_path=beta_cfg_path)["inbox_path"]
    assert beta_inbox is not None

    def lookup(message_id: str, route_key: str | None = None) -> dict[str, Any]:
        return read_routed_material_review(
            project=project, config_path=config, message_id=message_id, route_key=route_key
        )

    # 1. Genuine missing message across healthy enabled routes -> not_captured.
    assert lookup("om_missing_healthy") == {
        "ok": True,
        "schema_version": "lark_material_review_readback_v0",
        "status": "not_captured",
        "write_performed": False,
    }

    # 2. Single hit on alpha only -> committed.
    ingest_routed_lark_event_inbox(
        project=project,
        config_path=config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_shared_unreadable",
                "content": "Material: route parity",
                "chat_id": alpha,
                "sender_type": "user",
            }
        ],
        execute=True,
    )
    settle_routed_lark_event_inbox_material_review(
        project=project,
        config_path=config,
        message_id="om_shared_unreadable",
        no_follow_up_reason="Settled on alpha.",
        execute=True,
    )
    committed_alpha = lookup("om_shared_unreadable")
    assert committed_alpha["ok"] is True
    assert committed_alpha["status"] == "committed"
    assert lookup("om_shared_unreadable", route_key="requirements-alpha") == committed_alpha
    assert lookup("om_shared_unreadable", route_key="requirements-beta")["status"] == "not_captured"

    # 3a. Non-file directory occupying a message path in beta when alpha lacks it:
    #     automatic lookup fails closed with readback_unavailable (never not_captured),
    #     while explicit alpha still reads not_captured and explicit beta reads readback_unavailable.
    beta_inbox.mkdir(parents=True, exist_ok=True)
    (beta_inbox / "om_dir_only.json").mkdir()
    assert lookup("om_dir_only") == {
        "ok": False,
        "schema_version": "lark_material_review_readback_v0",
        "status": "readback_unavailable",
        "write_performed": False,
    }
    assert lookup("om_dir_only", route_key="requirements-alpha")["status"] == "not_captured"
    assert lookup("om_dir_only", route_key="requirements-beta")["status"] == "readback_unavailable"

    # Symlink occupying a message path in beta also fails closed on automatic and explicit lookup.
    (beta_inbox / "om_symlink_only.json").symlink_to(beta_inbox / "missing_target.json")
    assert lookup("om_symlink_only") == {
        "ok": False,
        "schema_version": "lark_material_review_readback_v0",
        "status": "readback_unavailable",
        "write_performed": False,
    }
    assert lookup("om_symlink_only", route_key="requirements-beta") == {
        "ok": False,
        "schema_version": "lark_material_review_readback_v0",
        "status": "readback_unavailable",
        "write_performed": False,
    }

    # 3b. Ingest om_shared_unreadable into beta, save its JSON, then replace with a directory:
    #     automatic lookup fails closed with readback_unavailable (never alpha's committed receipt!),
    #     explicit alpha still returns committed, explicit beta returns readback_unavailable,
    #     and mutating route resolution also refuses to pick alpha blindly.
    ingest_routed_lark_event_inbox(
        project=project,
        config_path=config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_shared_unreadable",
                "content": "Material: route parity beta",
                "chat_id": beta,
                "sender_type": "user",
            }
        ],
        execute=True,
    )
    beta_event_file = beta_inbox / "om_shared_unreadable.json"
    saved_beta_bytes = beta_event_file.read_bytes()
    beta_event_file.unlink()
    beta_event_file.mkdir()

    assert lookup("om_shared_unreadable") == {
        "ok": False,
        "schema_version": "lark_material_review_readback_v0",
        "status": "readback_unavailable",
        "write_performed": False,
    }
    assert lookup("om_shared_unreadable", route_key="requirements-alpha") == committed_alpha
    assert lookup("om_shared_unreadable", route_key="requirements-beta")["status"] == "readback_unavailable"
    with pytest.raises(ValueError, match="must resolve to exactly one configured Lark inbox route"):
        resolve_routed_lark_inbox_config(
            project=project, config_path=config, message_id="om_shared_unreadable"
        )

    # 4. Restore the regular file on beta -> automatic lookup immediately returns ambiguous_route.
    beta_event_file.rmdir()
    beta_event_file.write_bytes(saved_beta_bytes)
    assert lookup("om_shared_unreadable") == {
        "ok": False,
        "schema_version": "lark_material_review_readback_v0",
        "status": "ambiguous_route",
        "write_performed": False,
    }


def test_read_material_disposition_explicit_route_rejects_dangling_symlink_and_recovers(
    tmp_path: Path,
) -> None:
    import os
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.routed_inbox import (
        read_routed_material_review,
        settle_routed_lark_event_inbox_material_review,
    )

    project, config, _alpha, beta = _two_route_config(tmp_path)
    beta_cfg_path = project / ".loopx/config/lark/requirements-beta.json"
    for path in (
        project / ".loopx/config/lark/requirements-alpha.json",
        beta_cfg_path,
    ):
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["material_review"] = {"enabled": True}
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    beta_inbox = load_lark_event_inbox_config(project=project, config_path=beta_cfg_path)["inbox_path"]
    assert beta_inbox is not None

    def lookup(message_id: str, route_key: str | None = None) -> dict[str, Any]:
        return read_routed_material_review(
            project=project, config_path=config, message_id=message_id, route_key=route_key
        )

    # Genuine missing remains not_captured.
    assert lookup("om_pending_symlink", route_key="requirements-beta") == {
        "ok": True,
        "schema_version": "lark_material_review_readback_v0",
        "status": "not_captured",
        "write_performed": False,
    }

    ingest_routed_lark_event_inbox(
        project=project,
        config_path=config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_pending_symlink",
                "content": "Material: symlink parity",
                "chat_id": beta,
                "sender_type": "user",
            }
        ],
        execute=True,
    )
    event_file = beta_inbox / "om_pending_symlink.json"
    saved_bytes = event_file.read_bytes()

    # Replace with dangling symlink -> both automatic and explicit route_key fail closed.
    event_file.unlink()
    event_file.symlink_to(beta_inbox / "does_not_exist.json")
    expected_unavailable = {
        "ok": False,
        "schema_version": "lark_material_review_readback_v0",
        "status": "readback_unavailable",
        "write_performed": False,
    }
    assert lookup("om_pending_symlink") == expected_unavailable
    assert lookup("om_pending_symlink", route_key="requirements-beta") == expected_unavailable
    assert lookup("om_pending_symlink", route_key="requirements-alpha")["status"] == "not_captured"

    # Unreadable regular file (chmod 000) also returns readback_unavailable when enforced by OS.
    if os.name != "nt" and os.geteuid() != 0:
        event_file.unlink()
        event_file.write_bytes(saved_bytes)
        event_file.chmod(0)
        try:
            assert lookup("om_pending_symlink") == expected_unavailable
            assert lookup("om_pending_symlink", route_key="requirements-beta") == expected_unavailable
        finally:
            event_file.chmod(0o600)

    # Restore regular file -> both automatic and explicit lookups return pending, then committed.
    if event_file.is_symlink():
        event_file.unlink()
    event_file.write_bytes(saved_bytes)
    expected_pending = {
        "ok": True,
        "schema_version": "lark_material_review_readback_v0",
        "status": "pending",
        "write_performed": False,
    }
    assert lookup("om_pending_symlink") == expected_pending
    assert lookup("om_pending_symlink", route_key="requirements-beta") == expected_pending

    settle_routed_lark_event_inbox_material_review(
        project=project,
        config_path=config,
        message_id="om_pending_symlink",
        no_follow_up_reason="Settled after restore.",
        execute=True,
    )
    assert lookup("om_pending_symlink", route_key="requirements-beta")["status"] == "committed"


def test_routed_material_lookup_verifies_candidate_events_before_reporting_ambiguous(
    tmp_path: Path,
) -> None:
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.routed_inbox import (
        ingest_routed_lark_event_inbox,
        read_routed_material_review,
    )

    project, config, alpha, beta = _two_route_config(tmp_path)
    alpha_cfg = project / ".loopx/config/lark/requirements-alpha.json"
    beta_cfg = project / ".loopx/config/lark/requirements-beta.json"
    for path in (alpha_cfg, beta_cfg):
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["material_review"] = {"enabled": True}
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    alpha_inbox = load_lark_event_inbox_config(project=project, config_path=alpha_cfg)["inbox_path"]
    beta_inbox = load_lark_event_inbox_config(project=project, config_path=beta_cfg)["inbox_path"]
    assert alpha_inbox is not None and beta_inbox is not None

    def lookup(message_id: str, route_key: str | None = None) -> dict[str, Any]:
        return read_routed_material_review(
            project=project, config_path=config, message_id=message_id, route_key=route_key
        )

    ingest_routed_lark_event_inbox(
        project=project,
        config_path=config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_dup_invalid_check",
                "content": "Material: route alpha",
                "chat_id": alpha,
                "sender_type": "user",
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "message_id": "om_dup_invalid_check",
                "content": "Material: route beta",
                "chat_id": beta,
                "sender_type": "user",
            },
        ],
        execute=True,
    )
    alpha_file = alpha_inbox / "om_dup_invalid_check.json"
    beta_file = beta_inbox / "om_dup_invalid_check.json"
    alpha_valid = alpha_file.read_bytes()
    beta_valid = beta_file.read_bytes()

    # 3) Two valid captures -> ambiguous_route.
    ambiguous = lookup("om_dup_invalid_check")
    assert ambiguous["ok"] is False
    assert ambiguous["status"] == "ambiguous_route"

    # 2) One valid + one invalid capture -> readback_unavailable (not ambiguous_route).
    beta_file.write_text("{}", encoding="utf-8")
    one_invalid = lookup("om_dup_invalid_check")
    assert one_invalid["ok"] is False
    assert one_invalid["status"] == "readback_unavailable"

    # 1) Two invalid captures ("" and "{}") -> readback_unavailable (not ambiguous_route).
    alpha_file.write_text("", encoding="utf-8")
    both_invalid = lookup("om_dup_invalid_check")
    assert both_invalid["ok"] is False
    assert both_invalid["status"] == "readback_unavailable"
    assert lookup("om_dup_invalid_check", route_key="requirements-alpha")["status"] == "readback_unavailable"
    assert lookup("om_dup_invalid_check", route_key="requirements-beta")["status"] == "readback_unavailable"

    # Mismatched message_id inside valid event JSON also fails closed as readback_unavailable.
    alpha_file.write_bytes(alpha_valid)
    mismatched_payload = json.loads(beta_valid.decode("utf-8"))
    mismatched_payload["message_id"] = "om_other"
    beta_file.write_text(json.dumps(mismatched_payload), encoding="utf-8")
    assert lookup("om_dup_invalid_check")["status"] == "readback_unavailable"

    # Restoring both valid captures brings back ambiguous_route.
    beta_file.write_bytes(beta_valid)
    assert lookup("om_dup_invalid_check")["status"] == "ambiguous_route"


def _write_bound_registry(
    tmp_path: Path,
    *,
    project: Path,
    collector_rel: str,
    digest: str | None,
    goal_id: str = "goal-sync-fixture",
    agent_id: str = "worker-alpha",
) -> Path:
    inbox_entry: dict[str, Any] = {
        "enabled": True,
        "config_path": collector_rel,
    }
    if digest is not None:
        inbox_entry["config_digest"] = digest
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": goal_id,
                        "name": "Sync Fixture",
                        "repo": str(project),
                        "status": "active",
                        "registered_agents": [agent_id],
                        "control_plane": {
                            "lark_event_inboxes": {
                                agent_id: inbox_entry,
                            }
                        },
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return registry_path


def test_collector_route_reconcile_syncs_verified_registry_binding_and_redacts_receipt(
    tmp_path: Path,
) -> None:
    from loopx.control_plane.operator_inbox_binding import (
        local_private_config_digest,
        operator_inbox_binding,
    )

    project, collector, _, _ = _two_route_config(tmp_path)
    collector_rel = str(collector.relative_to(project))
    initial_digest = local_private_config_digest(project=project, config_path=collector_rel)
    assert initial_digest is not None
    registry_path = _write_bound_registry(
        tmp_path,
        project=project,
        collector_rel=collector_rel,
        digest=initial_digest,
    )
    third_chat = "oc_public_fixture_sync_gamma"
    third_inbox = _write_inbox(project, name="requirements-sync-gamma", chat_id=third_chat)

    preview = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-sync-gamma",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=False,
        registry_path=registry_path,
        sync_registry_binding=True,
        goal_id="goal-sync-fixture",
    )
    assert preview["status"] == "preview_ready"
    assert preview["registry_binding_sync"] == {
        "requested": True,
        "status": "preview_ready",
        "matched_binding_count": 1,
        "updated_binding_count": 0,
        "verified": False,
    }

    applied = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-sync-gamma",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=True,
        registry_path=registry_path,
        sync_registry_binding=True,
        goal_id="goal-sync-fixture",
    )
    assert applied["status"] == "applied"
    assert applied["registry_binding_sync"] == {
        "requested": True,
        "status": "synced",
        "matched_binding_count": 1,
        "updated_binding_count": 1,
        "verified": True,
    }
    updated_registry = json.loads(registry_path.read_text(encoding="utf-8"))
    new_digest = updated_registry["goals"][0]["control_plane"]["lark_event_inboxes"]["worker-alpha"][
        "config_digest"
    ]
    assert new_digest != initial_digest
    binding_status = operator_inbox_binding(
        project=project,
        config_path=collector_rel,
        expected_digest=new_digest,
    )
    assert binding_status["status"] == "verified"
    assert binding_status["binding_verified"] is True

    # Idempotent replay stays verified without extra writes.
    replayed = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-sync-gamma",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=True,
        registry_path=registry_path,
        sync_registry_binding=True,
        goal_id="goal-sync-fixture",
    )
    assert replayed["status"] == "already_applied"
    assert replayed["registry_binding_sync"] == {
        "requested": True,
        "status": "unchanged",
        "matched_binding_count": 1,
        "updated_binding_count": 0,
        "verified": True,
    }

    serialized = json.dumps(applied)
    assert third_chat not in serialized
    assert third_inbox not in serialized
    assert str(project) not in serialized
    assert str(registry_path) not in serialized
    assert new_digest not in serialized
    assert "goal-sync-fixture" not in serialized
    assert "worker-alpha" not in serialized


def test_collector_route_reconcile_refuses_to_launder_preexisting_registry_drift(
    tmp_path: Path,
) -> None:
    project, collector, _, _ = _two_route_config(tmp_path)
    collector_rel = str(collector.relative_to(project))
    registry_path = _write_bound_registry(
        tmp_path,
        project=project,
        collector_rel=collector_rel,
        digest="sha256:" + "0" * 64,
    )
    before_collector = collector.read_bytes()
    before_registry = registry_path.read_bytes()
    third_chat = "oc_public_fixture_drifted"
    third_inbox = _write_inbox(project, name="requirements-drifted", chat_id=third_chat)

    with pytest.raises(ValueError, match="already drifted"):
        reconcile_lark_event_collector_route(
            project=project,
            config_path=collector,
            route_key="requirements-drifted",
            chat_id=third_chat,
            event_inbox_config=third_inbox,
            execute=True,
            registry_path=registry_path,
            sync_registry_binding=True,
        )

    assert collector.read_bytes() == before_collector
    assert registry_path.read_bytes() == before_registry


def test_collector_route_reconcile_rolls_back_collector_bytes_when_registry_commit_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.operator_inbox_binding import (
        local_private_config_digest,
        operator_inbox_binding,
    )

    project, collector, _, _ = _two_route_config(tmp_path)
    # Use non-canonical indentation to prove rollback is bit-for-bit exact.
    non_canonical = json.dumps(
        json.loads(collector.read_text(encoding="utf-8")),
        indent=4,
        sort_keys=False,
    ).encode("utf-8")
    collector.write_bytes(non_canonical)
    collector_rel = str(collector.relative_to(project))
    initial_digest = local_private_config_digest(project=project, config_path=collector_rel)
    assert initial_digest is not None
    registry_path = _write_bound_registry(
        tmp_path,
        project=project,
        collector_rel=collector_rel,
        digest=initial_digest,
    )
    third_chat = "oc_public_fixture_sync_rollback"
    third_inbox = _write_inbox(project, name="requirements-sync-rollback", chat_id=third_chat)

    original_tx = event_collector_routes.project_registry_transaction

    class _FailingTxProxy:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def payload_copy(self) -> dict[str, Any]:
            return self._inner.payload_copy()

        def commit(self, payload: dict[str, Any]) -> None:
            raise OSError("synthetic registry commit failure")

    from contextlib import contextmanager

    @contextmanager
    def _failing_tx(*args: Any, **kwargs: Any):
        with original_tx(*args, **kwargs) as tx:
            yield _FailingTxProxy(tx)

    monkeypatch.setattr(event_collector_routes, "project_registry_transaction", _failing_tx)

    with pytest.raises(ValueError, match="rolled back"):
        reconcile_lark_event_collector_route(
            project=project,
            config_path=collector,
            route_key="requirements-sync-rollback",
            chat_id=third_chat,
            event_inbox_config=third_inbox,
            execute=True,
            registry_path=registry_path,
            sync_registry_binding=True,
        )

    assert collector.read_bytes() == non_canonical
    status = operator_inbox_binding(
        project=project,
        config_path=collector_rel,
        expected_digest=initial_digest,
    )
    assert status["binding_verified"] is True


def test_cli_collector_route_reconcile_sync_registry_binding_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.operator_inbox_binding import (
        local_private_config_digest,
        operator_inbox_binding,
    )

    project, collector, _, _ = _two_route_config(tmp_path)
    collector_rel = str(collector.relative_to(project))
    initial_digest = local_private_config_digest(project=project, config_path=collector_rel)
    assert initial_digest is not None
    registry_path = _write_bound_registry(
        tmp_path,
        project=project,
        collector_rel=collector_rel,
        digest=initial_digest,
    )
    third_chat = "oc_public_fixture_cli_sync"
    third_inbox = _write_inbox(project, name="requirements-cli-sync", chat_id=third_chat)
    monkeypatch.setattr(
        lark_inbox,
        "_resolve_lark_activation",
        lambda *_args, **_kwargs: {"enabled": True},
    )
    rendered: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="lark-inbox",
        lark_inbox_command="collector-route-reconcile",
        project=str(project),
        config=str(collector),
        route_key="requirements-cli-sync",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=True,
        sync_registry_binding=True,
        goal_id="goal-sync-fixture",
    )

    code = lark_inbox.handle_lark_inbox_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=None,
        output_format=lambda _args: "json",
        print_payload=lambda payload, *_args: rendered.append(payload),
    )

    assert code == 0
    assert rendered[0]["status"] == "applied"
    assert rendered[0]["registry_binding_sync"] == {
        "requested": True,
        "status": "synced",
        "matched_binding_count": 1,
        "updated_binding_count": 1,
        "verified": True,
    }
    updated_registry = json.loads(registry_path.read_text(encoding="utf-8"))
    new_digest = updated_registry["goals"][0]["control_plane"]["lark_event_inboxes"]["worker-alpha"][
        "config_digest"
    ]
    assert (
        operator_inbox_binding(
            project=project,
            config_path=collector_rel,
            expected_digest=new_digest,
        )["binding_verified"]
        is True
    )


def test_collector_route_reconcile_rejects_narrow_goal_sync_when_collector_shared_by_other_goal(
    tmp_path: Path,
) -> None:
    from loopx.control_plane.operator_inbox_binding import (
        local_private_config_digest,
        operator_inbox_binding,
    )

    project, collector, _, _ = _two_route_config(tmp_path)
    collector_rel = str(collector.relative_to(project))
    initial_digest = local_private_config_digest(project=project, config_path=collector_rel)
    assert initial_digest is not None
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": "goal-alpha",
                        "name": "Goal Alpha",
                        "repo": str(project),
                        "status": "active",
                        "registered_agents": ["agent-alpha"],
                        "control_plane": {
                            "lark_event_inboxes": {
                                "agent-alpha": {
                                    "enabled": True,
                                    "config_path": collector_rel,
                                    "config_digest": initial_digest,
                                }
                            }
                        },
                    },
                    {
                        "id": "goal-beta",
                        "name": "Goal Beta",
                        "repo": str(project),
                        "status": "active",
                        "registered_agents": ["agent-beta"],
                        "control_plane": {
                            "lark_event_inboxes": {
                                "agent-beta": {
                                    "enabled": True,
                                    "config_path": collector_rel,
                                    "config_digest": initial_digest,
                                }
                            }
                        },
                    },
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    before_collector = collector.read_bytes()
    before_registry = registry_path.read_bytes()
    third_chat = "oc_public_fixture_shared_goals"
    third_inbox = _write_inbox(project, name="requirements-shared-goals", chat_id=third_chat)

    # Both preview and execute fail closed when --goal-id excludes another bound Goal.
    for execute in (False, True):
        with pytest.raises(ValueError, match="outside the requested goal_id"):
            reconcile_lark_event_collector_route(
                project=project,
                config_path=collector,
                route_key="requirements-shared-goals",
                chat_id=third_chat,
                event_inbox_config=third_inbox,
                execute=execute,
                registry_path=registry_path,
                sync_registry_binding=True,
                goal_id="goal-alpha",
            )
    assert collector.read_bytes() == before_collector
    assert registry_path.read_bytes() == before_registry

    # Omitting --goal-id updates both Goals cleanly and preserves verified bindings for both.
    applied = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-shared-goals",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=True,
        registry_path=registry_path,
        sync_registry_binding=True,
    )
    assert applied["registry_binding_sync"] == {
        "requested": True,
        "status": "synced",
        "matched_binding_count": 2,
        "updated_binding_count": 2,
        "verified": True,
    }
    updated = json.loads(registry_path.read_text(encoding="utf-8"))
    for goal_row, agent_id in ((updated["goals"][0], "agent-alpha"), (updated["goals"][1], "agent-beta")):
        digest = goal_row["control_plane"]["lark_event_inboxes"][agent_id]["config_digest"]
        assert (
            operator_inbox_binding(
                project=project,
                config_path=collector_rel,
                expected_digest=digest,
            )["binding_verified"]
            is True
        )
    # Idempotent replay with --goal-id still succeeds without mutation when route is already present.
    replayed = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector,
        route_key="requirements-shared-goals",
        chat_id=third_chat,
        event_inbox_config=third_inbox,
        execute=True,
        registry_path=registry_path,
        sync_registry_binding=True,
        goal_id="goal-alpha",
    )
    assert replayed["status"] == "already_applied"
    assert replayed["registry_binding_sync"]["status"] == "unchanged"


@pytest.mark.parametrize("blank_goal_id", ["", "   "])
@pytest.mark.parametrize("execute", [False, True])
def test_collector_route_reconcile_rejects_explicit_blank_goal_id_without_mutation(
    tmp_path: Path,
    blank_goal_id: str,
    execute: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit empty or whitespace --goal-id must fail closed before preview or mutation."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from loopx.control_plane.operator_inbox_binding import local_private_config_digest

    project, collector, _, _ = _two_route_config(tmp_path)
    collector_rel = str(collector.relative_to(project))
    inbox_b = _write_inbox(project, name="route-blank-b", chat_id="oc_blankgoal0002")
    initial_digest = local_private_config_digest(project=project, config_path=collector_rel)
    assert initial_digest is not None
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": "goal-alpha",
                        "repo": str(project),
                        "control_plane": {
                            "lark_event_inboxes": {
                                "agent-alpha": {
                                    "enabled": True,
                                    "config_path": collector_rel,
                                    "config_digest": initial_digest,
                                }
                            }
                        },
                    },
                    {
                        "id": "goal-beta",
                        "repo": str(project),
                        "control_plane": {
                            "lark_event_inboxes": {
                                "agent-beta": {
                                    "enabled": True,
                                    "config_path": collector_rel,
                                    "config_digest": initial_digest,
                                }
                            }
                        },
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    collector_before = collector.read_bytes()
    registry_before = registry_path.read_bytes()

    with pytest.raises(ValueError, match="non-empty goal id"):
        reconcile_lark_event_collector_route(
            project=project,
            config_path=collector,
            route_key="route-b",
            chat_id="oc_blankgoal0002",
            event_inbox_config=inbox_b,
            execute=execute,
            registry_path=registry_path,
            sync_registry_binding=True,
            goal_id=blank_goal_id,
        )
    assert collector.read_bytes() == collector_before
    assert registry_path.read_bytes() == registry_before

    argv = [
        "--format",
        "json",
        "--registry",
        str(registry_path),
        "lark-inbox",
        "collector-route-reconcile",
        "--project",
        str(project),
        "--config",
        str(collector),
        "--route-key",
        "route-b",
        "--chat-id",
        "oc_blankgoal0002",
        "--event-inbox-config",
        inbox_b,
        "--sync-registry-binding",
        "--goal-id",
        blank_goal_id,
    ]
    if execute:
        argv.append("--execute")
    monkeypatch.setattr(lark_inbox, "resolve_extension_activation", lambda *_a, **_kw: {"enabled": True})
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = loopx_main(argv)
    assert rc == 1
    assert json.loads(buf.getvalue())["ok"] is False
    assert collector.read_bytes() == collector_before
    assert registry_path.read_bytes() == registry_before


def test_collector_route_reconcile_detects_samefile_alias_eio_and_distinct_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno
    from loopx.control_plane.operator_inbox_binding import local_private_config_digest

    project, collector_lower, _, _ = _two_route_config(tmp_path)
    inbox_b = _write_inbox(project, name="route-alias-b", chat_id="oc_alias0002")
    collector_hardlink = collector_lower.parent / "collector-hardlink.json"
    os.link(collector_lower, collector_hardlink)

    lower_rel = str(collector_lower.relative_to(project))
    hardlink_rel = str(collector_hardlink.relative_to(project))
    digest_lower = local_private_config_digest(project=project, config_path=lower_rel)
    digest_hardlink = local_private_config_digest(project=project, config_path=hardlink_rel)
    assert digest_lower is not None and digest_lower == digest_hardlink

    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": "goal-alpha",
                        "repo": str(project),
                        "control_plane": {
                            "lark_event_inboxes": {
                                "agent-alpha": {
                                    "enabled": True,
                                    "config_path": lower_rel,
                                    "config_digest": digest_lower,
                                }
                            }
                        },
                    },
                    {
                        "id": "goal-beta",
                        "repo": str(project),
                        "control_plane": {
                            "lark_event_inboxes": {
                                "agent-beta": {
                                    "enabled": True,
                                    "config_path": hardlink_rel,
                                    "config_digest": digest_hardlink,
                                }
                            }
                        },
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    lower_before = collector_lower.read_bytes()
    hardlink_before = collector_hardlink.read_bytes()
    registry_before = registry_path.read_bytes()

    for execute in (False, True):
        with pytest.raises(ValueError, match="outside the requested goal_id"):
            reconcile_lark_event_collector_route(
                project=project,
                config_path=collector_lower,
                route_key="route-b",
                chat_id="oc_alias0002",
                event_inbox_config=inbox_b,
                execute=execute,
                registry_path=registry_path,
                sync_registry_binding=True,
                goal_id="goal-alpha",
            )
        with pytest.raises(ValueError, match="hardlinked path alias"):
            reconcile_lark_event_collector_route(
                project=project,
                config_path=collector_lower,
                route_key="route-b",
                chat_id="oc_alias0002",
                event_inbox_config=inbox_b,
                execute=execute,
                registry_path=registry_path,
                sync_registry_binding=True,
            )
    assert collector_lower.read_bytes() == lower_before
    assert collector_hardlink.read_bytes() == hardlink_before
    assert registry_path.read_bytes() == registry_before

    # EIO on samefile identity check must fail closed on both preview and execute without mutating files.
    orig_samefile = os.path.samefile

    def _eio_samefile(a: Any, b: Any) -> bool:
        if Path(a) == collector_hardlink.resolve() or Path(b) == collector_hardlink.resolve():
            raise OSError(errno.EIO, "simulated identity probe failure")
        return orig_samefile(a, b)

    with monkeypatch.context() as patch:
        patch.setattr(os.path, "samefile", _eio_samefile)
        for execute in (False, True):
            with pytest.raises(ValueError, match="unable to verify collector file identity"):
                reconcile_lark_event_collector_route(
                    project=project,
                    config_path=collector_lower,
                    route_key="route-b",
                    chat_id="oc_alias0002",
                    event_inbox_config=inbox_b,
                    execute=execute,
                    registry_path=registry_path,
                    sync_registry_binding=True,
                    goal_id="goal-alpha",
                )
    assert collector_lower.read_bytes() == lower_before
    assert collector_hardlink.read_bytes() == hardlink_before
    assert registry_path.read_bytes() == registry_before

    # Replacing collector-hardlink.json with a distinct file copy must allow narrow alpha sync.
    collector_hardlink.unlink()
    collector_hardlink.write_bytes(hardlink_before)
    assert not os.path.samefile(collector_lower, collector_hardlink)

    result = reconcile_lark_event_collector_route(
        project=project,
        config_path=collector_lower,
        route_key="route-b",
        chat_id="oc_alias0002",
        event_inbox_config=inbox_b,
        execute=True,
        registry_path=registry_path,
        sync_registry_binding=True,
        goal_id="goal-alpha",
    )
    assert result["status"] == "applied"
    assert result["registry_binding_sync"]["updated_binding_count"] == 1
    assert collector_hardlink.read_bytes() == hardlink_before
    updated_registry = json.loads(registry_path.read_text(encoding="utf-8"))
    alpha_binding = updated_registry["goals"][0]["control_plane"]["lark_event_inboxes"]["agent-alpha"]
    beta_binding = updated_registry["goals"][1]["control_plane"]["lark_event_inboxes"]["agent-beta"]
    assert alpha_binding["config_digest"] == local_private_config_digest(
        project=project,
        config_path=lower_rel,
    )
    assert alpha_binding["config_digest"] != digest_lower
    assert beta_binding["config_digest"] == digest_hardlink

    # On native case-insensitive filesystems, Collector.json resolves to collector.json without os.link.
    native_case_alias = collector_lower.parent / "Collector.json"
    if native_case_alias.exists() and os.path.samefile(collector_lower, native_case_alias):
        native_rel = str(native_case_alias.relative_to(project))
        alpha_digest = local_private_config_digest(project=project, config_path=lower_rel)
        assert alpha_digest is not None
        updated_registry["goals"][1]["control_plane"]["lark_event_inboxes"]["agent-beta"] = {
            "enabled": True,
            "config_path": native_rel,
            "config_digest": alpha_digest,
        }
        registry_path.write_text(json.dumps(updated_registry, indent=2), encoding="utf-8")
        inbox_c = _write_inbox(project, name="route-alias-c", chat_id="oc_alias0003")
        with pytest.raises(ValueError, match="outside the requested goal_id"):
            reconcile_lark_event_collector_route(
                project=project,
                config_path=collector_lower,
                route_key="route-c",
                chat_id="oc_alias0003",
                event_inbox_config=inbox_c,
                execute=True,
                registry_path=registry_path,
                sync_registry_binding=True,
                goal_id="goal-alpha",
            )


def test_routed_selection_batches_complete_routes_without_disclosing_messages(monkeypatch):
    from loopx.extensions.lark import routed_inbox

    invoke = routed_inbox.invoke_ts_module_export
    sizes = []

    def record(module, export, payload):
        assert set(payload) == {"rows", "limit"}
        assert all(
            type(rank) is int and (route is None or type(route) is int) and type(allowed) is bool
            and (facts is None or (len(facts) == 3 and all(type(flag) is bool for flag in facts)))
            for rank, route, allowed, facts in payload["rows"]
        )
        assert len(json.dumps(payload).encode()) < 1_000_000
        sizes.append(len(payload["rows"]))
        return invoke(module, export, payload)

    monkeypatch.setattr(routed_inbox, "invoke_ts_module_export", record)
    select = routed_inbox._select_bounded_routed_items
    primary = [{"message_id": "om_primary", "create_time": "2"}]
    assert select(primary, [], limit=0) == primary
    assert sizes == []
    observed = [
        {"route_key": f"route-{i}", "create_time": "0", "message_id": f"om_{j:03}", "content": "private"}
        for i in range(201) for j in range(100)
    ]
    observed[-1]["outbound_reply_allowed"] = True
    for item in observed:
        item["joined_chat_speak_policy"] = "observe_only"
    selected = select(primary, [
        (item, None if item.get("outbound_reply_allowed") else (False, False, False))
        for item in observed
    ], limit=4)
    assert selected[0]["reply_guidance"]["speak_request_allowed"] is False
    assert "reply_guidance" not in observed[1]
    assert selected == [observed[0], observed[100], observed[-1], primary[0]]
    assert len(sizes) == 2


def test_event_drain_urgency_ranks_explicit_mentions_above_direct_replies_and_human_sidetalk():
    from loopx.extensions.lark.event_inbox import event_drain_urgency

    explicit_mention = {
        "addressed_to_bot": True,
        "reply_to_bot": True,
        "reply_context_verified": True,
        "provider_mention_count": 1,
        "target_mention_count": 1,
    }
    direct_reply = {
        "addressed_to_bot": True,
        "reply_to_bot": True,
        "reply_context_verified": True,
        "provider_mention_count": 0,
        "target_mention_count": 0,
    }
    human_sidetalk_in_bot_thread = {
        "addressed_to_bot": True,
        "reply_to_bot": True,
        "reply_context_verified": True,
        "provider_mention_count": 1,
        "target_mention_count": 0,
    }
    ambient = {
        "addressed_to_bot": False,
        "reply_to_bot": False,
        "provider_mention_count": 0,
        "target_mention_count": 0,
    }
    historical = {
        "addressed_to_bot": True,
        "target_mention_count": 1,
        "historical_context_only": True,
    }

    assert event_drain_urgency(explicit_mention) == 2
    assert event_drain_urgency(direct_reply) == 1
    assert event_drain_urgency(human_sidetalk_in_bot_thread) == 0
    assert event_drain_urgency(ambient) == 0
    assert event_drain_urgency(historical) == 0


def test_single_inbox_drain_surfaces_explicit_mention_past_cached_ambient_backlog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from loopx.extensions.lark import event_inbox
    from loopx.extensions.lark.inbox_index import CaptureFiles

    project = tmp_path / "project"
    project.mkdir()
    cfg_rel = _write_inbox(project, name="backlog-route", chat_id="oc_backlog001")
    cfg_path = project / cfg_rel
    cfg_payload = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_payload["material_review"] = {"enabled": True, "drain_limit": 20}
    cfg_path.write_text(json.dumps(cfg_payload), encoding="utf-8")
    loaded = event_inbox.load_lark_event_inbox_config(project=project, config_path=cfg_rel)
    inbox_dir = Path(loaded["inbox_path"])
    inbox_dir.mkdir(parents=True, exist_ok=True)
    (inbox_dir / ".state").mkdir(exist_ok=True)

    cache_writer = CaptureFiles(inbox_dir, Path(loaded["config_file_path"]))
    for index in range(110):
        mid = f"om_ambient_{index:04d}"
        payload = {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": mid,
            "message_id": mid,
            "route_key": "backlog-route",
            "create_time": f"{1700000000000 + index}",
            "content": f"ambient chatter {index}",
            "attachment_count": 0,
            "sender_type": "user",
            "addressed_to_bot": False,
            "reply_to_bot": False,
            "provider_mention_count": 0,
            "target_mention_count": 0,
        }
        target = inbox_dir / f"{mid}.json"
        target.write_text(json.dumps(payload), encoding="utf-8")
        cache_writer.record_write(target, payload)

    urgent_id = "om_urgent_mention"
    urgent_payload = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": urgent_id,
        "message_id": urgent_id,
        "route_key": "backlog-route",
        "create_time": "1700000999999",
        "content": "@Bot please check this thread",
        "attachment_count": 0,
        "sender_type": "user",
        "addressed_to_bot": True,
        "reply_to_bot": True,
        "reply_context_verified": True,
        "provider_mention_count": 1,
        "target_mention_count": 1,
    }
    urgent_path = inbox_dir / f"{urgent_id}.json"
    urgent_path.write_text(json.dumps(urgent_payload), encoding="utf-8")
    cache_writer.record_write(urgent_path, urgent_payload)
    cache_writer.save()

    read_paths: list[str] = []
    real_reader = event_inbox._event_from_file

    def tracked_reader(path: Path):
        read_paths.append(path.name)
        return real_reader(path)

    monkeypatch.setattr(event_inbox, "_event_from_file", tracked_reader)
    drained = event_inbox.inspect_loaded_inbox(loaded, limit=5)
    assert drained["pending_count"] == 111
    assert drained["returned_count"] == 5
    assert drained["items"][0]["message_id"] == urgent_id
    assert [row["message_id"] for row in drained["items"][1:]] == [
        "om_ambient_0000", "om_ambient_0001", "om_ambient_0002", "om_ambient_0003",
    ]
    # Only the 1 uncached urgent event plus 4 ambient items filling limit=5 were decoded.
    assert len(read_paths) == 5

    # material_only=True continues to exclude explicit bot mentions.
    material = event_inbox.inspect_loaded_inbox(loaded, limit=3, material_only=True)
    assert [row["message_id"] for row in material["items"]] == [
        "om_ambient_0000", "om_ambient_0001", "om_ambient_0002",
    ]


def test_routed_drain_prioritizes_explicit_mention_across_routes_and_joined_chats():
    from loopx.extensions.lark import routed_inbox

    select = routed_inbox._select_bounded_routed_items
    static_items = [
        {
            "route_key": "route-old-chatter",
            "message_id": f"om_old_{idx:02d}",
            "create_time": f"{100 + idx}",
            "addressed_to_bot": False,
            "reply_to_bot": False,
        }
        for idx in range(25)
    ] + [
        {
            "route_key": "route-human-thread",
            "message_id": "om_sidetalk",
            "create_time": "200",
            "addressed_to_bot": True,
            "reply_to_bot": True,
            "reply_context_verified": True,
            "provider_mention_count": 1,
            "target_mention_count": 0,
        },
        {
            "route_key": "route-direct-reply",
            "message_id": "om_direct_reply",
            "create_time": "300",
            "addressed_to_bot": True,
            "reply_to_bot": True,
            "reply_context_verified": True,
            "provider_mention_count": 0,
            "target_mention_count": 0,
        },
        {
            "route_key": "route-explicit-mention",
            "message_id": "om_explicit_mention",
            "create_time": "400",
            "addressed_to_bot": True,
            "reply_to_bot": True,
            "reply_context_verified": True,
            "provider_mention_count": 1,
            "target_mention_count": 1,
        },
    ]
    joined_alert = {
        "route_key": "joined-alert",
        "message_id": "om_alert_00",
        "create_time": "050",
        "addressed_to_bot": False,
        "reply_to_bot": False,
        "outbound_reply_allowed": False,
        "joined_chat_speak_policy": "read_only_alert",
    }

    selected_static_only = select(static_items, [], limit=3)
    assert [item["message_id"] for item in selected_static_only] == [
        "om_explicit_mention", "om_direct_reply", "om_old_00",
    ]

    selected_with_joined = select(static_items, [(joined_alert, (True, False, False))], limit=3)
    assert [item["message_id"] for item in selected_with_joined] == [
        "om_explicit_mention", "om_direct_reply", "om_old_00",
    ]


@pytest.mark.parametrize("context_flag", ["bot_loop_guarded", "worker_co_addressed"])
def test_context_only_degraded_mentions_cannot_displace_live_mention_in_routed_or_single_drain(
    tmp_path: Path, context_flag: str,
):
    from loopx.extensions.lark import event_inbox, routed_inbox

    degraded_route_items = [
        {
            "route_key": "route-degraded-context",
            "message_id": f"om_ctx_{idx:02d}",
            "create_time": f"{1000 + idx}",
            "addressed_to_bot": False,
            "reply_to_bot": False,
            "provider_mention_count": 1,
            "target_mention_count": 1,
            context_flag: True,
        }
        for idx in range(20)
    ]
    live_mention = {
        "route_key": "route-live-mention",
        "message_id": "om_live_mention",
        "create_time": "2000",
        "addressed_to_bot": True,
        "addressing_source": "provider_mention",
        "reply_to_bot": False,
        "provider_mention_count": 1,
        "target_mention_count": 1,
    }

    for row in degraded_route_items:
        assert event_inbox.event_drain_urgency(row) == 0
    assert event_inbox.event_drain_urgency(live_mention) == 2

    selected = routed_inbox._select_bounded_routed_items(
        [*degraded_route_items, live_mention], [], limit=20,
    )
    assert len(selected) == 20
    assert selected[0]["message_id"] == "om_live_mention"
    assert selected[1]["message_id"] == "om_ctx_00"

    # Single-inbox read and material_only=True behavior remain consistent.
    project = tmp_path / "project"
    project.mkdir()
    cfg_rel = _write_inbox(project, name="ctx-guard-route", chat_id="oc_ctxguard01")
    cfg_path = project / cfg_rel
    cfg_payload = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_payload["material_review"] = {"enabled": True, "drain_limit": 20}
    cfg_path.write_text(json.dumps(cfg_payload), encoding="utf-8")
    loaded = event_inbox.load_lark_event_inbox_config(project=project, config_path=cfg_rel)
    inbox_dir = Path(loaded["inbox_path"])
    inbox_dir.mkdir(parents=True, exist_ok=True)
    (inbox_dir / ".state").mkdir(exist_ok=True)
    for idx, row in enumerate(degraded_route_items):
        payload = {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": row["message_id"],
            "message_id": row["message_id"],
            "route_key": "ctx-guard-route",
            "create_time": row["create_time"],
            "content": f"degraded context {idx}",
            "attachment_count": 0,
            "sender_type": "user",
            "addressed_to_bot": False,
            "reply_to_bot": False,
            "provider_mention_count": 1,
            "target_mention_count": 1,
            context_flag: True,
        }
        (inbox_dir / f"{row['message_id']}.json").write_text(json.dumps(payload), encoding="utf-8")
    live_payload = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "om_live_mention",
        "message_id": "om_live_mention",
        "route_key": "ctx-guard-route",
        "create_time": "2000",
        "content": "@bot live request",
        "attachment_count": 0,
        "sender_type": "user",
        "addressed_to_bot": True,
        "addressing_source": "provider_mention",
        "reply_to_bot": False,
        "provider_mention_count": 1,
        "target_mention_count": 1,
    }
    (inbox_dir / "om_live_mention.json").write_text(json.dumps(live_payload), encoding="utf-8")

    drained = event_inbox.inspect_loaded_inbox(loaded, limit=20)
    assert drained["returned_count"] == 20
    assert drained["items"][0]["message_id"] == "om_live_mention"
    assert drained["items"][1]["message_id"] == "om_ctx_00"

    material = event_inbox.inspect_loaded_inbox(loaded, limit=20, material_only=True)
    assert material["returned_count"] == 20
    assert [item["message_id"] for item in material["items"]] == [
        f"om_ctx_{idx:02d}" for idx in range(20)
    ]


def test_legacy_text_mention_outranks_verified_replies_in_single_and_routed_drain(tmp_path: Path):
    from loopx.extensions.lark import event_inbox, routed_inbox

    project = tmp_path / "project"
    project.mkdir()
    cfg_rel = _write_inbox(project, name="legacy-mention-route", chat_id="oc_legacymention01")
    cfg_path = project / cfg_rel
    cfg_payload = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_payload["capture_scope"] = "addressed_only"
    cfg_path.write_text(json.dumps(cfg_payload), encoding="utf-8")

    ingested_events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": f"ev_reply_{idx:02d}",
            "message_id": f"om_reply_{idx:02d}",
            "chat_id": "oc_legacymention01",
            "parent_id": "om_bot_root",
            "reply_context_verified": True,
            "reply_to_bot": True,
            "create_time": f"{1700000000000 + idx}",
            "content": f"follow-up reply {idx}",
            "sender_type": "user",
            "sender_id": "ou_sender_1",
        }
        for idx in range(20)
    ] + [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "ev_legacy_mention",
            "message_id": "om_legacy_mention",
            "chat_id": "oc_legacymention01",
            "create_time": "1700000099999",
            "content": "@Shared Context Bot please check",
            "sender_type": "user",
            "sender_id": "ou_sender_1",
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "ev_negative_not_mentioned",
            "message_id": "om_negative_not_mentioned",
            "chat_id": "oc_legacymention01",
            "create_time": "1700000099998",
            "content": "regular message",
            "mentioned": False,
            "sender_type": "user",
            "sender_id": "ou_sender_1",
        },
    ]

    receipt = event_inbox.ingest_lark_event_inbox(
        project=project,
        config_path=cfg_rel,
        events=ingested_events,
        execute=True,
    )
    assert receipt["ok"] is True

    full = event_inbox.inspect_lark_event_inbox(project=project, config_path=cfg_rel, limit=25)
    by_id = {item["message_id"]: item for item in full["items"]}
    negative_item = by_id["om_negative_not_mentioned"]
    assert negative_item["addressed_to_bot"] is False
    assert event_inbox.event_drain_urgency(negative_item) == 0
    legacy_item = by_id["om_legacy_mention"]
    assert legacy_item["addressed_to_bot"] is True
    assert legacy_item["addressing_source"] == "legacy_text"
    assert event_inbox.event_drain_urgency(legacy_item) == 2
    assert event_inbox.event_drain_urgency(by_id["om_reply_00"]) == 1

    bounded = event_inbox.inspect_lark_event_inbox(project=project, config_path=cfg_rel, limit=20)
    assert bounded["returned_count"] == 20
    assert bounded["items"][0]["message_id"] == "om_legacy_mention"
    assert bounded["items"][1]["message_id"] == "om_reply_00"
    assert all(item["message_id"] != "om_negative_not_mentioned" for item in bounded["items"])

    routed_items = [
        {**by_id[f"om_reply_{idx:02d}"], "route_key": "route-replies"}
        for idx in range(20)
    ] + [{**legacy_item, "route_key": "route-legacy-mention"}]
    selected = routed_inbox._select_bounded_routed_items(routed_items, [], limit=20)
    assert len(selected) == 20
    assert selected[0]["message_id"] == "om_legacy_mention"
    assert selected[1]["message_id"] == "om_reply_00"
