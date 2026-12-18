"""End-to-end tests for TypeScript extension runtime contracts and @loopx/lark Strangler-Fig slice."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from typing import Any

import pytest

from loopx.extensions.entrypoint_surface import (
    EntrypointKind,
    resolve_declared_entrypoints,
)
from loopx.extensions.hook_adapters import discover_extension_hook_adapters
from loopx.extensions.lark import outbound, periodic_report_request, provider
from loopx.extensions.lark.outbound import (
    LarkOutboundTextError,
    lark_provider_preview_matches_outbound,
    lark_readback_matches_outbound,
    normalize_lark_outbound_text,
    safe_lark_plain_text_fallback,
    split_lark_outbound_text,
)
from loopx.extensions.manifest import load_extension_manifest
from loopx.extensions.presentation import publish_extension_projection
from loopx.extensions.runtime import (
    EXTENSION_DOCTOR_NOT_READY_STATUS,
    doctor_installed_extension,
    install_extension,
    run_standalone_extension,
)
from loopx.extensions.ts_runtime import (
    TsExtensionRuntimeUnavailableError,
    call_ts_extension_host,
    invoke_ts_module_export,
)


def _write_ts_demo_extension(
    ext_root: Path,
    *,
    standalone: bool = True,
    greeting: str = "hello-v1",
) -> Path:
    src_dir = ext_root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "shared.ts").write_text(
        textwrap.dedent(
            f"""\
            export const GREETING = {json.dumps(greeting)};
            """
        ),
        encoding="utf-8",
    )
    (src_dir / "provider.ts").write_text(
        textwrap.dedent(
            """\
            import { GREETING } from "./shared.ts";

            export function doctor(): { ok: true; pid: number; greeting: string } {
              return { ok: true, pid: process.pid, greeting: GREETING };
            }

            export function runStandalone(request: Record<string, unknown>): Record<string, unknown> {
              if (request.mode === "projection") {
                return {
                  ok: true,
                  pid: process.pid,
                  presentation_projection: {
                    schema_version: "extension_presentation_projection_v0",
                    surface_id: "ts-demo-surface",
                    goal_id: "goal-alpha",
                    generated_at: "2026-12-19T00:00:00Z",
                    review_due_at: null,
                    lineage: {
                      source_id: "src-1",
                      version: 1,
                      row_lifecycle: "active",
                      supersedes: [],
                      superseded_by: null,
                    },
                    view_schema: "ts_demo_surface_v0",
                    view: request.view ?? { headline: GREETING, count: 2 },
                  },
                };
              }
              return { ok: true, pid: process.pid, greeting: GREETING, echo: request };
            }
            """
        ),
        encoding="utf-8",
    )
    (src_dir / "hooks.ts").write_text(
        textwrap.dedent(
            """\
            import { GREETING } from "./shared.ts";

            export function buildDemoHookAdapter(
              context: Record<string, unknown>,
            ): Record<string, (kwargs: Record<string, unknown>) => unknown> {
              return {
                "periodic_report.request.bind_source": (kwargs: Record<string, unknown>) => ({
                  ok: true,
                  pid: process.pid,
                  greeting: GREETING,
                  goal_id: context.goal_id,
                  source_ref: kwargs.source_ref,
                }),
              };
            }
            """
        ),
        encoding="utf-8",
    )
    (src_dir / "views.ts").write_text(
        textwrap.dedent(
            """\
            import { GREETING } from "./shared.ts";

            export function validateDemoView(value: unknown): Record<string, unknown> {
              if (typeof value !== "object" || value === null || Array.isArray(value)) {
                throw new Error("view must be an object");
              }
              const rec = value as Record<string, unknown>;
              if (typeof rec.headline !== "string" || !rec.headline.trim()) {
                throw new Error("headline is required");
              }
              if (typeof rec.count !== "number" || rec.count < 0) {
                throw new Error("count must be non-negative");
              }
              return { headline: rec.headline.trim(), count: rec.count, tag: GREETING };
            }
            """
        ),
        encoding="utf-8",
    )
    permissions = "[]" if standalone else '["demo.inbox.read"]'
    req_perms = "[]" if standalone else '["demo.inbox.read"]'
    manifest_path = ext_root / "extension.toml"
    manifest_path.write_text(
        textwrap.dedent(
            f"""\
            schema_version = "loopx_extension_manifest_v0"
            id = "ts-demo-provider"
            version = "0.1.0"
            requires_loopx_api = ">=1,<2"
            permissions = {permissions}

            [runtime]
            protocol = "ts_demo_lifecycle_v0"
            ts_module = "src/provider.ts"
            args = []
            doctor_args = ["--doctor"]
            required_permissions = []
            timeout_seconds = 30

            [[hook_adapters]]
            id = "ts-demo-hook"
            capability_id = "periodic-report"
            target_hook_id = "periodic_report.request"
            phase = "capability_action"
            factory = "ts:src/hooks.ts:buildDemoHookAdapter"
            required_permissions = {req_perms}
            ports = ["periodic_report.request.bind_source"]

            [[presentation_surfaces]]
            id = "ts-demo-surface"
            kind = "decision_research_dashboard"
            title = "TS Demo Surface"
            view_schema = "ts_demo_surface_v0"
            view_validator = "ts:src/views.ts:validateDemoView"
            visibility = "public-safe"
            empty_state_title = "No TS demo projection"
            empty_state_detail = "Publish a validated TypeScript projection."
            """
        ),
        encoding="utf-8",
    )
    return manifest_path


def test_manifest_accepts_ts_runtime_hooks_and_views_and_rejects_traversal(
    tmp_path: Path,
) -> None:
    manifest_path = _write_ts_demo_extension(tmp_path / "ext")
    loaded = load_extension_manifest(manifest_path)
    assert loaded["runtime"]["ts_module"] == "src/provider.ts"
    assert loaded["hook_adapters"][0]["factory"] == "ts:src/hooks.ts:buildDemoHookAdapter"
    assert (
        loaded["presentation_surfaces"][0]["view_validator"]
        == "ts:src/views.ts:validateDemoView"
    )

    bad_traversal = tmp_path / "bad_traversal.toml"
    bad_traversal.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            'ts_module = "src/provider.ts"',
            'ts_module = "../escape.ts"',
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="traversal"):
        load_extension_manifest(bad_traversal)

    bad_dual_runtime = tmp_path / "bad_dual.toml"
    bad_dual_runtime.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            'ts_module = "src/provider.ts"',
            'ts_module = "src/provider.ts"\npython_module = "loopx.extensions.lark.provider"',
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="requires exactly one of"):
        load_extension_manifest(bad_dual_runtime)


def test_entrypoint_surface_resolves_and_guards_typescript_declarations(
    tmp_path: Path,
) -> None:
    ext_dir = tmp_path / "packages" / "ts-demo-provider"
    _write_ts_demo_extension(ext_dir)
    report = resolve_declared_entrypoints(tmp_path)
    assert report.ok is True, [item.as_dict(tmp_path) for item in report.unresolved]
    kinds = {item.kind for item in report.entrypoints}
    assert EntrypointKind.TS_MODULE in kinds
    assert EntrypointKind.HOOK_FACTORY in kinds
    assert EntrypointKind.VIEW_VALIDATOR in kinds

    (ext_dir / "src" / "hooks.ts").write_text(
        "export function renamedFactory() { return {}; }\n",
        encoding="utf-8",
    )
    broken = resolve_declared_entrypoints(tmp_path)
    assert broken.ok is False
    assert len(broken.unresolved) == 1
    assert broken.unresolved[0].kind is EntrypointKind.HOOK_FACTORY


def test_ts_extension_lifecycle_reuses_persistent_worker_and_invalidates_on_dep_edit(
    tmp_path: Path,
) -> None:
    ext_dir = tmp_path / "ext"
    manifest_path = _write_ts_demo_extension(ext_dir, standalone=True, greeting="alpha-v1")
    state_file = tmp_path / "runtime" / "extensions" / "state.json"

    ping = call_ts_extension_host("ping", {})
    assert ping["ok"] is True
    persistent_pid = ping["pid"]

    installed = install_extension(manifest_path, state_file=state_file, execute=True)
    doctor_info = installed["doctor"]
    assert isinstance(doctor_info, dict) and doctor_info["verified"] is True

    # 1. Standalone TS execution reuses the exact same persistent Node worker PID.
    run_receipt = run_standalone_extension(
        "ts-demo-provider",
        state_file=state_file,
        request={"schema_version": "demo_req_v0", "hello": "world"},
        execute=True,
    )
    assert run_receipt["ok"] is True
    first_result = run_receipt["provider_result"]
    assert isinstance(first_result, dict)
    assert first_result["pid"] == persistent_pid
    assert first_result["greeting"] == "alpha-v1"

    # 2. TS hook adapter discovery + port invocation reuse the same persistent worker PID.
    discovery = discover_extension_hook_adapters(
        state_file=state_file,
        phase="capability_action",
        capability_id="periodic-report",
        target_hook_id="periodic_report.request",
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="goal-alpha",
        agent_id="antigravity",
    )
    assert discovery.failures == ()
    assert len(discovery.ports) == 1
    port_result = discovery.ports[0].handler(source_ref="om_demo_123")
    assert port_result["ok"] is True
    assert port_result["pid"] == persistent_pid
    assert port_result["greeting"] == "alpha-v1"
    assert port_result["source_ref"] == "om_demo_123"

    # 3. TS presentation view_validator executes over the same persistent worker.
    pub_receipt = publish_extension_projection(
        "ts-demo-provider",
        "ts-demo-surface",
        state_file=state_file,
        request={"mode": "projection", "view": {"headline": "Clean TS View", "count": 5}},
        execute=True,
    )
    assert pub_receipt["ok"] is True
    assert pub_receipt["executed"] is True

    with pytest.raises(ValueError, match="count must be non-negative"):
        publish_extension_projection(
            "ts-demo-provider",
            "ts-demo-surface",
            state_file=state_file,
            request={"mode": "projection", "view": {"headline": "Bad", "count": -1}},
            execute=True,
        )

    # 4. Mutating transitive TS dependency `shared.ts` invalidates doctor identity fail-closed!
    (ext_dir / "src" / "shared.ts").write_text(
        'export const GREETING = "alpha-v2";\n',
        encoding="utf-8",
    )
    stale_discovery = discover_extension_hook_adapters(
        state_file=state_file,
        phase="capability_action",
        capability_id="periodic-report",
        target_hook_id="periodic_report.request",
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="goal-alpha",
        agent_id="antigravity",
    )
    assert stale_discovery.ports == ()
    assert len(stale_discovery.failures) == 1
    assert stale_discovery.failures[0].error_code == EXTENSION_DOCTOR_NOT_READY_STATUS

    # Re-doctoring refreshes the verified identity and recycles the persistent worker
    # once so transitive static ESM dependencies (`shared.ts`) reload cleanly!
    redoctored = doctor_installed_extension(
        "ts-demo-provider",
        state_file=state_file,
        execute=True,
    )
    assert redoctored["verified"] is True
    refreshed_run = run_standalone_extension(
        "ts-demo-provider",
        state_file=state_file,
        request={"schema_version": "demo_req_v0"},
        execute=True,
    )
    refreshed_result = refreshed_run["provider_result"]
    assert isinstance(refreshed_result, dict)
    assert refreshed_result["greeting"] == "alpha-v2"
    refreshed_pid = refreshed_result["pid"]
    second_refreshed_run = run_standalone_extension(
        "ts-demo-provider",
        state_file=state_file,
        request={"schema_version": "demo_req_v0"},
        execute=True,
    )
    second_result = second_refreshed_run["provider_result"]
    assert isinstance(second_result, dict)
    assert second_result["pid"] == refreshed_pid


def test_colocated_loopx_lark_ts_hook_and_strangler_fig_delegation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Verify bundled `loopx-lark` provider doctor invokes `@loopx/lark` over TS IPC.
    ts_calls: list[tuple[str, str]] = []
    real_invoke = invoke_ts_module_export

    def spy_invoke(
        specifier: str,
        export_name: str,
        payload: object,
        **kwargs: Any,
    ) -> Any:
        ts_calls.append((specifier, export_name))
        return real_invoke(specifier, export_name, payload, **kwargs)

    monkeypatch.setattr(outbound, "invoke_ts_module_export", spy_invoke)
    monkeypatch.setattr(periodic_report_request, "invoke_ts_module_export", spy_invoke)
    monkeypatch.setattr(provider, "invoke_ts_module_export", spy_invoke)

    provider.doctor_lark_provider()
    assert ("packages/loopx-lark/src/provider.ts", "doctorLarkTsProvider") in ts_calls

    # 2. Outbound text normalization, splitting, fallback, preview & readback run through TS.
    ts_calls.clear()
    mention_text = '<at open_id="ou_reviewer_9">Reviewer Nine</at> shipped slice'
    assert normalize_lark_outbound_text(mention_text) == mention_text
    assert len(split_lark_outbound_text("a" * 1300, limit=700)) == 2
    assert safe_lark_plain_text_fallback("hi @bob\\nok") == "hi ＠bob\nok"
    assert lark_provider_preview_matches_outbound(
        outbound_text=mention_text,
        payload={"api": [{"body": {"text": mention_text}}]},
    )
    assert lark_readback_matches_outbound(
        outbound_text=mention_text,
        message={
            "content": json.dumps({"text": "@_user_1 shipped slice"}),
            "mentions": [{"key": "@_user_1", "open_id": "ou_reviewer_9", "name": "Reviewer Nine"}],
        },
    )
    assert len(ts_calls) >= 5

    # Domain errors from TS propagate as LarkOutboundTextError without falling back.
    with pytest.raises(LarkOutboundTextError):
        normalize_lark_outbound_text("literal @bob mention")

    # 3. Periodic-report source bind & settle delegate receipt/drift checks to `@loopx/lark`.
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    msg_id = "om_ts_slice_1"
    (inbox / f"{msg_id}.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": f"evt_{msg_id}",
                "message_id": msg_id,
                "create_time": "2026-12-19T01:00:00Z",
                "content": "weekly summary request",
                "attachment_count": 0,
                "sender_type": "user",
                "addressed_to_bot": True,
                "addressing_source": "provider_mention",
                "provider_mention_count": 1,
                "target_mention_count": 1,
                "reply_context_verified": False,
                "reply_to_bot": False,
            }
        ),
        encoding="utf-8",
    )
    ctx = {
        "project": tmp_path,
        "selected_config_ref": ".loopx/inbox.json",
        "config": {"inbox_path": inbox},
        "binding_revision": "sha256:" + "d" * 64,
    }
    monkeypatch.setattr(periodic_report_request, "_resolved_request_context", lambda **_kw: ctx)
    monkeypatch.setattr(
        periodic_report_request,
        "acknowledge_lark_event_inbox",
        lambda **_kw: {
            "ok": True,
            "new_count": 1,
            "already_acknowledged_count": 0,
            "write_performed": True,
        },
    )
    ts_calls.clear()
    receipt = periodic_report_request.bind_lark_periodic_report_source(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="goal-alpha",
        agent_id="antigravity",
        source_ref=msg_id,
    )
    settled = periodic_report_request.settle_lark_periodic_report_source(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="goal-alpha",
        agent_id="antigravity",
        source_receipt=receipt,
        execute=True,
    )
    assert settled["status"] == "settled"
    assert (
        "packages/loopx-lark/src/periodic_report_source.ts",
        "periodicReportSourceRpcDispatch",
    ) in ts_calls

    # 4. Wheel-only `without_node` fallback still preserves identical domain semantics.
    def unavailable(*_args: object, **_kwargs: object) -> object:
        raise TsExtensionRuntimeUnavailableError("node unavailable in isolated wheel")

    monkeypatch.setattr(outbound, "invoke_ts_module_export", unavailable)
    monkeypatch.setattr(periodic_report_request, "invoke_ts_module_export", unavailable)
    monkeypatch.setattr(provider, "invoke_ts_module_export", unavailable)

    provider.doctor_lark_provider()
    assert normalize_lark_outbound_text(mention_text) == mention_text
    fallback_receipt = periodic_report_request.bind_lark_periodic_report_source(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="goal-alpha",
        agent_id="antigravity",
        source_ref=msg_id,
    )
    assert fallback_receipt == receipt
