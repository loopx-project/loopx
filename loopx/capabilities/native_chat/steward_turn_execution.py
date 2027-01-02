"""Execution orchestration for native Steward Turn workers."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from functools import partial
import json
from pathlib import Path
import sys
import time
from typing import Any, Protocol, cast

from ...control_plane.effect_runtime import EffectRuntimeLockTimeout, EffectRuntimeResponseAmbiguous
from ...control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from ...control_plane.quota.effective_action import EffectiveAction
from ...control_plane.turn_driver.decision_capture import (
    MAX_HOST_RESULT_CORRECTIONS,
    RESULT_KIND_GUIDANCE,
    InvalidCorrectionFormat,
)
from ...file_lock import LockAcquireTimeoutError, exclusive_file_lock
from .steward_turn_common import (
    StewardTurnHostProtocol,
    append_native_result,
    as_dict,
    as_dict_list,
    as_mapping,
    as_optional_dict,
    delivered_live_steer,
    native_steward_client_id,
    steward_monitor_for,
)
from .steward_turn_context import (
    MONITOR_REPORT_VALIDATOR,
    ExecutionReportServiceProtocol,
    build_steward_turn_prompt,
    finalize_steward_execution_response,
    section_monitor_report,
)


_INTERNAL_CONTROL_PAYLOAD_MARKERS = (
    "<loopx-review-json>",
    "</loopx-review-json>",
    '"inbox_actions"',
    '"inbox_read"',
    '"read_token"',
    '"peer_read_tokens"',
    '"acknowledge_command"',
    '"steward_actions"',
)

_STEERED_RAW_WAIT_CLASSIFICATIONS = frozenset({
    "no_typed_host_result",
    "unsupported_host_result_kind",
    "missing_host_execution_evidence",
})


_INBOX_LOCK_RETRY_DELAYS = (1.0, 2.0)


def _is_safe_visible_steered_answer(raw_visible: str) -> bool:
    """Reject raw/truncated JSON or private control envelopes from steered reply promotion."""
    text = raw_visible.strip()
    if not text:
        return False
    if text[0] in "{[":
        return False
    if text.startswith("```"):
        lines = text.splitlines()
        body = "\n".join(lines[1:]).lstrip() if len(lines) > 1 else ""
        if body.startswith(("{", "[")):
            return False
    lowered = text.lower()
    return not any(marker in lowered for marker in _INTERNAL_CONTROL_PAYLOAD_MARKERS)


_MANAGED_RESULT_LABELS: dict[str, dict[str, str]] = {
    "zh": {
        "validated_progress": "已推进",
        "validated_completion": "已完成",
        "user_action_required": "需要你拍板",
        "replan_required": "已完成重规划",
        "repair_required": "需修复",
        "iteration_failed": "本轮失败",
        "evidence": "关键产出",
        "next": "下一步",
        "action": "需要你处理",
    },
    "en": {
        "validated_progress": "Progress",
        "validated_completion": "Completed",
        "user_action_required": "Action needed",
        "replan_required": "Replanned",
        "repair_required": "Repair needed",
        "iteration_failed": "Iteration failed",
        "evidence": "Key updates",
        "next": "Next step",
        "action": "Action required",
    },
    "ja": {
        "validated_progress": "進捗あり",
        "validated_completion": "完了",
        "user_action_required": "確認が必要",
        "replan_required": "再計画済み",
        "repair_required": "修復が必要",
        "iteration_failed": "実行失敗",
        "evidence": "主な成果",
        "next": "次のステップ",
        "action": "対応が必要",
    },
}


_QUOTE_PAIRS: dict[str, str] = {
    "`": "`",
    '"': '"',
    "\u201c": "\u201d",
    "\u2018": "\u2019",
    "\u300c": "\u300d",
    "\u300e": "\u300f",
}


def _strip_quoted_spans(text: str) -> str:
    """Remove inline quoted/code spans line-by-line so foreign quoted tokens do not hijack locale."""
    out_lines: list[str] = []
    for line in text.splitlines():
        buf: list[str] = []
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            closer = _QUOTE_PAIRS.get(ch)
            if closer is None and ch == "'" and (i == 0 or not line[i - 1].isascii() or not line[i - 1].isalpha()):
                closer = "'"
            if closer is not None:
                end = line.find(closer, i + 1)
                while closer == "'" and end != -1 and end + 1 < n and line[end + 1].isascii() and line[end + 1].isalpha():
                    end = line.find(closer, end + 1)
                if end != -1:
                    buf.append(" ")
                    i = end + 1
                    continue
            buf.append(ch)
            i += 1
        out_lines.append("".join(buf))
    return "\n".join(out_lines)


def _has_script_char(text: str) -> bool:
    return any(
        (ch.isascii() and ch.isalpha()) or ("\u3040" <= ch <= "\u30ff") or ("\u4e00" <= ch <= "\u9fff")
        for ch in text
    )


def _count_ascii_words(text: str) -> int:
    words = 0
    run = 0
    for ch in text:
        if ch.isascii() and ch.isalpha():
            run += 1
        else:
            if run >= 2:
                words += 1
            run = 0
    if run >= 2:
        words += 1
    return words


def _detect_display_locale(*texts: str) -> str:
    combined = "\n".join(t for t in texts if t)
    if not combined.strip():
        return "zh"
    unquoted = _strip_quoted_spans(combined)
    active = unquoted if _has_script_char(unquoted) else combined
    kana = sum(1 for ch in active if "\u3040" <= ch <= "\u30ff")
    han = sum(1 for ch in active if "\u4e00" <= ch <= "\u9fff")
    cjk = kana + han
    if cjk == 0:
        return "en"
    latin_words = _count_ascii_words(active)
    if latin_words >= 4 and latin_words > cjk * 2:
        return "en"
    if kana > 0 and (han == 0 or kana * 5 >= cjk):
        return "ja"
    return "zh"


def _request_language_hint(
    native_request: Mapping[str, object] | None,
    *,
    authority: Mapping[str, object] | None = None,
) -> str:
    auth: Mapping[str, object] = as_mapping(authority)
    if not auth and isinstance(native_request, Mapping):
        try:
            from ...control_plane.turn_driver.host_candidate import extract_turn_authority

            auth = as_mapping(extract_turn_authority(native_request))
        except Exception:
            auth = {}
    model_input = as_mapping(auth.get("_model_input"))
    req_map = as_mapping(native_request)
    contexts = (
        auth,
        as_mapping(req_map.get("work_contract")),
        as_mapping(model_input.get("task_context")),
        as_mapping(auth.get("task_context")),
        as_mapping(req_map.get("task_context")),
        as_mapping(as_mapping(req_map.get("turn_envelope")).get("action")),
    )
    objectives: list[str] = []
    for ctx in contexts:
        if not ctx:
            continue
        replan_ctx = as_mapping(as_mapping(ctx.get("autonomous_replan_obligation")).get("replan_context"))
        for goal_node in (
            as_mapping(as_mapping(ctx.get("planning_horizon")).get("core_goal")),
            as_mapping(ctx.get("core_goal")),
            as_mapping(replan_ctx.get("core_goal")),
        ):
            obj_text = goal_node.get("objective")
            if isinstance(obj_text, str) and obj_text.strip() and obj_text.strip() not in objectives:
                objectives.append(obj_text.strip())
    if objectives:
        return "\n".join(objectives)
    for ctx in contexts:
        if not ctx:
            continue
        todo_text = as_mapping(ctx.get("selected_todo")).get("text") or ctx.get("selected_todo_text")
        if isinstance(todo_text, str) and todo_text.strip():
            return todo_text.strip()
    return ""


def _managed_answer(built: Mapping[str, object], *, context_text: str = "") -> str:
    from ...control_plane.content_digest import ENVELOPED_SHA256_PATTERN

    kind = str(built.get("result_kind") or "").strip()
    summary = str(built.get("summary") or "").strip()
    next_action = str(built.get("next_action") or "").strip()
    if kind == "wait":
        if ENVELOPED_SHA256_PATTERN.fullmatch(summary):
            return next_action
        return summary

    raw_evidence = built.get("work_evidence")
    evidence: list[str] = []
    if isinstance(raw_evidence, list):
        for entry in raw_evidence:
            if not isinstance(entry, str):
                continue
            item = " ".join(entry.split())
            if item and item != summary and item not in evidence:
                evidence.append(item)
            if len(evidence) >= 3:
                break

    if not summary and not next_action and not evidence:
        return ""

    # Prefer the Goal's language when present; otherwise follow the reply prose itself.
    locale = _detect_display_locale(context_text) if context_text.strip() else _detect_display_locale(summary, next_action, *evidence)
    labels = _MANAGED_RESULT_LABELS.get(locale, _MANAGED_RESULT_LABELS["zh"])
    status_label = labels.get(kind)

    sections: list[str] = []
    if status_label and summary:
        sections.append(f"**{status_label}**\n\n{summary}")
    elif summary:
        sections.append(summary)
    elif status_label:
        sections.append(f"**{status_label}**")

    if evidence:
        bullets = "\n".join(f"- {item}" for item in evidence)
        sections.append(f"**{labels['evidence']}**\n{bullets}")

    if next_action and next_action != summary:
        next_heading = labels["action"] if kind == "user_action_required" else labels["next"]
        sections.append(f"**{next_heading}**\n{next_action}")

    return "\n\n".join(sections)


def _resolve_live_steered_wait_answer(
    store: object,
    *,
    session_id: str,
    turn_id: str,
    built: Mapping[str, object],
    response: Mapping[str, object],
    managed_answer: str,
) -> str:
    """Return a safe user-visible answer for a wait Turn only after a confirmed mid-turn steer."""
    if not delivered_live_steer(store, session_id, turn_id):
        return ""
    raw_visible = str(response.get("message") or "").strip()
    if built.get("classification") in _STEERED_RAW_WAIT_CLASSIFICATIONS:
        return raw_visible if _is_safe_visible_steered_answer(raw_visible) else ""
    if managed_answer and _is_safe_visible_steered_answer(managed_answer):
        return managed_answer
    return raw_visible if _is_safe_visible_steered_answer(raw_visible) else ""


class _GuardOwnerProtocol(Protocol):
    _launch_guard: Callable[[], AbstractContextManager[None]] | None


class _TurnAdapterProtocol(Protocol):
    def start_turn(
        self,
        message: str,
        event_sink: Callable[[str, dict[str, object]], None] | None = None,
        *, on_usage_observed: Callable[[Mapping[str, object]], None] | None = None,
    ) -> dict[str, object]: ...

    def start_native_task_turn(
        self,
        message: str,
        event_sink: Callable[[str, dict[str, object]], None] | None,
        policy: dict[str, object],
        *,
        attachments: list[dict[str, object]] | None = None,
        on_usage_observed: Callable[[Mapping[str, object]], None] | None = None,
    ) -> dict[str, object]: ...


def _resolve_turn_selection_recovery(
    host: StewardTurnHostProtocol,
    *,
    session_id: str,
    turn_id: str,
    turn: Mapping[str, object],
    request: Mapping[str, object],
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    actor = as_mapping(request["actor"])
    turn_instance_id = str(request["turn_instance_id"])
    original_client = (
        "managed." + turn_instance_id.removeprefix("managed-session.")
        if actor.get("schema_version") == "loopx_managed_session_actor_v0"
        else native_steward_client_id(actor, turn_instance_id)
    )
    original = host.store.turn_for_client(session_id, original_client) if request.get("work_kind") == "report" else None
    selection_recovery = (
        host.report_selection_recovery(original) if original and original.get("turn_id") != turn_id else None
    )
    resumed_client = (
        original_client + ".admission-resume"
        if actor.get("schema_version") == "loopx_managed_session_actor_v0"
        else native_steward_client_id(actor, turn_instance_id + ".admission-resume")
    )
    if selection_recovery and turn.get("client_turn_id") == resumed_client:
        retry_client = (
            original_client + ".admission-retry"
            if actor.get("schema_version") == "loopx_managed_session_actor_v0"
            else native_steward_client_id(actor, turn_instance_id + ".admission-retry")
        )
        retry = host.store.turn_for_client(session_id, retry_client)
        if retry is None:
            raise ValueError("the original admission probe is unavailable")
        if original is None:
            raise ValueError("the original report Turn is unavailable")
        selection_recovery = host.report_selection_recovery(original, probe_turn=retry)
        if selection_recovery is None:
            raise ValueError("the original admission probe has no canonical journal")
    return original, selection_recovery


def _allows_contract_correction(
    candidate: Mapping[str, object] | None, *, expected_turn_key: str, allow_completion: bool,
) -> bool:
    if candidate is None or candidate.get("turn_key", expected_turn_key) != expected_turn_key:
        return False
    kind = candidate.get("result_kind")
    return allow_completion or not (isinstance(kind, str) and kind.strip() == "validated_completion")


def _finalize_candidate_and_build_result(
    host: StewardTurnHostProtocol,
    *,
    native_request: Mapping[str, object],
    response: Mapping[str, object],
    actor: Mapping[str, object],
    request: Mapping[str, object],
    context: Mapping[str, object],
    adapter: object,
    reports: ExecutionReportServiceProtocol | None,
    governance_work: bool,
    report_work: bool,
    managed_completion: bool,
    steward_advancement: bool,
    steward_actions_state: dict[str, object],
    current_fn: Callable[[dict[str, object] | None], None],
    normalize_advancement: Callable[[Mapping[str, object]], dict[str, object]],
    normalize_report: Callable[[Mapping[str, object]], dict[str, object]],
) -> tuple[dict[str, object], bool]:
    from ...chat.oar_chat_adapter import OarChatAdapter
    from ...control_plane.turn_driver.host_candidate import build_result, parse_model_json
    from .antigravity_adapter import AntigravityAdapter

    candidate = parse_model_json(str(response.get("message") or ""))
    # build_result supplies the request key and may normalize a forbidden kind to wait.
    # Neither transformation may authorize an extra model call.
    may_correct = _allows_contract_correction(
        candidate, expected_turn_key=str(native_request.get("turn_key") or ""),
        allow_completion=not governance_work and managed_completion,
    )
    kernel_candidate = as_dict(candidate) if isinstance(candidate, Mapping) else None
    if kernel_candidate is not None and actor.get("schema_version") == "loopx_managed_session_actor_v0":
        kernel_candidate.pop("inbox_actions", None)
        kernel_candidate.pop("inbox_read", None)
    if (managed_completion or steward_advancement or governance_work) and kernel_candidate is not None:
        from ...control_plane.turn_driver.host_candidate import normalize_turn_evidence_candidate
        from .steward_commands import native_goal_source

        def _evidence_runtime_root() -> Path | None:
            controller, gid = getattr(host, "controller", None), actor.get("goal_id")
            if controller is None or not isinstance(gid, str) or not gid:
                return None
            try:
                root = native_goal_source(controller, gid)[1]
                return root if isinstance(root, Path) else None
            except Exception:  # noqa: BLE001
                return None

        kernel_candidate = normalize_turn_evidence_candidate(
            kernel_candidate, turn_key=str(native_request.get("turn_key") or ""), runtime_root_resolver=_evidence_runtime_root,
        )
    if steward_advancement and not governance_work and kernel_candidate is not None:
        if steward_actions_state.get("monitor_id"):
            section_monitor_report(kernel_candidate)
        steward_actions_state.update(host._normalize_steward_actions(kernel_candidate, context))
        kernel_candidate.pop("context_handoff", None)
        kernel_candidate.pop("steward_user_actions", None)
        kernel_candidate.pop("steward_owner_report", None)
        kernel_candidate = normalize_advancement(kernel_candidate)
    elif governance_work and kernel_candidate is not None:
        kernel_candidate.pop("context_handoff", None)
        kernel_candidate.pop("steward_user_actions", None)
        kernel_candidate.pop("steward_owner_report", None)
        kernel_candidate = normalize_advancement(kernel_candidate)
    if (
        governance_work
        and kernel_candidate
        and kernel_candidate.get("result_kind") not in {"replan_required", "wait", "user_action_required", "iteration_failed"}
    ):
        kernel_candidate = {
            "result_kind": "wait",
            "classification": "report_replan_not_settled",
            "next_action": "Retain the original report until its native semantic replan is settled.",
        }
    if (
        report_work
        and not governance_work
        and kernel_candidate
        and kernel_candidate.get("result_kind") in {"validated_progress", "validated_completion"}
    ):
        observed = host._observe(actor)
        with host.controller.lock, host._report_fence(request):
            current_fn(observed)
            assert reports is not None
            reports.freeze(request, kernel_candidate)
            # This finite task's postcondition is the complete validated
            # generation, not the model's choice of progress wording.
            # The kernel still runs its independent validator and lease
            # fence before closing only this window's generation Todo.
            kernel_candidate = normalize_report(kernel_candidate)
    host_name = (
        "Antigravity"
        if isinstance(adapter, AntigravityAdapter)
        else f"OAR ({adapter.display_name})"
        if isinstance(adapter, OarChatAdapter)
        else "Codex app-server"
    )
    built = build_result(
        native_request,
        kernel_candidate,
        host_name=host_name,
        allow_completion=bool((report_work or managed_completion or steward_advancement) and not governance_work),
    )
    return as_dict(built), may_correct


def _remediation_raw_reply_matches_turn(
    raw_message: str,
    *,
    expected_turn_key: str,
    allow_completion: bool = False,
) -> str | None:
    from ...control_plane.turn_driver.host_candidate import (
        ACCEPTED_RESULT_KINDS,
        parse_model_json,
    )

    raw_candidate = parse_model_json(raw_message)
    if raw_candidate is None:
        raise InvalidCorrectionFormat("The last correction was not a JSON object.")
    if not _allows_contract_correction(
        raw_candidate, expected_turn_key=expected_turn_key, allow_completion=allow_completion,
    ):
        return None
    raw_kind = raw_candidate.get("result_kind")
    normalized_kind = raw_kind.strip() if isinstance(raw_kind, str) else ""
    if normalized_kind == "validated_completion":
        return normalized_kind
    if normalized_kind not in ACCEPTED_RESULT_KINDS:
        raise InvalidCorrectionFormat(RESULT_KIND_GUIDANCE)
    return normalized_kind


def execute_steward_turn(
    host: StewardTurnHostProtocol,
    *,
    session_id: str,
    turn_id: str,
    adapter: object,
    event_sink: object,
    context: dict[str, object],
    normalize_advancement: Callable[[Mapping[str, object]], dict[str, object]],
    normalize_report: Callable[[Mapping[str, object]], dict[str, object]],
    is_replan_deferral: Callable[[Mapping[str, object]], bool],
) -> dict[str, object]:
    """Run in the original Chat worker, through all native settlement owners."""
    from ...chat.oar_chat_adapter import OarChatAdapter
    from ...cli_runtime import _build_selected_parser
    from ...cli_commands.context_machine import OpeningRetention
    from ...cli_commands.turn import handle_turn_command
    from ...cli_commands.turn_action_selection import NativeTaskSelector
    from .managed_goal_continuation import current_advancement_choice
    from .managed_inbox_read import ManagedInbox, managed_inbox_read
    from ...control_plane.turn_driver.host_candidate import build_result, extract_turn_authority
    from .antigravity_adapter import AntigravityAdapter
    from .codex_adapter import CodexAppServerAdapter, CodexNetworkTaskGuard
    from ...control_plane.turn_driver.command_validation import CanonicalTaskValidationUnavailable
    from .steward_managed_mode import ManagedSessionTurn
    from .steward_commands import native_goal_source
    from .steward_reports import report_service

    turn_raw = host.store.load_turn(session_id, turn_id)
    if turn_raw is None:
        raise ValueError("the accepted Turn is unavailable")
    turn = as_dict(turn_raw)
    request = as_dict(turn["loopx_request"])
    original, selection_recovery = _resolve_turn_selection_recovery(
        host, session_id=session_id, turn_id=turn_id, turn=turn, request=request
    )
    admitted = host._admit(request, turn=turn, selection_recovery=selection_recovery)
    actor = as_mapping(admitted["actor"])
    local_session = actor.get("schema_version") == "loopx_managed_session_actor_v0"
    report_work = request.get("work_kind") == "report"
    review_page = request.get("material_review_page_ref")
    managed_native = local_session and request.get("work_kind") == "native_turn"
    steward_advancement = not local_session and not report_work
    managed_turn = ManagedSessionTurn(host.controller) if local_session and not report_work else None
    if admitted["observation_only"]:
        monitor = steward_monitor_for(host.controller)
        todo = next(
            (row for row in as_dict_list(monitor.todos(dict(actor))) if row.get("todo_id") == request.get("todo_id")),
            None,
        )
        if todo is None:
            raise ValueError("the original steward monitor Todo is unavailable")
        return as_dict(monitor.observe(host=host, request=request, turn=turn, context=context, todo=todo))
    if local_session and not isinstance(adapter, (CodexAppServerAdapter, OarChatAdapter)):
        raise ValueError("native steward work requires the original Codex app-server or OAR adapter")
    if local_session and isinstance(adapter, OarChatAdapter):
        if request.get("host") != "oar" or adapter.permission_mode != "unrestricted_explicit":
            raise ValueError("native OAR managed work requires an explicitly authorized unrestricted OAR session")
    if local_session and isinstance(adapter, CodexAppServerAdapter) and request.get("host") != "codex-app-server":
        raise ValueError("native Codex managed work requires the codex-app-server host")
    if not local_session and not isinstance(adapter, (CodexAppServerAdapter, AntigravityAdapter)):
        raise ValueError("native steward work requires the original Codex app-server or Antigravity adapter")
    # Only an admitted local member can recover the selector's private Quota capture.
    local_reader = managed_native and isinstance(adapter, (CodexAppServerAdapter, OarChatAdapter))
    registry_path, runtime_root = native_goal_source(host.controller, str(actor["goal_id"]))

    original_thread = getattr(adapter, "upstream_thread_id", None)
    reports_pair = report_service(host.controller, dict(actor)) if report_work else (None, None)
    reports = cast(ExecutionReportServiceProtocol | None, reports_pair[0])
    report_owner_key: str | None = reports_pair[1]
    report_context = ""
    governance_work = False
    report_launch_rejected = False
    managed_answer = ""
    stop_answers: dict[tuple[object, object], tuple[str, bool]] = {}
    managed_lease: dict[str, object] | None = None
    managed_lease_request: dict[str, object] | None = None
    host_usage: Mapping[str, object] | None = None
    captured_material_page_state: dict[str, object] = {}

    def record_host_usage(usage: Mapping[str, object]) -> None:
        nonlocal host_usage
        host_usage = usage

    def read_host_usage() -> Mapping[str, object] | None:
        return host_usage

    usage_callback = (
        {"on_usage_observed": record_host_usage}
        if isinstance(adapter, CodexAppServerAdapter)
        else {}
    )
    usage_readback = read_host_usage if usage_callback else None
    preparation_status: str | None = None
    report_lease: dict[str, object] | None = None
    steward_actions_state: dict[str, object] = {
        "context_handoff": None,
        "user_actions": [],
        "owner_report": None,
        "validation_error": None,
    }
    managed_leases = ExitStack()
    retention = OpeningRetention()
    # Selection may stop before the work prompt. Flush any unsubmitted captures on exit.
    managed_leases.callback(retention.submit)
    # A key without a proposal still constrains later corrections to a review.
    receivers: dict[str, ManagedInbox | None] = {}

    def apply_receiver_actions(outcome: dict[str, object]) -> None:
        receiver = receivers.pop(str(outcome.get("resume_turn_key")), None)
        if receiver is None:
            return
        summary = receiver.apply(
            outcome, actor, registry_path=registry_path, runtime_root=runtime_root,
            # Settlement has already closed the task lease. An Inbox decision
            # uses the current actor grant, never an expired task write grant.
            recheck=lambda: current_session(None),
        )
        if summary:
            outcome["receiver_followthrough"] = summary

    def report_lease_proof() -> dict[str, object]:
        return host._task_lease_proof(request, report_lease)

    def current_session(observed: dict[str, object] | None, *, returning: bool = False) -> None:
        fresh = host.store.load_turn(session_id, turn_id)
        if fresh is None:
            raise ValueError("the accepted Turn is unavailable")
        if returning and managed_turn is not None:
            managed_turn.admit(request, turn=fresh, selection_recovery=selection_recovery, returning=True)
        else:
            checked = host._admit(request, turn=fresh, observed=observed, selection_recovery=selection_recovery)
            if managed_native and checked["session_permission_mode"] != admitted["session_permission_mode"]:
                raise ValueError("managed permission changed before launch")
        if getattr(adapter, "upstream_thread_id", None) != original_thread:
            raise ValueError("the original steward native thread changed")

    def current(observed: dict[str, object] | None = None, *, after_reply: bool = False) -> None:
        def check() -> None:
            current_session(observed, returning=after_reply)
            if report_lease:
                report_lease_proof()
            if managed_lease and managed_lease_request is not None:
                host._task_lease_proof(
                    managed_lease_request,
                    managed_lease,
                    allow_settled_self_release=after_reply and not report_work,
                )

        try:
            check()
        except (EffectRuntimeResponseAmbiguous, EffectRuntimeLockTimeout, LockAcquireTimeoutError):
            if not (managed_native and after_reply):
                raise
            # The answer is in hand. Repeat the full read-only check once, so a
            # contended lease read cannot reuse stale session or thread evidence.
            check()

    def observation_policy() -> dict[str, object]:
        return (
            {
                "type": "unrestricted_explicit",
                "permissionMode": "unrestricted_explicit",
                "oarRuntimeId": adapter.runtime_id,
                "sandboxEnforced": False,
                "readOnlyEnforced": False,
                "workspacePath": str(admitted["workspace_path"]),
                "admittedWriteScope": "read_only_advisory",
            }
            if isinstance(adapter, OarChatAdapter)
            else {"type": "readOnly", "networkAccess": False}
        )

    def select_task(
        prompt: str, launch_scope: Callable[[], AbstractContextManager[None]],
        on_usage: Callable[[Mapping[str, object]], None],
    ) -> str:
        """One observation on the accepted native session, before any task lease exists."""
        if review or review_page is not None:
            raise ValueError("inbox review or retained intake cannot select an advancement task")
        if not original_thread:
            raise ValueError("Selection requires the original managed thread")
        current(None)
        owner = cast(_GuardOwnerProtocol, adapter.session if isinstance(adapter, CodexAppServerAdapter) else adapter)
        previous = owner._launch_guard

        @contextmanager
        def launch() -> Iterator[None]:
            observed = host._observe(actor)
            with previous() if previous else nullcontext():
                current(observed)
                with launch_scope():
                    yield

        owner._launch_guard = launch
        try:
            usage = {"on_usage_observed": on_usage} if usage_callback else {}
            response = cast(_TurnAdapterProtocol, adapter).start_native_task_turn(
                prompt, None, observation_policy(), **usage,
            )
        finally:
            owner._launch_guard = previous
        current(None)
        answer = response.get("message")
        if not isinstance(answer, str):
            raise ValueError("A managed selection requires a typed Todo answer")
        return answer

    def session_binding(envelope: Mapping[str, object]) -> dict[str, object]:
        current(None)
        identity = envelope.get("agent_identity") if envelope.get("schema_version") == "loopx_turn_envelope_v1" else envelope
        if (
            envelope.get("goal_id") != actor["goal_id"]
            or not isinstance(identity, Mapping)
            or identity.get("agent_id") != actor["agent_id"]
        ):
            raise ValueError("native Turn belongs to another actor")
        return {
            "schema_version": "loopx_turn_session_binding_v0",
            "goal_id": actor["goal_id"],
            "agent_id": actor["agent_id"],
        }

    def prepare_native_task(decision: Mapping[str, object]) -> str | None:
        nonlocal managed_lease, managed_lease_request, preparation_status
        from ...control_plane.turn_driver.codex_execution_preparation import compact_execution_preparation_request

        claim = as_optional_dict(compact_execution_preparation_request(decision))
        preparation = claim or as_mapping(decision.get("execution_preparation"))
        if claim is None:
            # A preclaimed hard lease can already be ready for Quota. Transfer
            # it before admission records a proof, then re-read the same Todo
            # through the ordinary preparation path, just like a new claim.
            if (managed_lease is not None or preparation.get("schema_version") != "execution_preparation_v0"
                    or preparation.get("state") != "ready" or preparation.get("handoff_mode") != "hard_lease"
                    or decision.get("normal_delivery_allowed") is not True or preparation.get("delivery_allowed") is not True):
                return None
        if review or review_page is not None:
            raise ValueError("inbox review or retained intake cannot acquire a task lease")
        todo_id = str(preparation["todo_id"])
        if (
            decision.get("goal_id") != actor["goal_id"]
            or as_mapping(decision.get("selected_todo")).get("todo_id") != todo_id
            or preparation["agent_id"] != actor["agent_id"]
            or preparation.get("turn_instance_id", request["turn_instance_id"]) != request["turn_instance_id"]
            or (request["todo_id"] is not None and todo_id != request["todo_id"])
        ):
            raise ValueError("native task preparation belongs to another Turn or Todo")
        current(None)
        if managed_turn is not None:
            try:
                managed_turn.prepare_validation(dict(request), {"work_contract": decision})
            except CanonicalTaskValidationUnavailable:
                managed_turn.validation_unavailable = True
                preparation_status = "stopped"
                raise
            except ValueError:
                preparation_status = "failed"
                raise
        managed_lease_request = {**request, "todo_id": todo_id}
        managed_lease = managed_leases.enter_context(
            host._task_execution_lease(
                managed_lease_request, turn_id, claim_args=cast(list[str], claim["claim_args"]) if claim else None,
            )
        )
        return todo_id

    last_run_remediation_state: dict[str, object] = {}

    def run(native_request: Mapping[str, object], launch_scope: Callable[[], AbstractContextManager[None]]) -> dict[str, object]:
        nonlocal managed_lease, managed_lease_request, managed_answer, host_usage
        host_usage = None
        last_run_remediation_state.clear()
        current(None)
        authority = as_mapping(extract_turn_authority(native_request))
        # The checked envelope can select governance even on an ordinary managed
        # submission. Only the core replan validator owns this Todo-less result.
        dispatch_work_lane = bool(
            managed_native
            and request.get("todo_id") is None
            and authority.get("effective_action") == EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value
            and as_mapping(authority.get("_work_identity")).get("todo_id") == ""
        )
        if review_page is not None or dispatch_work_lane:
            from ...control_plane.work_items.interaction_contract import operator_inbox_material_review_lane_fields

            # The idle observation binds the page. Only the fresh work contract can authorize it.
            active_page, limit = operator_inbox_material_review_lane_fields(authority)
            if not dispatch_work_lane or not active_page or active_page != review_page:
                raise ValueError("the original idle inbox review changed before launch")
        dispatch_governance = governance_work or bool(
            managed_native
            and not dispatch_work_lane
            and request.get("todo_id") is None
            and authority.get("replan_action_packet")
            and as_mapping(authority.get("_work_identity")).get("todo_id") == ""
        )
        if review:
            from .managed_retry import replan_operation
            from .steward_monitor_turns import ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
            obligation = as_mapping(authority.get("replan_action_packet")).get("obligation_id")
            if not dispatch_governance or not isinstance(obligation, str):
                raise ValueError("an intake review cannot run an ordinary task")
            client = str(turn.get("client_turn_id"))
            expected = "managed." + replan_operation(obligation)
            if client != expected and not client.startswith(expected + "."):
                raise ValueError("the incoming delegation review changed before launch")
        managed_todo_execution = bool(managed_turn and not dispatch_governance and not dispatch_work_lane)
        if dispatch_governance and not authority.get("replan_action_packet"):
            return as_dict(
                build_result(
                    native_request,
                    {
                        "result_kind": "wait",
                        "classification": "report_replan_not_admitted",
                        "next_action": "Retain the original report; its native governance route is no longer admitted.",
                    },
                )
            )
        task_validation = None
        if managed_todo_execution and managed_turn is not None:
            raw_work_identity = authority.get("_work_identity")
            checked_identity = (
                {str(k): str(v) for k, v in as_mapping(raw_work_identity).items()}
                if isinstance(raw_work_identity, Mapping)
                else None
            )
            try:
                task_validation = managed_turn.prepare_validation(
                    dict(request),
                    dict(native_request),
                    _checked_work_identity=checked_identity,
                )
            except CanonicalTaskValidationUnavailable:
                managed_turn.validation_unavailable = True
                return as_dict(
                    build_result(
                        native_request,
                        {
                            "result_kind": "user_action_required",
                            "classification": "independent_task_validation_unavailable",
                            "summary": "The selected task has no usable independent argv validation declaration.",
                            "next_action": "Configure the original task's independent validation before executing it.",
                        },
                        host_name=(
                            f"OAR ({adapter.display_name})"
                            if isinstance(adapter, OarChatAdapter)
                            else "Codex app-server"
                        ),
                    )
                )
            validation_basis = as_mapping(task_validation.validation_basis)
            selected_request = {**request, "todo_id": validation_basis["todo_id"]}
            if managed_lease is None:
                managed_lease_request = selected_request
                managed_lease = managed_leases.enter_context(host._task_execution_lease(managed_lease_request, turn_id))
            elif managed_lease_request is None or selected_request["todo_id"] != managed_lease_request["todo_id"]:
                raise ValueError("native task preparation no longer matches the selected Todo")
            host._task_lease_proof(selected_request, managed_lease)

        managed_policy: dict[str, object] | None = None
        if task_validation is not None or (managed_native and dispatch_governance):
            from ...control_plane.effect_runtime import effect_runtime_result

            policy_params: dict[str, object] = {
                "host": request["host"],
                "actor": actor,
                "authority": authority,
                **({"creation_read_only": True} if admitted.get("creation_read_only") is True else {}),
                **({"registered_watch": request["registered_watch"]} if "registered_watch" in request else {}),
            }
            if task_validation is not None:
                policy_params.update(validation=validation_basis["plan"], task_lease=managed_lease)
            if managed_native:
                policy_params["session_permission_mode"] = admitted["session_permission_mode"]
                if (isinstance(adapter, CodexAppServerAdapter) and "registered_watch" not in request
                        and not admitted.get("creation_read_only")):
                    policy_params["host_network_disabled"] = adapter.native_task_network_disabled()
            if request["host"] == "oar":
                policy_params["oar_runtime_id"] = (
                    adapter.runtime_id if isinstance(adapter, OarChatAdapter) else ""
                )
            managed_policy = as_dict(
                effect_runtime_result(
                    "collaboration.session.managed_turn.sandbox_policy",
                    policy_params,
                )
            )
            if task_validation is not None:
                task_validation.bind_managed_access(writable=(
                    managed_policy.get("type") in ("workspaceWrite", "dangerFullAccess")
                    or (
                        managed_policy.get("type") == "unrestricted_explicit"
                        and managed_policy.get("admittedWriteScope") == "workspace_write"
                    )
                ))
        observation_only = bool(task_validation and task_validation.observation_only)
        managed_completion = bool(task_validation and task_validation.allows_completion)
        local_inbox = local_reader and not (
            isinstance(adapter, CodexAppServerAdapter) and adapter.uses_oar_backend)
        deliver_model_input = None
        prepare_inbox = None
        progressive = compare = False
        local_session = bool(managed_turn and local_inbox)
        file_session = (managed_turn and managed_policy is not None and isinstance(original_thread, str)
                        and bool(original_thread)
                        and isinstance(adapter, (CodexAppServerAdapter, OarChatAdapter)))
        if local_session or file_session:
            from ..machine_configuration.context_delivery import read_context_delivery_defaults

            try:
                preferences, _ = read_context_delivery_defaults(host.controller.coordination_runtime_root)
            except (OSError, ValueError):
                # A missing preference has a registered default. A broken one
                # must still permit the original full read.
                preferences = {}
            progressive = preferences.get("mode") == "on"
            compare = preferences.get("delta_delivery") == "auto"
        if file_session:
            from ...control_plane.turn_driver.session_context import (
                managed_session_inbox_delivery, managed_session_model_delivery,
            )

            delivery_scope = dict(
                root=runtime_root / "context-delivery", host=str(request["host"]),
                native_session=original_thread, session_id=session_id,
                identity=as_mapping(authority["_work_identity"]), policy=managed_policy,
                capture_id=str(native_request["turn_key"]),
                epoch=adapter.context_generation, goal_instance_id=actor.get("goal_instance_id"),
                retain_capture=retention.retain,
            )
            if compare:
                deliver_model_input = managed_session_model_delivery(**delivery_scope)
            if local_inbox and (progressive or compare):
                # A proven no-start may still have staged a file the receiver never saw.
                fresh_inbox = intake and client.endswith(ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
                prepare_inbox = partial(managed_session_inbox_delivery, **delivery_scope,
                                        progressive_enabled=progressive, delta_enabled=compare and not fresh_inbox)
        prompt = build_steward_turn_prompt(
            host,
            actor=actor,
            session_id=session_id,
            request=request,
            authority=authority,
            context=context,
            report_work=report_work,
            governance_work=dispatch_governance,
            managed_turn_active=managed_completion,
            steward_advancement=steward_advancement,
            report_context=report_context,
            steward_actions_state=steward_actions_state,
            deliver_model_input=deliver_model_input,
            capture_snapshot=(
                partial(retention.capture, runtime_root=runtime_root)
                if steward_advancement and isinstance(adapter, CodexAppServerAdapter)
                and not adapter.uses_oar_backend and adapter.session.runtime_profile == "trusted_owner"
                and not adapter.session.read_only_review else None
            ),
        )
        if task_validation is not None:
            prompt += ("\nFor interrupted or repair work, check this Todo's earlier receipts, workspace and delivery "
                       "before acting. Decide what remains, verify uncertain effects before repeating them, "
                       "and report existing results when already complete.")
        receiver = None
        if local_inbox:
            inbox_retry_delays = iter(_INBOX_LOCK_RETRY_DELAYS)
            while True:
                receiver = ManagedInbox(session_id if local_session and progressive else None)
                try:
                    prompt += managed_inbox_read(
                        actor=actor, authority=authority, registry_path=registry_path,
                        runtime_root=runtime_root, workspace=Path(str(admitted["workspace_path"])),
                        bulk_context_reader=local_session and isinstance(adapter, CodexAppServerAdapter) and
                            getattr(adapter.session, "bulk_context_reader", False) is True,
                        prepare_context=prepare_inbox, receiver=receiver, capture=retention.capture,
                        work_turn_key=(native_request.get("turn_key")
                            if managed_todo_execution and not observation_only else None),
                    )
                    break
                except LockAcquireTimeoutError as exc:
                    delay = next(inbox_retry_delays, None) if receiver.deferred_supply else None
                    if delay is not None:
                        time.sleep(delay)
                        continue
                    print(
                        f"Managed Inbox read timed out waiting for Goal lock "
                        f"(goal={actor.get('goal_id')}, agent={actor.get('agent_id')}, error={type(exc).__name__})",
                        file=sys.stderr,
                    )
                    note = (
                        "The required Inbox read timed out waiting for the Goal lock. "
                        "Retry this Turn once concurrent Goal activity settles."
                    )
                    stopped = as_dict(build_result(native_request, {
                        "result_kind": "wait", "classification": "manager_context_unreadable", "next_action": note,
                    }))
                    stop_answers[(stopped["turn_key"], "wait")] = (note, False)
                    return stopped
                except (OSError, RuntimeError, ValueError) as exc:
                    print(
                        f"Managed Inbox read failed "
                        f"(goal={actor.get('goal_id')}, agent={actor.get('agent_id')}, error={type(exc).__name__})",
                        file=sys.stderr,
                    )
                    # A read may already have recorded delivery. Don't retry an uncertain receipt.
                    note = "The required Inbox read is incomplete. Check the original receipts before retrying this Turn."
                    stopped = as_dict(build_result(native_request, {
                        "result_kind": "wait", "classification": "manager_context_unreadable", "next_action": note,
                    }))
                    stop_answers[(stopped["turn_key"], "wait")] = (note, False)
                    return stopped
        retention.submit()
        from ...cli_commands.lark_inbox import capture_material_review_work_lane
        from ...control_plane.turn_driver.command_validation import MATERIAL_REVIEW_WORK_LANE_REMINDER

        if dispatch_work_lane:
            captured_material_page_state.clear()
            captured_material_page_state.update(
                capture_material_review_work_lane(
                    registry_path=registry_path, goal_id=str(actor["goal_id"]),
                    agent_id=str(actor["agent_id"]), page_ref=active_page, limit=limit,
                )
            )
            if captured_material_page_state.get("error"):
                raise ValueError("the original idle inbox page is unavailable before launch")
            prompt += MATERIAL_REVIEW_WORK_LANE_REMINDER + str(captured_material_page_state.get("recovery_note") or "")
        if task_validation is not None:
            prompt += task_validation.managed_prompt_suffix()
        full_task = bool(managed_policy and managed_policy.get("type") == "dangerFullAccess")
        network_task = full_task
        if full_task:
            prompt += ("\nThe local owner selected Full Access for this managed Codex Turn. "
                       "The sandbox permits network and files outside the workspace.")
        if (managed_policy and managed_policy.get("type") == "workspaceWrite"
                and managed_policy.get("writableRoots") == [str(admitted["workspace_path"])]):
            # Project the admitted policy, never infer write access from paths in the prompt.
            prompt += ("\nThis Loop permits edits in the delivery checkout. "
                       "Use project-relative paths. For tests that need TMPDIR, "
                       "use a private temporary directory here and clean it up.")
            network_task = managed_policy.get("networkAccess") is True
            prompt += ("\nThis Turn's Codex workspace policy requests networkAccess=true. Check actual "
                       "connectivity and credentials separately."
                       if network_task else "\nThis Turn's Codex workspace policy sets networkAccess=false.")
        if steward_advancement and not dispatch_governance:
            selected_todo_id = as_mapping(authority.get("_work_identity")).get("todo_id") or request.get("todo_id")
            if selected_todo_id and managed_lease is None:
                managed_lease_request = {**request, "todo_id": selected_todo_id}
                managed_lease = managed_leases.enter_context(host._task_execution_lease(managed_lease_request, turn_id))

        raw_owner = getattr(adapter, "session", None) if isinstance(adapter, CodexAppServerAdapter) else adapter
        guard_owner = cast(_GuardOwnerProtocol, raw_owner)
        previous_guard = guard_owner._launch_guard

        @contextmanager
        def launch() -> Iterator[None]:
            nonlocal report_launch_rejected
            if review:
                from .managed_goal_continuation import verify_idle_review

                verify_idle_review(host.controller, actor, review, registry_path, runtime_root)
            observed = host._observe(actor)
            with ExitStack() as stack:
                try:
                    if previous_guard is not None:
                        stack.enter_context(previous_guard())
                    stack.enter_context(launch_scope())
                    stack.enter_context(
                        nullcontext()
                        if actor.get("schema_version") == "loopx_managed_session_actor_v0" or host.bindings is None
                        else exclusive_file_lock(host.bindings.path, operation="native_steward_launch")
                    )
                    current(observed)
                    if task_validation and task_validation.observing_undeclared_task:
                        task_validation.recheck_observation()
                except FirstPartyHostRuntimeRejected as exc:
                    if not report_work or exc.code != "stale_goal_authority":
                        raise
                    if not local_session and not dispatch_governance and original and original.get("turn_id") == turn_id:
                        report_launch_rejected = True
                    from ...control_plane.turn_driver.host_failure import BuiltInHostError

                    raise BuiltInHostError(str(exc), failure_kind="contract_rejected") from exc
                yield

        guard_owner._launch_guard = (
            CodexNetworkTaskGuard(launch, adapter.session, full_access=full_task)
            if network_task and isinstance(adapter, CodexAppServerAdapter) else launch
        )
        try:
            typed_adapter = cast(_TurnAdapterProtocol, adapter)
            sink_fn = cast(Callable[[str, dict[str, object]], None] | None, event_sink)
            # Calendar and private receiver results can contain control data even
            # on a later Turn with no new requests. Keep activity events and
            # publish the host-verified answer, never raw model answer events.
            filter_answer = receiver is not None or dispatch_governance or request.get("work_kind") == "scheduled_task"
            invocation_sink = (
                (
                    lambda kind, payload: sink_fn(kind, payload)
                    if kind not in {"answer.delta", "answer.final", "turn.native_result"}
                    else None
                )
                if filter_answer and sink_fn is not None
                else sink_fn
            )
            if managed_native:
                from .managed_handoff import previous_context

                prompt = previous_context(
                    host.controller, host.store.load_session(session_id) or {}, adapter, prompt,
                    lane="native_loopx", runtime_root=Path(runtime_root),
                )
            if managed_todo_execution or (managed_native and dispatch_governance):
                from ...control_plane.turn_driver.todo_unit_settlement import NativeFoldRequest

                assert managed_policy is not None
                # Only an admitted native invocation may claim the launch input.
                initial = host.store.load_unconsumed_initial_input(session_id) if managed_native else None
                options: dict[str, Any] = {} if dispatch_governance else dict(usage_callback)
                if initial:
                    if initial.get("text"):
                        prompt += (
                            "\n\nOriginal owner launch input (complete initial request and attachment notes):\n"
                            + str(initial["text"])
                        )
                    if initial.get("attachments"):
                        options["attachments"] = initial["attachments"]
                direct_codex = (isinstance(adapter, CodexAppServerAdapter) and not adapter.uses_oar_backend
                                and original_thread == adapter.upstream_thread_id)
                if managed_todo_execution and isinstance(native_request, NativeFoldRequest) and direct_codex:
                    from .codex_task_fold import prepare_codex_task_fold

                    prompt, options["on_task_completed"] = prepare_codex_task_fold(adapter.session, native_request, prompt)
                elif (managed_native and dispatch_governance and direct_codex and original_thread
                      and turn.get("_automatic_continuation") is True and not review):
                    # Private invocation identity only. Core owns the result and decides whether it can resume.
                    def retain_review(upstream: str, _usage: object) -> None:
                        try:
                            host.store.retain_native_result(session_id, turn_id, {
                                "session_id": session_id, "turn_id": turn_id, "upstream_turn_id": upstream,
                                "upstream_thread_id": original_thread, "turn_key": native_request.get("turn_key"),
                            })
                        except (OSError, RuntimeError, ValueError):
                            # Missing proof must block recovery, never discard an in-hand response.
                            return

                    options["on_task_completed"] = retain_review
                response = as_mapping(typed_adapter.start_native_task_turn(prompt, invocation_sink, managed_policy, **options))
                if initial:
                    host.store.mark_initial_input_consumed(session_id, turn_id)
            else:
                if (report_work or steward_advancement or dispatch_governance) and isinstance(adapter, AntigravityAdapter):
                    response = as_mapping(
                        adapter.start_turn(
                            prompt,
                            invocation_sink,
                            isolated_cascade=True,
                            raw_prompt=True,
                            idle_timeout_sec=adapter.idle_timeout_sec,
                        )
                    )
                else:
                    response = as_mapping(typed_adapter.start_turn(prompt, invocation_sink, **usage_callback))
        finally:
            guard_owner._launch_guard = previous_guard
        current(None, after_reply=True)
        if task_validation and task_validation.observing_undeclared_task:
            task_validation.recheck_observation()
        built, may_correct = _finalize_candidate_and_build_result(
            host,
            native_request=native_request,
            response=response,
            actor=actor,
            request=request,
            context=context,
            adapter=adapter,
            reports=reports,
            governance_work=dispatch_governance,
            report_work=report_work,
            managed_completion=managed_completion,
            steward_advancement=steward_advancement,
            steward_actions_state=steward_actions_state,
            current_fn=current,
            normalize_advancement=normalize_advancement,
            normalize_report=normalize_report,
        )
        if (
            isinstance(adapter, OarChatAdapter)
            and adapter.runtime_id == "antigravity"
            and built.get("result_kind") == "wait"
            and built.get("classification") == "no_typed_host_result"
        ):
            # Force next turn through session_open so bloated or stream-stalled
            # Antigravity OAR threads rotate cleanly instead of wedging in place.
            adapter._unhealthy = True
        if observation_only and built.get("result_kind") not in {"wait", "user_action_required", "iteration_failed"}:
            return as_dict(build_result(native_request, None,
                fallback_reason="Read-only observations cannot settle material work without independent validation."))
        if receiver is not None and receiver.has_offers:
            key = str(built["turn_key"])
            receiver.propose(str(response.get("message") or ""), key)
            receivers[key] = receiver
            # A read receipt is independent of a public correction. Actions are not.
            may_correct = (may_correct and dispatch_governance and receiver.kind == "replan_required"
                           and receiver.actions is None)
        if managed_turn or steward_advancement:
            managed_answer = _managed_answer(
                built,
                context_text=_request_language_hint(native_request, authority=authority),
            )
        # An OAR transport cannot enforce this sandbox.
        if (
            isinstance(adapter, CodexAppServerAdapter)
            and not adapter.uses_oar_backend
            and not report_work
            and not observation_only
            and may_correct
        ):
            last_run_remediation_state.update(
                {
                    "remaining": MAX_HOST_RESULT_CORRECTIONS,
                    "turn_key": built["turn_key"],
                    "authority": authority,
                    "dispatch_governance": dispatch_governance,
                    "managed_completion": managed_completion,
                    "invocation_sink": invocation_sink,
                    "usage_callback": usage_callback,
                }
            )
        kind = built.get("result_kind")
        if managed_native and not dispatch_governance and kind in ("user_action_required", "wait"):
            # An observation in the original Chat result, never a grant for a later task.
            read_only = managed_policy is not None and managed_policy.get("type") == "readOnly"
            stopped_answer = managed_answer if kind == "user_action_required" or observation_only else ""
            if kind == "wait" and not stopped_answer:
                # Host completion may precede the receipt that qualifies the answer.
                host.controller.steering_writes.wait(session_id, turn_id)
                stopped_answer = _resolve_live_steered_wait_answer(
                    host.store,
                    session_id=session_id,
                    turn_id=turn_id,
                    built=built,
                    response=response,
                    managed_answer=managed_answer,
                )
            stop_answers[(built["turn_key"], kind)] = (stopped_answer, read_only)
        return built

    def remediate_contract(
        native_request: Mapping[str, object],
        _rejected_result: Mapping[str, object],
        remediation: str,
        launch_scope: Callable[[], AbstractContextManager[None]],
    ) -> dict[str, object] | None:
        nonlocal managed_answer
        if not isinstance(adapter, CodexAppServerAdapter) or not last_run_remediation_state:
            return None
        remaining = cast(int, last_run_remediation_state["remaining"])
        if remaining <= 0 or native_request.get("turn_key") != last_run_remediation_state["turn_key"]:
            return None
        last_run_remediation_state["remaining"] = remaining - 1
        authority = as_mapping(last_run_remediation_state.get("authority"))
        dispatch_governance = bool(last_run_remediation_state.get("dispatch_governance"))
        managed_completion = bool(last_run_remediation_state.get("managed_completion"))
        invocation_sink = last_run_remediation_state.get("invocation_sink")
        usage_callback = as_dict(last_run_remediation_state.get("usage_callback"))
        from ...control_plane.quota.execution_prompt_rules import build_structured_result_schema_rules

        allow_completion = managed_completion and not dispatch_governance
        schema_rules = build_structured_result_schema_rules(
            allow_completion=allow_completion,
            has_execution_profile=bool(authority.get("execution_profile")),
            include_replan_rules=dispatch_governance or bool(authority.get("replan_action_packet")),
        )
        reformat_prompt = (
            "Your previous Turn result JSON failed host_result_contract validation. "
            "Do NOT call any tools, do NOT perform new work or edits, and do NOT invent facts. "
            "Return the COMPLETE Turn result JSON object (preserving all other valid fields, "
            "and setting a valid top-level result_kind) with ONLY the rejected fields corrected "
            "using evidence already verified in this turn.\n"
            f"{remediation}\n\n"
            f"{schema_rules}"
        )
        guard_owner = cast(_GuardOwnerProtocol, adapter.session)
        previous_guard = guard_owner._launch_guard

        @contextmanager
        def reformat_launch() -> Iterator[None]:
            with ExitStack() as stack:
                if previous_guard is not None:
                    stack.enter_context(previous_guard())
                stack.enter_context(launch_scope())
                yield

        guard_owner._launch_guard = reformat_launch
        try:
            response = as_mapping(
                adapter.start_native_task_turn(
                    reformat_prompt,
                    cast(Callable[[str, dict[str, object]], None] | None, invocation_sink),
                    observation_policy(),
                    **usage_callback,
                )
            )
        finally:
            guard_owner._launch_guard = previous_guard
        current(None, after_reply=True)
        raw_kind = _remediation_raw_reply_matches_turn(
            str(response.get("message") or ""),
            expected_turn_key=str(native_request.get("turn_key") or ""),
            allow_completion=allow_completion,
        )
        key = str(native_request["turn_key"])
        if key in receivers:
            if raw_kind != "replan_required":
                return None
            # Only the original response can attest a read. Never parse a new
            # proposal from a correction, even across multiple repair attempts.
            original = receivers[key]
            if original is not None and not original.confirmed:
                receivers[key] = None
        if raw_kind is None:
            return None
        built, _ = _finalize_candidate_and_build_result(
            host,
            native_request=native_request,
            response=response,
            actor=actor,
            request=request,
            context=context,
            adapter=adapter,
            reports=reports,
            governance_work=dispatch_governance,
            report_work=False,
            managed_completion=managed_completion,
            steward_advancement=steward_advancement,
            steward_actions_state=steward_actions_state,
            current_fn=current,
            normalize_advancement=normalize_advancement,
            normalize_report=normalize_report,
        )
        if built.get("result_kind") != raw_kind:
            return None
        if managed_turn or steward_advancement:
            managed_answer = _managed_answer(
                built,
                context_text=_request_language_hint(native_request, authority=authority),
            )
        if managed_native and not dispatch_governance and raw_kind in ("user_action_required", "wait"):
            stopped_answer = managed_answer if raw_kind == "user_action_required" else ""
            stop_answers[(built["turn_key"], raw_kind)] = (stopped_answer, True)
        return built

    setattr(run, "remediate_contract", remediate_contract)
    setattr(run, "native_thread_id", original_thread)

    argv = [
        "turn", "run-once", "--goal-id", str(actor["goal_id"]), "--agent-id", str(actor["agent_id"]),
        "--project", str(admitted["workspace_path"]), "--host", "generic-cli", "--execute",
    ]
    if request.get("resume_turn_key"):
        argv += ["--resume-turn-key", str(request["resume_turn_key"]), "--retry-failed-turn"]
    else:
        argv += ["--turn-instance-id", str(request["turn_instance_id"])]
    if request.get("todo_id") is not None and not request.get("resume_turn_key"):
        argv += ["--todo-id", str(request["todo_id"])]
    if request.get("validation_command") is not None:
        argv += ["--validation-command-json", json.dumps(request["validation_command"])]
    if managed_native and turn.get("_automatic_continuation") is False:
        argv += ["--manual-interval-bypass-reason", "operator_manual_advance"]
    args = _build_selected_parser("turn").parse_args(argv)
    args.host, args.session_scope = str(request["host"]), "agent"
    if isinstance(adapter, OarChatAdapter):
        args.oar_runtime = adapter.runtime_id
    if managed_native:
        args.validation_command_scope = "selected_todo"
    result: dict[str, object] = {}

    def retain_report_lease() -> bool:
        failure = as_mapping(result.get("host_failure"))
        return report_launch_rejected and failure.get("kind") == "contract_rejected" and failure.get("attempt") == 1

    from ...control_plane.quota.live_decision_turn_reads import held_review_scope

    intake = request.get("idle_delegation")
    review = intake or request.get("held_frontier_bypass")
    with (
        managed_leases,
        held_review_scope(Path(runtime_root), actor, review),
        (
            host._task_execution_lease(
                request,
                turn_id,
                admission_retry=bool(selection_recovery),
                retain_for_retry=retain_report_lease,
            )
            if report_work
            else nullcontext(None)
        ) as entered_report_lease,
    ):
        report_lease = as_optional_dict(entered_report_lease)
        if not report_work and request.get("todo_id") and not request.get("resume_turn_key"):
            from .steward_commands import native_command

            selected = native_command(host.controller, [
                "todo", "list", "--goal-id", str(actor["goal_id"]), "--todo-id", str(request["todo_id"]),
                "--agent-id", str(actor["agent_id"]),
            ])
            if selected.get("matched") is True:
                managed_lease_request = dict(request)
                managed_lease = managed_leases.enter_context(host._task_execution_lease(request, turn_id))

        managed_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None
        scheduled_work = request.get("work_kind") == "scheduled_task"
        if managed_native or report_work or scheduled_work:
            session_row = host.store.load_session(session_id) or {}
            args.managed_goal_continuation = managed_native and session_row.get("continue_goal") is True
            if report_work or scheduled_work or args.managed_goal_continuation:
                from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector

                # An already-admitted managed Goal Turn, frozen periodic report, or
                # scheduled calendar task (including its correlated replan recovery)
                # must not be preempted by foreign routes or ordinary non-@ inbox
                # messages: live @ mentions steer natively and ordinary group
                # messages flow via turn_start hooks.
                managed_inbox_urgency_projector = build_lark_operator_inbox_urgency_projector(
                    runtime_root_arg=runtime_root,
                    allowed_reply_routes=(),
                    defer_material_review_preemption=review_page is None,
                )

        def invoke_turn(turn_args: object, *, primary: bool = False) -> dict[str, object]:
            captured: dict[str, object] = {}
            handle_turn_command(
                cast(Any, turn_args),
                registry_path=registry_path,
                runtime_root_arg=str(runtime_root),
                output_format=lambda *_a, **_kw: "json",
                print_payload=lambda value, *_a: captured.update(as_mapping(value)),
                native_host_runner=run,
                native_session_binding_resolver=session_binding,
                native_host_usage_readback=usage_readback,
                native_operator_inbox_urgency_projector=managed_inbox_urgency_projector,
                **(
                    {
                        "native_task_selector": task_selector,
                        "native_execution_preparer": prepare_native_task if not report_work else None,
                        "native_completion_lease_resolver": completion_lease_resolver,
                        "native_task_validator": task_validator,
                    }
                    if primary else {}
                ),
            )
            return captured

        task_validator: Callable[[Mapping[str, object], Mapping[str, object]], Mapping[str, object]] | None = None
        completion_lease_resolver: Callable[[], Mapping[str, object]] | None = None
        task_selector = None

        if selection_recovery and "probe" not in selection_recovery:
            governance_work = True

            def probe_governance(todo_id: object) -> dict[str, object]:
                governance_args = type(args)(**vars(args))
                governance_args.todo_id, governance_args.validation_command_json = todo_id, None
                governance_args.turn_instance_id = str(request["turn_instance_id"]) + ".replan"
                return invoke_turn(governance_args)

            governance = probe_governance(request["todo_id"])
            if (
                governance.get("error_code") == "turn_todo_selection_deferred"
                and as_mapping(governance.get("selection_rejection")).get("reason_code") == "autonomous_replan"
            ):
                governance = probe_governance(None)
            apply_receiver_actions(governance)
            host.store.append_event(session_id, turn_id, kind="native_loopx.replan_result", payload=governance)
            if governance.get("status") != "committed" or governance.get("result_kind") != "replan_required":
                assert original is not None
                probe = host.report_selection_recovery(original, probe_turn=host.store.load_turn(session_id, turn_id))
                try:
                    if probe is None or "probe" not in probe:
                        raise ValueError("no canonical admission probe")
                    host._admit(request, turn=host.store.load_turn(session_id, turn_id), selection_recovery=probe)
                except (OSError, ValueError, RuntimeError):
                    retained = as_dict(as_mapping(as_mapping(selection_recovery["original"]).get("response")).get("native_loopx"))
                    host.store.append_event(session_id, turn_id, kind="native_loopx.result", payload=retained)
                    return {
                        "schema_version": "loopx_chat_agent_response_v0",
                        "message": "原生重规划尚未完成；保留原报告及执行证据。",
                        "proposals": [],
                        "gate": None,
                        "native_loopx": retained,
                    }
                selection_recovery = probe
            governance_work = False
        if report_work:
            assert reports is not None
            current(None)
            report_context = reports.prepare(request, adapter, authorization_scope_id=admitted.get("observed_scope_id"))
            current(None)

        def steward_validator(_plan: Mapping[str, object], candidate_result: Mapping[str, object]) -> dict[str, object]:
            if steward_actions_state.get("validation_error"):
                report_only = (
                    steward_actions_state.get("monitor_id") and steward_actions_state.get("report_failure")
                    and not steward_actions_state.get("context_handoff") and not steward_actions_state.get("user_actions")
                )
                return {
                    "status": "failed", "validator_kind": MONITOR_REPORT_VALIDATOR if report_only else "callback",
                    "recovery_kind": "repair_required",
                    "summary": str(steward_actions_state["validation_error"]),
                }
            summary = (
                "steward advancement actions passed validation"
                if candidate_result.get("result_kind") in {"validated_progress", "validated_completion"}
                else "steward advancement non-completion result recorded"
            )
            return {"status": "passed", "validator_kind": "callback", "summary": summary}

        def managed_completion_lease_proof() -> dict[str, object]:
            return host._task_lease_proof(managed_lease_request or request, managed_lease)

        if report_work:
            task_validator, completion_lease_resolver = host._report_validator(request), report_lease_proof
        elif managed_turn is not None:
            task_validator = managed_turn.validator(
                dict(request), turn_id=turn_id,
                captured_material_page_state=captured_material_page_state if review_page is not None else None,
            )
            completion_lease_resolver = managed_completion_lease_proof
        elif steward_advancement:
            task_validator, completion_lease_resolver = steward_validator, managed_completion_lease_proof

        if managed_native and not request.get("todo_id") and not request.get("resume_turn_key") and not request.get("creation_request"):
            revisions = as_optional_dict(request.get("advancement_choices"))
            task_selector = NativeTaskSelector(
                select_task, tuple(sorted(revisions or {})),
                (lambda tid, fresh: current_advancement_choice(
                    host.store, host.controller, dict(actor), revisions, tid, fresh,
                )) if revisions is not None else None,
                opening=retention if local_reader else None,
            )

        def run_primary_turn() -> None:
            result.clear()
            result.update(invoke_turn(args, primary=True))

        run_primary_turn()
        if (
            (steward_advancement or managed_native)
            and request.get("todo_id")
            and not request.get("resume_turn_key")
            and is_replan_deferral(result)
        ):
            governance_args = type(args)(**vars(args))
            governance_args.todo_id, governance_args.validation_command_json = None, None
            governance_args.turn_instance_id = str(request["turn_instance_id"]) + ".replan"
            governance_work = True
            try:
                adv_governance = invoke_turn(governance_args)
                gov_receipt = as_mapping(adv_governance.get("receipt"))
                gov_effects = as_mapping(adv_governance.get("effects"))
                gov_validation = as_mapping(adv_governance.get("validation"))
                gov_summary = str(gov_validation.get("summary") or adv_governance.get("reason") or "")
                gov_resume_key = str(adv_governance.get("resume_turn_key") or "").strip()
                if (
                    adv_governance.get("status") == "failed"
                    and adv_governance.get("result_kind") == "validation_failed"
                    and gov_receipt.get("failed_phase") == "validation"
                    and gov_resume_key
                    and gov_effects.get("state_written") is False
                    and gov_effects.get("quota_spent") is False
                    and gov_effects.get("scheduler_acknowledged") is False
                    and "different review context" not in gov_summary
                ):
                    retry_gov_args = type(governance_args)(**vars(governance_args))
                    retry_gov_args.turn_instance_id = None
                    retry_gov_args.resume_turn_key = gov_resume_key
                    retry_gov_args.retry_failed_turn = True
                    adv_governance = invoke_turn(retry_gov_args) or adv_governance
            finally:
                governance_work = False
            apply_receiver_actions(adv_governance)
            host.store.append_event(session_id, turn_id, kind="native_loopx.replan_result", payload=adv_governance)
            replan_committed = (
                adv_governance.get("status") == "committed" and adv_governance.get("result_kind") == "replan_required"
            )
            steward_actions_state["replan_committed"] = replan_committed
            replan_cleared = replan_committed or (
                adv_governance.get("status") == "stopped"
                and as_mapping(adv_governance.get("host_result")).get("classification") == "report_replan_not_admitted"
                and host._cleared_replan_guard(actor) is not None
            )
            if replan_cleared:
                run_primary_turn()
            elif isinstance(adv_governance.get("effects"), Mapping):
                gov_effects = as_mapping(adv_governance["effects"])
                merged_effects = dict(as_mapping(result.get("effects")))
                for key in ("host_invoked", "state_written", "quota_spent", "scheduler_acknowledged"):
                    if gov_effects.get(key) is True:
                        merged_effects[key] = True
                result["effects"] = merged_effects
    if preparation_status is not None:
        result["status"] = preparation_status
        if preparation_status == "stopped":
            result.update(ok=True, result_kind="user_action_required")
    managed_stop_answer = ""
    if preparation_status is None and result.get("status") == "stopped":
        managed_stop_answer, read_only = stop_answers.get(
            (result.get("resume_turn_key"), result.get("result_kind")), ("", False))
        if read_only:
            result["task_read_only"] = True
    if managed_native and result.get("status") == "committed":
        from .managed_handoff import delivered_context

        delivered_context(adapter, lane="native_loopx")
    apply_receiver_actions(result)
    append_native_result(host.store, session_id, turn_id, result)
    return finalize_steward_execution_response(
        host,
        actor=actor,
        session_id=session_id,
        turn_id=turn_id,
        request=request,
        selection_recovery=selection_recovery,
        result=result,
        reports=reports,
        report_owner_key=report_owner_key,
        runtime_root=runtime_root,
        local_session=local_session,
        steward_advancement=steward_advancement,
        steward_actions_state=steward_actions_state,
        managed_turn_validation_unavailable=bool(managed_turn and managed_turn.validation_unavailable),
        managed_stop_answer=managed_stop_answer,
        managed_answer=managed_answer,
        managed_lease_request=managed_lease_request,
    )
