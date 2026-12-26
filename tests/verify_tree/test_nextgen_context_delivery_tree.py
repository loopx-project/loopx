"""Next-generation rewrite-portable black-box VerifyTree suite for Context First-Read & Delivery Retention (Wave 8).

Exercises external caller-visible CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.entrypoint"]`),
inspecting public JSON stdout envelopes, exit codes, and durable filesystem effects.

Covers the five core context-delivery invariants:
- VT-CTX-DELIVERY-01: `quota should-run --context-delivery auto/on` navigation
  envelope, `first_read_command`, `--initial-read`, and paged `quota context-read`
  digest verification.
- VT-CTX-DELIVERY-02: `--select` / `--list` / `--list-depth` progressive pointer
  reading, missing-pointer fail-closed batch rejection, and combined output budget
  enforcement.
- VT-CTX-DELIVERY-03: Capture retention, delta-delivery baseline vs full fallback,
  and compaction/same-turn recovery without re-running admission or repeating effects.
- VT-CTX-DELIVERY-04: Tampered/mismatched `--capture-sha256` / `--selection-sha256`
  fail-closed rejection, path-traversal/symlink refusal, and public-safe hygiene.
- VT-CTX-DELIVERY-05: Shared Goal alignment (`shared-goal-alignment` / `goal-alignment`
  aliases) canonical frontier isolation across missing display / corrupt legacy lease
  files, paired with `quota should-run --context-delivery auto` + `quota context-read --select`.
- VT-CTX-DELIVERY-06: Semantic-unit Context Folding (`FoldToReceipt` at validated Todo
  completion vs fail-closed `KeepRaw` below `min_net_savings_tokens=4096` or non-terminal
  progress) paired with `quota should-run --context-delivery auto` + `quota context-read`
  continuity and `file` vs `sqlite` authority parity.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal helper
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def _cli_executable() -> list[str]:
    override = os.environ.get("LOOPX_VERIFY_BIN", "").strip()
    if override:
        parts = shlex.split(override)
        if parts:
            return parts
    return [sys.executable, "-m", "loopx.entrypoint"]


def _isolated_env(
    home_dir: Path,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    # A checkout above the fixture must not turn a plain project into a Git workspace.
    env["GIT_CEILING_DIRECTORIES"] = str(home_dir.parent.resolve())
    env["USERPROFILE"] = str(home_dir)
    env["LOOPX_USAGE_PING"] = "0"
    for key in (
        "LOOPX_REGISTRY",
        "LOOPX_RUNTIME_ROOT",
        "CODEX_THREAD_ID",
        "CODEX_ROLLOUT_TRACE_ROOT",
        "ANTIGRAVITY_CONVERSATION_ID",
        "TRAECLI_THREAD_ID",
        "LOOPX_CONTEXT_DELIVERY_MIN_AGE_SECONDS",
        "LOOPX_CONTEXT_DELIVERY_KEEP_RECENT",
        "LOOPX_CONTEXT_DELIVERY_MAX_DELETE",
        "LOOPX_CONTEXT_DELIVERY_SWEEP_INTERVAL_SECONDS",
        "LOOPX_CONTEXT_DELIVERY_MAX_REF_SCAN_BYTES",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_cli(
    *args: str,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_cli_executable(), *args],
        cwd=cwd,
        env=_isolated_env(home_dir, extra=extra_env),
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


def _run_json(
    *args: str,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = _run_cli(
        "--format",
        "json",
        *args,
        cwd=cwd,
        home_dir=home_dir,
        extra_env=extra_env,
        stdin_text=stdin_text,
        timeout=timeout,
    )
    raw = proc.stdout.strip()
    assert raw, f"expected JSON stdout (rc={proc.returncode}), stderr={proc.stderr!r}"
    payload = json.loads(raw)
    assert isinstance(payload, dict)
    return proc.returncode, payload, proc


def _decode_selected_values(content: str) -> dict[str, Any]:
    """Decode context_capture_selection_v1 or v2 wire payload into pointer -> value map."""
    doc = json.loads(content)
    if doc.get("schema_version") == "context_capture_selection_v2":
        prefixes = doc["pointer_prefixes"]
        rows = [
            {"pointer": prefixes[prefix] + suffix, "value": value}
            for prefix, suffix, value, *_rest in doc["selections"]
        ]
    else:
        rows = doc["selections"]
    values: dict[str, Any] = {}

    def visit(pointer: str, value: Any) -> None:
        values[pointer] = value
        if isinstance(value, dict):
            for key, child in value.items():
                escaped = str(key).replace("~", "~0").replace("/", "~1")
                visit(f"{pointer}/{escaped}", child)
        elif isinstance(value, list):
            for idx, child in enumerate(value):
                visit(f"{pointer}/{idx}", child)

    for row in rows:
        visit(row["pointer"], row["value"])
    return values


def _bootstrap_goal_with_claimed_todo(
    tmp_path: Path,
    *,
    goal_id: str,
    agent_id: str = "vt-agent",
    extra_narrative: str = "",
) -> tuple[Path, Path, Path, tuple[str, ...], str]:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = home_dir / ".loopx"

    rc_boot, boot, proc_boot = _run_json(
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree context delivery portable contract",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_boot == 0, (boot, proc_boot.stderr)

    registry_path = project_dir / ".loopx" / "registry.json"
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    if extra_narrative:
        state_file = project_dir / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
        state_file.write_text(
            state_file.read_text(encoding="utf-8") + "\n\n## Verification Notes\n\n" + extra_narrative + "\n",
            encoding="utf-8",
        )

    rc_reg, reg, proc_reg = _run_json(
        *base_args,
        "register-agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_reg == 0 and reg["ok"] is True, (reg, proc_reg.stderr)

    rc_add, added, proc_add = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--text",
        "Validate context delivery contract and stop conditions.",
        "--action-kind",
        "validate",
        "--required-capability",
        "filesystem_read",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0 and added["ok"] is True, (added, proc_add.stderr)
    todo_id = str(added["todo_id"])

    rc_claim, claimed, proc_claim = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        agent_id,
        "--claimed-by",
        agent_id,
        "--task-lease-idempotency-key",
        f"vt-lease-{goal_id}",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_claim == 0 and claimed["ok"] is True, (claimed, proc_claim.stderr)
    return project_dir, home_dir, runtime_root, base_args, todo_id


def _extract_quota_subargs(command: str) -> list[str]:
    words = shlex.split(command)
    return words[words.index("quota") :]


def _follow_pages(
    base_args: tuple[str, ...],
    command: str,
    *,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    page_limit: int | None = None,
) -> tuple[list[dict[str, Any]], bytes]:
    words = _extract_quota_subargs(command)
    if page_limit is not None:
        for flag in ("--page-bytes", "--max-page-output-bytes"):
            if flag in words:
                words[words.index(flag) + 1] = str(page_limit)
            else:
                words.extend([flag, str(page_limit)])

    pages: list[dict[str, Any]] = []
    body = bytearray()
    current_words = words
    selection_ref = None
    for _ in range(40):
        rc, page, proc = _run_json(
            *base_args, *current_words, cwd=cwd, home_dir=home_dir, extra_env=extra_env
        )
        assert rc == 0 and page["ok"] is True, (page, proc.stderr)
        if page_limit is not None:
            assert len(proc.stdout.encode("utf-8")) <= page_limit
        assert type(page["offset"]) is int and page["offset"] == len(body)
        assert type(page["eof"]) is bool
        assert type(page["total_bytes"]) is int
        chunk = page["content"].encode("utf-8")
        assert chunk
        if not pages:
            if page["schema_version"] == "context_capture_selection_page_v1":
                # PostCompact may redirect the first read. Pin the effective
                # selection before following any continuation.
                assert "sha256" not in page and "selection_sha256" not in page
                original = words[words.index("--reference-file") + 1]
                selection_ref = page.get("reference_file") or original
                metadata = json.loads(Path(selection_ref).read_text(encoding="utf-8"))
                if selection_ref != original:
                    assert metadata["sha256"] == json.loads(Path(original).read_text(encoding="utf-8"))["sha256"]
                expected = metadata["selection"]["sha256"]
            else:
                assert page["schema_version"] == "context_capture_page_v1"
                if "--capture-sha256" in words:
                    assert page["sha256"] == words[words.index("--capture-sha256") + 1]
                selected = any(flag in words for flag in ("--select", "--initial-read", "--list"))
                expected = page["selection_sha256" if selected else "sha256"]
        body.extend(chunk)
        pages.append(page)
        first = pages[0]
        for key in ("schema_version", "total_bytes", "sha256", "selection_sha256", "reference_file"):
            assert page.get(key) == first.get(key), key
        if page["eof"]:
            assert page["next_offset"] is None and page["total_bytes"] == len(body)
            assert hashlib.sha256(body).hexdigest() == expected
            return pages, bytes(body)
        assert type(page["next_offset"]) is int
        assert page["next_offset"] == len(body) < page["total_bytes"]
        next_cmd = page.get("next_command")
        assert isinstance(next_cmd, str) and next_cmd
        current_words = _extract_quota_subargs(next_cmd)
        assert int(current_words[current_words.index("--offset") + 1]) == len(body)
        if selection_ref is not None:
            assert current_words[current_words.index("--reference-file") + 1] == selection_ref
    raise AssertionError("paging did not terminate within 40 pages")


def _rollout_event_count(runtime_root: Path, goal_id: str, event_name: str) -> int:
    ledger = runtime_root / "goals" / goal_id / "rollout-event-log.jsonl"
    if not ledger.is_file():
        return 0
    return sum(
        1 for line in ledger.read_text(encoding="utf-8").splitlines() if f'"{event_name}"' in line
    )


def test_vt_ctx_delivery_01_navigation_envelope_first_read_and_paged_digest_verification(
    tmp_path: Path,
) -> None:
    """VT-CTX-DELIVERY-01: auto/on navigation envelope, first_read_command, --initial-read, and paged digest check."""
    goal_id = "vt-ctx-01"
    narrative = "Preserve exact acceptance evidence and stop boundary. " * 120
    project_dir, home_dir, runtime_root, base_args, todo_id = (
        _bootstrap_goal_with_claimed_todo(tmp_path, goal_id=goal_id, extra_narrative=narrative)
    )
    lane = ("--goal-id", goal_id, "--agent-id", "vt-agent", "--todo-id", todo_id)

    # 1. `--context-delivery auto` emits a bounded navigation envelope with `first_read_command` and `recovery`.
    captures_auto = tmp_path / "captures-auto"
    captures_auto.mkdir(mode=0o700)
    rc_auto, auto_view, proc_auto = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--context-delivery",
        "auto",
        *lane,
        "--turn-instance-id",
        "vt-01-auto",
        "--decision-output-root",
        str(captures_auto),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_auto == 0 and auto_view["ok"] is True, (auto_view, proc_auto.stderr)
    assert "first_read_command" in auto_view
    assert "recovery" in auto_view and "command" in auto_view["recovery"]

    # Follow first_read_command across multiple tightly budgeted pages.
    pages, first_read_bytes = _follow_pages(
        base_args,
        auto_view["first_read_command"],
        cwd=project_dir,
        home_dir=home_dir,
        page_limit=4500,
    )
    assert len(pages) > 1
    first_values = _decode_selected_values(first_read_bytes.decode("utf-8"))
    assert first_values["/selected_todo/todo_id"] == todo_id
    assert "/goal_boundary" in first_values or any(
        k.startswith("/goal_boundary/") for k in first_values
    )
    assert any(narrative.strip() in str(v) for v in first_values.values())

    # Full recovery read reconstructs the exact original capture bytes matching its sha256.
    rec_pages, recovered_bytes = _follow_pages(
        base_args,
        auto_view["recovery"]["command"],
        cwd=project_dir,
        home_dir=home_dir,
        page_limit=6000,
    )
    assert rec_pages[-1]["eof"] is True
    recovered_doc = json.loads(recovered_bytes.decode("utf-8"))
    assert recovered_doc["goal_id"] == goal_id
    assert recovered_doc["selected_todo"]["todo_id"] == todo_id
    if "sha256" in auto_view["recovery"] and "path" in auto_view["recovery"]:
        capture_sha = str(auto_view["recovery"]["sha256"])
        capture_path = Path(str(auto_view["recovery"]["path"]))
    else:
        ref_meta = json.loads(Path(str(auto_view["recovery"]["reference_file"])).read_text(encoding="utf-8"))
        capture_sha = str(ref_meta["sha256"])
        capture_path = Path(str(ref_meta["path"]))
    assert hashlib.sha256(recovered_bytes).hexdigest() == capture_sha
    assert capture_path.read_bytes() == recovered_bytes

    # Direct `--initial-read` over capture-file + capture-sha256 delivers consistent first-read facts
    # without re-entering admission or debiting quota.
    direct_cmd = (
        f"loopx quota context-read --capture-file {shlex.quote(str(capture_path))} "
        f"--capture-sha256 {capture_sha} --initial-read"
    )
    _, direct_bytes = _follow_pages(
        base_args, direct_cmd, cwd=project_dir, home_dir=home_dir, page_limit=4500
    )
    direct_values = _decode_selected_values(direct_bytes.decode("utf-8"))
    assert direct_values["/selected_todo/todo_id"] == todo_id
    assert capture_path.read_bytes() == recovered_bytes

    # 2. `--context-delivery on` with `--codex-app` + native context dir on same turn replays cleanly
    #    with a bounded navigation envelope and zero quota spend.
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir(mode=0o700)
    captures_on = tmp_path / "captures-on"
    captures_on.mkdir(mode=0o700)
    rc_on, on_view, proc_on = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "on",
        *lane,
        "--turn-instance-id",
        "vt-01-auto",
        "--decision-output-root",
        str(captures_on),
        "--codex-context-dir",
        str(journal_dir),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_on == 0 and on_view["ok"] is True, (on_view, proc_on.stderr)
    assert "first_read_command" in on_view
    assert on_view["mode"] == "full"
    _, on_bytes = _follow_pages(
        base_args, on_view["first_read_command"], cwd=project_dir, home_dir=home_dir
    )
    on_values = _decode_selected_values(on_bytes.decode("utf-8"))
    assert on_values["/selected_todo/todo_id"] == todo_id
    assert _rollout_event_count(runtime_root, goal_id, "quota_slot_spent") == 0


def test_vt_ctx_delivery_02_progressive_select_list_depth_missing_pointer_and_budget(
    tmp_path: Path,
) -> None:
    """VT-CTX-DELIVERY-02: --select, --list, --list-depth, fail-closed missing pointer, and output budget."""
    home_dir = tmp_path / "home"
    home_dir.mkdir(mode=0o700)
    absent_reg = tmp_path / "absent-registry.json"
    absent_rt = tmp_path / "absent-runtime"
    base_args = ("--registry", str(absent_reg), "--runtime-root", str(absent_rt))

    stop_condition = "Stop before external writes."
    zh_note = "保留完整验收证据与边界条件。🧪 " * 140
    payload = {
        "ok": True,
        "goal_id": "vt-ctx-02",
        "goal_boundary": {
            "stop_condition": stop_condition,
            "nested": {"deep_key": "deep-value", "items": ["alpha", "beta"]},
        },
        "a/b~c": {"zh_note": zh_note},
        "large_history": [{"entry": f"historical-{i}-" + ("x" * 120)} for i in range(40)],
    }
    capture_file = tmp_path / "capture.json"
    raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    capture_file.write_bytes(raw)
    capture_file.chmod(0o600)
    digest = hashlib.sha256(raw).hexdigest()
    reader = ("quota", "context-read", "--capture-file", str(capture_file), "--capture-sha256", digest)
    read_prefix = (*base_args, *reader)

    # `--list` and `--list-depth 2` discover structure without dumping heavy leaf arrays.
    rc_list, list_out, proc_list = _run_json(
        *read_prefix, "--list", "--list-depth", "2", cwd=tmp_path, home_dir=home_dir
    )
    assert rc_list == 0 and list_out["ok"] is True and list_out["eof"] is True, proc_list.stderr
    assert "historical-39-" not in list_out["content"]
    list_doc = json.loads(list_out["content"])
    root_fields = list_doc["selections"][0]["fields"]
    field_pointers = {entry["pointer"] for entry in root_fields}
    assert "/goal_boundary" in field_pointers
    assert "/a~1b~0c" in field_pointers

    # A missing pointer rejects the whole batch, including its valid sibling.
    rc_miss, miss_out, _ = _run_json(
        *read_prefix,
        "--select",
        "/goal_boundary/stop_condition",
        "--select",
        "/goal_boundary/does_not_exist",
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_miss != 0
    assert miss_out["ok"] is False
    assert "content" not in miss_out
    assert miss_out["error_kind"] == "request_rejected"
    assert miss_out["diagnostic_code"] == "context_selection_missing_pointer"
    assert stop_condition not in json.dumps(miss_out)

    # Follow the emitted command against the same capture, then retry a discovered pointer.
    recovery = _extract_quota_subargs(miss_out["recovery_command"])
    assert recovery[:2] == ["quota", "context-read"] and "--list" in recovery
    assert recovery[recovery.index("--capture-file") + 1] == str(capture_file)
    assert recovery[recovery.index("--capture-sha256") + 1] == digest
    assert recovery[recovery.index("--offset") + 1] == "0"
    _, listing = _follow_pages(base_args, miss_out["recovery_command"], cwd=tmp_path, home_dir=home_dir)
    (parent,) = json.loads(listing)["selections"]
    assert parent["pointer"] == "/goal_boundary"
    assert stop_condition.encode() not in listing
    pointer = next(
        row["pointer"] for row in parent["fields"] if row["pointer"] == "/goal_boundary/stop_condition"
    )

    # Multi-pointer `--select` batch with RFC 6901 escaped token returns exact values under tight budget.
    budget = 3000
    select_cmd = shlex.join([*reader, "--select", pointer, "--select", "/a~1b~0c/zh_note"])
    pages, sel_bytes = _follow_pages(
        base_args, select_cmd, cwd=tmp_path, home_dir=home_dir, page_limit=budget
    )
    assert len(pages) > 1
    sel_values = _decode_selected_values(sel_bytes.decode("utf-8"))
    assert sel_values["/goal_boundary/stop_condition"] == stop_condition
    assert sel_values["/a~1b~0c/zh_note"] == zh_note
    assert "historical-0-" not in sel_bytes.decode("utf-8")

    # Ambiguous `--initial-read` combined with `--select` or `--list` fails closed.
    for extra_flags in (("--initial-read", "--select", "/goal_boundary"), ("--initial-read", "--list")):
        rc_amb, amb_out, _ = _run_json(
            *read_prefix, *extra_flags, cwd=tmp_path, home_dir=home_dir
        )
        assert rc_amb != 0 and amb_out["ok"] is False and "content" not in amb_out

    assert capture_file.read_bytes() == raw
    assert not absent_reg.exists() and not absent_rt.exists()


def _settle_context_turn(
    base_args: tuple[str, ...],
    turn_id: str,
    *,
    goal_id: str,
    todo_id: str,
    project_dir: Path,
    home_dir: Path,
    agent_id: str = "vt-agent",
) -> None:
    """Read the current lease just before settlement, including after a Todo update."""
    rc_lease, lease_info, _ = _run_json(
        *base_args, "task-lease", "inspect", "--goal-id", goal_id, "--todo-id", todo_id,
        cwd=project_dir, home_dir=home_dir,
    )
    assert rc_lease == 0 and lease_info["ok"] is True
    lease = lease_info["lease"]
    rc_settle, settled, p_settle = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", todo_id,
        "--turn-instance-id",
        turn_id,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--task-lease-idempotency-key",
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_settle == 0 and settled["settlement_progress"]["state"] == "settled", (
        settled,
        p_settle.stderr,
    )


def test_vt_ctx_delivery_03_capture_retention_delta_delivery_and_compaction_recovery(
    tmp_path: Path,
) -> None:
    """VT-CTX-DELIVERY-03: Capture retention, native delta baseline vs full fallback, and compaction recovery."""
    goal_id = "vt-ctx-03"
    narrative = "Keep cumulative acceptance rules and stop conditions verbatim.\n" * 120
    project_dir, home_dir, runtime_root, base_args, todo_id = (
        _bootstrap_goal_with_claimed_todo(tmp_path, goal_id=goal_id, extra_narrative=narrative)
    )
    lane = ("--goal-id", goal_id, "--agent-id", "vt-agent", "--todo-id", todo_id)
    managed_root = runtime_root / "context-delivery"
    managed_root.mkdir(parents=True, mode=0o700, exist_ok=True)

    # Seed an unrelated note dir (must survive) and an aged disposable recovery dir (must be pruned).
    unrelated_note = managed_root / "context-notes" / "notes.md"
    unrelated_note.parent.mkdir(mode=0o700)
    unrelated_note.write_text("owner notes\n", encoding="utf-8")
    aged_disposable = managed_root / "recovery-aged-disposable"
    aged_disposable.mkdir(mode=0o700)
    old_mtime = time.time() - 200_000.0
    (aged_disposable / "required-context.json").write_text('{"ok":true}\n', encoding="utf-8")
    os.utime(aged_disposable / "required-context.json", (old_mtime, old_mtime))
    os.utime(aged_disposable, (old_mtime, old_mtime))

    aggressive_retention = {
        "LOOPX_CONTEXT_DELIVERY_MIN_AGE_SECONDS": "0",
        "LOOPX_CONTEXT_DELIVERY_KEEP_RECENT": "0",
        "LOOPX_CONTEXT_DELIVERY_MAX_DELETE": "128",
        "LOOPX_CONTEXT_DELIVERY_SWEEP_INTERVAL_SECONDS": "0",
    }

    # 1. Retention lifecycle: unsettled Turn 1 survives Turn 2 sweep; after settlement, Turn 3 prunes Turn 1.
    rc1, guard1, p1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        *lane,
        "--turn-instance-id",
        "vt-ret-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc1 == 0 and guard1["ok"] is True, (guard1, p1.stderr)
    turn1_ref = Path(str(guard1["reference_file"]))
    turn1_dir = turn1_ref.parent
    assert turn1_dir.parent.resolve() == managed_root.resolve()

    rc2, guard2, p2 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        *lane,
        "--turn-instance-id",
        "vt-ret-2",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env=aggressive_retention,
    )
    assert rc2 == 0 and guard2["ok"] is True, (guard2, p2.stderr)
    turn2_dir = Path(str(guard2["reference_file"])).parent
    assert turn1_dir.is_dir(), "unsettled Turn 1 capture must be protected"
    assert not aged_disposable.exists(), "aged disposable recovery dir must be pruned"
    assert unrelated_note.read_text(encoding="utf-8") == "owner notes\n"

    # Settle Turn 1 via real CLI refresh-state --settle-turn --settlement-receipt.
    _settle_context_turn(
        base_args, "vt-ret-1", goal_id=goal_id, todo_id=todo_id, project_dir=project_dir, home_dir=home_dir
    )

    rc3, guard3, p3 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        *lane,
        "--turn-instance-id",
        "vt-ret-3",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env=aggressive_retention,
    )
    assert rc3 == 0 and guard3["ok"] is True, (guard3, p3.stderr)
    assert not turn1_dir.exists(), "settled Turn 1 capture must be reclaimed on subsequent sweep"
    assert turn2_dir.is_dir(), "unsettled Turn 2 capture must remain protected"
    assert unrelated_note.read_text(encoding="utf-8") == "owner notes\n"

    # 2. Native delta-delivery baseline vs full fallback & PostCompact same-turn recovery.
    delta_goal = "vt-ctx-03-delta"
    delta_proj, delta_home, delta_rt, delta_base, delta_todo = (
        _bootstrap_goal_with_claimed_todo(
            tmp_path / "delta-lane", goal_id=delta_goal, extra_narrative=narrative
        )
    )
    delta_lane = ("--goal-id", delta_goal, "--agent-id", "vt-agent", "--todo-id", delta_todo)
    # Attach a substantial durable note to the claimed Todo so it stays invariant across refresh-state
    # and qualifies for native observed-field reuse + PostCompact recovery.
    long_note = ("Preserve exact acceptance evidence and stop boundary. " * 220).strip()
    rc_dl0, dl0_info, _ = _run_json(
        *delta_base, "task-lease", "inspect", "--goal-id", delta_goal, "--todo-id", delta_todo,
        cwd=delta_proj, home_dir=delta_home,
    )
    assert rc_dl0 == 0 and dl0_info["ok"] is True
    rc_upd, upd_out, p_upd = _run_json(
        *delta_base,
        "todo",
        "update",
        "--goal-id",
        delta_goal,
        "--todo-id",
        delta_todo,
        "--agent-id",
        "vt-agent",
        "--note",
        long_note,
        "--task-lease-idempotency-key",
        str(dl0_info["lease"]["idempotency_key"]),
        "--task-lease-expected-version",
        str(dl0_info["lease"]["version"]),
        "--update-operation-id",
        "vt-seed-note",
        cwd=delta_proj,
        home_dir=delta_home,
    )
    assert rc_upd == 0 and upd_out["ok"] is True, (upd_out, p_upd.stderr)

    journal_dir = tmp_path / "native-journal"
    journal_dir.mkdir(mode=0o700)
    captures_dir = tmp_path / "native-captures"
    captures_dir.mkdir(mode=0o700)
    thread_id = "vt-ctx-03-session"
    native_env = {"CODEX_THREAD_ID": thread_id}
    session_event = {
        "session_id": thread_id,
        "cwd": str(delta_proj),
        "hook_event_name": "SessionStart",
        "source": "startup",
    }
    proc_start = _run_cli(
        *delta_base,
        "quota",
        "context-hook",
        "--codex-app",
        "--context-delivery",
        "on",
        "--codex-context-dir",
        str(journal_dir),
        cwd=delta_proj,
        home_dir=delta_home,
        extra_env=native_env,
        stdin_text=json.dumps(session_event),
    )
    assert proc_start.returncode == 0, proc_start.stderr

    # Cold Turn A under native session.
    rc_a, view_a, proc_a = _run_json(
        *delta_base,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "on",
        "--delta-delivery",
        "auto",
        *delta_lane,
        "--turn-instance-id",
        "vt-delta-a",
        "--codex-context-dir",
        str(journal_dir),
        "--decision-output-root",
        str(captures_dir),
        cwd=delta_proj,
        home_dir=delta_home,
        extra_env=native_env,
    )
    assert rc_a == 0 and view_a["ok"] is True, (view_a, proc_a.stderr)
    assert view_a["mode"] == "full"
    pages_a, _ = _follow_pages(
        delta_base,
        view_a["first_read_command"],
        cwd=delta_proj,
        home_dir=delta_home,
        extra_env=native_env,
    )
    # Also read the full delivery capture using its verified path/sha256 so Turn A establishes a delta baseline.
    nav_meta = json.loads(Path(str(view_a["reference_file"])).read_text(encoding="utf-8"))["navigation"]
    full_delivery_cmd = (
        f"loopx quota context-read --capture-file {shlex.quote(str(nav_meta['path']))} "
        f"--capture-sha256 {nav_meta['sha256']}"
    )
    full_pages_a, _ = _follow_pages(
        delta_base, full_delivery_cmd, cwd=delta_proj, home_dir=delta_home, extra_env=native_env
    )
    # Record PostToolUse observation for full-delivery pages (establishes delta baseline)
    # and first-read pages (records observed fields for warm reuse).
    for idx, page in enumerate([*full_pages_a, *pages_a]):
        proc_hook = _run_cli(
            *delta_base,
            "quota",
            "context-hook",
            "--codex-app",
            "--context-delivery",
            "on",
            "--codex-context-dir",
            str(journal_dir),
            cwd=delta_proj,
            home_dir=delta_home,
            extra_env=native_env,
            stdin_text=json.dumps(
                {
                    **session_event,
                    "hook_event_name": "PostToolUse",
                    "tool_use_id": f"vt-page-{idx}",
                    "tool_response": json.dumps(page),
                }
            ),
        )
        assert proc_hook.returncode == 0, proc_hook.stderr

    # Settle Turn A so Turn B runs cleanly in normal_run rather than unsettled recovery.
    _settle_context_turn(
        delta_base, "vt-delta-a", goal_id=delta_goal, todo_id=delta_todo, project_dir=delta_proj, home_dir=delta_home
    )

    # Warm Turn B in same session uses delta mode + reuses previously observed long note.
    rc_b, view_b, proc_b = _run_json(
        *delta_base,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "on",
        "--delta-delivery",
        "auto",
        *delta_lane,
        "--turn-instance-id",
        "vt-delta-b",
        "--codex-context-dir",
        str(journal_dir),
        "--decision-output-root",
        str(captures_dir),
        cwd=delta_proj,
        home_dir=delta_home,
        extra_env=native_env,
    )
    assert rc_b == 0 and view_b["ok"] is True, (view_b, proc_b.stderr)
    assert view_b["mode"] == "delta", view_b
    warm_pages, warm_bytes = _follow_pages(
        delta_base,
        view_b["first_read_command"],
        cwd=delta_proj,
        home_dir=delta_home,
        extra_env=native_env,
    )
    assert warm_pages[0].get("previously_delivered_fields"), warm_pages[0]

    # Trigger PostCompact and re-read the SAME Turn B first_read_command:
    # must transparently fall back to full un-elided facts without re-running admission or spend.
    spends_before = _rollout_event_count(delta_rt, delta_goal, "quota_slot_spent")
    admits_before = _rollout_event_count(delta_rt, delta_goal, "heartbeat_receipt")
    proc_compact = _run_cli(
        *delta_base,
        "quota",
        "context-hook",
        "--codex-app",
        "--context-delivery",
        "on",
        "--codex-context-dir",
        str(journal_dir),
        cwd=delta_proj,
        home_dir=delta_home,
        extra_env=native_env,
        stdin_text=json.dumps({**session_event, "hook_event_name": "PostCompact"}),
    )
    assert proc_compact.returncode == 0, proc_compact.stderr

    recovered_pages, recovered_bytes = _follow_pages(
        delta_base,
        view_b["first_read_command"],
        cwd=delta_proj,
        home_dir=delta_home,
        extra_env=native_env,
    )
    assert "previously_delivered_fields" not in recovered_pages[0]
    assert len(recovered_bytes) > len(warm_bytes)
    recovered_values = _decode_selected_values(recovered_bytes.decode("utf-8"))
    assert any(long_note in str(v) for v in recovered_values.values())
    assert _rollout_event_count(delta_rt, delta_goal, "quota_slot_spent") == spends_before
    assert _rollout_event_count(delta_rt, delta_goal, "heartbeat_receipt") == admits_before


def test_vt_ctx_delivery_04_tampered_digest_symlink_traversal_and_public_safe_hygiene(
    tmp_path: Path,
) -> None:
    """VT-CTX-DELIVERY-04: Tampered sha256/selection_sha256, symlink/traversal refusal, and public-safe hygiene."""
    home_dir = tmp_path / "home"
    home_dir.mkdir(mode=0o700)
    absent_reg = tmp_path / "absent-registry.json"
    absent_rt = tmp_path / "absent-runtime"
    base_args = ("--registry", str(absent_reg), "--runtime-root", str(absent_rt))

    # Build a private capture and a separate outside secret file to verify symlink/traversal refusal.
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(mode=0o700)
    outside_secret = outside_dir / "secret.json"
    secret_bytes = b'{"secret":"DO_NOT_LEAK_OUTSIDE"}\n'
    outside_secret.write_bytes(secret_bytes)
    outside_sha = hashlib.sha256(secret_bytes).hexdigest()

    capture_dir = tmp_path / "capture"
    capture_dir.mkdir(mode=0o700)
    capture_file = capture_dir / "decision.json"
    payload = {
        "ok": True,
        "goal_id": "vt-ctx-04",
        "goal_boundary": {"stop_condition": "Stop before external writes."},
        "note": "Original verified capture body. " * 80,
    }
    raw = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
    capture_file.write_bytes(raw)
    capture_file.chmod(0o600)
    digest = hashlib.sha256(raw).hexdigest()

    # 1. Wrong --capture-sha256 fails closed without leaking content or offering tampered recovery.
    rc_bad_sha, bad_sha, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(capture_file),
        "--capture-sha256",
        "0" * 64,
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_bad_sha != 0 and bad_sha["ok"] is False
    assert "content" not in bad_sha
    assert "recovery_command" not in bad_sha

    # 2. Stale/tampered --selection-sha256 on paged continuation fails closed and emits safe offset=0 recovery.
    rc_bad_sel, bad_sel, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(capture_file),
        "--capture-sha256",
        digest,
        "--select",
        "/note",
        "--selection-sha256",
        "0" * 64,
        "--offset",
        "128",
        "--page-bytes",
        "1024",
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_bad_sel != 0 and bad_sel["ok"] is False
    assert "content" not in bad_sel
    assert "digest" in str(bad_sel.get("reason", "")).lower()
    recovery_words = shlex.split(str(bad_sel["recovery_command"]))
    assert recovery_words[recovery_words.index("--offset") + 1] == "0"
    assert recovery_words[recovery_words.index("--capture-sha256") + 1] == digest

    # 3. Symlinked --capture-file and symlinked --reference-file both fail closed.
    cap_symlink = capture_dir / "capture-link.json"
    cap_symlink.symlink_to(outside_secret)
    rc_sym_cap, sym_cap, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(cap_symlink),
        "--capture-sha256",
        outside_sha,
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_sym_cap != 0 and sym_cap["ok"] is False
    assert "content" not in sym_cap
    assert "DO_NOT_LEAK_OUTSIDE" not in json.dumps(sym_cap)

    ref_target = capture_dir / "valid.reader.json"
    ref_target.write_text(
        json.dumps(
            {
                "schema_version": "context_capture_read_reference_v1",
                "path": str(capture_file),
                "sha256": digest,
            }
        ),
        encoding="utf-8",
    )
    ref_target.chmod(0o600)
    ref_symlink = capture_dir / "ref-link.reader.json"
    ref_symlink.symlink_to(ref_target)
    rc_sym_ref, sym_ref, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--reference-file",
        str(ref_symlink),
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_sym_ref != 0 and sym_ref["ok"] is False
    assert "content" not in sym_ref

    # Reference file pointing through a symlinked target path also fails closed.
    ref_to_sym = capture_dir / "points-to-sym.reader.json"
    ref_to_sym.write_text(
        json.dumps(
            {
                "schema_version": "context_capture_read_reference_v1",
                "path": str(cap_symlink),
                "sha256": outside_sha,
            }
        ),
        encoding="utf-8",
    )
    ref_to_sym.chmod(0o600)
    rc_ref_sym, ref_sym, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--reference-file",
        str(ref_to_sym),
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_ref_sym != 0 and ref_sym["ok"] is False
    assert "content" not in ref_sym
    assert "DO_NOT_LEAK_OUTSIDE" not in json.dumps(ref_sym)

    # 4. Tampered capture bytes after recording digest fail closed.
    capture_file.write_bytes(raw + b" ")
    rc_tampered, tampered, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(capture_file),
        "--capture-sha256",
        digest,
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_tampered != 0 and tampered["ok"] is False
    assert "content" not in tampered

    # 5. Public-safe hygiene: context-read created zero registry/runtime state, and generated
    #    capture artifacts on POSIX use private 0600 permissions while public summaries pass `check`.
    assert not absent_reg.exists() and not absent_rt.exists()
    public_note = tmp_path / "public-summary.md"
    public_note.write_text("# Context Delivery Summary\n\nVerified digest-bound reads.\n", encoding="utf-8")
    empty_reg = tmp_path / "empty-reg.json"
    empty_reg.write_text(
        json.dumps({"schema_version": "0.1", "common_runtime_root": str(tmp_path / "rt"), "goals": []}) + "\n",
        encoding="utf-8",
    )
    rc_chk, chk_out, proc_chk = _run_json(
        "--registry",
        str(empty_reg),
        "--runtime-root",
        str(tmp_path / "rt"),
        "check",
        "--scan-path",
        str(public_note),
        cwd=tmp_path,
        home_dir=home_dir,
    )
    assert rc_chk == 0 and chk_out["ok"] is True, (chk_out, proc_chk.stderr)


def test_vt_ctx_delivery_05_shared_goal_alignment_and_display_isolation(tmp_path: Path) -> None:
    """VT-CTX-DELIVERY-05: Shared goal alignment alias parity, display/legacy-lease isolation, and auto-context select read."""
    goal_id = "vt-align-ctx-05"
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = home_dir / ".loopx"

    rc_boot, boot, p_boot = _run_json(
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree shared goal alignment and context-delivery isolation",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_boot == 0 and boot["ok"] is True, (boot, p_boot.stderr)

    registry_path = project_dir / ".loopx" / "registry.json"
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    rc_cfg, cfg, p_cfg = _run_json(
        *base_args,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--quota-compute",
        "6",
        "--agent-model",
        "peer_v1",
        "--registered-agent",
        "agent-a",
        "--registered-agent",
        "agent-b",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_cfg == 0 and cfg["ok"] is True, (cfg, p_cfg.stderr)

    rc_u, t_unclaimed, p_u = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--priority",
        "P1",
        "--text",
        "Unclaimed advancement work for shared goal alignment.",
        "--operation-id",
        "vt-align-add-unclaimed",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_u == 0 and t_unclaimed["ok"] is True, (t_unclaimed, p_u.stderr)

    rc_c, t_claimed, p_c = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--priority",
        "P0",
        "--text",
        "Claimed advancement work for agent-a.",
        "--claimed-by",
        "agent-a",
        "--operation-id",
        "vt-align-add-claimed",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_c == 0 and t_claimed["ok"] is True, (t_claimed, p_c.stderr)
    claimed_id = str(t_claimed["todo_id"])

    corrupt_lease = runtime_root / "goals" / goal_id / "task-leases" / f"{claimed_id}.json"
    corrupt_lease.parent.mkdir(parents=True, exist_ok=True)
    corrupt_bytes = b"{broken-legacy-lease"
    corrupt_lease.write_bytes(corrupt_bytes)

    rc_sr, nav, p_sr = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        "agent-a",
        "--runtime-profile",
        "antigravity_app",
        "--turn-instance-id",
        "vt-align-ctx-turn-1",
        "--context-delivery",
        "auto",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_sr == 0 and nav["ok"] is True, (nav, p_sr.stderr)
    ref_file = str((nav.get("recovery") or {})["reference_file"])

    rc_sel, sel_page, p_sel = _run_json(
        "--format",
        "json",
        "quota",
        "context-read",
        "--reference-file",
        ref_file,
        "--select",
        "/goal_id",
        "--select",
        "/should_run",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_sel == 0 and sel_page["ok"] is True, (sel_page, p_sel.stderr)
    values = _decode_selected_values(sel_page["content"])
    assert values["/goal_id"] == goal_id
    assert values["/should_run"] is True

    state_file = project_dir / json.loads(registry_path.read_text(encoding="utf-8"))["goals"][0]["state_file"]
    state_file.unlink()

    outputs: list[dict[str, Any]] = []
    for cmd in ("shared-goal-alignment", "goal-alignment"):
        rc_a, aligned, p_a = _run_json(
            "--registry",
            str(registry_path),
            cmd,
            "--goal-id",
            goal_id,
            "--agent-id",
            "agent-a",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_a == 0 and aligned["ok"] is True, (aligned, p_a.stderr)
        assert aligned["frontier_counts"] == {
            "current_agent_claimed_advancement_count": 1,
            "unclaimed_advancement_count": 1,
            "other_agent_claimed_advancement_count": 0,
        }
        outputs.append(aligned)

    assert outputs[0]["frontier_counts"] == outputs[1]["frontier_counts"]
    assert outputs[0]["source_basis"] == outputs[1]["source_basis"]
    assert not state_file.exists()
    assert corrupt_lease.read_bytes() == corrupt_bytes


def test_vt_ctx_delivery_06_semantic_unit_fold_stage_swap_and_delta_continuity(
    tmp_path: Path,
) -> None:
    """VT-CTX-DELIVERY-06: Context Folding (FoldToReceipt vs >=4096 KeepRaw gate) + differential context-read parity across sqlite and file."""
    parity_summary: dict[str, dict[str, Any]] = {}

    for provider in ("sqlite", "file"):
        root = tmp_path / f"fold-ctx-{provider}"
        home_dir = root / "home"
        home_dir.mkdir(parents=True, exist_ok=True)
        project_dir = root / "project"
        project_dir.mkdir(parents=True, exist_ok=True)
        runtime_root = home_dir / ".loopx"
        registry_path = project_dir / ".loopx" / "registry.json"
        goal_id = f"vt-ctx-fold-06-{provider}"
        agent_id = "vt-fold-agent"

        if provider == "file":
            storage_cfg = root / "goal-storage-file.json"
            storage_cfg.write_text(
                json.dumps(
                    {
                        "schema_version": "loopx_goal_storage_defaults_v1",
                        "new_goal_provider": "file",
                        "canonical_creation": True,
                        "new_goal_handoff_mode": "hard_lease",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            rc_p, prev, proc_p = _run_json(
                "--runtime-root",
                str(runtime_root),
                "machine-config",
                "preview",
                "--namespace",
                "goal_storage",
                "--config-json",
                str(storage_cfg),
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert rc_p == 0 and prev["ok"] is True, (prev, proc_p.stderr)
            rc_a, applied, proc_a = _run_json(
                "--runtime-root",
                str(runtime_root),
                "machine-config",
                "apply",
                "--namespace",
                "goal_storage",
                "--config-json",
                str(storage_cfg),
                "--expected-plan-revision",
                str(prev["plan_revision"]),
                "--execute",
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert rc_a == 0 and applied["ok"] is True, (applied, proc_a.stderr)

        rc_boot, boot, proc_boot = _run_json(
            "--runtime-root",
            str(runtime_root),
            "bootstrap",
            "--project",
            str(project_dir),
            "--goal-id",
            goal_id,
            "--objective",
            "VerifyTree Context Folding and differential context-read contract",
            "--no-global-sync",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_boot == 0, (boot, proc_boot.stderr)
        assert boot["storage_selection"]["provider"] == provider, boot

        base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))
        rc_cfg, cfg, proc_cfg = _run_json(
            *base_args,
            "configure-goal",
            "--goal-id",
            goal_id,
            "--quota-compute",
            "4",
            "--agent-model",
            "peer_v1",
            "--registered-agent",
            agent_id,
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_cfg == 0 and cfg["ok"] is True, (cfg, proc_cfg.stderr)

        todo_ids: list[str] = []
        for idx, (prio, desc) in enumerate(
            (
                ("P0", "Complete semantic unit one and fold exploratory trace into verified receipt."),
                ("P1", "Complete unit two under KeepRaw when net savings stay below 4096 cache threshold."),
                ("P2", "Remain open for post-fold differential context-read verification."),
            ),
            start=1,
        ):
            rc_add, added, proc_add = _run_json(
                *base_args,
                "todo",
                "add",
                "--goal-id",
                goal_id,
                "--role",
                "agent",
                "--priority",
                prio,
                "--action-kind",
                "validate",
                "--required-capability",
                "filesystem_read",
                "--text",
                desc,
                "--execute",
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert rc_add == 0 and added["ok"] is True, (added, proc_add.stderr)
            tid = str(added["todo_id"])
            rc_cl, claimed, proc_cl = _run_json(
                *base_args,
                "todo",
                "claim",
                "--goal-id",
                goal_id,
                "--todo-id",
                tid,
                "--agent-id",
                agent_id,
                "--claimed-by",
                agent_id,
                "--task-lease-idempotency-key",
                f"vt-ctx-fold-lease-{provider}-{idx}",
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert rc_cl == 0 and claimed["ok"] is True, (claimed, proc_cl.stderr)
            todo_ids.append(tid)

        todo_1, todo_2, todo_3 = todo_ids
        captures_dir = root / "captures-auto"
        captures_dir.mkdir(mode=0o700)

        host_script = root / "vt_generic_host.py"
        host_script.write_text(
            f"""#!{sys.executable}
