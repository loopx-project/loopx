from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

from loopx import doctor
from loopx.command_invocation import loopx_cli_argv
from loopx.canary.premerge import build_premerge_validation_gate, render_premerge_validation_gate_markdown
from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.machine_configuration.contract import merge_machine_configuration_namespace
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
from loopx.capabilities.machine_configuration.verify_tree_packs import (
    VERIFY_TREE_PACKS_MACHINE_SCHEMA,
    VERIFY_TREE_PACKS_NAMESPACE,
    normalize_verify_tree_packs_machine_configuration,
    collect_verify_tree_pack_doctor_diagnostics,
    project_verify_tree_packs_public,
    resolve_verify_tree_pack_statuses,
)
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _initialize_fixture_authority,
    _run_cli,
    _write_fixture,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, "verify-tree-packs-machine-config"):
        yield


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _init_git_repo(repo: Path, *, files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.name", "VerifyTree Fixture")
    _git(repo, "config", "user.email", "verify-tree@example.invalid")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "fixture")
    return _git(repo, "rev-parse", "HEAD")


def _configure_verify_tree_packs(
    registry: Path,
    runtime: Path,
    tmp_path: Path,
    packs: list[dict[str, Any]],
) -> dict[str, Any]:
    config_file = tmp_path / "verify_tree_packs.json"
    config_file.write_text(
        json.dumps(
            {
                "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
                "packs": packs,
            }
        ),
        encoding="utf-8",
    )
    args = ["--namespace", VERIFY_TREE_PACKS_NAMESPACE, "--config-json", str(config_file)]
    code, preview = _run_cli(registry, runtime, "machine-config", "preview", *args)
    assert code == 0, preview
    code, applied = _run_cli(
        registry,
        runtime,
        "machine-config",
        "apply",
        *args,
        "--expected-plan-revision",
        preview["plan_revision"],
        "--execute",
    )
    assert code == 0, applied
    return applied


@pytest.mark.parametrize(
    "bad_pack",
    [
        {"repository": "owner/repo", "local_path": "relative/pack", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "~/pack", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "/", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "/tmp/..", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "https://github.com/owner/repo", "local_path": "/tmp/pack", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "noslash", "local_path": "/tmp/pack", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "../repo", "local_path": "/tmp/pack", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "/tmp/pack", "access_mode": "write", "tiers": ["L2_private_deep"], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "/tmp/pack", "access_mode": "read_only", "tiers": [], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "/tmp/pack", "access_mode": "read_only", "tiers": ["L1_public"], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "/tmp/pack", "access_mode": "read_only", "tiers": ["L2_private_deep", "L2_private_deep"], "pack_id": "p1"},
        {"repository": "owner/repo", "local_path": "/tmp/pack", "access_mode": "read_only", "tiers": ["L2_private_deep"], "pack_id": "../escape"},
    ],
)
def test_verify_tree_packs_validation_fails_closed(bad_pack: dict[str, Any]) -> None:
    with pytest.raises((ValueError, TypeError)):
        normalize_verify_tree_packs_machine_configuration(
            {"schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA, "packs": [bad_pack]}
        )


def test_machine_config_cli_persists_privately_and_never_leaks_local_path(tmp_path: Path) -> None:
    registry = tmp_path / "absent.json"
    runtime = tmp_path / "runtime"
    secret_path = "/private/maintainer/verify-tree-checkout"

    applied = _configure_verify_tree_packs(
        registry,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "core-private",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": secret_path,
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep", "L3_held_out"],
            }
        ],
    )
    assert applied["readback_verified"] is True
    assert secret_path not in json.dumps(applied)

    store_file = runtime / "machine" / "configuration.json"
    assert store_file.is_file()
    if os.name == "posix":
        assert (store_file.stat().st_mode & 0o777) == 0o600
    assert json.loads(store_file.read_text(encoding="utf-8"))["namespaces"][
        VERIFY_TREE_PACKS_NAMESPACE
    ]["packs"][0]["local_path"] == secret_path

    code, inspected = _run_cli(registry, runtime, "machine-config", "inspect")
    assert code == 0
    assert secret_path not in json.dumps(inspected)
    public_packs = inspected["machine_configuration"]["namespaces"][VERIFY_TREE_PACKS_NAMESPACE]["packs"]
    assert public_packs == [
        {
            "pack_id": "core-private",
            "repository": "loopx-project/loopx-private-verify",
            "local_path_configured": True,
            "access_mode": "read_write_pr",
            "tiers": ["L2_private_deep", "L3_held_out"],
        }
    ]

    # Public/Dashboard updates cannot write local_path-bearing packs.
    with pytest.raises(ValueError, match="local CLI: packs"):
        merge_machine_configuration_namespace(
            None,
            namespace=VERIFY_TREE_PACKS_NAMESPACE,
            namespace_configuration={
                "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
                "packs": [
                    {
                        "pack_id": "core-private",
                        "repository": "loopx-project/loopx-private-verify",
                        "local_path": secret_path,
                        "access_mode": "read_only",
                        "tiers": ["L2_private_deep"],
                    }
                ],
            },
            registry=build_builtin_machine_configuration_registry(),
            allow_local_only=False,
        )

    projected = project_verify_tree_packs_public(
        normalize_verify_tree_packs_machine_configuration(
            {
                "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
                "packs": [
                    {
                        "pack_id": "core-private",
                        "repository": "loopx-project/loopx-private-verify",
                        "local_path": secret_path,
                        "access_mode": "read_only",
                        "tiers": ["L2_private_deep"],
                    }
                ],
            }
        )
    )
    assert secret_path not in json.dumps(projected)
    assert "local_path" not in projected["packs"][0]


