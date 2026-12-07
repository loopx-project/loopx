from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from ..hosts.dsh.turn_host_adapter import DshHostConfig, DshSession, run_dsh_host
from ..hosts.oar_client import ensure_oar_execution_engine
from ..hosts.dsh_capabilities import DSH_SDK_SESSION_FILE
from ..control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
from ..control_plane.turn_driver.codex_sessions import (
    _lineage,
    _select_codex_cli_session_snapshot,
    _session_path,
    _store_codex_cli_session,
    select_codex_cli_session,
)
from ..control_plane.turn_driver.execution_profile import managed_execution_profile
from ..control_plane.turn_driver.host_binding import (
    HostResultWithSessionCandidate,
    dsh_operation_module_path,
    dsh_output_token_budget,
)
from ..control_plane.turn_driver.host_failure import BuiltInHostError
from ..control_plane.effect_program import SettlementBindingKind
from ..hosts.dsh.turn_host_adapter import resolve_dsh_home
from ..control_plane.operator_credential import (
    OPERATOR_CREDENTIAL_ENV_VARS,
    OPERATOR_ENDPOINT_ENV_VAR,
)
from ..control_plane.operator_provider import (
    MESSAGES_COMPATIBILITY_OK,
    messages_endpoint_compatibility,
)


DshHostRunner = Callable[[Mapping[str, Any]], dict[str, Any]]


def dsh_session_profile_digest(arguments: Mapping[str, Any]) -> str | None:
    ensure_oar_execution_engine()
    cordis = arguments.get("cordis")
    patch = Path(cordis).expanduser().resolve() if cordis is not None else None
    profile = {
        **{key: arguments[key] for key in ("provider", "model", "reasoning_effort", "max_tokens")},
        "engine": "oar-dsh-v0",
        "workspace": str(arguments["workspace"]),
        "dsh_home": str(arguments["session_root"]),
        "runtime_bin": str(arguments["runtime_bin"]) if arguments.get("runtime_bin") else None,
        # Bind the resolved endpoint without retaining its URL or authentication.
        "endpoint": arguments["env"].get(OPERATOR_ENDPOINT_ENV_VAR, os.environ.get(OPERATOR_ENDPOINT_ENV_VAR)),
        "cordis": str(patch) if patch is not None else None,
        "cordis_digest": hashlib.sha256(patch.read_bytes()).hexdigest() if patch is not None else None,
    }
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


_dsh_session_profile = dsh_session_profile_digest


