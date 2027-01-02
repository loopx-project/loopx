"""End-to-end tests for TypeScript capability/provider extension runtime contracts."""

from __future__ import annotations

import json
from pathlib import Path
import textwrap

import pytest

from loopx.extensions.entrypoint_surface import EntrypointKind, resolve_declared_entrypoints
from loopx.extensions.hook_adapters import discover_extension_hook_adapters
from loopx.extensions.manifest import load_extension_manifest
from loopx.extensions.presentation import publish_extension_projection
from loopx.extensions.runtime import (
    EXTENSION_DOCTOR_NOT_READY_STATUS,
    doctor_installed_extension,
    install_extension,
    run_standalone_extension,
)
from loopx.extensions.ts_runtime import call_ts_extension_host


def _write_ts_demo_extension(ext_root: Path, *, greeting: str = "hello-v1") -> Path:
    src_dir = ext_root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "shared.ts").write_text(f"export const GREETING = {json.dumps(greeting)};\n", encoding="utf-8")
    (src_dir / "provider.ts").write_text(
        textwrap.dedent(
            """\
            import { GREETING } from "./shared.ts";
            export function doctor() { return { ok: true, pid: process.pid, greeting: GREETING }; }
            export function runStandalone(req: Record<string, unknown>): Record<string, unknown> {
              if (req.mode !== "projection") return { ok: true, pid: process.pid, greeting: GREETING, echo: req };
              return {
                ok: true, pid: process.pid,
                presentation_projection: {
                  schema_version: "extension_presentation_projection_v0",
                  surface_id: "ts-demo-surface", goal_id: "goal-alpha",
                  generated_at: "2026-12-19T00:00:00Z", review_due_at: null,
                  lineage: { source_id: "src-1", version: 1, row_lifecycle: "active", supersedes: [], superseded_by: null },
                  view_schema: "ts_demo_surface_v0", view: req.view ?? { headline: GREETING, count: 2 },
                },
              };
            }
            """
        ),
        encoding="utf-8",
    )
    (src_dir / "hooks.ts").write_text(
        'import { GREETING } from "./shared.ts";\n'
        "export const buildDemoHookAdapter = (ctx: Record<string, unknown>) => ({\n"
        '  "periodic_report.request.bind_source": (kw: Record<string, unknown>) => '
        "({ ok: true, pid: process.pid, greeting: GREETING, goal_id: ctx.goal_id, source_ref: kw.source_ref }),\n"
        "});\n",
        encoding="utf-8",
    )
    (src_dir / "views.ts").write_text(
        'import { GREETING } from "./shared.ts";\n'
        "export function validateDemoView(v: unknown): Record<string, unknown> {\n"
        '  if (typeof v !== "object" || v === null || Array.isArray(v)) throw new Error("view must be an object");\n'
        "  const r = v as Record<string, unknown>;\n"
        '  if (typeof r.headline !== "string" || !r.headline.trim()) throw new Error("headline is required");\n'
        '  if (typeof r.count !== "number" || r.count < 0) throw new Error("count must be non-negative");\n'
        "  return { headline: r.headline.trim(), count: r.count, tag: GREETING };\n"
        "}\n",
        encoding="utf-8",
    )
    manifest_path = ext_root / "extension.toml"
    manifest_path.write_text(
        textwrap.dedent(
            """\
            schema_version = "loopx_extension_manifest_v0"
            id = "ts-demo-provider"
            version = "0.1.0"
            requires_loopx_api = ">=1,<2"
            permissions = []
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
            required_permissions = []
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


def test_manifest_accepts_ts_runtime_hooks_and_views_and_rejects_traversal(tmp_path: Path) -> None:
    manifest_path = _write_ts_demo_extension(tmp_path / "ext")
    loaded = load_extension_manifest(manifest_path)
    assert loaded["runtime"]["ts_module"] == "src/provider.ts"
    assert loaded["hook_adapters"][0]["factory"] == "ts:src/hooks.ts:buildDemoHookAdapter"
    assert loaded["presentation_surfaces"][0]["view_validator"] == "ts:src/views.ts:validateDemoView"

    raw = manifest_path.read_text(encoding="utf-8")
    (tmp_path / "bad_traversal.toml").write_text(raw.replace('ts_module = "src/provider.ts"', 'ts_module = "../escape.ts"'), encoding="utf-8")
    with pytest.raises(ValueError, match="traversal"):
        load_extension_manifest(tmp_path / "bad_traversal.toml")

    (tmp_path / "bad_dual.toml").write_text(
        raw.replace('ts_module = "src/provider.ts"', 'ts_module = "src/provider.ts"\npython_module = "loopx.extensions.lark.provider"'),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="requires exactly one of"):
        load_extension_manifest(tmp_path / "bad_dual.toml")


def test_entrypoint_surface_resolves_and_guards_typescript_declarations(tmp_path: Path) -> None:
    ext_dir = tmp_path / "packages" / "ts-demo-provider"
    _write_ts_demo_extension(ext_dir)
    report = resolve_declared_entrypoints(tmp_path)
    assert report.ok is True, [item.as_dict(tmp_path) for item in report.unresolved]
    assert {EntrypointKind.TS_MODULE, EntrypointKind.HOOK_FACTORY, EntrypointKind.VIEW_VALIDATOR}.issubset({i.kind for i in report.entrypoints})

    (ext_dir / "src" / "hooks.ts").write_text("export function renamedFactory() { return {}; }\n", encoding="utf-8")
    broken = resolve_declared_entrypoints(tmp_path)
    assert broken.ok is False and len(broken.unresolved) == 1 and broken.unresolved[0].kind is EntrypointKind.HOOK_FACTORY


def test_ts_extension_lifecycle_reuses_persistent_worker_and_invalidates_on_dep_edit(tmp_path: Path) -> None:
    ext_dir = tmp_path / "ext"
    manifest_path = _write_ts_demo_extension(ext_dir, greeting="alpha-v1")
    state_file = tmp_path / "runtime" / "extensions" / "state.json"

    persistent_pid = call_ts_extension_host("ping", {})["pid"]
    installed = install_extension(manifest_path, state_file=state_file, execute=True)
    assert isinstance(installed["doctor"], dict) and installed["doctor"]["verified"] is True

    run_res = run_standalone_extension(
        "ts-demo-provider", state_file=state_file, request={"schema_version": "demo_req_v0", "hello": "world"}, execute=True
    )
    assert run_res["ok"] is True and run_res["provider_result"]["pid"] == persistent_pid and run_res["provider_result"]["greeting"] == "alpha-v1"

    hook_args = dict(
        state_file=state_file, phase="capability_action", capability_id="periodic-report",
        target_hook_id="periodic_report.request", registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime", goal_id="goal-alpha", agent_id="antigravity",
    )
    discovery = discover_extension_hook_adapters(**hook_args)
    assert discovery.failures == () and len(discovery.ports) == 1
    port_res = discovery.ports[0].handler(source_ref="om_demo_123")
    assert port_res["ok"] is True and port_res["pid"] == persistent_pid and port_res["source_ref"] == "om_demo_123"

    pub_res = publish_extension_projection(
        "ts-demo-provider", "ts-demo-surface", state_file=state_file,
        request={"mode": "projection", "view": {"headline": "Clean TS View", "count": 5}}, execute=True,
    )
    assert pub_res["ok"] is True and pub_res["executed"] is True
    with pytest.raises(ValueError, match="count must be non-negative"):
        publish_extension_projection(
            "ts-demo-provider", "ts-demo-surface", state_file=state_file,
            request={"mode": "projection", "view": {"headline": "Bad", "count": -1}}, execute=True,
        )

    (ext_dir / "src" / "shared.ts").write_text('export const GREETING = "alpha-v2";\n', encoding="utf-8")
    stale = discover_extension_hook_adapters(**hook_args)
    assert stale.ports == () and len(stale.failures) == 1 and stale.failures[0].error_code == EXTENSION_DOCTOR_NOT_READY_STATUS

    assert doctor_installed_extension("ts-demo-provider", state_file=state_file, execute=True)["verified"] is True
    refreshed = run_standalone_extension("ts-demo-provider", state_file=state_file, request={"schema_version": "demo_req_v0"}, execute=True)["provider_result"]
    assert refreshed["greeting"] == "alpha-v2"
    second = run_standalone_extension("ts-demo-provider", state_file=state_file, request={"schema_version": "demo_req_v0"}, execute=True)["provider_result"]
    assert second["pid"] == refreshed["pid"]


@pytest.mark.parametrize("export_name", ["doctor", "doctorProvider", "run", "runCli"])
@pytest.mark.parametrize("outcome", ["false", "{ok: false}", "1"])
def test_ts_doctor_refusal_cannot_install_or_retain_readiness(tmp_path, export_name, outcome):
    manifest = _write_ts_demo_extension(tmp_path / "ext")
    provider = manifest.parent / "src/provider.ts"
    marker = tmp_path / "unavailable"
    provider.write_text(
        'import {existsSync} from "node:fs";\n'
        f'export function {export_name}() {{ return existsSync({json.dumps(str(marker))}) ? {outcome} : undefined; }}\n'
        'export function runStandalone() { return {ok: true}; }\n', encoding="utf-8",
    )
    state = tmp_path / "state.json"
    marker.touch()
    with pytest.raises(ValueError, match="doctor is not ready"):
        install_extension(manifest, state_file=state, execute=True)
    assert not state.exists()
    marker.unlink()
    assert install_extension(manifest, state_file=state, execute=True)["doctor"]["verified"] is True
    marker.touch()  # The source identity is unchanged; only the dependency becomes unavailable.
    doctor = doctor_installed_extension("ts-demo-provider", state_file=state, execute=True)
    assert doctor["verified"] is False and doctor["status"] == "provider_unavailable"
    with pytest.raises(ValueError):
        run_standalone_extension("ts-demo-provider", state_file=state, request={}, execute=True)


def test_ts_module_tree_digest_includes_vendored_mjs_imports(tmp_path: Path) -> None:
    from loopx.extensions.ts_runtime import resolve_typescript_module_artifact

    vendor = tmp_path / "vendor"
    vendor.mkdir()
    entry = tmp_path / "entry.ts"
    helper = vendor / "helper.mjs"
    entry.write_text(
        'import { helper } from "./vendor/helper.mjs";\nexport const value = helper;\n',
        encoding="utf-8",
    )
    helper.write_text("export const helper = 1;\n", encoding="utf-8")

    first = resolve_typescript_module_artifact(str(entry), search_roots=[tmp_path])
    assert first is not None
    helper.write_text("export const helper = 2;\n", encoding="utf-8")
    second = resolve_typescript_module_artifact(str(entry), search_roots=[tmp_path])
    assert second is not None
    assert first.tree_sha256 != second.tree_sha256