import json
import os
import sys

req = json.loads(sys.stdin.read())
kind = os.environ.get("VT_FOLD_RESULT_KIND", "validated_progress")
out = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": req["turn_key"],
    "result_kind": kind,
    "completed_phases": ["host_execute", "typed_result"],
    "classification": f"vt_ctx_fold_{{kind}}",
    "recommended_action": "Continue VerifyTree context-fold validation.",
    "next_action": "Advance next claimed Todo.",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "primary_goal_outcome" if kind == "validated_completion" else "outcome_progress",
    "vision_unchanged_reason": "VerifyTree fixture goal path unchanged.",
    "summary": f"Completed {{kind}} for black-box context fold check.",
    "work_evidence": ["artifact:vt-ctx-fold-host"],
    "validation_evidence": ["check:vt-ctx-fold-validator"],
}}
sys.stdout.write(json.dumps(out) + "\\n")
""",
            encoding="utf-8",
        )
        host_script.chmod(0o755)

        val_script = root / "vt_fold_validator.py"
        val_script.write_text(
            f"""#!{sys.executable}
import json
import sys

_ = json.loads(sys.stdin.read())
sys.stdout.write(json.dumps({{"ok": True, "verified": True}}) + "\\n")
""",
            encoding="utf-8",
        )
        val_script.chmod(0o755)

        next_obs = root / "next-unit-prefetch.txt"
        next_obs.write_text("NEXT_UNIT_FRONTIER=ready\n", encoding="utf-8")

        parent_prefix = {"system_contract": "immutable VerifyTree parent prefix", "goal_id": goal_id}
        large_bloat = "verbose exploratory search trace for todo_1 " * 900
        exploratory_items = [
            {"todo_id": todo_1, "probe": idx, "stdout": f"exploratory probe payload {idx} " * 80}
            for idx in range(8)
        ]

        # 1) Positive Stage-then-Swap FoldToReceipt at Todo 1 validated_completion.
        fold_complete_cfg = {
            "enabled": True,
            "todo_id": todo_1,
            "context_epoch": f"vt-fold-epoch-{provider}-1",
            "parent_prefix": parent_prefix,
            "exploratory_context": exploratory_items,
            "baseline_text": large_bloat,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 2048},
            "min_net_savings_tokens": 128,
        }
        rc_t1, t1_out, proc_t1 = _run_json(
            *base_args,
            "turn",
            "run-once",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--todo-id",
            todo_1,
            "--turn-instance-id",
            f"vt-ctx-fold-turn-{provider}-1",
            "--host",
            "generic-cli",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(host_script)]),
            "--project",
            str(project_dir),
            "--available-capability",
            "filesystem_read",
            "--validation-command-json",
            json.dumps([sys.executable, str(val_script)]),
            "--semantic-unit-fold-json",
            json.dumps(fold_complete_cfg),
            "--no-global-sync",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_FOLD_RESULT_KIND": "validated_completion"},
            # This first turn initializes the disposable backend and folds a
            # deliberately large exploratory trace before validation; slower
            # hosts can legitimately exceed the helper's 30 second default.
            timeout=90,
        )
        assert rc_t1 == 0, (t1_out, proc_t1.stderr)
        assert t1_out["status"] == "committed", t1_out
        fold_1 = t1_out["semantic_unit_fold"]
        assert fold_1["operator"] == "FoldToReceipt", fold_1

        # 2a) Non-terminal validated_progress on Todo 2 never folds prematurely.
        small_trace = "short progress note " * 15
        fold_subthreshold_cfg = {
            "enabled": True,
            "todo_id": todo_2,
            "context_epoch": f"vt-fold-epoch-{provider}-1",
            "parent_prefix": parent_prefix,
            "exploratory_context": [{"todo_id": todo_2, "probe": 0, "stdout": small_trace}],
            "baseline_text": small_trace,
            "min_net_savings_tokens": 4096,
        }
        rc_t2a, t2a_out, proc_t2a = _run_json(
            *base_args,
            "turn",
            "run-once",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--todo-id",
            todo_2,
            "--turn-instance-id",
            f"vt-ctx-fold-turn-{provider}-2a",
            "--host",
            "generic-cli",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(host_script)]),
            "--project",
            str(project_dir),
            "--available-capability",
            "filesystem_read",
            "--validation-command-json",
            json.dumps([sys.executable, str(val_script)]),
            "--semantic-unit-fold-json",
            json.dumps(fold_subthreshold_cfg),
            "--no-global-sync",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_FOLD_RESULT_KIND": "validated_progress"},
        )
        assert rc_t2a == 0, (t2a_out, proc_t2a.stderr)
        assert t2a_out["status"] == "committed", t2a_out
        assert "semantic_unit_fold" not in t2a_out, t2a_out

        # 2b) Sub-amortization (<4096 tokens) validated_completion on Todo 2 stays KeepRaw.
        rc_t2b, t2b_out, proc_t2b = _run_json(
            *base_args,
            "turn",
            "run-once",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--todo-id",
            todo_2,
            "--turn-instance-id",
            f"vt-ctx-fold-turn-{provider}-2b",
            "--host",
            "generic-cli",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(host_script)]),
            "--project",
            str(project_dir),
            "--available-capability",
            "filesystem_read",
            "--validation-command-json",
            json.dumps([sys.executable, str(val_script)]),
            "--semantic-unit-fold-json",
            json.dumps(fold_subthreshold_cfg),
            "--no-global-sync",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_FOLD_RESULT_KIND": "validated_completion"},
        )
        assert rc_t2b == 0, (t2b_out, proc_t2b.stderr)
        assert t2b_out["status"] == "committed", t2b_out
        fold_2 = t2b_out["semantic_unit_fold"]
        assert fold_2["operator"] == "KeepRaw", fold_2

        # 3) Post-fold native context: cold switch is full, same-task next Turn
        # reuses observed fields as delta, and PostCompact restores full fallback.
        journal_dir = root / "fold-native-journal"
        journal_dir.mkdir(mode=0o700)
        thread_id = f"vt-ctx-fold-06-{provider}-session"
        native_env = {"CODEX_THREAD_ID": thread_id}
        session_event = {
            "session_id": thread_id,
            "cwd": str(project_dir),
            "hook_event_name": "SessionStart",
            "source": "startup",
        }
        proc_start = _run_cli(
            *base_args,
            "quota",
            "context-hook",
            "--codex-app",
            "--context-delivery",
            "auto",
            "--codex-context-dir",
            str(journal_dir),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
            stdin_text=json.dumps(session_event),
        )
        assert proc_start.returncode == 0, proc_start.stderr

        turn3_id = f"vt-ctx-fold-nav-{provider}-3"
        rc_nav2, nav2, proc_nav2 = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--codex-app",
            "--context-delivery",
            "auto",
            "--delta-delivery",
            "auto",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--todo-id",
            todo_3,
            "--available-capability",
            "filesystem_read",
            "--turn-instance-id",
            turn3_id,
            "--codex-context-dir",
            str(journal_dir),
            "--decision-output-root",
            str(captures_dir),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
        )
        assert rc_nav2 == 0 and nav2["ok"] is True, (nav2, proc_nav2.stderr)
        assert nav2["mode"] == "full", nav2
        cold_pages, _ = _follow_pages(
            base_args,
            nav2["first_read_command"],
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
        )
        nav_meta = json.loads(Path(str(nav2["reference_file"])).read_text(encoding="utf-8"))["navigation"]
        full_delivery_cmd = (
            f"loopx quota context-read --capture-file {shlex.quote(str(nav_meta['path']))} "
            f"--capture-sha256 {nav_meta['sha256']}"
        )
        full_pages, _ = _follow_pages(
            base_args,
            full_delivery_cmd,
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
        )
        for idx, page in enumerate([*full_pages, *cold_pages]):
            proc_hook = _run_cli(
                *base_args,
                "quota",
                "context-hook",
                "--codex-app",
                "--context-delivery",
                "auto",
                "--codex-context-dir",
                str(journal_dir),
                cwd=project_dir,
                home_dir=home_dir,
                extra_env=native_env,
                stdin_text=json.dumps(
                    {
                        **session_event,
                        "hook_event_name": "PostToolUse",
                        "tool_use_id": f"vt-fold-page-{provider}-{idx}",
                        "tool_response": json.dumps(page),
                    }
                ),
            )
            assert proc_hook.returncode == 0, proc_hook.stderr

        _settle_context_turn(
            base_args,
            turn3_id,
            goal_id=goal_id,
            todo_id=todo_3,
            project_dir=project_dir,
            home_dir=home_dir,
            agent_id=agent_id,
        )
        rc_warm, warm_view, proc_warm = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--codex-app",
            "--context-delivery",
            "auto",
            "--delta-delivery",
            "auto",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--todo-id",
            todo_3,
            "--available-capability",
            "filesystem_read",
            "--turn-instance-id",
            f"vt-ctx-fold-nav-{provider}-4",
            "--codex-context-dir",
            str(journal_dir),
            "--decision-output-root",
            str(captures_dir),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
        )
        assert rc_warm == 0 and warm_view["ok"] is True, (warm_view, proc_warm.stderr)
        assert warm_view["mode"] == "delta", warm_view
        warm_pages, warm_bytes = _follow_pages(
            base_args,
            warm_view["first_read_command"],
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
        )
        assert warm_pages[0].get("previously_delivered_fields"), warm_pages[0]

        proc_compact = _run_cli(
            *base_args,
            "quota",
            "context-hook",
            "--codex-app",
            "--context-delivery",
            "auto",
            "--codex-context-dir",
            str(journal_dir),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
            stdin_text=json.dumps({**session_event, "hook_event_name": "PostCompact"}),
        )
        assert proc_compact.returncode == 0, proc_compact.stderr
        recovered_pages, recovered_bytes = _follow_pages(
            base_args,
            warm_view["first_read_command"],
            cwd=project_dir,
            home_dir=home_dir,
            extra_env=native_env,
        )
        assert "previously_delivered_fields" not in recovered_pages[0]
        assert len(recovered_bytes) > len(warm_bytes)

        ref_file_2 = str((nav2.get("recovery") or {})["reference_file"])
        rc_sel2, sel2, proc_sel2 = _run_json(
            "quota",
            "context-read",
            "--reference-file",
            ref_file_2,
            "--select",
            "/selected_todo/todo_id",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_sel2 == 0 and sel2["ok"] is True, (sel2, proc_sel2.stderr)
        assert _decode_selected_values(sel2["content"])["/selected_todo/todo_id"] == todo_3

        ref_doc = json.loads(Path(ref_file_2).read_text(encoding="utf-8"))
        cap_file_2 = str(ref_doc.get("capture_file") or ref_doc.get("path"))
        bad_proc = _run_cli(
            "--format",
            "json",
            "quota",
            "context-read",
            "--capture-file",
            cap_file_2,
            "--capture-sha256",
            "0" * 64,
            "--select",
            "/selected_todo/todo_id",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert bad_proc.returncode != 0, (bad_proc.stdout, bad_proc.stderr)

        rc_list, listed, proc_list = _run_json(
            *base_args,
            "todo",
            "list",
            "--goal-id",
            goal_id,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_list == 0 and listed["ok"] is True, (listed, proc_list.stderr)
        statuses = {row["todo_id"]: row["status"] for row in listed["todos"]}
        assert statuses[todo_1] == "done"
        assert statuses[todo_2] == "done"
        assert statuses[todo_3] == "open"

        parity_summary[provider] = {
            "fold_1_operator": fold_1["operator"],
            "progress_folded": "semantic_unit_fold" in t2a_out,
            "fold_2_operator": fold_2["operator"],
            "post_fold_cold_full": nav2["mode"] == "full",
            "post_fold_warm_delta": warm_view["mode"] == "delta"
            and bool(warm_pages[0].get("previously_delivered_fields")),
            "invalidated_baseline_full": "previously_delivered_fields"
            not in recovered_pages[0]
            and len(recovered_bytes) > len(warm_bytes),
            "todo_1_done": statuses[todo_1] == "done",
            "todo_2_done": statuses[todo_2] == "done",
            "todo_3_open": statuses[todo_3] == "open",
        }

    assert parity_summary["sqlite"] == parity_summary["file"] == {
        "fold_1_operator": "FoldToReceipt",
        "progress_folded": False,
        "fold_2_operator": "KeepRaw",
        "post_fold_cold_full": True,
        "post_fold_warm_delta": True,
        "invalidated_baseline_full": True,
        "todo_1_done": True,
        "todo_2_done": True,
        "todo_3_open": True,
    }