def _prepare_dsh_session(
    runtime_root: Path,
    goal_admission: FirstPartyHostGoalAdmission | None,
    request: Mapping[str, Any],
    identity: Mapping[str, Any],
    arguments: Mapping[str, Any],
    *,
    on_session_stored: Callable[[dict[str, Any]], None] | None = None,
    on_epoch_candidate: Callable[[dict[str, Any]], None] | None = None,
) -> DshSession | None:
    plan = request.get("session") or {}
    action = plan.get("action")
    context = plan.get("context_policy") or {}
    session_scope = str(context.get("binding_scope") or "todo")
    strategy = request.get("context_strategy_contract")
    handoff = strategy.get("handoff_receipt") if isinstance(strategy, Mapping) else None
    replacing = (
        context.get("mode") == "fresh" and action == "start_new"
        and isinstance(handoff, Mapping) and handoff.get("adopted_operator") == "EpochReset"
        and on_epoch_candidate is not None
    )
    if (
        "work_contract" not in request
        or (context.get("mode") != "resume" and not replacing)
        or action not in {"start_new", "resume"}
        or session_scope not in {"todo", "agent"}
        or (session_scope == "todo" and not identity.get("todo_id"))
        or (
            session_scope == "agent"
            and (
                not identity.get("goal_id")
                or not identity.get("agent_id")
                or bool(identity.get("todo_id"))
            )
        )
    ):
        return None

    profile_digest = dsh_session_profile_digest(arguments)
    if action == "start_new" and profile_digest is None:
        return None
    lineage = _lineage(
        request,
        session_scope=session_scope,
        checked_lineage={key: str(identity.get(key) or "") for key in ("goal_id", "agent_id", "todo_id")},
    )
    if action == "resume":
        def selected_binding() -> dict[str, Any] | None:
            return select_codex_cli_session(
                runtime_root, lineage=lineage, session_scope=session_scope, host="dsh",
                goal_admission=goal_admission, session_file=DSH_SDK_SESSION_FILE,
            )

        original = selected_binding()
        if original is None:
            if profile_digest is None:
                return None
            raise BuiltInHostError("dsh_session_binding_missing", failure_kind="contract_rejected")
        native_id = original["session_id"]
        if (original["session_profile_digest"] != profile_digest
                or original.get("goal_ref") != request.get("goal_ref")):
            raise BuiltInHostError("dsh_session_binding_changed", failure_kind="contract_rejected")

        def confirm_resume() -> None:
            if selected_binding() != original:
                raise BuiltInHostError("dsh_session_binding_changed", failure_kind="contract_rejected")

        return DshSession(session_id=native_id, confirm_resume=confirm_resume)

    if replacing:
        from ..capabilities.context_strategy.turn_hooks import read_context_strategy_state

        state = read_context_strategy_state(
            runtime_root, goal_id=lineage["goal_id"], agent_id=lineage["agent_id"],
            todo_id=lineage["todo_id"], session_scope=session_scope,
        )
        pending = state.get("pending_handoff") or {}
        backup = state.get("prior_session_binding_backup") or {}
        prior, binding = _select_codex_cli_session_snapshot(
            runtime_root, lineage=lineage, session_scope=session_scope, host="dsh",
            goal_admission=goal_admission, session_file=DSH_SDK_SESSION_FILE,
        )
        if (
            state.get("state_conflict") is True
            or pending.get("status") != "staged_for_next_turn"
            or not handoff.get("handoff_sha256")
            or pending.get("handoff_sha256") != handoff.get("handoff_sha256")
            or (backup and backup.get("candidate_turn_key") != request.get("turn_key"))
            or backup.get("document") != prior
            or (prior is not None and (
                binding is None or binding.get("session_profile_digest") != profile_digest
                or binding.get("goal_ref") != request.get("goal_ref")
            ))
        ):
            raise BuiltInHostError("dsh_session_binding_changed", failure_kind="contract_rejected")

        def capture_candidate(native_id: str) -> None:
            on_epoch_candidate({
                "lineage": lineage,
                "session_scope": session_scope,
                "session_id": native_id,
                "goal_ref": request.get("goal_ref"),
                "session_profile_digest": profile_digest,
                "previous_binding": prior,
            })

        return DshSession(session_id=None, store_created=capture_candidate)

    binding_path = _session_path(
        runtime_root, lineage, session_scope=session_scope, session_file=DSH_SDK_SESSION_FILE,
    )
    if binding_path.exists() or binding_path.is_symlink():
        raise BuiltInHostError("dsh_session_binding_conflict", failure_kind="contract_rejected")

    def store_created(native_id: str) -> None:
        written_doc: dict[str, Any] | None = None

        def store() -> None:
            nonlocal written_doc
            written_doc = _store_codex_cli_session(
                runtime_root, lineage=lineage, session_scope=session_scope, host="dsh",
                session_id=native_id, goal_ref=request.get("goal_ref"),
                session_profile_digest=profile_digest, session_file=DSH_SDK_SESSION_FILE, require_absent=True,
            )

        if goal_admission is None:
            store()
        else:
            goal_admission.accept_result(store)
        if written_doc is not None and on_session_stored is not None:
            on_session_stored(written_doc)

    return DshSession(session_id=None, store_created=store_created)


def build_dsh_host_runner(
    args: argparse.Namespace,
    *,
    workspace: Path,
    environ: Mapping[str, str],
    runtime_root: Path,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    before_prompt: Callable[[], None] | None = None,
    on_session_stored: Callable[[dict[str, Any]], None] | None = None,
) -> DshHostRunner:
    """Bind CLI-owned DSH options to the in-process Turn host adapter."""
    resume_turn_key = getattr(args, "resume_turn_key", None)
    if getattr(args, "execute", False) and resume_turn_key and not args.dsh_runner:
        from ..control_plane.turn_driver.journal_store import turn_journal_path
        from ..hosts.dsh.context_pages import reclaim_abandoned_context_pages

        # Recover old SDK page copies even when paging is off and the
        # driver can replay the Turn without invoking the host.
        journal = turn_journal_path(runtime_root, goal_id=args.goal_id, turn_key=resume_turn_key)
        reclaim_abandoned_context_pages(journal.parent / "decisions")

    # The Turn planner and this host launch receive the same already-resolved
    # environment. Forward only the operator provider pair: unrelated service
    # variables are not part of the child host's credential contract.
    credential = {
        name: str(environ[name])
        for name in (*OPERATOR_CREDENTIAL_ENV_VARS, OPERATOR_ENDPOINT_ENV_VAR)
        if environ and environ.get(name)
    }
    config = DshHostConfig(
        workspace=workspace,
        env=credential,
        decision_capture_dir=(runtime_root / "goals" / args.goal_id / "turns" / "decisions"
                              if getattr(args, "dsh_context_pages", False) else None),
        session_context_root=(runtime_root / "context-delivery"
                              if getattr(args, "dsh_context_pages", False) else None),
        **{
            key: value
            for key, value in {
                "provider": args.dsh_provider,
                "model": args.dsh_model,
                "reasoning_effort": args.dsh_reasoning_effort,
                "max_tokens": args.dsh_max_tokens,
                "dsh_home": Path(args.dsh_home) if args.dsh_home else None,
                "cordis": Path(args.dsh_cordis) if args.dsh_cordis else None,
                "runtime_bin": args.dsh_runtime_bin,
                "request_timeout_seconds": None if args.timeout_seconds is None else max(1.0, args.timeout_seconds - 5.0),
                "dsh_runner": Path(args.dsh_runner) if args.dsh_runner else None,
            }.items()
            if value is not None
        },
    )

    def run(request: Mapping[str, Any]) -> dict[str, Any]:
        if config.dsh_runner is not None:
            return run_dsh_host(request, config=config)
        candidate: dict[str, Any] = {}
        result = run_dsh_host(
            request,
            config=config,
            prepare_session=lambda req, identity, arguments: _prepare_dsh_session(
                runtime_root, goal_admission, req, identity, arguments,
                on_session_stored=on_session_stored,
                on_epoch_candidate=candidate.update,
            ),
            before_prompt=before_prompt,
        )
        return HostResultWithSessionCandidate(result, candidate) if candidate else result

    return run


