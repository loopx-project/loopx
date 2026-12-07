"""Next-generation rewrite-portable black-box VerifyTree contract suite (Wave 3: Lark, Manager Returns & Cold Source).

Exercises external public CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.cli"]`),
inspecting public JSON stdout, exit codes, and durable workspace artifacts.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal prose
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any


def _cli_executable() -> list[str]:
    override = os.environ.get("LOOPX_VERIFY_BIN", "").strip()
    if override:
        parts = shlex.split(override)
        if parts:
            return parts
    return [sys.executable, "-m", "loopx.cli"]


def _isolated_env(home_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    return env


def _run_cli(
    *args: str,
    cwd: Path,
    home_dir: Path,
    stdin_text: str | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_cli_executable(), *args],
        cwd=cwd,
        env=_isolated_env(home_dir),
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _run_json(
    *args: str,
    cwd: Path,
    home_dir: Path,
    stdin_text: str | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = _run_cli(
        "--format",
        "json",
        *args,
        cwd=cwd,
        home_dir=home_dir,
        stdin_text=stdin_text,
        timeout=timeout,
    )
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc.returncode, payload, proc


def _bootstrap_isolated_goal(
    tmp_path: Path,
    *,
    goal_id: str = "vt-mgr",
    agents: tuple[str, ...] = ("manager-a", "worker-b"),
) -> tuple[Path, Path, Path, Path]:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    rc, boot, proc = _run_json(
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree Lark/Chat/Manager contract",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc == 0, proc.stderr
    assert boot["storage_selection"]["ok"] is True

    registry_path = project_dir / ".loopx" / "registry.json"
    runtime_root = home_dir / ".loopx"
    assert registry_path.is_file()

    for agent_id in agents:
        rc_reg, reg_payload, reg_proc = _run_json(
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "register-agent",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_reg == 0, reg_proc.stderr
        assert reg_payload["ok"] is True

    return project_dir, home_dir, registry_path, runtime_root


def test_vt_cold_import_01_inspect_prepare_fences_tamper_and_recover(tmp_path: Path) -> None:
    """VT-COLD-IMPORT-01: Cold-source inspect -> prepare -> stop/tamper fail-closed -> apply -> recover."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    runtime_root = home_dir / ".loopx"

    state_path = project_dir / ".loopx" / "goals" / "cold-vt" / "ACTIVE_GOAL_STATE.md"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        "# Cold Source Goal\n\n## Agent Todo\n- [ ] Active legacy task\n- [x] Done legacy task\n",
        encoding="utf-8",
    )
    original_bytes = state_path.read_bytes()

    registry_path = project_dir / ".loopx" / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "cold-vt",
                        "repo": str(project_dir),
                        "state_file": ".loopx/goals/cold-vt/ACTIVE_GOAL_STATE.md",
                        "coordination": {"registered_agents": ["worker-a"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    base = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    # 1. Read-only inspection inventories legacy Todos without mutating state or fencing writers.
    rc_insp, insp, insp_proc = _run_json(
        *base,
        "coordination-shadow",
        "inspect-source",
        "--goal-id",
        "cold-vt",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp == 0, insp_proc.stderr
    assert insp["ok"] is True
    assert insp["executed"] is False
    assert insp["source_inventory"]["active_todo_count"] == 2
    assert state_path.read_bytes() == original_bytes
    assert not list(runtime_root.rglob("legacy-writer-fence-*.json"))

    # 2. Prepare-import saves reviewed plan + verified backup without cutting over authority.
    rc_prep, prep, prep_proc = _run_json(
        *base,
        "coordination-shadow",
        "prepare-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-1",
        "--provider",
        "sqlite",
        "--target-handoff-mode",
        "hard_lease",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prep == 0, prep_proc.stderr
    ci_prep = prep["cold_import"]
    assert ci_prep["ok"] is True
    assert ci_prep["coordination_source_backup_verified"] is True
    assert ci_prep["authority_changed"] is False
    assert ci_prep["legacy_writer_fenced"] is False
    assert ci_prep["execution_authority_granted"] is False
    plan_sha_1 = ci_prep["plan_sha256"]
    assert plan_sha_1

    # 3. Missing --writers-stopped must fail closed before mutating authority or fencing writers.
    no_stop_proc = _run_cli(
        "--format",
        "json",
        *base,
        "coordination-shadow",
        "apply-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-1",
        "--plan-sha256",
        plan_sha_1,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert no_stop_proc.returncode != 0
    assert not list(runtime_root.rglob("legacy-writer-fence-*.json"))

    # 4. Mutating source Markdown after prepare invalidates apply-import fail-closed.
    state_path.write_text(state_path.read_text(encoding="utf-8") + "- [ ] Drifted task\n", encoding="utf-8")
    rc_drift, drift_payload, _ = _run_json(
        *base,
        "coordination-shadow",
        "apply-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-1",
        "--plan-sha256",
        plan_sha_1,
        "--execute",
        "--writers-stopped",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_drift != 0
    assert drift_payload["ok"] is False
    assert not list(runtime_root.rglob("legacy-writer-fence-*.json"))

    # 5. Re-prepare cleanly, then tamper with the backup archive -> must fail closed.
    state_path.write_bytes(original_bytes)
    rc_prep2, prep2, prep2_proc = _run_json(
        *base,
        "coordination-shadow",
        "prepare-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-2",
        "--provider",
        "sqlite",
        "--target-handoff-mode",
        "hard_lease",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prep2 == 0, prep2_proc.stderr
    plan_sha_2 = prep2["cold_import"]["plan_sha256"]
    archives = list((runtime_root / "backups" / "cold-import").glob("*op-vt-2*.tar.gz"))
    assert len(archives) == 1
    archives[0].write_bytes(b"corrupted-backup-bytes")
    rc_bad_bak, bad_bak, _ = _run_json(
        *base,
        "coordination-shadow",
        "apply-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-2",
        "--plan-sha256",
        plan_sha_2,
        "--execute",
        "--writers-stopped",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_bak != 0
    assert bad_bak["ok"] is False
    assert not list(runtime_root.rglob("legacy-writer-fence-*.json"))

    # 6. Fresh prepare + authorized apply cuts over cleanly without granting execution authority.
    rc_prep3, prep3, prep3_proc = _run_json(
        *base,
        "coordination-shadow",
        "prepare-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-3",
        "--provider",
        "sqlite",
        "--target-handoff-mode",
        "hard_lease",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prep3 == 0, prep3_proc.stderr
    plan_sha_3 = prep3["cold_import"]["plan_sha256"]
    rc_app, app, app_proc = _run_json(
        *base,
        "coordination-shadow",
        "apply-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-3",
        "--plan-sha256",
        plan_sha_3,
        "--execute",
        "--writers-stopped",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_app == 0, app_proc.stderr
    ci_app = app["cold_import"]
    assert ci_app["status"] == "applied"
    assert ci_app["authority_changed"] is True
    assert ci_app["legacy_writer_fenced"] is True
    assert ci_app["execution_authority_granted"] is False

    # 7. Canonical readback survives deletion of legacy Markdown and recover-import replays idempotently.
    state_path.unlink()
    rc_rec, rec, rec_proc = _run_json(
        *base,
        "coordination-shadow",
        "recover-import",
        "--goal-id",
        "cold-vt",
        "--operation-id",
        "op-vt-3",
        "--plan-sha256",
        plan_sha_3,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rec == 0, rec_proc.stderr
    assert rec["cold_import"]["status"] == "replayed"
    assert rec["cold_import"]["authority_changed"] is False

    rc_list, list_payload, list_proc = _run_json(
        *base,
        "todo",
        "list",
        "--goal-id",
        "cold-vt",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_list == 0, list_proc.stderr
    titles = {row.get("title") or row.get("text") for row in list_payload["todos"]}
    assert {"Active legacy task", "Done legacy task"}.issubset(titles)


def test_vt_lark_privacy_01_extension_gate_inbox_dedup_and_audience_boundary(tmp_path: Path) -> None:
    """VT-LARK-PRIVACY-01: Extension opt-in gate, preview-by-default, dedup, audience isolation, drain/ack."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    config_path = project_dir / ".loopx" / "config" / "lark-private-inbox.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/private-vt",
                "capture_scope": "addressed_only",
                "reply": {
                    "enabled": True,
                    "sender_profile": "private-bot",
                    "sender_identity": "bot",
                    "bot_display_name": "LoopX Private Bot",
                    "chat_id": "oc_private_owner",
                    "placement_policy": "source_thread",
                },
            }
        ),
        encoding="utf-8",
    )

    # 1. Default-off extension boundary: lark-inbox fails closed before loopx-lark is installed.
    rc_off, off_payload, _ = _run_json(
        "lark-inbox",
        "drain",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_off != 0
    assert off_payload["ok"] is False

    # 2. Explicit opt-in installs bundled loopx-lark extension.
    rc_inst, inst_payload, inst_proc = _run_json(
        "extension",
        "install",
        "--bundled",
        "loopx-lark",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_inst == 0, inst_proc.stderr
    assert inst_payload["ok"] is True

    authorized_event = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "evt_priv_1",
        "message_id": "om_priv_1",
        "chat_id": "oc_private_owner",
        "addressed_to_bot": True,
        "create_time": "2026-12-06T00:00:00Z",
        "content": "Private owner request",
    }

    # 2b. Explicit non-default sender_profile invariant: "default" profile must fail closed.
    bad_cfg = project_dir / ".loopx" / "config" / "lark-default-profile-invalid.json"
    bad_cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/bad-default",
                "capture_scope": "addressed_only",
                "reply": {
                    "enabled": True,
                    "sender_profile": "default",
                    "sender_identity": "bot",
                    "bot_display_name": "Default Bot",
                    "chat_id": "oc_private_owner",
                },
            }
        ),
        encoding="utf-8",
    )
    rc_bad_prof, bad_prof, _ = _run_json(
        "lark-inbox",
        "drain",
        "--project",
        str(project_dir),
        "--config",
        str(bad_cfg),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_prof != 0
    assert bad_prof["ok"] is False

    # 2c. Path traversal in inbox_dir must fail closed before touching outside directories.
    escape_cfg = project_dir / ".loopx" / "config" / "lark-escape-invalid.json"
    escape_cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": "../escaped-inbox",
                "capture_scope": "addressed_only",
            }
        ),
        encoding="utf-8",
    )
    rc_esc, esc_payload, _ = _run_json(
        "lark-inbox",
        "drain",
        "--project",
        str(project_dir),
        "--config",
        str(escape_cfg),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_esc != 0
    assert esc_payload["ok"] is False

    # 3. Preview by default: ingest without --execute does not mutate inbox.
    rc_prev, prev_payload, prev_proc = _run_json(
        "lark-inbox",
        "ingest",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        cwd=project_dir,
        home_dir=home_dir,
        stdin_text=json.dumps(authorized_event) + "\n",
    )
    assert rc_prev == 0, prev_proc.stderr
    assert prev_payload["write_performed"] is False

    rc_d0, d0_payload, d0_proc = _run_json(
        "lark-inbox",
        "drain",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_d0 == 0, d0_proc.stderr
    assert d0_payload["pending_count"] == 0

    # 4. Authorized ingest with --execute commits once; malformed/traversal message_id fails closed.
    bad_event = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "evt_bad_1",
        "message_id": "../escape_msg",
        "create_time": "2026-12-06T00:00:01Z",
        "content": "Path traversal message id must be rejected",
    }
    rc_bad_ev, bad_ev_payload, bad_ev_proc = _run_json(
        "lark-inbox",
        "ingest",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        stdin_text=json.dumps(bad_event) + "\n",
    )
    assert rc_bad_ev == 0, bad_ev_proc.stderr
    assert bad_ev_payload["invalid_count"] == 1
    assert bad_ev_payload["accepted_count"] == 0
    assert bad_ev_payload["write_performed"] is False
    assert bad_ev_payload["local_private_content_returned"] is False
    assert bad_ev_payload["external_writes_performed"] is False

    rc_ing, ing_payload, ing_proc = _run_json(
        "lark-inbox",
        "ingest",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        stdin_text=json.dumps(authorized_event) + "\n",
    )
    assert rc_ing == 0, ing_proc.stderr
    assert ing_payload["write_performed"] is True
    assert ing_payload["accepted_count"] == 1

    # 5. Re-ingesting the exact same message_id deduplicates cleanly without creating a second item.
    rc_dup, dup_payload, dup_proc = _run_json(
        "lark-inbox",
        "ingest",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        stdin_text=json.dumps(authorized_event) + "\n",
    )
    assert rc_dup == 0, dup_proc.stderr
    assert dup_payload["accepted_count"] == 0
    assert dup_payload["duplicate_count"] == 1

    # 6. Drain is non-destructive until explicit ack --execute.
    rc_d1, d1_payload, d1_proc = _run_json(
        "lark-inbox",
        "drain",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_d1 == 0, d1_proc.stderr
    assert d1_payload["pending_count"] == 1
    assert [item["message_id"] for item in d1_payload["items"]] == ["om_priv_1"]

    rc_ack, ack_payload, ack_proc = _run_json(
        "lark-inbox",
        "ack",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        "--message-id",
        "om_priv_1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ack == 0, ack_proc.stderr
    assert ack_payload["ok"] is True

    rc_d2, d2_payload, d2_proc = _run_json(
        "lark-inbox",
        "drain",
        "--project",
        str(project_dir),
        "--config",
        str(config_path),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_d2 == 0, d2_proc.stderr
    assert d2_payload["pending_count"] == 0


def test_vt_manager_return_01_policy_scope_grant_revoke_and_return_lifecycle(tmp_path: Path) -> None:
    """VT-MANAGER-RETURN-01: External channel policy grant/revoke + request/adopt/partial/final return lifecycle."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(
        tmp_path, goal_id="vt-mgr", agents=("manager-a", "worker-b")
    )
    base = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    # 1. External delivery scope requires an exact manager.external.* channel (fails closed otherwise).
    rc_bad_ch, bad_ch, _ = _run_json(
        *base,
        "manager-inbox",
        "configure-delivery-scope",
        "--channel-id",
        "invalid-channel",
        "--local-delivery-scope",
        "selected",
        "--sender-id",
        "ou_owner_vt",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_ch != 0
    assert bad_ch["ok"] is False

    # 2. Preview-by-default -> execute -> grant -> revoke delivery target lifecycle.
    # Exact hex external channel identity is strictly required (prefixes fail closed).
    channel_id = "manager.external.native." + ("a" * 24) + "." + ("b" * 24)
    rc_sc_prev, sc_prev, sc_prev_proc = _run_json(
        *base,
        "manager-inbox",
        "configure-delivery-scope",
        "--channel-id",
        channel_id,
        "--local-delivery-scope",
        "selected",
        "--sender-id",
        "ou_owner_vt",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_sc_prev == 0, sc_prev_proc.stderr
    assert sc_prev["ok"] is True
    assert sc_prev["executed"] is False

    rc_sc_exec, sc_exec, sc_exec_proc = _run_json(
        *base,
        "manager-inbox",
        "configure-delivery-scope",
        "--channel-id",
        channel_id,
        "--local-delivery-scope",
        "selected",
        "--sender-id",
        "ou_owner_vt",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_sc_exec == 0, sc_exec_proc.stderr
    assert sc_exec["ok"] is True
    assert sc_exec["executed"] is True

    rc_gr, gr, gr_proc = _run_json(
        *base,
        "manager-inbox",
        "grant-delivery-target",
        "--channel-id",
        channel_id,
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_gr == 0, gr_proc.stderr
    assert gr["ok"] is True
    assert gr["executed"] is True

    rc_rev, rev, rev_proc = _run_json(
        *base,
        "manager-inbox",
        "revoke-delivery-target",
        "--channel-id",
        channel_id,
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rev == 0, rev_proc.stderr
    assert rev["ok"] is True
    assert rev["executed"] is True

    # 3. Peer request -> idempotent replay -> adopt -> partial return -> final update -> consumption ack.
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(
        json.dumps(
            {
                "schema_version": "collaboration_brief_v0",
                "purpose": "Verify portable manager return lifecycle",
                "context": "Black-box VerifyTree check of return delivery and consumption.",
                "constraints": ["Preserve exact provenance"],
                "inputs": [],
                "acceptance": ["Conclusion returned and acknowledged"],
                "return_requirement": "Return partial progress followed by verified final conclusion.",
            }
        ),
        encoding="utf-8",
    )

    rc_req1, req1, req1_proc = _run_json(
        *base,
        "manager-inbox",
        "request",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "manager-a",
        "--peer-agent-id",
        "worker-b",
        "--operation-id",
        "vt-op-return-1",
        "--brief-file",
        str(brief_path),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_req1 == 0, req1_proc.stderr
    assert req1["ok"] is True
    request_id = req1["request_id"]
    assert request_id

    # Idempotent replay under identical operation-id returns the exact same request_id.
    rc_req2, req2, req2_proc = _run_json(
        *base,
        "manager-inbox",
        "request",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "manager-a",
        "--peer-agent-id",
        "worker-b",
        "--operation-id",
        "vt-op-return-1",
        "--brief-file",
        str(brief_path),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_req2 == 0, req2_proc.stderr
    assert req2["request_id"] == request_id

    # Worker adopts request, publishes partial conclusion with remaining work, then final conclusion.
    rc_adopt, adopt, adopt_proc = _run_json(
        *base,
        "manager-inbox",
        "acknowledge",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--request-id",
        request_id,
        "--decision",
        "adopt",
        "--reason",
        "Independently adopting verification scope",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_adopt == 0, adopt_proc.stderr
    assert adopt["ok"] is True

    rc_part, part, part_proc = _run_json(
        *base,
        "manager-inbox",
        "report",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--request-id",
        request_id,
        "--phase",
        "conclusion",
        "--reply-text",
        "Initial verification complete; final check pending.",
        "--remaining-work",
        "Run final black-box readback",
        "--resume-when",
        "Readback evidence is captured",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_part == 0, part_proc.stderr
    assert part["ok"] is True

    rc_final, final_rep, final_proc = _run_json(
        *base,
        "manager-inbox",
        "report",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--request-id",
        request_id,
        "--phase",
        "conclusion",
        "--reply-text",
        "Final verification passed cleanly.",
        "--update-id",
        "final-1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_final == 0, final_proc.stderr
    assert final_rep["ok"] is True

    rc_st, st, st_proc = _run_json(
        *base,
        "manager-inbox",
        "status",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--request-id",
        request_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_st == 0, st_proc.stderr
    assert st["ok"] is True
    rows = st["rows"]
    assert len(rows) == 1
    assert rows[0]["request_id"] == request_id
    assert rows[0]["decision"]["status"] == "adopt"
    assert len(rows[0]["return_replies"]) == 2

    # Receiver can inspect its exact request; sender sees returned peer results in its own inbox.
    rc_read_rx, read_rx, read_rx_proc = _run_json(
        *base,
        "manager-inbox",
        "read",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--request-id",
        request_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_read_rx == 0, read_rx_proc.stderr
    assert read_rx["ok"] is True

    rc_read_tx, read_tx, read_tx_proc = _run_json(
        *base,
        "manager-inbox",
        "read",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "manager-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_read_tx == 0, read_tx_proc.stderr
    assert read_tx["ok"] is True

    # Negative check: reporting against an unknown request_id fails closed.
    rc_unk, unk_payload, _ = _run_json(
        *base,
        "manager-inbox",
        "report",
        "--goal-id",
        "vt-mgr",
        "--agent-id",
        "worker-b",
        "--request-id",
        "req-does-not-exist",
        "--phase",
        "conclusion",
        "--reply-text",
        "Must fail closed",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_unk != 0
    assert unk_payload["ok"] is False
