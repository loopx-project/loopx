from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from loopx.control_plane.coordination.coordination_state_contract_generated import (
    LEGACY_COORDINATION_WRITE_CHECK_RESULT_SCHEMA,
)
from loopx.control_plane.coordination.legacy_writer_fence import (
    LegacyCoordinationWriterFenced,
    legacy_coordination_write_remediation,
    legacy_coordination_writer_fence_path,
    require_legacy_coordination_write_allowed,
)
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)
from loopx.todos import add_goal_todo

SPLIT_ROOT_GOAL_ID = "legacy-fence-split-root"
SPLIT_ROOT_AGENT = "codex-author"


def _write_split_root_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path, Path]:
    """A registry whose common_runtime_root differs from the CLI override root."""

    repo = tmp_path / "repo"
    repo.mkdir()
    state = repo / "ACTIVE_GOAL_STATE.md"
    state.write_text(
        "\n".join(
            [
                "---",
                f"goal_id: {SPLIT_ROOT_GOAL_ID}",
                "updated_at: 2026-09-04T00:00:00+00:00",
                "---",
                "",
                "## Agent Todo",
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    runtime_registry = tmp_path / "runtime-registry"
    runtime_override = tmp_path / "runtime-override"
    runtime_registry.mkdir()
    runtime_override.mkdir()
    registry = tmp_path / "registry.global.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_registry),
                "goals": [
                    {
                        "id": SPLIT_ROOT_GOAL_ID,
                        "domain": "harness_self_improvement",
                        "status": "active",
                        "repo": str(repo),
                        "state_file": state.name,
                        "adapter": {"kind": "harness_self_improvement"},
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": [SPLIT_ROOT_AGENT],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry, state, runtime_registry, runtime_override


def _engage_fence(runtime_root: Path) -> None:
    fence_path = legacy_coordination_writer_fence_path(
        runtime_root=runtime_root,
        goal_id=SPLIT_ROOT_GOAL_ID,
    )
    fence_path.parent.mkdir(parents=True)
    fence_path.write_text(json.dumps({"state": "present"}), encoding="utf-8")


REPO = Path(__file__).resolve().parents[2]


def _blocked_effect_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "loopx.control_plane.coordination.legacy_writer_fence.effect_runtime_result",
        lambda *_args, **_kwargs: {
            "status": "blocked",
            "reason_code": "legacy_coordination_writer_fenced",
            "authority_mode": "file_v0",
        },
    )


def test_missing_fence_preserves_default_without_starting_typescript(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "loopx.control_plane.coordination.legacy_writer_fence.effect_runtime_result",
        lambda *_args, **_kwargs: pytest.fail("default path must not start runtime"),
    )

    require_legacy_coordination_write_allowed(
        runtime_root=tmp_path,
        goal_id="goal-a",
    )


def test_present_fence_delegates_to_typescript_and_blocks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = legacy_coordination_writer_fence_path(
        runtime_root=tmp_path,
        goal_id="goal-a",
    )
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"state": "present"}), encoding="utf-8")
    captured: dict[str, object] = {}

    blocked = {
        "schema_version": LEGACY_COORDINATION_WRITE_CHECK_RESULT_SCHEMA,
        "status": "blocked",
        "reason_code": "legacy_coordination_writer_fenced",
        "authority_mode": "file_v0",
        "fence_id": "fence-a",
    }

    def invoke(method: str, params: dict[str, object]) -> dict[str, object]:
        captured.update(method=method, params=params)
        return dict(blocked)

    monkeypatch.setattr(
        "loopx.control_plane.coordination.legacy_writer_fence.effect_runtime_result",
        invoke,
    )

    with pytest.raises(LegacyCoordinationWriterFenced) as exc_info:
        require_legacy_coordination_write_allowed(
            runtime_root=tmp_path,
            goal_id="goal-a",
        )

    assert exc_info.value.code == "legacy_coordination_writer_fenced"
    assert captured["method"] == "coordination.local_authority.legacy_write_check"
    # The adapter renders the operator remediation from the guard's data and
    # keeps the complete check result under its contract name.
    assert str(exc_info.value) == (
        "legacy coordination writer is fenced; verify the canonical authority "
        "(file_v0) for goal goal-a; fence fence-a; the primary record was not changed"
    )
    assert exc_info.value.payload == {"write_check": blocked}


_RENDER_CASES: list[tuple[str, dict[str, object], str]] = [
    (
        "blocked_file_v0",
        {"status": "blocked", "reason_code": "legacy_coordination_writer_fenced",
         "authority_mode": "file_v0", "fence_id": "legacy-writer-fence:goal-a:state-1"},
        "legacy coordination writer is fenced; verify the canonical authority "
        "(file_v0) for goal goal-a; fence legacy-writer-fence:goal-a:state-1; "
        "the primary record was not changed",
    ),
    (
        "blocked_opaque_profile",
        {"status": "blocked", "reason_code": "legacy_coordination_writer_fenced",
         "authority_mode": "profile-x", "fence_id": "fence-b"},
        "legacy coordination writer is fenced; verify the canonical authority "
        "(profile-x) for goal goal-a; fence fence-b; the primary record was not changed",
    ),
    (
        "blocked_single_pass_substitution",
        {"status": "blocked", "reason_code": "legacy_coordination_writer_fenced",
         "authority_mode": "file_v0", "fence_id": "fence $&{goal_id}"},
        "legacy coordination writer is fenced; verify the canonical authority "
        "(file_v0) for goal goal-a; fence fence $&{goal_id}; the primary record was not changed",
    ),
    (
        "blocked_without_binding_facts",
        {"status": "blocked", "reason_code": "legacy_coordination_writer_fenced"},
        "legacy coordination writer is fenced; verify the canonical authority "
        "(unknown_fail_closed) for goal goal-a; fence unknown; the primary record was not changed",
    ),
    (
        "failed_with_reason",
        {"status": "failed", "reason_code": "legacy_writer_fence_read_failed",
         "reason": "legacy coordination writer fence must be engaged",
         "authority_mode": "unknown_fail_closed"},
        "legacy coordination writer fence must be engaged",
    ),
    (
        "failed_without_reason",
        {"status": "failed", "reason_code": "legacy_writer_fence_read_failed",
         "reason": "", "authority_mode": "unknown_fail_closed"},
        "legacy coordination writer fence check failed",
    ),
    (
        "invalid_check_request",
        {"status": "failed", "reason_code": "invalid_legacy_coordination_write_check",
         "reason": "legacy coordination write check request schema mismatch",
         "authority_mode": "unknown_fail_closed"},
        "legacy coordination write check request schema mismatch",
    ),
]


@pytest.mark.parametrize(("name", "guard", "expected"), _RENDER_CASES, ids=[c[0] for c in _RENDER_CASES])
def test_remediation_renders_identically_in_python_and_typescript(
    name: str, guard: dict[str, object], expected: str
) -> None:
    """Both caller adapters render one text from the same guard data."""

    assert legacy_coordination_write_remediation("goal-a", guard) == expected
    module = (REPO / "loopx/control_plane/coordination/legacy_writer_fence.ts").as_uri()
    script = (
        f"import {{legacyCoordinationWriteRemediation}} from {json.dumps(module)};"
        "let input='';for await (const chunk of process.stdin) input += chunk;"
        "process.stdout.write(legacyCoordinationWriteRemediation('goal-a', JSON.parse(input)));"
    )
    rendered = subprocess.run(
        ["node", "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e", script],
        input=json.dumps(guard), capture_output=True, text=True, check=True, timeout=45,
    )
    assert rendered.stdout == expected, name


def test_goal_todo_add_uses_provider_at_override_root_when_promoted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """End to end: promoted todo add reads authority from the override root."""

    registry, state, _runtime_registry, runtime_override = _write_split_root_fixture(
        tmp_path
    )
    _engage_fence(runtime_override)
    captured: dict[str, object] = {}

    def missing_provider(
        method: str, params: dict[str, object], **_kwargs: object
    ) -> dict[str, object]:
        captured.update(method=method, params=params)
        return {
            "status": "missing",
            "source_authority": "file_v0",
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
        }

    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_create.effect_runtime_result",
        missing_provider,
    )
    state_before = state.read_text(encoding="utf-8")

    with pytest.raises(LocalCoordinationAuthorityUnavailable) as exc_info:
        add_goal_todo(
            registry_path=registry,
            goal_id=SPLIT_ROOT_GOAL_ID,
            role="agent",
            text="Deliver one bounded control-plane change.",
            task_class="advancement_task",
            claimed_by=SPLIT_ROOT_AGENT,
            runtime_root_arg=str(runtime_override),
        )

    assert exc_info.value.code == "local_authority_todo_list_unavailable"
    assert captured["method"] == "coordination.local_authority.todo_create"
    params = captured["params"]
    assert isinstance(params, dict)
    assert params["runtime_root"] == str(runtime_override.resolve())
    assert state.read_text(encoding="utf-8") == state_before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("origin", ["creation", "cold"])
