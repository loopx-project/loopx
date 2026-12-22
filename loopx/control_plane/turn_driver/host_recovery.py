"""Opt-in Host recovery from a private dispatch capture."""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..content_digest import BARE_SHA256_PATTERN

if TYPE_CHECKING:
    from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission
    from .command_validation import TaskValidator
    from .recovery import CliStartReplay, TurnRecoveryAssessment
    from .session_recovery import SessionBindingResolver

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "write_bytes_atomic": ("...file_lock", "write_bytes_atomic"),
    "COMPLETE_TURN_PLAN_SCHEMA_VERSION": ("..quota.turn_envelope", "COMPLETE_TURN_PLAN_SCHEMA_VERSION"),
    "FirstPartyHostGoalAdmission": ("..goals.first_party_host_admission", "FirstPartyHostGoalAdmission"),
    "record_failed_host_stage_journal": (".host_failure", "record_failed_host_stage_journal"),
    "CliStartReplay": (".recovery", "CliStartReplay"),
    "TurnRecoveryAssessment": (".recovery", "TurnRecoveryAssessment"),
    "accept_recovered_host_result": (".recovery", "accept_recovered_host_result"),
    "assess_existing_turn_recovery": (".recovery", "assess_existing_turn_recovery"),
    "assess_locked_turn_recovery": (".recovery", "assess_locked_turn_recovery"),
    "host_attempt_requirements": (".recovery", "host_attempt_requirements"),
    "SessionBindingResolver": (".session_recovery", "SessionBindingResolver"),
    "TRANSACTION_PHASES": (".transaction", "TRANSACTION_PHASES"),
    "LoopXTurnResultKind": (".turn_contract_generated", "LoopXTurnResultKind"),
    "TaskValidator": (".command_validation", "TaskValidator"),
    "normalize_host_argv": (".command_validation", "normalize_host_argv"),
    "open_regular_capture": (".decision_capture", "open_regular_capture"),
    "private_capture_uid": (".decision_capture", "private_capture_uid"),
    "HOST_PROCESS_PARENT_ENV": (".host_process_transport", "HOST_PROCESS_PARENT_ENV"),
    "HOST_PROCESS_RECORD_ENV": (".host_process_transport", "HOST_PROCESS_RECORD_ENV"),
    "HOST_RESULT_MAX_BYTES": (".host_process_transport", "HOST_RESULT_MAX_BYTES"),
    "run_host_process": (".host_process_transport", "run_host_process"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

MAX_DISPATCH_BYTES = 1_048_576
# JSON can expand an ASCII control character to a six-byte escape.
_MAX_CAPTURE_BYTES = 6 * MAX_DISPATCH_BYTES + 4096


def require_host_recovery_support(
    plan: Mapping[str, Any], host: Mapping[str, Any], *, host_runner: object, task_validator: object,
) -> None:
    from .executor import LaunchFinalizingHostRunner

    direct = host.get("kind") == "codex-cli" and isinstance(host_runner, LaunchFinalizingHostRunner)
    generic = host.get("kind") == "generic-cli" and host_runner is None
    if (not (generic or direct) or task_validator is None
            or plan.get("schema_version") != _resolve("COMPLETE_TURN_PLAN_SCHEMA_VERSION")):
        raise ValueError("Host receipt recovery requires a complete supported Turn and an independent validator")
    _resolve("private_capture_uid")()


@dataclass(frozen=True)
class GenericHostRecoveryDescriptor:
    """Trusted argv prefix for read-only lookup. Core appends the original Turn key."""

    argv: tuple[str, ...]
    validator: str | None = None

    @classmethod
    def parse(cls, raw: str, *, validator: str | None = None) -> GenericHostRecoveryDescriptor:
        value = json.loads(raw)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError("--host-recovery-command-json must be a JSON string array")
        # Keep room for the Turn key, which the operator cannot replace.
        if not value:
            raise ValueError("--host-recovery-command-json must contain a command")
        return cls(tuple(_resolve("normalize_host_argv")([*value, "turn-key"])[:-1]), validator)

    def binding(self, project: Path) -> str:
        parts = [self.argv, str(project.resolve())]
        if self.validator is not None:
            parts.append(self.validator)
        return _digest(json.dumps(parts, ensure_ascii=True))


def prepare_host_invocation(
    plan: Mapping[str, Any], *, host_argv: Sequence[str] | None,
    host_runner: object, resume_existing_turn: bool,
    host_recovery: GenericHostRecoveryDescriptor | None, task_validator: TaskValidator | None,
) -> tuple[list[str] | None, dict[str, str | int]]:
    """Normalize the existing external or built-in transport before admission."""
    planned_host = plan.get("host") if isinstance(plan.get("host"), Mapping) else {}
    if host_recovery is not None:
        require_host_recovery_support(plan, planned_host, host_runner=host_runner, task_validator=task_validator)
    if host_runner is not None and host_argv is not None:
        raise ValueError("run-once accepts either host_argv or host_runner, not both")
    if host_runner is None:
        if host_argv is None and resume_existing_turn:
            return None, {}
        argv = _resolve("normalize_host_argv")(host_argv or [])
        return argv, {"executable": Path(argv[0]).name, "argv_count": len(argv)}
    return None, {"executable": "built-in", "kind": str(planned_host.get("kind") or "codex-cli")}


def _argv_digest(argv: Sequence[str]) -> str:
    return _digest(json.dumps(list(argv), ensure_ascii=True))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key in Host recovery")
        value[key] = item
    return value


def _reject_constant(_token: str) -> None:
    raise ValueError("non-finite JSON constant in Host recovery")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number in Host recovery")
    return value


def _strict_object(text: str) -> dict[str, Any]:
    value = json.loads(
        text, object_pairs_hook=_unique_object, parse_constant=_reject_constant, parse_float=_finite_float,
    )
    if not isinstance(value, dict):
        raise ValueError("Host recovery requires a JSON object")
    return value


def _capture_path(journal_path: Path, attempt: int) -> Path:
    return journal_path.with_suffix(f".host-dispatch-{attempt}.capture")


def capture_host_dispatch(
    path: Path, *, turn_key: str, attempt: int, request: str, argv: Sequence[str],
    descriptor: GenericHostRecoveryDescriptor, project: Path,
) -> str:
    _resolve("private_capture_uid")()
    if len(request.encode("utf-8")) > MAX_DISPATCH_BYTES:
        raise ValueError("Host recovery dispatch exceeds the private capture budget")
    raw = (json.dumps(
        {
            "turn_key": turn_key,
            "attempt": attempt,
            "stdin": request,
            "stdin_sha256": _digest(request),
            "host_argv_sha256": _argv_digest(argv),
            "lookup_sha256": descriptor.binding(project),
        },
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ) + "\n").encode("utf-8")
    _resolve("write_bytes_atomic")(_capture_path(path, attempt), raw, mode=0o600, directory_mode=0o700, fsync_directory=True)
    return hashlib.sha256(raw).hexdigest()


def check_pending_codex_dispatch(
    path: Path, plan: Mapping[str, Any], *, publish: bool = False,
) -> None:
    """Find the original journal even when a fresh plan assigns another Turn key."""
    from .journal_store import load_turn_journal, turn_runtime_artifact_mutation

    contract = plan.get("work_contract")
    selected = contract.get("selected_todo") if isinstance(contract, Mapping) else None
    todo = selected.get("todo_id") if isinstance(selected, Mapping) else None
    if not isinstance(todo, str) or not todo:
        if publish:
            raise ValueError("Direct Codex recovery requires a selected Todo")
        return
    locator = path.parent / f"{_digest(todo)}.codex-dispatch"

    def check() -> None:
        try:
            with locator.open("rb") as stream:
                digest = stream.read(65).decode("ascii")
        except FileNotFoundError:
            return
        if not BARE_SHA256_PATTERN.fullmatch(digest):
            raise ValueError("Invalid Codex dispatch locator")
        if digest == path.stem:
            return  # Same-key continuation stays with the existing recovery owner.
        prior = load_turn_journal(path.with_name(f"{digest}.json"))
        if prior is not None and prior.get("turn_key") == f"sha256:{digest}":
            if prior.get("status") in {"committed", "stopped"}:
                return
            # A failed result contract says nothing about effects of a dispatched
            # prompt. Only the original Turn can reconcile its private capture.
            if prior.get("status") == "failed" and "host_dispatch_capture" not in prior:
                return
        raise ValueError(
            f"Unsettled Codex dispatch for this Todo. Reconcile the original Turn "
            f"with --resume-turn-key sha256:{digest} before starting another."
        )

    if not publish:
        check()
        return
    # Serialize competing publications across Turn keys. A crash after this
    # write still points at the already durable Host attempt, before prompt.
    with turn_runtime_artifact_mutation(path):
        check()
        _resolve("write_bytes_atomic")(locator, path.stem.encode("ascii"), mode=0o600, directory_mode=0o700, fsync_directory=True)


def record_host_dispatch(
    wire: str, *, journal: dict[str, Any], persist_journal: Callable[[Mapping[str, Any]], None],
    path: Path, turn_key: str, argv: Sequence[str], descriptor: GenericHostRecoveryDescriptor,
    project: Path,
) -> None:
    attempt = journal["host_attempt_count"]
    digest = capture_host_dispatch(
        path, turn_key=turn_key, attempt=attempt, request=wire, argv=argv, descriptor=descriptor, project=project,
    )
    journal["host_dispatch_capture"] = {"attempt": attempt, "sha256": digest}
    persist_journal(journal)


def recover_host_candidate(
    path: Path, *, turn_key: str, attempt: object, binding: object, argv: Sequence[str] | None,
    descriptor: GenericHostRecoveryDescriptor, project: Path, timeout_seconds: float | None,
    codex: bool = False,
) -> dict[str, Any] | None:
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
        return None
    if (not isinstance(binding, Mapping) or type(binding.get("attempt")) is not int
            or binding["attempt"] != attempt):
        return None
    expected_sha256 = binding.get("sha256")
    if not isinstance(expected_sha256, str) or BARE_SHA256_PATTERN.fullmatch(expected_sha256) is None:
        return None
    try:
        uid = _resolve("private_capture_uid")()
        with os.fdopen(_resolve("open_regular_capture")(_capture_path(path, attempt)), "rb") as stream:
            info = os.fstat(stream.fileno())
            if info.st_uid != uid or info.st_mode & 0o077:
                return None
            raw = stream.read(_MAX_CAPTURE_BYTES + 1)
        if len(raw) > _MAX_CAPTURE_BYTES or hashlib.sha256(raw).hexdigest() != expected_sha256:
            return None
        capture = _strict_object(raw.decode("utf-8"))
        request = capture.get("stdin")
        if (
            capture.get("turn_key") != turn_key or capture.get("attempt") != attempt
            or capture.get("lookup_sha256") != descriptor.binding(project)
            or not isinstance(request, str) or len(request.encode("utf-8")) > MAX_DISPATCH_BYTES
            or capture.get("stdin_sha256") != _digest(request)
            or (argv is not None and capture.get("host_argv_sha256") != _argv_digest(argv))
        ):
            return None
        output: list[str] = []
        environment = os.environ.copy()
        environment.pop(_resolve("HOST_PROCESS_RECORD_ENV"), None)
        environment.pop(_resolve("HOST_PROCESS_PARENT_ENV"), None)
        process = _resolve("run_host_process")(
            [*descriptor.argv, turn_key], project=project, input_text=request,
            timeout_seconds=min(timeout_seconds or 30, 30),
            stdout_limit_bytes=_resolve("HOST_RESULT_MAX_BYTES") + 256,
            on_stdout=output.append, environment=environment,
        )
        if process["outcome"] != "exited" or process["returncode"] != 0 or not process["output_complete"]:
            return None
        response = _strict_object("".join(output))
        if codex:
            # A trusted, pre-bound verifier must independently witness both
            # termination and the outcome of this exact dispatch.
            witness = _strict_object(request)
            digest = witness.get("native_session_sha256")
            if (witness.get("turn_key") == turn_key and witness.get("attempt") == attempt
                    and isinstance(digest, str) and BARE_SHA256_PATTERN.fullmatch(digest)
                    and response.get("dispatch_sha256") == _digest(request)
                    and response.get("host_stopped") is True):
                fields = {"dispatch_sha256", "host_stopped", "effects_absent"}
                if set(response) == fields and response["effects_absent"] is True:
                    return witness
                if (set(response) == fields | {"candidate"} and response["effects_absent"] is False
                        and isinstance(response["candidate"], dict)):
                    return {**witness, "candidate": response["candidate"]}
            return None
        if set(response) == {"ok", "candidate"} and response["ok"] is True:
            candidate = response["candidate"]
            if isinstance(candidate, dict):
                return candidate
    except (OSError, RuntimeError, ValueError, RecursionError):
        pass
    return None


def _accept_codex_completion(
    journal: dict[str, Any], plan: Mapping[str, Any], witness: Mapping[str, Any], *,
    session_binding_resolver: SessionBindingResolver | None, task_validator: TaskValidator | None,
    completion_lifecycle_configured: bool, persist_journal: Callable[[Mapping[str, Any]], None],
) -> bool:
    """Require independent validation before publishing either ordered checkpoint."""
    from .executor import _run_task_validator, validate_loopx_turn_host_result

    candidate = witness["candidate"]
    if (session_binding_resolver is None or task_validator is None
            or candidate.get("result_kind") != _resolve("LoopXTurnResultKind").VALIDATED_COMPLETION.value
            or candidate.get("turn_key") != journal["turn_key"]
            or not candidate.get("work_evidence") or not candidate.get("validation_evidence")):
        return False
    binding = session_binding_resolver(plan["work_contract"])
    if not binding or binding.get("native_session_sha256") != witness["native_session_sha256"]:
        return False
    staged = dict(journal)
    if not _resolve("accept_recovered_host_result")(
        staged, plan, candidate, validator=validate_loopx_turn_host_result,
        completion_lifecycle_configured=completion_lifecycle_configured, persist_journal=lambda _: None,
    ):
        return False
    validation = _run_task_validator(plan, staged["host_result"], validator=task_validator)
    if not validation.get("ok"):
        return False
    persist_journal(dict(staged))
    staged.update(task_validation=validation, validation_stage="task_postcondition",
                  completed_phases=list(_resolve("TRANSACTION_PHASES")[:3]))
    persist_journal(staged)
    journal.update(staged)
    return True


def assess_host_recovery(
    journal: dict[str, Any], plan: Mapping[str, Any], request: Mapping[str, Any], *,
    journal_path: Path, project: Path, goal_id: str, agent_id: str, turn_key: str,
    retry_failed: bool, host_recovery: GenericHostRecoveryDescriptor | None,
    host_runner: Callable[..., Any] | None, argv: Sequence[str] | None, timeout_seconds: float | None,
    session_binding_resolver: SessionBindingResolver | None, explicit_replay: bool,
    resume_existing_turn: bool, terminal_role_replay: bool, cli_start_replay: CliStartReplay | None,
    goal_admission: FirstPartyHostGoalAdmission | None, task_validator: TaskValidator | None,
    completion_lifecycle_configured: bool, persist_journal: Callable[[Mapping[str, Any]], None],
) -> tuple[TurnRecoveryAssessment, bool]:
    """Probe under the journal lock and publish only validated recovery decisions."""
    from .executor import (
        LaunchFinalizingHostRunner, _host_failure, _recover_original_role_result,
        validate_loopx_turn_host_result,
    )

    witness = None

    def probe_dispatch():
        if host_recovery is None or not explicit_replay:
            return None
        return recover_host_candidate(
            journal_path, turn_key=turn_key, attempt=journal.get("host_attempt_count"),
            binding=journal.get("host_dispatch_capture"), argv=["codex-cli"], descriptor=host_recovery,
            project=project, timeout_seconds=timeout_seconds, codex=True,
        )

    def recover_original_result() -> bool:
        nonlocal witness
        if host_recovery is not None and isinstance(host_runner, LaunchFinalizingHostRunner):
            if (not explicit_replay or journal.get("completed_phases")
                    or "host_result" in journal
                    or journal.get("host") != {"executable": "built-in", "kind": "codex-cli"}):
                return False
            witness = probe_dispatch()
            if witness is None or "candidate" not in witness:
                return False
            if goal_admission is not None:
                with goal_admission.launch_lifetime(operation="turn_receipt_recovery_lifetime"):
                    pass
            return _accept_codex_completion(
                journal, plan, witness, session_binding_resolver=session_binding_resolver,
                task_validator=task_validator, completion_lifecycle_configured=completion_lifecycle_configured,
                persist_journal=persist_journal,
            )
        if host_recovery is None:
            return _recover_original_role_result(
                journal, plan, request, runner=host_runner,
                resume_existing_turn=resume_existing_turn, task_validator=task_validator,
                completion_lifecycle_configured=completion_lifecycle_configured,
                persist_journal=persist_journal,
            )
        if not explicit_replay or not resume_existing_turn:
            return False
        candidate = recover_host_candidate(
            journal_path, turn_key=turn_key, attempt=journal.get("host_attempt_count"),
            binding=journal.get("host_dispatch_capture"), argv=argv, descriptor=host_recovery, project=project, timeout_seconds=timeout_seconds,
        )
        if candidate is not None and goal_admission is not None:
            with goal_admission.launch_lifetime(operation="turn_receipt_recovery_lifetime"):
                pass
        return _resolve("accept_recovered_host_result")(
            journal, plan, candidate, validator=validate_loopx_turn_host_result,
            completion_lifecycle_configured=completion_lifecycle_configured,
            persist_journal=persist_journal,
        )

    assessment, original_result_recovered = _resolve("assess_locked_turn_recovery")(
        journal,
        request,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key=turn_key,
        retry_failed=retry_failed,
        terminal_role_replay=terminal_role_replay,
        session_binding_resolver=session_binding_resolver,
        recover_original_result=(lambda: False) if cli_start_replay is not None else recover_original_result,
    )
    # A returned but invalid result can follow a real side effect. Only
    # redispatch needs a witness, never validation or settlement alone.
    if (retry_failed and not original_result_recovered
            and assessment.decision.get("action") == "continue"
            and journal.get("status") == "failed" and "host_dispatch_capture" in journal
            and journal.get("host") == {"executable": "built-in", "kind": "codex-cli"}
            and _resolve("host_attempt_requirements")(journal)[0]):
        proof = probe_dispatch()
        if proof is None or "candidate" in proof:
            raise ValueError("Retry requires proof that the original Codex dispatch stopped without effects")
    if (assessment.decision.get("reason") == "host_outcome_unknown" and retry_failed
            and witness is not None and "candidate" not in witness):
        # Reuse failed-attempt policy, identity and retry limits. Do
        # not change the original journal on any failed check.
        reconciled = dict(journal)
        failure = _host_failure(plan, completed_phases=[],
                                failed_phase="host_execute", reason="codex_cli_transport_lost")
        _resolve("record_failed_host_stage_journal")(
            reconciled, reason=failure["reason"], receipt=failure["receipt"],
            result_kind=failure["receipt"]["result_kind"], failure_kind="transport_lost",
            recovery_kind="resume_session", native_session_sha256=witness["native_session_sha256"],
            persist_journal=lambda _: None,
        )
        assessment = _resolve("assess_existing_turn_recovery")(
            reconciled, request, goal_id=goal_id, agent_id=agent_id, turn_key=turn_key,
            retry_failed=True, session_binding_resolver=session_binding_resolver,
        )
        if assessment.decision.get("action") == "continue":
            journal.update(reconciled)
    return assessment, original_result_recovered
