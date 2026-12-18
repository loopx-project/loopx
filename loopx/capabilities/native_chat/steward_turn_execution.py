"""Execution orchestration for native Steward Turn workers."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from functools import partial
import json
from pathlib import Path
from typing import Protocol, cast

from ...control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from ...control_plane.quota.effective_action import EffectiveAction
from ...file_lock import exclusive_file_lock
from .steward_turn_common import (
    StewardTurnHostProtocol,
    as_dict,
    as_dict_list,
    as_mapping,
    as_optional_dict,
    native_steward_client_id,
    steward_monitor_for,
)
from .steward_turn_context import (
    ExecutionReportServiceProtocol,
    build_steward_turn_prompt,
    finalize_steward_execution_response,
)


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
        *, on_usage_observed: Callable[[Mapping[str, object]], None] | None = None,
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
        return None
    if "turn_key" in raw_candidate and raw_candidate.get("turn_key") != expected_turn_key:
        return None
    accepted_kinds = ACCEPTED_RESULT_KINDS | ({"validated_completion"} if allow_completion else set())
    raw_kind = raw_candidate.get("result_kind")
    if not isinstance(raw_kind, str):
        return None
    normalized_kind = raw_kind.strip()
    if normalized_kind not in accepted_kinds:
        return None
    return normalized_kind


def _build_queued_operator_yield_notice(
    store: object,
    session_id: str,
) -> str | None:
    """Build a public-safe yield advisory when interactive input waits behind an autonomous turn."""
    queued_fn = getattr(store, "queued_turns", None)
    if not callable(queued_fn):
        return None
    try:
        queued = queued_fn(session_id)
    except (KeyError, OSError, RuntimeError, ValueError, TypeError):
        return None
    if not isinstance(queued, Sequence) or isinstance(queued, (str, bytes)):
        return None
    waiting = [
        row
        for row in queued
        if isinstance(row, Mapping)
        and str(row.get("origin") or "").strip() != "native_loopx"
    ]
    if not waiting:
        return None
    head_id = str(waiting[0].get("turn_id") or "").strip()[:8] or "pending"
    tail_id = str(waiting[-1].get("turn_id") or "").strip()[:8] or "pending"
    return (
        f"[LoopX Runtime Notice] {len(waiting)} queued operator message(s) "
        f"(queue_head={head_id}, queue_tail={tail_id}) are waiting behind this autonomous turn. "
        "Finish or checkpoint your current atomic step cleanly within your admitted write scope "
        "and return your structured turn result now so "
        "the queued operator input can run promptly."
    )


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
    managed_turn_active: bool,
    steward_advancement: bool,
    steward_actions_state: dict[str, object],
    current_fn: Callable[[dict[str, object] | None], None],
    normalize_advancement: Callable[[Mapping[str, object]], dict[str, object]],
    normalize_report: Callable[[Mapping[str, object]], dict[str, object]],
) -> dict[str, object]:
    from ...chat.oar_chat_adapter import OarChatAdapter
    from ...chat.ark_ma_chat_adapter import ArkMaChatAdapter
    from ...control_plane.turn_driver.host_candidate import build_result, parse_model_json
    from ...control_plane.turn_driver.session_context import requires_remote_context_recovery
    from .antigravity_adapter import AntigravityAdapter

    candidate = parse_model_json(str(response.get("message") or ""))
    kernel_candidate = as_dict(candidate) if isinstance(candidate, Mapping) else None
    if isinstance(adapter, ArkMaChatAdapter) and kernel_candidate is not None:
        for json_field in ("agent_vision_json", "replan_successor_json", "progress_observation_json"):
            raw_value = kernel_candidate.get(json_field)
            if isinstance(raw_value, Mapping):
                kernel_candidate[json_field] = json.dumps(raw_value, ensure_ascii=False, separators=(",", ":"))
    if kernel_candidate is not None and actor.get("schema_version") == "loopx_managed_session_actor_v0":
        kernel_candidate.pop("inbox_actions", None)
        kernel_candidate.pop("inbox_read", None)
    if isinstance(adapter, ArkMaChatAdapter) and requires_remote_context_recovery(kernel_candidate):
        import uuid

        adapter.context_generation = uuid.uuid4().hex
    if steward_advancement and not governance_work and kernel_candidate is not None:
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
        else "Ark Managed Agent"
        if isinstance(adapter, ArkMaChatAdapter)
        else "Codex app-server"
    )
    built = build_result(
        native_request,
        kernel_candidate,
        host_name=host_name,
        allow_completion=bool((report_work or managed_turn_active or steward_advancement) and not governance_work),
    )
    return as_dict(built)


def _append_native_result_with_readback(
    host: StewardTurnHostProtocol,
    *,
    session_id: str,
    turn_id: str,
    result: Mapping[str, object],
) -> None:
    try:
        host.store.append_event(session_id, turn_id, kind="native_loopx.result", payload=dict(result))
    except OSError:
        # The native transaction already owns execution and settlement.
        # A lost Chat append acknowledgment must not discard its answer
        # when this exact committed event is independently readable.
        # Reuse the store's ordered readback without re-entering native work.
        if result.get("ok") is not True or result.get("status") != "committed":
            raise
        recorded = [row for row in host.store.events_after(session_id, turn_id, None) if row.get("kind") == "native_loopx.result"]
        if len(recorded) != 1 or recorded[0].get("payload") != result:
            raise


_MATERIAL_REVIEW_WORK_LANE_REMINDER = (
    "\nOperator inbox material review work lane: Your final JSON response in this turn "
    "is NOT auto-posted to any group—staying silent is the default unless you explicitly "
    "run `loopx lark-inbox reply` followed by `loopx lark-inbox ack`. Drain pending items using the inbox drain command in "
    "the inbox work lane / `required_reads`, decide autonomously per message whether to "
    "reply and ACK, create/update/replan canonical work, or settle silently "
    "via `loopx lark-inbox material-review` (every item on the drained page must have a verified "
    "disposition/reply receipt and ACK before committing), then return `result_kind='validated_progress'` "
    "(or `'replan_required'`/`'wait'`; never `'validated_completion'`)."
)


def _capture_managed_material_review_page(
    *,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
    authority: Mapping[str, object],
) -> dict[str, object]:
    from ...cli_commands.lark_inbox import (
        material_review_page,
        material_review_page_existing_receipts,
        resolve_goal_lark_inbox_scope,
    )
    from ...control_plane.work_items.interaction_contract import operator_inbox_material_review_lane_fields

    page_ref, limit = operator_inbox_material_review_lane_fields(authority)
    if not page_ref:
        return {"error": "operator inbox material review turn is missing material_review_page_ref"}
    try:
        inbox_project, inbox_config = resolve_goal_lark_inbox_scope(
            registry_path=registry_path,
            goal_id=goal_id,
            agent_id=agent_id,
        )
        if not inbox_config:
            return {"error": "goal does not configure a Lark event inbox for material review verification"}
        page = material_review_page(
            project=inbox_project,
            config_path=inbox_config,
            limit=limit,
            expected=page_ref,
        )
        existing = material_review_page_existing_receipts(
            project=inbox_project,
            config_path=inbox_config,
            page=page,
        )
    except (OSError, ValueError) as exc:
        return {"error": f"could not capture original material review page: {exc}"}
    unacked = [row for row in existing if not row.get("acknowledged")]
    recovery_note = ""
    if unacked:
        summary = ", ".join(f"{row['message_id']} ({row['receipt_kind']})" for row in unacked)
        recovery_note = (
            f"\nRecovery check: prior verified event receipts already exist without ACK for [{summary}]. "
            "Verify and run `loopx lark-inbox ack` for those message_ids without re-sending duplicate replies."
        )
    return {
        "project": inbox_project,
        "config_path": inbox_config,
        "expected": page_ref,
        "page": page,
        "recovery_note": recovery_note,
    }


def _verify_captured_material_review_page(
    captured_page_state: Mapping[str, object],
    *,
    expected_page_ref: str,
) -> dict[str, object]:
    from ...cli_commands.lark_inbox import verify_material_review_page

    if not expected_page_ref:
        return {
            "status": "failed",
            "validator_kind": "work_lane",
            "recovery_kind": "repair_required",
            "summary": "operator inbox material review plan is missing material_review_page_ref",
        }
    if captured_page_state.get("error"):
        return {
            "status": "failed",
            "validator_kind": "work_lane",
            "recovery_kind": "repair_required",
            "summary": str(captured_page_state["error"]),
        }
    if captured_page_state.get("expected") != expected_page_ref or not isinstance(captured_page_state.get("page"), dict):
        return {
            "status": "failed",
            "validator_kind": "work_lane",
            "recovery_kind": "repair_required",
            "summary": "original material review page capture is missing or does not match the planned page",
        }
    try:
        verification = verify_material_review_page(
            project=cast(Path, captured_page_state["project"]),
            config_path=cast(str | Path, captured_page_state["config_path"]),
            page=captured_page_state["page"],
            expected=expected_page_ref,
        )
    except (OSError, ValueError) as exc:
        return {
            "status": "failed",
            "validator_kind": "work_lane",
            "recovery_kind": "repair_required",
            "summary": f"operator inbox material review page verification failed: {exc}",
        }
    settled = int(verification.get("settled_count") or 0)
    total = int(verification.get("item_count") or 0)
    if verification.get("ok") is True:
        return {
            "status": "passed",
            "validator_kind": "work_lane",
            "summary": f"operator inbox material review page verified ({settled}/{total} settled)",
        }
    return {
        "status": "failed",
        "validator_kind": "work_lane",
        "recovery_kind": "repair_required",
        "summary": (
            f"operator inbox material review page unsettled ({settled}/{total} items have "
            "verified disposition/reply receipts and ACK)"
        ),
    }


def _managed_work_lane_validator(
    host: StewardTurnHostProtocol,
    managed_turn: object,
    request: Mapping[str, object],
    *,
    session_id: str,
    turn_id: str,
    captured_page_state: Mapping[str, object],
) -> Callable[[Mapping[str, object], Mapping[str, object]], Mapping[str, object]]:
    todo_validator = cast(
        Callable[[Mapping[str, object], Mapping[str, object]], Mapping[str, object]],
        getattr(managed_turn, "validator")(dict(request), turn_id=turn_id),
    )

    def validate(plan: Mapping[str, object], result: Mapping[str, object]) -> Mapping[str, object]:
        route = as_mapping(plan.get("route"))
        identity = as_mapping(as_mapping(as_mapping(plan.get("transaction")).get("settlement_plan")).get("identity"))
        if (
            route.get("effective_action") == EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value
            and not identity.get("todo_id")
            and identity.get("work_lane_obligation_id")
        ):
            getattr(managed_turn, "admit")(dict(request), turn=host.store.load_turn(session_id, turn_id))
            result_kind = str(result.get("result_kind") or "")
            if result_kind not in {"validated_progress", "replan_required", "repair_required"}:
                return {
                    "status": "failed",
                    "validator_kind": "work_lane",
                    "recovery_kind": "repair_required",
                    "summary": f"unsupported result_kind for operator inbox material review work lane: {result_kind}",
                }
            from ...control_plane.work_items.interaction_contract import operator_inbox_material_review_lane_fields

            plan_page_ref, _ = operator_inbox_material_review_lane_fields(plan)
            expected_page_ref = str(
                as_mapping(route.get("material_review_source")).get("material_review_page_ref")
                or plan_page_ref
                or ""
            ).strip()
            return _verify_captured_material_review_page(
                captured_page_state,
                expected_page_ref=expected_page_ref,
            )
        return todo_validator(plan, result)

    return validate


def _is_remote_only_ma_adapter(
    adapter: object,
    *,
    execution_policy: Mapping[str, object] | None = None,
    read_only_turn: bool = False,
) -> bool:
    """Return True when Ark MA cannot invoke local context-read shell commands in this turn."""
    from ...chat.ark_ma_chat_adapter import ArkMaChatAdapter

    if not isinstance(adapter, ArkMaChatAdapter):
        return False
    if not adapter.self_hosted_tools or read_only_turn:
        return True
    return bool(
        execution_policy is not None
        and execution_policy.get("admittedWriteScope") == "read_only_advisory"
    )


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
    from ...chat.ark_ma_chat_adapter import ArkMaChatAdapter
    from ...cli_runtime import _build_selected_parser
    from ...cli_commands.turn import handle_turn_command
    from ...cli_commands.turn_action_selection import NativeTaskSelector
    from .managed_goal_continuation import current_advancement_choice
    from .managed_inbox_read import ManagedInbox, managed_inbox_read
    from ...control_plane.turn_driver.host_candidate import build_result, extract_turn_authority
    from .antigravity_adapter import ANTIGRAVITY_IDLE_TIMEOUT_SEC, AntigravityAdapter
    from .codex_adapter import CodexAppServerAdapter, CodexNetworkTaskGuard
    from .steward_managed_mode import ManagedSessionTurn, ManagedTaskValidationUnavailable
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
    if local_session and not isinstance(adapter, (CodexAppServerAdapter, OarChatAdapter, ArkMaChatAdapter)):
        raise ValueError("native steward work requires the original Codex app-server, OAR, or Ark Managed Agent adapter")
    if local_session and isinstance(adapter, OarChatAdapter):
        if request.get("host") != "oar" or adapter.permission_mode != "unrestricted_explicit":
            raise ValueError("native OAR managed work requires an explicitly authorized unrestricted OAR session")
    if local_session and isinstance(adapter, CodexAppServerAdapter) and request.get("host") != "codex-app-server":
        raise ValueError("native Codex managed work requires the codex-app-server host")
    if local_session and isinstance(adapter, ArkMaChatAdapter) and request.get("host") != "ark-managed-agent":
        raise ValueError("native Ark Managed Agent work requires the ark-managed-agent host")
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
        if isinstance(adapter, (CodexAppServerAdapter, ArkMaChatAdapter))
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
    receivers: dict[str, ManagedInbox] = {}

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

    def current_session(observed: dict[str, object] | None) -> None:
        fresh = host.store.load_turn(session_id, turn_id)
        host._admit(request, turn=fresh, observed=observed, selection_recovery=selection_recovery)
        if getattr(adapter, "upstream_thread_id", None) != original_thread:
            raise ValueError("the original steward native thread changed")

    def current(
        observed: dict[str, object] | None = None,
        *,
        allow_settled_self_release: bool = False,
    ) -> None:
        current_session(observed)
        if report_lease:
            report_lease_proof()
        if managed_lease and managed_lease_request is not None:
            host._task_lease_proof(
                managed_lease_request,
                managed_lease,
                allow_settled_self_release=allow_settled_self_release,
            )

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
            else {
                "type": "remote_managed_sandbox",
                "sandboxEnforced": True,
                "readOnlyEnforced": False,
                "workspacePath": str(admitted["workspace_path"]),
                "admittedWriteScope": "read_only_advisory",
            }
            if isinstance(adapter, ArkMaChatAdapter)
            else {"type": "readOnly", "networkAccess": False}
        )

    def select_task(
        prompt: str, launch_scope: Callable[[], AbstractContextManager[None]],
        on_usage: Callable[[Mapping[str, object]], None],
    ) -> str:
        """One observation on the accepted native session, before any task lease exists."""
        if intake:
            raise ValueError("a retained intake cannot select an advancement task")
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
        if intake:
            raise ValueError("a retained intake cannot acquire a task lease")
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
            except ManagedTaskValidationUnavailable:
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
        current(None)
        remote_only_ma = _is_remote_only_ma_adapter(adapter)
        authority = as_mapping(
            extract_turn_authority(
                native_request,
                allow_local_capture_reader=not remote_only_ma,
            )
        )
        # The checked envelope can select governance even on an ordinary managed
        # submission. Only the core replan validator owns this Todo-less result.
        dispatch_work_lane = bool(
            managed_native
            and request.get("todo_id") is None
            and authority.get("effective_action") == EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value
            and as_mapping(authority.get("_work_identity")).get("todo_id") == ""
        )
        dispatch_governance = governance_work or bool(
            managed_native
            and not dispatch_work_lane
            and request.get("todo_id") is None
            and authority.get("replan_action_packet")
            and as_mapping(authority.get("_work_identity")).get("todo_id") == ""
        )
        if intake:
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
        if managed_todo_execution:
            raw_work_identity = authority.get("_work_identity")
            checked_identity = (
                {str(k): str(v) for k, v in as_mapping(raw_work_identity).items()}
                if isinstance(raw_work_identity, Mapping)
                else None
            )
            try:
                managed_turn.prepare_validation(
                    dict(request),
                    dict(native_request),
                    _checked_work_identity=checked_identity,
                )
            except ManagedTaskValidationUnavailable:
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
                            else "Ark Managed Agent"
                            if isinstance(adapter, ArkMaChatAdapter)
                            else "Codex app-server"
                        ),
                    )
                )
            validation_basis = as_mapping(managed_turn.validation_basis)
            selected_request = {**request, "todo_id": validation_basis["todo_id"]}
            if managed_lease is None:
                managed_lease_request = selected_request
                managed_lease = managed_leases.enter_context(host._task_execution_lease(managed_lease_request, turn_id))
            elif managed_lease_request is None or selected_request["todo_id"] != managed_lease_request["todo_id"]:
                raise ValueError("native task preparation no longer matches the selected Todo")
            host._task_lease_proof(selected_request, managed_lease)

        managed_policy: dict[str, object] | None = None
        if managed_todo_execution:
            from ...control_plane.effect_runtime import effect_runtime_result

            validation_basis = as_mapping(managed_turn.validation_basis)
            policy_params: dict[str, object] = {
                "host": request["host"],
                "actor": actor,
                "authority": authority,
                "validation": validation_basis["plan"],
                "task_lease": managed_lease,
                "goal_workspace_path": admitted["goal_workspace_path"],
                **({"creation_read_only": True} if admitted.get("creation_read_only") is True else {}),
                **({"registered_watch": request["registered_watch"]} if "registered_watch" in request else {}),
            }
            if (managed_native and isinstance(adapter, CodexAppServerAdapter)
                    and "registered_watch" not in request and not admitted.get("creation_read_only")):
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
        undeclared_task = bool(
            managed_todo_execution and managed_turn is not None and managed_turn.observing_undeclared_task
        )
        write_authorized_undeclared = bool(
            undeclared_task
            and managed_policy is not None
            and (
                managed_policy.get("type") == "workspaceWrite"
                or (
                    managed_policy.get("type") == "unrestricted_explicit"
                    and managed_policy.get("admittedWriteScope") == "workspace_write"
                )
                or (
                    managed_policy.get("type") == "remote_managed_sandbox"
                    and managed_policy.get("admittedWriteScope") == "workspace_write"
                )
            )
        )
        if managed_turn is not None:
            managed_turn.allow_undeclared_progress = write_authorized_undeclared
        observation_only = bool(undeclared_task and not write_authorized_undeclared)
        effective_remote_only_ma = _is_remote_only_ma_adapter(
            adapter,
            execution_policy=managed_policy,
            read_only_turn=dispatch_governance or observation_only,
        )
        if effective_remote_only_ma and not remote_only_ma:
            remote_only_ma = True
            authority = as_mapping(
                extract_turn_authority(
                    native_request,
                    allow_local_capture_reader=False,
                )
            )
        local_inbox = local_reader and not (
            isinstance(adapter, CodexAppServerAdapter) and adapter.uses_oar_backend)
        # A read-only review can separate two work Turns on the same thread.
        # Bind its Inbox to the actual review policy, never the last task grant.
        delivery_policy = observation_policy() if local_inbox and dispatch_governance else managed_policy
        deliver_model_input = None
        prepare_inbox = None
        progressive = compare = False
        local_session = bool(managed_turn and local_inbox and not remote_only_ma)
        file_session = (managed_turn and delivery_policy is not None and isinstance(original_thread, str)
                        and bool(original_thread)
                        and isinstance(adapter, (CodexAppServerAdapter, OarChatAdapter, ArkMaChatAdapter)))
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
            from ...cli_commands.context_delivery_session_retention import maybe_prune_for_capture_location
            from ...control_plane.turn_driver.session_context import (
                managed_session_inbox_delivery, managed_session_model_delivery,
            )

            delivery_scope = dict(
                root=runtime_root / "context-delivery", host=str(request["host"]),
                native_session=original_thread, session_id=session_id,
                identity=as_mapping(authority["_work_identity"]), policy=delivery_policy,
                capture_id=str(native_request["turn_key"]),
                epoch=adapter.context_generation,
                prune_root=maybe_prune_for_capture_location,
            )
            if compare:
                deliver_model_input = managed_session_model_delivery(**delivery_scope, remote_sandbox=remote_only_ma)
            if local_inbox and not remote_only_ma and (progressive or compare):
                # A proven no-start may still have staged a file the receiver never saw.
                fresh_inbox = intake and client.endswith(ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
                prepare_inbox = partial(managed_session_inbox_delivery, **delivery_scope,
                                        goal_instance_id=actor.get("goal_instance_id"),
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
            managed_turn_active=managed_todo_execution and not undeclared_task,
            steward_advancement=steward_advancement,
            report_context=report_context,
            steward_actions_state=steward_actions_state,
            deliver_model_input=deliver_model_input,
            remote_only_sandbox=remote_only_ma,
        )
        receiver = None
        if local_inbox:
            receiver = ManagedInbox(session_id if local_session and progressive else None)

            try:
                prompt += managed_inbox_read(actor=actor, authority=authority, registry_path=registry_path,
                                             runtime_root=runtime_root, workspace=Path(str(admitted["workspace_path"])),
                                             bulk_context_reader=local_session and isinstance(adapter, CodexAppServerAdapter) and
                                                 getattr(adapter.session, "bulk_context_reader", False) is True,
                                             prepare_context=prepare_inbox, receiver=receiver,
                                             work_turn_key=(native_request.get("turn_key")
                                                 if managed_todo_execution and not observation_only else None))
            except (OSError, RuntimeError, ValueError):
                # A read may already have recorded delivery. Don't retry an uncertain receipt.
                note = "The required Inbox read is incomplete. Check the original receipts before retrying this Turn."
                stopped = as_dict(build_result(native_request, {
                    "result_kind": "wait", "classification": "manager_context_unreadable", "next_action": note,
                }))
                stop_answers[(stopped["turn_key"], "wait")] = (note, False)
                return stopped
        if dispatch_work_lane:
            captured_material_page_state.clear()
            captured_material_page_state.update(
                _capture_managed_material_review_page(
                    registry_path=registry_path,
                    goal_id=str(actor["goal_id"]),
                    agent_id=str(actor["agent_id"]),
                    authority=authority,
                )
            )
            prompt += _MATERIAL_REVIEW_WORK_LANE_REMINDER
            if captured_material_page_state.get("recovery_note"):
                prompt += str(captured_material_page_state["recovery_note"])
        if observation_only:
            prompt += ("\nInspect available task evidence in this read-only turn. Return result_kind=wait "
                       "with your concrete observations in summary and the actionable next step in next_action. "
                       "The task stays open pending independent validation.")
        elif write_authorized_undeclared:
            prompt += ("\nThis Task has no declared completion validator; execute authorized work within the "
                       "approved workspace scope and return result_kind=validated_progress, replan_required, "
                       "repair_required, user_action_required, or wait (do not return validated_completion "
                       "without a declared completion validator).")
        network_task = False
        if (managed_policy and managed_policy.get("type") == "workspaceWrite"
                and managed_policy.get("writableRoots") == [str(admitted["workspace_path"])]):
            # Project the admitted policy, never infer write access from paths in the prompt.
            prompt += ("\nThe current Todo lease and effective Goal scope permit ordinary in-scope edits "
                       "in this delivery checkout. Use project-relative paths here. The project grant "
                       "maps to this checkout, including when the registered project is elsewhere. "
                       "Checkpointed paths supplement the configured scope. For tests that need TMPDIR, "
                       "use a private temporary directory here and clean it up. Other approval, publication, "
                       "production and stop conditions remain in force.")
            network_task = managed_policy.get("networkAccess") is True
            prompt += ("\nThis Turn's Codex workspace policy requests networkAccess=true. Check actual "
                       "connectivity and credentials separately. Publication still requires authorization."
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
            if intake:
                from .managed_goal_continuation import verify_idle_review

                verify_idle_review(host.controller, actor, intake, registry_path, runtime_root)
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
                    if (observation_only or write_authorized_undeclared) and managed_turn:
                        managed_turn.recheck_observation(dict(request))
                except FirstPartyHostRuntimeRejected as exc:
                    if not report_work or exc.code != "stale_goal_authority":
                        raise
                    if not local_session and not dispatch_governance and original and original.get("turn_id") == turn_id:
                        report_launch_rejected = True
                    from ...control_plane.turn_driver.host_failure import BuiltInHostError

                    raise BuiltInHostError(str(exc), failure_kind="contract_rejected") from exc
                yield

        guard_owner._launch_guard = (
            CodexNetworkTaskGuard(launch, adapter.session)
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
                from .managed_handoff import delivered_context, previous_context

                prompt = previous_context(host.store, host.store.load_session(session_id) or {}, adapter, prompt)
            ark_ma_queue_notice = (
                (lambda: _build_queued_operator_yield_notice(host.store, session_id))
                if isinstance(adapter, ArkMaChatAdapter)
                else None
            )
            if managed_native and dispatch_governance:
                if isinstance(adapter, ArkMaChatAdapter):
                    response = as_mapping(adapter.start_native_task_turn(
                        prompt,
                        invocation_sink,
                        observation_policy(),
                        pending_queue_notice=ark_ma_queue_notice,
                    ))
                else:
                    response = as_mapping(typed_adapter.start_native_task_turn(
                        prompt, invocation_sink, observation_policy(),
                    ))
            elif managed_todo_execution:
                assert managed_policy is not None
                from ...control_plane.turn_driver.todo_unit_settlement import NativeFoldRequest

                if (isinstance(native_request, NativeFoldRequest) and isinstance(adapter, CodexAppServerAdapter)
                        and not adapter.uses_oar_backend and original_thread == adapter.upstream_thread_id):
                    from .codex_task_fold import prepare_codex_task_fold

                    prompt, completed = prepare_codex_task_fold(adapter.session, native_request, prompt)
                    response = as_mapping(adapter.start_native_task_turn(
                        prompt, invocation_sink, managed_policy, on_task_completed=completed, **usage_callback,
                    ))
                elif isinstance(adapter, ArkMaChatAdapter):
                    response = as_mapping(adapter.start_native_task_turn(
                        prompt,
                        invocation_sink,
                        managed_policy,
                        pending_queue_notice=ark_ma_queue_notice,
                        **usage_callback,
                    ))
                else:
                    response = as_mapping(typed_adapter.start_native_task_turn(
                        prompt, invocation_sink, managed_policy, **usage_callback,
                    ))
            else:
                if (report_work or steward_advancement or dispatch_governance) and isinstance(adapter, AntigravityAdapter):
                    response = as_mapping(
                        adapter.start_turn(
                            prompt,
                            invocation_sink,
                            isolated_cascade=True,
                            raw_prompt=True,
                            idle_timeout_sec=(
                                adapter.idle_timeout_sec
                                if adapter.idle_timeout_sec is not None
                                else ANTIGRAVITY_IDLE_TIMEOUT_SEC
                            ),
                        )
                    )
                else:
                    response = as_mapping(typed_adapter.start_turn(prompt, invocation_sink, **usage_callback))
            if managed_native:
                delivered_context(adapter)
        finally:
            guard_owner._launch_guard = previous_guard
        current(None, allow_settled_self_release=not report_work)
        if (observation_only or write_authorized_undeclared) and managed_turn:
            managed_turn.recheck_observation(dict(request))
        built = _finalize_candidate_and_build_result(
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
            managed_turn_active=managed_todo_execution and not undeclared_task,
            steward_advancement=steward_advancement,
            steward_actions_state=steward_actions_state,
            current_fn=current,
            normalize_advancement=normalize_advancement,
            normalize_report=normalize_report,
        )
        if observation_only and built.get("result_kind") not in {"wait", "user_action_required", "iteration_failed"}:
            return as_dict(build_result(native_request, None,
                fallback_reason="Read-only observations cannot settle material work without independent validation."))
        if write_authorized_undeclared and built.get("result_kind") == "validated_completion":
            return as_dict(build_result(native_request, None,
                fallback_reason="Undeclared tasks cannot settle validated_completion without independent completion validation."))
        if receiver is not None and receiver.has_offers:
            key = str(built["turn_key"])
            receiver.propose(str(response.get("message") or ""), key)
            receivers[key] = receiver
        if managed_turn or steward_advancement:
            managed_answer = str(built.get("summary") or "")
        last_run_remediation_state.clear()
        if isinstance(adapter, ArkMaChatAdapter) and not report_work and not observation_only:
            last_run_remediation_state.update(
                {
                    "remediated": False,
                    "authority": authority,
                    "dispatch_governance": dispatch_governance,
                    "write_authorized_undeclared": write_authorized_undeclared,
                    "managed_todo_execution": managed_todo_execution,
                    "undeclared_task": undeclared_task,
                    "invocation_sink": invocation_sink,
                    "usage_callback": dict(usage_callback),
                }
            )
        kind = built.get("result_kind")
        if managed_native and not dispatch_governance and kind in ("user_action_required", "wait"):
            # An observation in the original Chat result, never a grant for a later task.
            read_only = managed_policy is not None and (
                managed_policy.get("type") == "readOnly"
                or (
                    request.get("registered_watch") is not None
                    and request.get("host") == "ark-managed-agent"
                    and managed_policy.get("admittedWriteScope") == "read_only_advisory"
                )
            )
            stopped_answer = managed_answer if kind == "user_action_required" or observation_only else ""
            next_action = built.get("next_action")
            if kind == "user_action_required" and isinstance(next_action, str) and next_action != managed_answer:
                stopped_answer = "\n\n".join(filter(None, (managed_answer, next_action)))
            stop_answers[(built["turn_key"], kind)] = (stopped_answer, read_only)
        return built

    def remediate_contract(
        native_request: Mapping[str, object],
        _rejected_result: Mapping[str, object],
        remediation: str,
        launch_scope: Callable[[], AbstractContextManager[None]],
    ) -> dict[str, object] | None:
        nonlocal managed_answer
        if not isinstance(adapter, ArkMaChatAdapter) or not last_run_remediation_state:
            return None
        if last_run_remediation_state.get("remediated") is True:
            return None
        last_run_remediation_state["remediated"] = True
        authority = as_mapping(last_run_remediation_state.get("authority"))
        dispatch_governance = bool(last_run_remediation_state.get("dispatch_governance"))
        write_authorized_undeclared = bool(last_run_remediation_state.get("write_authorized_undeclared"))
        managed_todo_execution = bool(last_run_remediation_state.get("managed_todo_execution"))
        undeclared_task = bool(last_run_remediation_state.get("undeclared_task"))
        invocation_sink = last_run_remediation_state.get("invocation_sink")
        usage_callback = as_dict(last_run_remediation_state.get("usage_callback"))
        from ...control_plane.quota.execution_prompt_rules import build_structured_result_schema_rules

        allow_completion = bool(
            not dispatch_governance
            and managed_todo_execution
            and not undeclared_task
            and request.get("validation_command") is not None
        )
        schema_rules = build_structured_result_schema_rules(
            allow_completion=allow_completion,
            has_execution_profile=bool(authority.get("execution_profile")),
            include_replan_rules=dispatch_governance or bool(authority.get("replan_action_packet")),
        )
        reformat_prompt = (
            "Your previous Turn result JSON failed host_result_contract validation. "
            "Do NOT call any tools, do NOT perform new work or edits, and do NOT invent facts. "
            "Return the COMPLETE Turn result JSON object (preserving all other valid fields, "
            "including result_kind) with ONLY the rejected fields corrected using evidence "
            "already verified in this turn.\n"
            f"{remediation}\n\n"
            f"{schema_rules}"
        )
        guard_owner = cast(_GuardOwnerProtocol, adapter)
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
                    disable_tools=True,
                    **usage_callback,
                )
            )
        finally:
            guard_owner._launch_guard = previous_guard
        current(None, allow_settled_self_release=True)
        raw_kind = _remediation_raw_reply_matches_turn(
            str(response.get("message") or ""),
            expected_turn_key=str(native_request.get("turn_key") or ""),
            allow_completion=allow_completion,
        )
        if raw_kind is None:
            return None
        built = _finalize_candidate_and_build_result(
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
            managed_turn_active=managed_todo_execution and not undeclared_task,
            steward_advancement=steward_advancement,
            steward_actions_state=steward_actions_state,
            current_fn=current,
            normalize_advancement=normalize_advancement,
            normalize_report=normalize_report,
        )
        if built.get("result_kind") != raw_kind:
            return None
        if write_authorized_undeclared and built.get("result_kind") == "validated_completion":
            return None
        if managed_turn or steward_advancement:
            managed_answer = str(built.get("summary") or "")
        return built

    setattr(run, "remediate_contract", remediate_contract)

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
    args = _build_selected_parser("turn").parse_args(argv)
    args.host, args.session_scope = str(request["host"]), "agent"
    # Chat validates read-only governance separately from Todo delivery.
    # Ask Quota for that route before claiming work or binding a receipt.
    args.requires_separate_replan = True
    if isinstance(adapter, OarChatAdapter):
        args.oar_runtime = adapter.runtime_id
    elif args.host == "ark-managed-agent":
        import os
        from ...control_plane.turn_driver.ark_ma_turn_host import (
            DEFAULT_ARK_MA_AGENT_ID_ENV,
            DEFAULT_ARK_MA_BASE_URL_ENV,
            DEFAULT_ARK_MA_CLI_ENV,
            DEFAULT_ARK_MA_ENVIRONMENT_ID_ENV,
        )
        args.ark_ma_agent_id = (
            adapter.ark_agent_id
            if isinstance(adapter, ArkMaChatAdapter) and adapter.ark_agent_id
            else (os.environ.get(DEFAULT_ARK_MA_AGENT_ID_ENV) or None)
        )
        args.ark_ma_environment_id = (
            adapter.environment_id
            if isinstance(adapter, ArkMaChatAdapter) and adapter.environment_id
            else (os.environ.get(DEFAULT_ARK_MA_ENVIRONMENT_ID_ENV) or None)
        )
        args.ark_ma_base_url = os.environ.get(DEFAULT_ARK_MA_BASE_URL_ENV) or None
        args.ark_ma_cli = os.environ.get(DEFAULT_ARK_MA_CLI_ENV) or None
    if managed_native:
        args.validation_command_scope = "selected_todo"
    result: dict[str, object] = {}

    def retain_report_lease() -> bool:
        failure = as_mapping(result.get("host_failure"))
        return report_launch_rejected and failure.get("kind") == "contract_rejected" and failure.get("attempt") == 1

    from ...control_plane.quota.live_decision_turn_reads import idle_delegation_review

    intake = request.get("idle_delegation")
    with (
        managed_leases,
        (idle_delegation_review(Path(runtime_root), actor["goal_id"], actor["agent_id"], intake)
         if isinstance(intake, dict) else nullcontext()),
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

            selected = as_mapping(
                native_command(
                    host.controller,
                    ["todo", "list", "--goal-id", str(actor["goal_id"]), "--todo-id", str(request["todo_id"]), "--agent-id", str(actor["agent_id"])],
                )
            )
            if selected.get("matched") is True:
                managed_lease_request = dict(request)
                managed_lease = managed_leases.enter_context(host._task_execution_lease(request, turn_id))

        dispatch_material_review = bool(
            managed_native
            and request.get("todo_id") is None
            and str(request.get("turn_instance_id") or "").startswith("managed-session.material-review.")
        )
        managed_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None
        scheduled_work = request.get("work_kind") == "scheduled_task"
        if managed_native or report_work or scheduled_work:
            session_row = host.store.load_session(session_id) or {}
            if report_work or scheduled_work or session_row.get("continue_goal") is True:
                from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector

                # An already-admitted managed Goal Turn, frozen periodic report, or
                # scheduled calendar task (including its correlated replan recovery)
                # must not be preempted by foreign routes or ordinary non-@ inbox
                # messages: live @ mentions steer natively and ordinary group
                # messages flow via turn_start hooks.
                managed_inbox_urgency_projector = build_lark_operator_inbox_urgency_projector(
                    runtime_root_arg=runtime_root,
                    allowed_reply_routes=(),
                    defer_material_review_preemption=not dispatch_material_review,
                )

        if selection_recovery and "probe" not in selection_recovery:
            governance_work = True

            def probe_governance(todo_id: object) -> dict[str, object]:
                governance_args = type(args)(**vars(args))
                governance_args.todo_id, governance_args.validation_command_json = todo_id, None
                governance_args.turn_instance_id = str(request["turn_instance_id"]) + ".replan"
                observed_gov: dict[str, object] = {}
                handle_turn_command(
                    governance_args,
                    registry_path=registry_path,
                    runtime_root_arg=str(runtime_root),
                    output_format=lambda *_a, **_kw: "json",
                    print_payload=lambda value, *_a: observed_gov.update(as_mapping(value)),
                    native_host_runner=run,
                    native_session_binding_resolver=session_binding,
                    native_host_usage_readback=usage_readback,
                    native_operator_inbox_urgency_projector=managed_inbox_urgency_projector,
                )
                return observed_gov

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
                return {
                    "status": "failed",
                    "validator_kind": "callback",
                    "summary": str(steward_actions_state["validation_error"]),
                    "recovery_kind": "repair_required",
                }
            if candidate_result.get("result_kind") in {"validated_progress", "validated_completion"}:
                return {
                    "status": "passed",
                    "validator_kind": "callback",
                    "summary": "steward advancement actions passed validation",
                }
            return {
                "status": "passed",
                "validator_kind": "callback",
                "summary": "steward advancement non-completion result recorded",
            }

        def managed_completion_lease_proof() -> dict[str, object]:
            return host._task_lease_proof(managed_lease_request or request, managed_lease)

        task_validator: Callable[[Mapping[str, object], Mapping[str, object]], Mapping[str, object]] | None = None
        completion_lease_resolver: Callable[[], Mapping[str, object]] | None = None
        if report_work:
            task_validator = host._report_validator(request)
            completion_lease_resolver = report_lease_proof
        elif managed_turn is not None:
            task_validator = (
                _managed_work_lane_validator(
                    host,
                    managed_turn,
                    request,
                    session_id=session_id,
                    turn_id=turn_id,
                    captured_page_state=captured_material_page_state,
                )
                if dispatch_material_review
                else managed_turn.validator(dict(request), turn_id=turn_id)
            )
            completion_lease_resolver = managed_completion_lease_proof
        elif steward_advancement:
            task_validator = steward_validator
            completion_lease_resolver = managed_completion_lease_proof

        task_selector = None
        if managed_native and not request.get("todo_id") and not request.get("resume_turn_key") and not request.get("creation_request"):
            revisions = as_optional_dict(request.get("advancement_choices"))
            task_selector = NativeTaskSelector(
                select_task, tuple(sorted(revisions or {})),
                (lambda tid, fresh: current_advancement_choice(
                    host.store, host.controller, dict(actor), revisions, tid, fresh,
                )) if revisions is not None else None,
                local_reader=local_reader,
            )

        adopted_managed_ops: dict[str, object] | None = None

        def run_primary_turn() -> None:
            nonlocal adopted_managed_ops
            result.clear()
            if managed_turn is not None:
                from ..managed_operator_config import adopt_session_managed_operators_for_turn

                perm_mode = (
                    "read_only"
                    if admitted.get("creation_read_only") is True or admitted.get("observation_only") is True
                    else "unrestricted_explicit"
                    if isinstance(adapter, OarChatAdapter) and adapter.permission_mode == "unrestricted_explicit"
                    else "remote_managed_sandbox"
                    if _is_remote_only_ma_adapter(adapter)
                    else "workspace_write"
                )
                adopted_managed_ops = adopt_session_managed_operators_for_turn(
                    store=host.store,
                    registry_path=registry_path,
                    runtime_root=Path(runtime_root),
                    session_id=session_id,
                    turn_id=turn_id,
                    turn_instance_id=str(request["turn_instance_id"]),
                    workspace_path=Path(str(admitted["workspace_path"])),
                    permission_mode=perm_mode,
                    local_reader=local_reader and not _is_remote_only_ma_adapter(adapter),
                    retry_or_repair=bool(request.get("resume_turn_key")),
                    adapter=adapter,
                )
                if adopted_managed_ops is not None:
                    args.fold_mode = adopted_managed_ops["fold_mode"]
                    args.semantic_unit_fold_json = adopted_managed_ops["semantic_unit_fold_json"]
                    args.research_mode = adopted_managed_ops["research_mode"]
                    args.research_mode_json = adopted_managed_ops["research_mode_json"]
                    args.managed_turn_memory_enabled = adopted_managed_ops["turn_memory_enabled"]
                    args.managed_operator_turn_context = adopted_managed_ops
            handle_turn_command(
                args,
                registry_path=registry_path,
                runtime_root_arg=str(runtime_root),
                output_format=lambda *_a, **_kw: "json",
                print_payload=lambda value, *_a: result.update(as_mapping(value)),
                native_host_runner=run,
                native_session_binding_resolver=session_binding,
                native_host_usage_readback=usage_readback,
                native_task_selector=task_selector,
                native_execution_preparer=prepare_native_task if not report_work else None,
                native_completion_lease_resolver=completion_lease_resolver,
                native_task_validator=task_validator,
                native_operator_inbox_urgency_projector=managed_inbox_urgency_projector,
            )
            if adopted_managed_ops is not None:
                result["managed_operators"] = adopted_managed_ops["effective"]
                result["launch_fingerprint"] = adopted_managed_ops["launch_fingerprint"]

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
            adv_governance: dict[str, object] = {}
            governance_work = True
            try:
                handle_turn_command(
                    governance_args,
                    registry_path=registry_path,
                    runtime_root_arg=str(runtime_root),
                    output_format=lambda *_a, **_kw: "json",
                    print_payload=lambda value, *_a: adv_governance.update(as_mapping(value)),
                    native_host_runner=run,
                    native_session_binding_resolver=session_binding,
                    native_host_usage_readback=usage_readback,
                    native_operator_inbox_urgency_projector=managed_inbox_urgency_projector,
                )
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
                    adv_governance_retry: dict[str, object] = {}
                    handle_turn_command(
                        retry_gov_args,
                        registry_path=registry_path,
                        runtime_root_arg=str(runtime_root),
                        output_format=lambda *_a, **_kw: "json",
                        print_payload=lambda value, *_a: adv_governance_retry.update(as_mapping(value)),
                        native_host_runner=run,
                        native_session_binding_resolver=session_binding,
                        native_host_usage_readback=usage_readback,
                        native_operator_inbox_urgency_projector=managed_inbox_urgency_projector,
                    )
                    if adv_governance_retry:
                        adv_governance = adv_governance_retry
            finally:
                governance_work = False
            apply_receiver_actions(adv_governance)
            host.store.append_event(session_id, turn_id, kind="native_loopx.replan_result", payload=adv_governance)
            replan_cleared = (
                adv_governance.get("status") == "committed" and adv_governance.get("result_kind") == "replan_required"
            ) or (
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
    if managed_turn is not None:
        from ..managed_operator_config import record_session_managed_turn_outcome

        record_session_managed_turn_outcome(
            store=host.store,
            registry_path=registry_path,
            session_id=session_id,
            turn_id=turn_id,
            turn_instance_id=str(request["turn_instance_id"]),
            result=result,
        )
    apply_receiver_actions(result)
    _append_native_result_with_readback(host, session_id=session_id, turn_id=turn_id, result=result)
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