def _build_v2_pack_files(
    pack_id: str,
    *,
    tier: str = "L2_private_deep",
    suite_body: str = "def test_sample():\n    assert True\n",
) -> tuple[dict[str, str], str]:
    raw_manifest = json.dumps(
        {
            "schema_version": "domain_verify_tree_pack_manifest_v2",
            "pack_id": pack_id,
            "tier": tier,
            "suite_discovery": {"dir": "suites", "pattern": "test_*.py"},
        },
        indent=2,
    ) + "\n"
    canonical_lines = [
        "domain_verify_tree_pack_manifest_v2",
        f"manifest\t{hashlib.sha256(raw_manifest.encode('utf-8')).hexdigest()}",
        f"suite\tsuites/test_sample.py\t{hashlib.sha256(suite_body.encode('utf-8')).hexdigest()}",
    ]
    digest = "sha256:" + hashlib.sha256(("\n".join(canonical_lines) + "\n").encode("utf-8")).hexdigest()
    return {
        f"packs/{pack_id}/manifest.json": raw_manifest,
        f"packs/{pack_id}/suites/test_sample.py": suite_body,
    }, digest


def test_mount_status_resolution_tracks_bindings_without_exposing_local_path(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    repo_root = tmp_path / "loopx-repo"
    pack_dir = tmp_path / "secret-external-pack"
    pack_files, manifest_sha = _build_v2_pack_files("core-private")
    pack_head = _init_git_repo(pack_dir, files=pack_files)

    registry = build_builtin_machine_configuration_registry()
    config = {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            VERIFY_TREE_PACKS_NAMESPACE: {
                "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
                "packs": [
                    {
                        "pack_id": "core-private",
                        "repository": "loopx-project/loopx-private-verify",
                        "local_path": str(pack_dir),
                        "access_mode": "read_only",
                        "tiers": ["L2_private_deep"],
                    }
                ],
            }
        },
    }
    plan = configure_machine_configuration(runtime_root=runtime, configuration=config, registry=registry)
    configure_machine_configuration(
        runtime_root=runtime,
        configuration=config,
        registry=registry,
        execute=True,
        expected_plan_revision=plan["plan_revision"],
    )

    # Without external_pack_bindings.json in repo -> mounted_unverified, still exposes live HEAD/sha256.
    unverified = resolve_verify_tree_pack_statuses(runtime, repo_root=repo_root)
    assert len(unverified) == 1
    assert unverified[0]["status"] == "mounted_unverified"
    assert unverified[0]["pinned_revision"] == pack_head
    assert unverified[0]["manifest_sha256"] == manifest_sha
    assert str(pack_dir) not in json.dumps(unverified)
    assert "local_path" not in unverified[0]

    # With matching external_pack_bindings.json -> mounted_verified.
    bindings_path = repo_root / "tests" / "verify_tree" / "external_pack_bindings.json"
    bindings_path.parent.mkdir(parents=True, exist_ok=True)
    bindings_path.write_text(
        json.dumps(
            {
                "packs": [
                    {
                        "pack_id": "core-private",
                        "repository": "loopx-project/loopx-private-verify",
                        "pinned_revision": pack_head,
                        "manifest_sha256": manifest_sha,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    verified = resolve_verify_tree_pack_statuses(runtime, repo_root=repo_root)
    assert verified[0]["status"] == "mounted_verified"
    assert str(pack_dir) not in json.dumps(verified)

    # Commit a newer suite in pack -> mismatches pinned binding -> mounted_unverified.
    (pack_dir / "packs" / "core-private" / "suites" / "test_sample.py").write_text(
        "def test_sample():\n    assert 1 == 1\n", encoding="utf-8"
    )
    _git(pack_dir, "add", ".")
    _git(pack_dir, "commit", "-m", "bump manifest")
    new_head = _git(pack_dir, "rev-parse", "HEAD")
    drifted = resolve_verify_tree_pack_statuses(runtime, repo_root=repo_root)
    assert drifted[0]["status"] == "mounted_unverified"
    assert drifted[0]["pinned_revision"] == new_head
    assert drifted[0]["manifest_sha256"] != manifest_sha


def test_quota_should_run_default_off_parity_and_delta_deduplication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEX_THREAD_ID", "vt-pack-delta-session")
    monkeypatch.delenv("CODEX_ROLLOUT_TRACE_ROOT", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider="sqlite")

    # 1. Default-off parity: unconfigured machine omits external_verify_tree_packs completely.
    base_args = [
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        "vt-dry-turn",
        "--context-delivery",
        "off",
    ]
    code, baseline_unconfigured = _run_cli(registry, runtime, *base_args, cwd=project)
    assert code == 0 and baseline_unconfigured["ok"] is True
    sources_unconfigured = baseline_unconfigured["interaction_contract"]["agent_channel"]["work_context"].get("sources", [])
    assert not any(src.get("kind") == "external_verify_tree_packs" for src in sources_unconfigured)
    dispatch_unconfigured = baseline_unconfigured.get("turn_start_capability_hook_dispatch") or {}
    assert not any(
        ctx.get("kind") == "external_verify_tree_packs"
        for ctx in (dispatch_unconfigured.get("contexts") or [])
    )
    assert not any(
        res.get("capability_id") == "verify_tree_packs"
        for res in (dispatch_unconfigured.get("results") or [])
    )

    # Even with an empty packs list, Turn admission sources and hook dispatch remain byte-identical.
    _configure_verify_tree_packs(registry, runtime, tmp_path, [])
    code, empty_packs_payload = _run_cli(registry, runtime, *base_args, cwd=project)
    assert code == 0
    assert (
        empty_packs_payload["interaction_contract"]["agent_channel"]["work_context"]
        == baseline_unconfigured["interaction_contract"]["agent_channel"]["work_context"]
    )
    assert (
        empty_packs_payload.get("turn_start_capability_hook_dispatch")
        == baseline_unconfigured.get("turn_start_capability_hook_dispatch")
    )

    # 2. Configure mounted VerifyTree pack with matching binding in project.
    pack_dir = tmp_path / "private-pack-checkout"
    pack_files, manifest_sha = _build_v2_pack_files("private-pack")
    pack_head = _init_git_repo(pack_dir, files=pack_files)
    bindings_path = project / "tests" / "verify_tree" / "external_pack_bindings.json"
    bindings_path.parent.mkdir(parents=True, exist_ok=True)
    bindings_path.write_text(
        json.dumps(
            {
                "packs": [
                    {
                        "pack_id": "private-pack",
                        "repository": "loopx-project/loopx-private-verify",
                        "pinned_revision": pack_head,
                        "manifest_sha256": manifest_sha,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    _configure_verify_tree_packs(
        registry,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "private-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep", "L3_held_out"],
            }
        ],
    )

    # Inline guard emits external_verify_tree_packs without leaking local_path.
    code, configured_payload = _run_cli(registry, runtime, *base_args, cwd=project)
    assert code == 0 and configured_payload["ok"] is True
    assert str(pack_dir) not in json.dumps(configured_payload)
    vt_sources = [
        src
        for src in configured_payload["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if src.get("kind") == "external_verify_tree_packs"
    ]
    assert len(vt_sources) == 1
    vt_content = vt_sources[0]["content"]
    assert vt_content["packs"] == [
        {
            "pack_id": "private-pack",
            "repository": "loopx-project/loopx-private-verify",
            "status": "mounted_verified",
            "access_mode": "read_write_pr",
            "tiers": ["L2_private_deep", "L3_held_out"],
            "pinned_revision": pack_head,
            "manifest_sha256": manifest_sha,
            "policy_summary": vt_content["packs"][0]["policy_summary"],
            "contribution_rule": vt_content["packs"][0]["contribution_rule"],
        }
    ]
    assert "local_path" not in vt_content["packs"][0]
    assert pack_dir.name not in json.dumps(vt_sources[0])

    # 3. Real codex-app delta delivery across Turn N -> Turn N+1.
    code, setup = _run_cli(
        registry,
        runtime,
        "quota",
        "context-config",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        cwd=project,
    )
    assert code == 0, setup
    hook_cmd = setup["native_config"]["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    event = {
        "session_id": "vt-pack-delta-session",
        "cwd": str(project),
        "hook_event_name": "SessionStart",
        "source": "startup",
    }
    subprocess.run(shlex.split(hook_cmd), input=json.dumps(event), text=True, cwd=project, check=True)

    guard_args = [
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        "vt-turn-delta",
    ]
    code, wire_full = _run_cli(registry, runtime, *guard_args, cwd=project, raw_guard=False)
    assert code == 0 and wire_full["mode"] == "full", wire_full
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    def _complete_native_read(wire: dict[str, Any]) -> dict[str, Any]:
        nav = read_context_read_reference(wire["reference_file"])[1]["navigation"]
        observed = bytearray()
        while True:
            c, page = _run_cli(
                registry,
                runtime,
                "quota",
                "context-read",
                "--capture-file",
                nav["path"],
                "--capture-sha256",
                nav["sha256"],
                "--offset",
                str(len(observed)),
                "--page-bytes",
                "4096",
                cwd=project,
            )
            assert c == 0 and page["ok"], page
            observed.extend(page["content"].encode("utf-8"))
            subprocess.run(
                shlex.split(hook_cmd),
                input=json.dumps({**event, "hook_event_name": "PostToolUse", "tool_response": json.dumps(page)}),
                text=True,
                cwd=project,
                check=True,
            )
            if page["eof"]:
                break
        return json.loads(observed.decode("utf-8"))

    full_doc = _complete_native_read(wire_full)
    assert "private-pack" in json.dumps(full_doc)
    assert str(pack_dir) not in json.dumps(full_doc)

    # Turn N+1 unchanged: delta omits external_verify_tree_packs packs.
    code, wire_delta = _run_cli(registry, runtime, *guard_args, cwd=project, raw_guard=False)
    assert code == 0 and wire_delta["mode"] == "delta", wire_delta
    delta_doc = _complete_native_read(wire_delta)
    assert str(pack_dir) not in json.dumps(delta_doc)
    assert "contribution_rule" not in json.dumps(delta_doc)

    # Change pack suite/revision on disk (without touching machine/configuration.json)
    # -> Turn N+2 delta stays in delta mode and immediately re-delivers changed status/revision/sha256.
    (pack_dir / "packs" / "private-pack" / "suites" / "test_sample.py").write_text(
        "def test_sample():\n    assert 2 == 2\n",
        encoding="utf-8",
    )
    _git(pack_dir, "add", ".")
    _git(pack_dir, "commit", "-m", "bump manifest")
    new_pack_head = _git(pack_dir, "rev-parse", "HEAD")
    code, wire_changed = _run_cli(registry, runtime, *guard_args, cwd=project, raw_guard=False)
    assert code == 0 and wire_changed["mode"] == "delta", wire_changed
    changed_doc = _complete_native_read(wire_changed)
    changed_json = json.dumps(changed_doc)
    assert "mounted_unverified" in changed_json
    assert new_pack_head in changed_json
    assert str(pack_dir) not in changed_json

    # Change access_mode in machine/configuration.json -> updates continuity generation and delivers read_only.
    _configure_verify_tree_packs(
        registry,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "private-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_only",
                "tiers": ["L2_private_deep", "L3_held_out"],
            }
        ],
    )
    code, wire_access = _run_cli(registry, runtime, *guard_args, cwd=project, raw_guard=False)
    assert code == 0 and wire_access["mode"] == "full", wire_access
    access_doc = _complete_native_read(wire_access)
    assert "read_only" in json.dumps(access_doc)
    assert str(pack_dir) not in json.dumps(access_doc)


def test_doctor_and_premerge_advisory_respect_default_off_and_private_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps({"schema_version": "0.1", "goals": [], "common_runtime_root": str(runtime)}),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    _init_git_repo(
        repo,
        files={
            "README.md": "# LoopX\n",
            "examples/README.md": "fixture\n",
            "loopx/control_plane/sample.py": "VALUE = 1\n",
            "docs/concepts/interaction-pattern-catalog.md": (
                Path(__file__).resolve().parents[2] / "docs" / "concepts" / "interaction-pattern-catalog.md"
            ).read_text(encoding="utf-8"),
        },
    )

    monkeypatch.setattr(
        doctor,
        "installed_skill_summary",
        lambda _roots: {
            "loopx-project": {
                "exists": True,
                "required_phrases": True,
                "route_conflict": False,
                "path": str(tmp_path / "loopx-project"),
            }
        },
    )
    monkeypatch.setattr(
        "loopx.control_plane.effect_runtime.collect_effect_runtime_readiness",
        lambda *, deep: {"ready": True, "status": "ready", "deep": deep},
    )
    monkeypatch.setattr(
        "loopx.control_plane.agents.host_delivery_diagnosis.collect_host_delivery_diagnosis_route",
        lambda **_kwargs: {"status": "healthy", "reason": "none", "lane_count": 0, "counts": {}, "lanes": []},
    )
    monkeypatch.setattr(
        "loopx.capabilities.decision_context.freshness.collect_capture_host_diagnostics",
        lambda _root: {"healthy": True, "host_count": 0, "unhealthy_count": 0},
    )

    # 1. Unconfigured machine: doctor stays clean/skipped, premerge has zero advisory.
    doc_unconfigured = doctor.collect_doctor(
        registry_path=registry_path,
        runtime_root_override=str(runtime),
    )
    vt_check = next(item for item in doc_unconfigured["checks"] if item["id"] == "verify_tree_packs")
    assert vt_check == {
        "id": "verify_tree_packs",
        "required": False,
        "ok": True,
        "applicable": False,
        "detail": "skipped_unmounted_public_contributor",
    }
    assert "verify_tree_packs" not in doc_unconfigured

    premerge_unconfigured = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=["loopx/control_plane/sample.py"],
        base_ref="HEAD",
        execute=False,
        runtime_root=runtime,
    )
    assert "verify_tree_pack_advisory" not in premerge_unconfigured

    # 2. Configure mounted read_only pack: doctor shows status, premerge stays silent.
    pack_dir = tmp_path / "secret-pack-checkout"
    pack_files, _ = _build_v2_pack_files("vt-pack")
    _init_git_repo(pack_dir, files=pack_files)
    _configure_verify_tree_packs(
        registry_path,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "vt-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_only",
                "tiers": ["L2_private_deep"],
            }
        ],
    )
    doc_ro = doctor.collect_doctor(
        registry_path=registry_path,
        runtime_root_override=str(runtime),
    )
    vt_ro = next(item for item in doc_ro["checks"] if item["id"] == "verify_tree_packs")
    assert vt_ro["ok"] is True and vt_ro["applicable"] is True
    assert "configured=1" in vt_ro["detail"]
    assert str(pack_dir) not in json.dumps(doc_ro)
    assert str(pack_dir) not in doctor.render_doctor_markdown(doc_ro)

    premerge_ro = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=["loopx/control_plane/sample.py"],
        base_ref="HEAD",
        execute=False,
        runtime_root=runtime,
    )
    assert "verify_tree_pack_advisory" not in premerge_ro

    # 3. Configure mounted read_write_pr pack: docs-only diff stays silent; core diff emits non-blocking advisory.
    _configure_verify_tree_packs(
        registry_path,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "vt-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep", "L3_held_out"],
            }
        ],
    )
    premerge_docs = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=["README.md"],
        base_ref="HEAD",
        execute=False,
        runtime_root=runtime,
    )
    assert "verify_tree_pack_advisory" not in premerge_docs

    premerge_core = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=["loopx/control_plane/sample.py"],
        base_ref="HEAD",
        execute=False,
        runtime_root=runtime,
    )
    assert premerge_core["ok"] is True
    advisory = premerge_core["verify_tree_pack_advisory"]
    assert advisory["blocking"] is False
    assert advisory["recommended_action"] == "consider_followup_pr_in_mounted_verify_tree_pack"
    assert advisory["matched_paths"] == ["loopx/control_plane/sample.py"]
    assert advisory["packs"][0]["pack_id"] == "vt-pack"
    assert str(pack_dir) not in json.dumps(premerge_core)
    md = render_premerge_validation_gate_markdown(premerge_core)
    assert "VerifyTree Pack Advisory" in md
    assert str(pack_dir) not in md