def build_dsh_operation_host_runner(
    args: argparse.Namespace,
    *,
    runtime_root: Path,
    registry_path: Path,
    workspace: Path,
    environ: Mapping[str, str],
    goal_admission: FirstPartyHostGoalAdmission | None,
) -> DshHostRunner:
    """Bind explicit native transport options; no runner or ambient actor hook."""
    from ..control_plane.turn_driver.dsh_operation_host import run_dsh_operation_host

    profile = managed_execution_profile(
        environ, provider=args.dsh_provider, model=args.dsh_model,
        reasoning_effort=args.dsh_reasoning_effort,
    )
    credential = {
        name: str(environ[name])
        for name in (*OPERATOR_CREDENTIAL_ENV_VARS, OPERATOR_ENDPOINT_ENV_VAR)
        if environ.get(name)
    }
    # The Messages transport resolves <base>/v1/messages, so a bare API root
    # answers 404 long after configuration. Fail the launch with a typed reason
    # instead of spending a model call on an endpoint that cannot answer.
    endpoint = credential.get(OPERATOR_ENDPOINT_ENV_VAR)
    if endpoint:
        compatibility = messages_endpoint_compatibility(endpoint)
        if compatibility != MESSAGES_COMPATIBILITY_OK:
            raise ValueError(
                "the managed DSH operation host requires a Messages-compatible "
                f"provider endpoint ({compatibility}); store the provider's "
                "compatibility root, for DeepSeek https://api.deepseek.com/anthropic"
            )
    options = {
        "runtime_root": runtime_root, "registry_path": registry_path,
        "project": workspace,
        "dsh_home": resolve_dsh_home(workspace, Path(args.dsh_home) if args.dsh_home else None),
        "operation_module": dsh_operation_module_path(args.dsh_operation_module, args.dsh_cordis),
        "provider": profile["provider"], "model": profile["model"],
        "reasoning_effort": profile["reasoning_effort"],
        "max_tokens": dsh_output_token_budget(args.dsh_max_tokens, operation=True)["max_tokens"],
        "timeout_seconds": 120 if args.timeout_seconds is None else max(1.0, args.timeout_seconds - 5.0),
        "runtime_bin": Path(args.dsh_runtime_bin) if args.dsh_runtime_bin else None,
        "cordis": Path(args.dsh_cordis) if args.dsh_cordis else None,
        "source_route": args.codex_operation_source_route_json,
        "confirmed_operation_id": args.codex_confirmed_operation_id,
        "goal_admission": goal_admission, "env": credential,
        "operation_request_file": (Path(args.operation_request_file)
            if getattr(args, "operation_request_file", None) else None),
        "operation_request_sha256": getattr(args, "operation_request_sha256", None),
    }

    def run(request: Mapping[str, Any]) -> dict[str, Any]:
        return run_dsh_operation_host(request, **options)

    return run


def native_dispatch_operation(args: argparse.Namespace, binding_kind: SettlementBindingKind) -> str | None:
    """Select the SDK launch guard that also binds the pre-prompt receipt."""
    if (
        getattr(args, "dsh_operation_module", None)
        or getattr(args, "dsh_runner", None)
        or binding_kind not in (SettlementBindingKind.TODO, SettlementBindingKind.AUTONOMOUS_REPLAN)
    ):
        return None
    return "dsh_turn_launch"