def test_original_authority_after_reopen(
    tmp_path, monkeypatch, provider, origin, shared_module_sqlite_runtime,
):
    from canonical_authority_fixture import run_json_cli_inprocess
    from test_cold_source_import_cli import workspace

    project, runtime = tmp_path / "project", tmp_path / "runtime"
    registry = project / ".loopx/registry.json"
    if origin == "creation":
        project.mkdir()
        config = runtime / "machine/configuration.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0",
            "namespaces": {"goal_storage": {"schema_version": "loopx_goal_storage_defaults_v1",
                "new_goal_provider": provider, "canonical_creation": True, "new_goal_handoff_mode": "hard_lease"}}}))
        rc, created = run_json_cli_inprocess(
            "bootstrap", "--project", str(project), "--goal-id", "cold",
            "--objective", "Keep the original authority", "--no-global-sync",
            registry_path=registry, runtime_root=runtime,
        )
        assert rc == 0 and created["storage_selection"]["provider"] == provider
    else:
        cli, state, backup, _, _, _, _ = workspace(tmp_path, monkeypatch)
        plan = cli("prepare-import", "--backup-manifest", backup["manifest_path"],
                   "--provider", provider, "--target-handoff-mode", "hard_lease")["cold_import"]
        args = ["--plan-sha256", plan["plan_sha256"], "--execute"]
        assert cli("apply-import", "--writers-stopped", *args)["cold_import"]["status"] == "applied"
        state.unlink()

    fence = legacy_coordination_writer_fence_path(runtime_root=runtime, goal_id="cold")
    original = fence.read_bytes()
    other = tmp_path / "other"
    other.mkdir()
    observations = []
    modes = {"file_v0": "(some 0)", "sqlite_v0": "(some 1)", "unknown_fail_closed": "none"}

    def observe(*, bound=True, conflict=False):
        before = fence.read_bytes(), registry.read_bytes()
        rc, reply = run_json_cli_inprocess(
            "connect", "--goal-id", "cold", "--project", str(other),
            "--state-file", str(other / "state.md"), "--objective", "Probe the old writer",
            "--no-global-sync", registry_path=other / "registry.json", runtime_root=runtime,
        )
        assert rc != 0 and reply["error_code"] == "legacy_coordination_writer_fenced", reply
        check = reply["write_check"]
        assert check["fence_id"] == json.loads(original)["fence_id"]
        expected = f"{provider}_v0" if bound and not conflict else "unknown_fail_closed"
        assert check["status"] == "blocked" and check["authority_mode"] == expected
        assert f"({expected})" in reply["error"]
        assert not (other / "state.md").exists()
        assert before == (fence.read_bytes(), registry.read_bytes())
        source = int(provider == "sqlite")
        blocked = check["status"] == "blocked"
        observations.append(
            f"example : accepts ⟨{source}, {str(bound).lower()}, {str(conflict).lower()}⟩ "
            f"{str(blocked).lower()} {modes[check['authority_mode']]} := by decide"
        )

    observe()
    if origin == "creation":
        value = json.loads(original)
        fence.write_text(json.dumps({**value, "creation_completed": False}))
        observe(bound=False)
        fence.write_text(json.dumps({**value, "creation_identity_sha256": "a" * 64}))
        observe(bound=False)
        fence.write_bytes(original)
    else:
        carrier = Path(plan["plan_path"])
        marker = Path(str(carrier) + ".completed.json")
        marker.write_text("{}")
        observe(conflict=True)
        marker.unlink()
        observe()  # A durable commit can precede this auxiliary file.
        assert not marker.exists()
        saved = carrier.read_bytes()
        carrier.unlink()
        observe(bound=False)
        assert not carrier.exists()
        carrier.write_bytes(saved)
        replay = cli("recover-import", *args)["cold_import"]
        assert replay["status"] == "replayed" and replay["cursor"] == "1"
        assert replay["execution_authority_granted"] is False
    observe()
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        model = (REPO / "regression/WriterFence.lean").read_text(encoding="utf-8")
        subprocess.run(
            ["lean", "-DwarningAsError=true", "--stdin"], check=True, text=True,
            input=model + "\nopen WriterFence\n" + "\n".join(observations), timeout=60,
        )