def test_missing_checkout_vs_mounted_unpinned_vs_verified_across_surfaces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEX_THREAD_ID", "vt-missing-vs-mounted-session")
    monkeypatch.delenv("CODEX_ROLLOUT_TRACE_ROOT", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider="sqlite")
    premerge_repo = tmp_path / "premerge-repo"
    _init_git_repo(
        premerge_repo,
        files={
            "README.md": "# Fixture\n",
            "examples/README.md": "fixture\n",
            "loopx/control_plane/sample.py": "VALUE = 1\n",
            "docs/concepts/interaction-pattern-catalog.md": (
                Path(__file__).resolve().parents[2] / "docs" / "concepts" / "interaction-pattern-catalog.md"
            ).read_text(encoding="utf-8"),
        },
    )

    monkeypatch.setattr(
        doctor,
        "installed_skill_summary",
        lambda _roots: {
            "loopx-project": {
                "exists": True,
                "required_phrases": True,
                "route_conflict": False,
                "path": str(tmp_path / "loopx-project"),
            }
        },
    )
    monkeypatch.setattr(
        "loopx.control_plane.effect_runtime.collect_effect_runtime_readiness",
        lambda *, deep: {"ready": True, "status": "ready", "deep": deep},
    )
    monkeypatch.setattr(
        "loopx.control_plane.agents.host_delivery_diagnosis.collect_host_delivery_diagnosis_route",
        lambda **_kwargs: {"status": "healthy", "reason": "none", "lane_count": 0, "counts": {}, "lanes": []},
    )
    monkeypatch.setattr(
        "loopx.capabilities.decision_context.freshness.collect_capture_host_diagnostics",
        lambda _root: {"healthy": True, "host_count": 0, "unhealthy_count": 0},
    )

    # Plan A compatibility: repo has external_pack_bindings.json without optional pins.
    bindings_path = project / "tests" / "verify_tree" / "external_pack_bindings.json"
    bindings_path.parent.mkdir(parents=True, exist_ok=True)
    bindings_path.write_text(
        json.dumps(
            {
                "packs": [
                    {
                        "pack_id": "vt-pack",
                        "repository": "loopx-project/loopx-private-verify",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    missing_dir = tmp_path / "not-yet-cloned-pack"
    assert not missing_dir.exists()
    _configure_verify_tree_packs(
        registry,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "vt-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(missing_dir),
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep", "L3_held_out"],
            }
        ],
    )

    # 1. Missing checkout: resolver, doctor, premerge, and Turn projection do not treat it as mounted.
    resolved_missing = resolve_verify_tree_pack_statuses(
        runtime,
        repo_root=project,
        include_mount_flag=True,
    )
    assert len(resolved_missing) == 1
    assert resolved_missing[0]["status"] == "missing_checkout"
    assert resolved_missing[0]["mounted"] is False
    assert resolved_missing[0]["pinned_revision"] is None
    assert resolved_missing[0]["manifest_sha256"] is None
    assert "contribution_rule" not in resolved_missing[0]
    assert "Mounted " not in json.dumps(resolved_missing)
    assert str(missing_dir) not in json.dumps(resolved_missing)

    doc_missing = doctor.collect_doctor(
        registry_path=registry,
        runtime_root_override=str(runtime),
    )
    vt_missing_check = next(item for item in doc_missing["checks"] if item["id"] == "verify_tree_packs")
    assert vt_missing_check["ok"] is True
    assert "configured=1, mounted_verified=0, mounted_unverified=0, missing_checkout=1" == vt_missing_check["detail"]
    assert str(missing_dir) not in json.dumps(doc_missing)

    premerge_missing = build_premerge_validation_gate(
        repo_root=premerge_repo,
        changed_files=["loopx/control_plane/sample.py"],
        base_ref="HEAD",
        execute=False,
        runtime_root=runtime,
    )
    assert "verify_tree_pack_advisory" not in premerge_missing

    # Start codex-app session while checkout is missing -> emits missing_checkout without mounted guidance.
    code, setup = _run_cli(
        registry,
        runtime,
        "quota",
        "context-config",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        cwd=project,
    )
    assert code == 0, setup
    hook_cmd = setup["native_config"]["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    event = {
        "session_id": "vt-missing-vs-mounted-session",
        "cwd": str(project),
        "hook_event_name": "SessionStart",
        "source": "startup",
    }
    subprocess.run(shlex.split(hook_cmd), input=json.dumps(event), text=True, cwd=project, check=True)

    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    def _read_native(wire: dict[str, Any]) -> dict[str, Any]:
        nav = read_context_read_reference(wire["reference_file"])[1]["navigation"]
        observed = bytearray()
        while True:
            c, page = _run_cli(
                registry,
                runtime,
                "quota",
                "context-read",
                "--capture-file",
                nav["path"],
                "--capture-sha256",
                nav["sha256"],
                "--offset",
                str(len(observed)),
                "--page-bytes",
                "4096",
                cwd=project,
            )
            assert c == 0 and page["ok"], page
            observed.extend(page["content"].encode("utf-8"))
            subprocess.run(
                shlex.split(hook_cmd),
                input=json.dumps({**event, "hook_event_name": "PostToolUse", "tool_response": json.dumps(page)}),
                text=True,
                cwd=project,
                check=True,
            )
            if page["eof"]:
                break
        return json.loads(observed.decode("utf-8"))

    guard_args = [
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        "vt-turn-mount-transition",
    ]
    code, wire_missing = _run_cli(registry, runtime, *guard_args, cwd=project, raw_guard=False)
    assert code == 0 and wire_missing["mode"] == "full", wire_missing
    missing_doc = _read_native(wire_missing)
    missing_json = json.dumps(missing_doc)
    assert "missing_checkout" in missing_json
    assert "Mounted read_write_pr pack" not in missing_json
    assert str(missing_dir) not in missing_json

    # 2. Clone checkout locally without pinned_revision/manifest_sha256 ->
    # delta invalidates missing_checkout -> mounted_unverified and emits mounted guidance.
    pack_files, manifest_sha = _build_v2_pack_files("vt-pack", tier="L2_private_deep")
    pack_head = _init_git_repo(missing_dir, files=pack_files)

    code, wire_cloned = _run_cli(registry, runtime, *guard_args, cwd=project, raw_guard=False)
    assert code == 0 and wire_cloned["mode"] == "delta", wire_cloned
    cloned_doc = _read_native(wire_cloned)
    cloned_json = json.dumps(cloned_doc)
    assert "mounted_unverified" in cloned_json
    assert "Mounted read_write_pr pack" in cloned_json
    assert pack_head in cloned_json
    assert str(missing_dir) not in cloned_json

    doc_unpinned = doctor.collect_doctor(
        registry_path=registry,
        runtime_root_override=str(runtime),
    )
    vt_unpinned_check = next(item for item in doc_unpinned["checks"] if item["id"] == "verify_tree_packs")
    assert "configured=1, mounted_verified=0, mounted_unverified=1" == vt_unpinned_check["detail"]

    premerge_unpinned = build_premerge_validation_gate(
        repo_root=premerge_repo,
        changed_files=["loopx/control_plane/sample.py"],
        base_ref="HEAD",
        execute=False,
        runtime_root=runtime,
    )
    assert premerge_unpinned["verify_tree_pack_advisory"]["packs"][0]["status"] == "mounted_unverified"

    # 3. Pin exact revision + manifest hash -> mounted_verified across resolver, doctor, and delta.
    bindings_path.write_text(
        json.dumps(
            {
                "packs": [
                    {
                        "pack_id": "vt-pack",
                        "repository": "loopx-project/loopx-private-verify",
                        "pinned_revision": pack_head,
                        "manifest_sha256": manifest_sha,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    code, wire_verified = _run_cli(registry, runtime, *guard_args, cwd=project, raw_guard=False)
    assert code == 0 and wire_verified["mode"] == "delta", wire_verified
    verified_doc = _read_native(wire_verified)
    assert "mounted_verified" in json.dumps(verified_doc)
    vt_verified_check, vt_verified_packs = collect_verify_tree_pack_doctor_diagnostics(
        runtime,
        repo_root=project,
    )
    assert vt_verified_check["ok"] is True
    assert "configured=1, mounted_verified=1, mounted_unverified=0" == vt_verified_check["detail"]
    assert vt_verified_packs is not None and vt_verified_packs[0]["status"] == "mounted_verified"
    assert str(missing_dir) not in json.dumps(vt_verified_packs)


def test_canary_premerge_cli_fails_open_on_corrupt_registry_for_optional_advisory(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(
        repo,
        files={
            "README.md": "# LoopX\n",
            "examples/README.md": "fixture\n",
            "loopx/control_plane/quota.py": "VALUE = 1\n",
            "docs/concepts/interaction-pattern-catalog.md": (
                Path(__file__).resolve().parents[2] / "docs" / "concepts" / "interaction-pattern-catalog.md"
            ).read_text(encoding="utf-8"),
        },
    )
    runtime = tmp_path / "runtime"
    seed_registry = tmp_path / "seed_registry.json"
    seed_registry.write_text(
        json.dumps({"schema_version": "0.1", "goals": [], "common_runtime_root": str(runtime)}),
        encoding="utf-8",
    )
    pack_dir = tmp_path / "mounted-pack"
    pack_files, _ = _build_v2_pack_files("vt-pack")
    _init_git_repo(pack_dir, files=pack_files)
    _configure_verify_tree_packs(
        seed_registry,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "vt-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep"],
            }
        ],
    )

    corrupt_registry = tmp_path / "corrupt_registry.json"
    corrupt_registry.write_text("{broken-registry-json", encoding="utf-8")

    # Explicit valid --runtime-root + corrupt --registry exits 0, outputs JSON, and keeps advisory.
    completed = subprocess.run(
        [
            *loopx_cli_argv(),
            "--registry",
            str(corrupt_registry),
            "--runtime-root",
            str(runtime),
            "canary",
            "premerge",
            "--changed-file",
            "loopx/control_plane/quota.py",
            "--no-execute",
            "--format",
            "json",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["verify_tree_pack_advisory"]["packs"][0]["pack_id"] == "vt-pack"
    assert str(pack_dir) not in completed.stdout

    # Without --runtime-root, broken --registry still fails open for optional advisory and exits 0.
    completed_no_rt = subprocess.run(
        [
            *loopx_cli_argv(),
            "--registry",
            str(corrupt_registry),
            "canary",
            "premerge",
            "--changed-file",
            "loopx/control_plane/quota.py",
            "--no-execute",
            "--format",
            "json",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed_no_rt.returncode == 0, completed_no_rt.stderr
    payload_no_rt = json.loads(completed_no_rt.stdout)
    assert isinstance(payload_no_rt.get("gate"), dict)


def test_canary_premerge_cli_preserves_registry_relative_runtime_root_from_other_cwd(
    tmp_path: Path,
) -> None:
    other_cwd = tmp_path / "other-worktree"
    _init_git_repo(
        other_cwd,
        files={
            "README.md": "# Other Worktree\n",
            "examples/README.md": "fixture\n",
            "loopx/control_plane/quota.py": "VALUE = 1\n",
            "docs/concepts/interaction-pattern-catalog.md": (
                Path(__file__).resolve().parents[2] / "docs" / "concepts" / "interaction-pattern-catalog.md"
            ).read_text(encoding="utf-8"),
        },
    )

    owner_root = tmp_path / "owner-repo"
    valid_registry = owner_root / ".loopx" / "registry.json"
    valid_registry.parent.mkdir(parents=True, exist_ok=True)
    rel_runtime = "relative-runtime"
    abs_runtime = owner_root / rel_runtime
    valid_registry.write_text(
        json.dumps({"schema_version": "0.1", "goals": [], "common_runtime_root": rel_runtime}),
        encoding="utf-8",
    )

    pack_dir = tmp_path / "mounted-pack"
    pack_files, _ = _build_v2_pack_files("vt-pack")
    _init_git_repo(pack_dir, files=pack_files)
    _configure_verify_tree_packs(
        valid_registry,
        abs_runtime,
        tmp_path,
        [
            {
                "pack_id": "vt-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep"],
            }
        ],
    )

    def _run_premerge(reg: Path, rt_arg: str) -> dict[str, Any]:
        completed = subprocess.run(
            [
                *loopx_cli_argv(),
                "--registry",
                str(reg),
                "--runtime-root",
                rt_arg,
                "canary",
                "premerge",
                "--changed-file",
                "loopx/control_plane/quota.py",
                "--no-execute",
                "--format",
                "json",
            ],
            cwd=other_cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        assert str(pack_dir) not in completed.stdout
        return json.loads(completed.stdout)

    payload_abs = _run_premerge(valid_registry, str(abs_runtime))
    payload_rel = _run_premerge(valid_registry, rel_runtime)

    advisory_abs = payload_abs["verify_tree_pack_advisory"]
    advisory_rel = payload_rel["verify_tree_pack_advisory"]
    assert advisory_abs["packs"][0]["status"] == "mounted_unverified"
    assert advisory_rel == advisory_abs

    # Corrupt registry + relative --runtime-root still resolves relative to registry_project_root.
    corrupt_registry = owner_root / ".loopx" / "corrupt-registry.json"
    corrupt_registry.write_text("{corrupt-registry-json", encoding="utf-8")
    payload_corrupt_rel = _run_premerge(corrupt_registry, rel_runtime)
    assert payload_corrupt_rel["verify_tree_pack_advisory"] == advisory_abs

    # Trailing whitespace in explicit --runtime-root (both absolute and registry-relative)
    # must be preserved verbatim under both valid and corrupt registries.
    trailing_rel = "runtime-root "
    trailing_abs = owner_root / trailing_rel
    _configure_verify_tree_packs(
        valid_registry,
        trailing_abs,
        tmp_path,
        [
            {
                "pack_id": "vt-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep"],
            }
        ],
    )
    payload_trailing_abs = _run_premerge(valid_registry, str(trailing_abs))
    payload_trailing_rel = _run_premerge(valid_registry, trailing_rel)
    payload_trailing_corrupt_abs = _run_premerge(corrupt_registry, str(trailing_abs))
    payload_trailing_corrupt_rel = _run_premerge(corrupt_registry, trailing_rel)
    for trailing_payload in (
        payload_trailing_abs,
        payload_trailing_rel,
        payload_trailing_corrupt_abs,
        payload_trailing_corrupt_rel,
    ):
        assert trailing_payload["verify_tree_pack_advisory"] == advisory_abs


def test_v2_directory_discovery_canonical_digest_pin_and_mutation(tmp_path: Path) -> None:
    project, runtime, registry = _write_fixture(tmp_path)
    pack_dir = tmp_path / "v2-pack"
    manifest_obj = {
        "schema_version": "domain_verify_tree_pack_manifest_v2",
        "pack_id": "vt-pack",
        "tier": "L2_private_deep",
        "suite_discovery": {"dir": "suites", "pattern": "test_*.py"},
    }
    raw_manifest = json.dumps(manifest_obj, indent=2) + "\n"
    suite_path_rel = "packs/vt-pack/suites/test_v2_sample.py"
    helper_path_rel = "packs/vt-pack/suites/_v2_helper.py"
    suite_bytes = b"def test_ok():\n    assert True\n"
    helper_bytes = b"HELPER = 1\n"
    pack_head = _init_git_repo(
        pack_dir,
        files={
            "packs/vt-pack/manifest.json": raw_manifest,
            suite_path_rel: suite_bytes.decode("utf-8"),
            helper_path_rel: helper_bytes.decode("utf-8"),
        },
    )
    canonical_lines = [
        "domain_verify_tree_pack_manifest_v2",
        f"manifest\t{hashlib.sha256(raw_manifest.encode('utf-8')).hexdigest()}",
        f"suite\tsuites/test_v2_sample.py\t{hashlib.sha256(suite_bytes).hexdigest()}",
        f"helper\tsuites/_v2_helper.py\t{hashlib.sha256(helper_bytes).hexdigest()}",
    ]
    expected_sha = "sha256:" + hashlib.sha256(
        ("\n".join(canonical_lines) + "\n").encode("utf-8")
    ).hexdigest()

    bindings_path = project / "tests" / "verify_tree" / "external_pack_bindings.json"
    bindings_path.parent.mkdir(parents=True, exist_ok=True)
    bindings_path.write_text(
        json.dumps(
            {
                "packs": [
                    {
                        "pack_id": "vt-pack",
                        "repository": "loopx-project/loopx-private-verify",
                        "pinned_revision": pack_head,
                        "manifest_sha256": expected_sha,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    _configure_verify_tree_packs(
        registry,
        runtime,
        tmp_path,
        [
            {
                "pack_id": "vt-pack",
                "repository": "loopx-project/loopx-private-verify",
                "local_path": str(pack_dir),
                "access_mode": "read_write_pr",
                "tiers": ["L2_private_deep"],
            }
        ],
    )

    verified = resolve_verify_tree_pack_statuses(runtime, repo_root=project)
    assert len(verified) == 1
    assert verified[0]["status"] == "mounted_verified"
    assert verified[0]["manifest_sha256"] == expected_sha

    # Mutating a discovered suite byte shifts the canonical v2 digest -> mounted_unverified
    (pack_dir / suite_path_rel).write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    mutated = resolve_verify_tree_pack_statuses(runtime, repo_root=project)
    assert len(mutated) == 1
    assert mutated[0]["status"] == "mounted_unverified"
    assert mutated[0]["manifest_sha256"] != expected_sha
