"""Bounded host commands and Reward Memory validator attestations."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .transaction import STOP_RESULT_KINDS, LoopXTurnResultKind


HOST_ARG_MAX_COUNT = 32
HOST_ARG_MAX_CHARS = 1_024
_KILLPG_GRACE_SECONDS = 0.5
_KILLPG_POLL_INTERVAL_SECONDS = 0.02
_KILLPG_REAP_SECONDS = 1.0
_PROC_ROOT = Path("/proc")

TaskValidator = Callable[
    [Mapping[str, Any], Mapping[str, Any]],
    Mapping[str, Any],
]


class CodexRoleValidatorUnavailable(ValueError):
    """The scoped role's declared validator executable cannot be located."""


def _normalize_argv(value: Sequence[str], *, label: str) -> list[str]:
    argv = [str(item) for item in value]
    if not argv:
        raise ValueError(f"{label} command must contain at least one argv item")
    if len(argv) > HOST_ARG_MAX_COUNT:
        raise ValueError(f"{label} command exceeds {HOST_ARG_MAX_COUNT} argv items")
    for item in argv:
        if not item or "\x00" in item or len(item) > HOST_ARG_MAX_CHARS:
            raise ValueError(
                f"{label} command contains an empty, NUL, or oversized argv item"
            )
    return argv


def normalize_host_argv(value: Sequence[str]) -> list[str]:
    return _normalize_argv(value, label="host")


def turn_transport_refusal(
    *,
    argv: Sequence[str] | None,
    built_in: bool,
    role_profile: object,
    needs_host: bool,
    request_schema: str,
    adapter_schema: str | None,
    journal: Mapping[str, object] | None,
    recovery: Mapping[str, object] | None,
    task_validator: TaskValidator | None,
    recorded_role_profile: object = None,
) -> str | None:
    """Check the selected transport against the locked journal before effects."""
    if needs_host and role_profile != recorded_role_profile:
        return "This Turn needs its original Host role profile before another invocation."
    if built_in:
        return None
    if needs_host or recovery is None or recovery["reinvoke_host"]:
        if argv is None:
            return "This Turn needs a host invocation. Supply --host-adapter-command-json."
        return host_request_schema_mismatch(request_schema, adapter_schema) if needs_host else None
    # A supplied adapter is irrelevant when resuming validation of a saved result.
    if recovery["resume_from"] == "validation" and task_validator is None:
        stored_result = journal.get("host_result") if journal is not None else None
        if (
            not isinstance(stored_result, Mapping)
            or str(stored_result.get("result_kind")) not in STOP_RESULT_KINDS
        ):
            return "The saved result still needs independent validation. Supply --validation-command-json."
    return None


def host_request_schema_mismatch(required_schema: str, declared_schema: str | None) -> str | None:
    """Refuse incompatible generic adapters before capture or host admission."""
    from ..quota.turn_envelope import LOOPX_TURN_HOST_REQUEST_SCHEMA

    declared = LOOPX_TURN_HOST_REQUEST_SCHEMA if declared_schema is None else declared_schema
    if declared == required_schema:
        return None
    return (f"Generic CLI adapter must support {required_schema}. "
            f"Use a compatible adapter and pass --host-adapter-request-schema {required_schema}.")

def reward_memory_reflection_digest(value: object) -> str:
    """Bind a validator attestation to the exact typed host reflection."""

    text = str(value or "").strip()
    if not text:
        raise ValueError("reward memory reflection is required")
    try:
        reflection = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("reward memory reflection must be JSON") from exc
    if not isinstance(reflection, Mapping):
        raise ValueError("reward memory reflection must decode to an object")
    canonical = json.dumps(
        reflection,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_reward_memory_reflection_validation(
    value: object,
    *,
    result: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("reward memory reflection validation must be an object")
    allowed = {"schema_version", "status", "reflection_digest", "evidence_refs"}
    if set(value) - allowed:
        raise ValueError("reward memory reflection validation has unsupported fields")
    if value.get("schema_version") != "reward_memory_reflection_validation_v0":
        raise ValueError("reward memory reflection validation schema is unsupported")
    if value.get("status") != "validated":
        raise ValueError("reward memory reflection validation status must be validated")
    reflection_json = result.get("reward_memory_reflection_json")
    expected_digest = reward_memory_reflection_digest(reflection_json)
    if value.get("reflection_digest") != expected_digest:
        raise ValueError("reward memory reflection validation digest does not match")
    reflection = json.loads(str(reflection_json))
    expected_refs = reflection.get("evidence_refs")
    refs = value.get("evidence_refs")
    if (
        not isinstance(refs, list)
        or any(not isinstance(ref, str) for ref in refs)
        or refs != expected_refs
    ):
        raise ValueError("reward memory reflection evidence refs were not validated")
    return {
        "schema_version": "reward_memory_reflection_validation_v0",
        "status": "validated",
        "reflection_digest": expected_digest,
        "evidence_refs": list(refs),
    }


def _resolve_role_validator_executable(executable: str, project: Path, role_workspace: Path) -> Path:
    if os.path.dirname(executable):
        resolved = shutil.which(str(project / executable))
    else:
        search_path = os.pathsep.join(str(project / entry) for entry in os.get_exec_path())
        resolved = shutil.which(executable, path=search_path)
    if resolved is None:
        raise CodexRoleValidatorUnavailable("Codex role validator executable is unavailable")
    path = Path(resolved).resolve()
    if path.is_relative_to(role_workspace) or path.is_relative_to(role_workspace.resolve()):
        raise ValueError("Codex role validator executable must be outside the role workspace")
    return path


def _terminate_validator_process_group(proc: subprocess.Popen[str], sig: int) -> None:
    if os.name != "nt" and hasattr(os, "killpg"):
        try:
            os.killpg(proc.pid, sig)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    try:
        if sig == getattr(signal, "SIGKILL", sig):
            proc.kill()
        else:
            proc.terminate()
    except OSError:
        pass


def _process_group_has_live_members(pgid: int) -> bool | None:
    if os.name == "nt" or not _PROC_ROOT.is_dir():
        return None
    try:
        entries = list(_PROC_ROOT.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rparen = raw.rfind(")")
        if rparen < 0:
            continue
        fields = raw[rparen + 2 :].split()
        if len(fields) < 3:
            continue
        state = fields[0]
        if state in {"Z", "X"}:
            continue
        try:
            member_pgrp = int(fields[2])
        except ValueError:
            continue
        if member_pgrp == pgid:
            return True
    return False


def _wait_for_process_group_exit(pgid: int, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while True:
        live = _process_group_has_live_members(pgid)
        if live is False:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_KILLPG_POLL_INTERVAL_SECONDS, remaining))


def _cleanup_timed_out_validator_process_group(proc: subprocess.Popen[str]) -> None:
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    if os.name != "nt" and hasattr(os, "killpg"):
        # Keep the process-group leader unreaped until group termination finishes so
        # its PID/PGID cannot be recycled before any escalated SIGKILL is sent.
        _terminate_validator_process_group(proc, signal.SIGTERM)
        if not _wait_for_process_group_exit(proc.pid, _KILLPG_GRACE_SECONDS):
            _terminate_validator_process_group(proc, sigkill)
            if _process_group_has_live_members(proc.pid) is None:
                time.sleep(0.05)
            else:
                _wait_for_process_group_exit(proc.pid, _KILLPG_REAP_SECONDS)
        try:
            proc.communicate(timeout=_KILLPG_REAP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        return
    _terminate_validator_process_group(proc, signal.SIGTERM)
    try:
        proc.communicate(timeout=_KILLPG_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        _terminate_validator_process_group(proc, sigkill)
        try:
            proc.communicate(timeout=_KILLPG_REAP_SECONDS)
        except subprocess.TimeoutExpired:
            pass


def _run_validator_process(
    command: Sequence[str],
    *,
    cwd: Path,
    stdin_text: str,
    timeout_seconds: float,
    creationflags: int,
) -> tuple[int, str]:
    proc = subprocess.Popen(
        list(command),
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=(os.name != "nt"),
        creationflags=creationflags,
    )
    try:
        stdout, _ = proc.communicate(input=stdin_text, timeout=timeout_seconds)
        return int(proc.returncode or 0), stdout or ""
    except subprocess.TimeoutExpired:
        _cleanup_timed_out_validator_process_group(proc)
        raise
    finally:
        if proc.poll() is None:
            _terminate_validator_process_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass


def build_loopx_turn_command_validator(
    argv: Sequence[str],
    *,
    project: Path,
    timeout_seconds: float,
    failure_recovery_kind: str = LoopXTurnResultKind.REPAIR_REQUIRED.value,
    role_workspace: Path | None = None,
) -> TaskValidator:
    """Build a trusted argv-only postcondition validator for one Turn workspace."""

    normalized = _normalize_argv(argv, label="task validator")
    if failure_recovery_kind not in {
        LoopXTurnResultKind.REPAIR_REQUIRED.value,
        LoopXTurnResultKind.REPLAN_REQUIRED.value,
    }:
        raise ValueError(
            "task validator failure recovery must be repair_required or replan_required"
        )

    command = normalized
    if role_workspace is not None:
        role_workspace = role_workspace.resolve()
        executable = _resolve_role_validator_executable(normalized[0], project, role_workspace)
        command = [str(executable), *normalized[1:]]

    def validate(
        _plan: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        from ...extensions.process_runtime import no_console_creationflags

        try:
            if role_workspace is not None and _resolve_role_validator_executable(
                normalized[0], project, role_workspace,
            ) != Path(command[0]):
                raise ValueError("Codex role validator executable changed after admission")
            returncode, stdout_raw = _run_validator_process(
                command,
                cwd=project,
                stdin_text=json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                timeout_seconds=max(1.0, timeout_seconds),
                creationflags=no_console_creationflags(),
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return {
                "status": "inconclusive",
                "validator_kind": "command",
                "summary": "independent task validation command could not complete",
                "recovery_kind": LoopXTurnResultKind.REPAIR_REQUIRED.value,
            }
        if returncode != 0:
            return {
                "status": "failed",
                "validator_kind": "command",
                "summary": "independent task validation command returned non-zero",
                "recovery_kind": failure_recovery_kind,
                "exit_code": returncode,
            }
        receipt: dict[str, Any] = {
            "status": "passed",
            "validator_kind": "command",
            "summary": "independent task validation command passed",
            "exit_code": 0,
        }
        stdout = stdout_raw.strip()
        if stdout and len(stdout.encode("utf-8")) <= 4_096:
            try:
                reflection_validation = json.loads(stdout)
            except json.JSONDecodeError:
                reflection_validation = None
            if (
                isinstance(reflection_validation, Mapping)
                and reflection_validation.get("schema_version")
                == "reward_memory_reflection_validation_v0"
            ):
                receipt["reward_memory_reflection_validation"] = dict(
                    reflection_validation
                )
        return receipt

    return validate


MATERIAL_REVIEW_WORK_LANE_REMINDER = (
    "\nOperator inbox material review work lane: Your final JSON response in this turn "
    "is NOT auto-posted to any group—staying silent is the default unless you explicitly "
    "run `loopx lark-inbox reply` followed by `loopx lark-inbox ack`. Drain pending items using the inbox drain command in "
    "the inbox work lane / `required_reads`, decide autonomously per message whether to "
    "reply and ACK, create/update/replan canonical work, or settle silently "
    "via `loopx lark-inbox material-review` (every item on the drained page must have a verified "
    "disposition/reply receipt and ACK before committing), then return `result_kind='validated_progress'` "
    "(or `'replan_required'`/`'wait'`; never `'validated_completion'`)."
)


class CanonicalTaskValidationUnavailable(ValueError):
    """The selected Todo lacks an available canonical validation or observation source."""


class CanonicalTurnTaskValidation:
    """Shared canonical Goal acceptance, undeclared-task, and work-lane validator for `loopx turn`."""

    IMMUTABLE_UNDECLARED_KEYS: tuple[str, ...] = (
        "todo_id", "role", "plan", "completion_validation_required", "completion_validation_sha256", "task_repository",
    )

    def __init__(self, *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str, workspace: Path) -> None:
        self.registry_path = Path(registry_path).expanduser().resolve()
        self.runtime_root = Path(runtime_root).expanduser().resolve()
        self.goal_id, self.agent_id = goal_id, agent_id
        self.workspace = Path(workspace).expanduser().resolve()
        self.validation_basis: dict[str, Any] | None = None
        self.task_validator: TaskValidator | None = None
        self.allow_undeclared_progress = False
        self._managed_completion_basis: str | None = None

    def read_source(self, todo_id: str, *, allow_observation: bool = False) -> dict[str, Any]:
        from ..goals.acceptance import TaskValidationUnavailable, read_task_validation_source

        try:
            return read_task_validation_source(
                registry_path=self.registry_path, runtime_root=self.runtime_root, goal_id=self.goal_id,
                agent_id=self.agent_id, todo_id=todo_id, workspace=self.workspace, allow_observation=allow_observation,
            )
        except TaskValidationUnavailable as exc:
            raise CanonicalTaskValidationUnavailable(str(exc)) from exc

    def prepare(
        self, native_request: Mapping[str, Any], *, allow_observation: bool = False,
        checked_work_identity: Mapping[str, str] | None = None, disallow_unscheduled_cadence: bool = False,
    ) -> None:
        import re
        from ..goals.acceptance import run_goal_acceptance_validation_effect
        from .driver import selected_turn_todo, turn_host_lineage

        selected = (
            (dict(checked_work_identity) if checked_work_identity is not None else turn_host_lineage(native_request))
            if "work_contract" in native_request
            else selected_turn_todo(native_request.get("turn_envelope") or {})
        )
        if not selected.get("todo_id"):
            raise CanonicalTaskValidationUnavailable("select an existing native task with independent validation")
        self._managed_completion_basis = None
        self.allow_undeclared_progress = False
        self.task_validator = None
        self.validation_basis = None
        self.validation_basis = self.read_source(selected["todo_id"], allow_observation=allow_observation)
        if disallow_unscheduled_cadence and re.fullmatch(r"cadence_[a-f0-9]{64}", str(self.validation_basis.get("target_key") or "")):
            raise ValueError("the original calendar Task must execute through its scheduled Session admission")
        if self.validation_basis["plan"]["state"] == "unbound":
            return
        validators: list[TaskValidator] = []
        for effect in self.validation_basis["plan"]["effects"]:
            if "criterion_id" not in effect:
                if not effect.get("validation_argv"):
                    raise CanonicalTaskValidationUnavailable("the selected task requires its existing argv validation declaration")
                validators.append(build_loopx_turn_command_validator(
                    effect["validation_argv"], project=self.workspace, timeout_seconds=effect["validation_timeout_seconds"] or 20,
                ))
            else:
                def goal_check(_plan: Mapping[str, Any], _result: Mapping[str, Any], effect: Mapping[str, Any] = effect) -> dict[str, Any]:
                    receipt = run_goal_acceptance_validation_effect(
                        effect=dict(effect), registry_path=self.registry_path, goal_id=self.goal_id, validation_workspace_path=self.workspace,
                    )
                    passed = bool(receipt["passed"])
                    return {
                        "status": "passed" if passed else "failed", "validator_kind": "command", "exit_code": receipt["exit_code"],
                        "summary": receipt.get("summary") or f"independent Goal acceptance check {'passed' if passed else 'failed'}",
                        **({} if passed else {"recovery_kind": "repair_required"}),
                    }

                validators.append(goal_check)

        def validate_checks(plan: Mapping[str, Any], result: Mapping[str, Any]) -> Mapping[str, Any]:
            receipts = [dict(check(plan, result)) for check in validators]
            if len(receipts) == 1:
                return receipts[0]
            return next((r for r in receipts if r["status"] != "passed"), None) or {
                **receipts[-1], "summary": f"{len(receipts)} independent task checks passed",
            }

        self.task_validator = validate_checks

    @property
    def observing_undeclared_task(self) -> bool:
        return bool(self.validation_basis and self.validation_basis["plan"].get("reason") == "no_declaration")

    def bind_managed_access(self, *, writable: bool) -> None:
        """Bind only the current native execution grant, never a saved host result."""
        self.allow_undeclared_progress = writable and self.observing_undeclared_task
        self._managed_completion_basis = (
            (self.validation_basis or {}).get("task_basis_sha256") if self.allow_undeclared_progress else None
        )

    @property
    def allows_completion(self) -> bool:
        return self.task_validator is not None or bool(self._managed_completion_basis)

    @property
    def observation_only(self) -> bool:
        return self.observing_undeclared_task and not self.allow_undeclared_progress

    def managed_prompt_suffix(self) -> str:
        if self.observation_only:
            return (
                "\nInspect available task evidence in this read-only turn. Return result_kind=wait "
                "with your concrete observations in summary and the actionable next step in next_action. "
                "The task stays open pending independent validation."
            )
        if not self.allow_undeclared_progress:
            return ""
        if self.allows_completion:
            return "\nNo command is required. Verify the original outcome and report the checks in work_evidence."
        return "\nReport authorized progress only. This Turn cannot close the selected task."

    def recheck_observation(self) -> dict[str, Any]:
        basis = self.validation_basis
        if not basis:
            raise ValueError("the observed original task or its acceptance changed")
        fresh = self.read_source(basis["todo_id"], allow_observation=True)
        # Authorized progress may change planning and lifecycle fields. Completion
        # additionally checks the original work and claim against this same read.
        if self.allow_undeclared_progress:
            unchanged = all(fresh.get(k) == basis.get(k) for k in self.IMMUTABLE_UNDECLARED_KEYS)
        else:
            unchanged = fresh == basis
        if not unchanged:
            raise ValueError("the observed original task or its acceptance changed")
        return fresh

    def build_validator(
        self, *, recheck_admission: Callable[[], None] | None = None,
        captured_material_page_state: Mapping[str, Any] | None = None,
        verify_work_lane: Callable[[Mapping[str, Any], str], Mapping[str, Any]] | None = None,
    ) -> TaskValidator:
        from ..quota.effective_action import EffectiveAction
        from ..work_items.interaction_contract import operator_inbox_material_review_lane_fields
        from .driver import COMPLETE_TURN_PLAN_SCHEMA_VERSION, selected_turn_todo, turn_host_lineage

        def validate(plan: Mapping[str, Any], result: Mapping[str, Any]) -> Mapping[str, Any]:
            route = plan.get("route") if isinstance(plan.get("route"), Mapping) else {}
            tx = plan.get("transaction") if isinstance(plan.get("transaction"), Mapping) else {}
            sp = tx.get("settlement_plan") if isinstance(tx.get("settlement_plan"), Mapping) else {}
            identity = sp.get("identity") if isinstance(sp.get("identity"), Mapping) else {}
            if (
                captured_material_page_state is not None
                and verify_work_lane is not None
                and route.get("effective_action") == EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value
                and not identity.get("todo_id")
                and identity.get("work_lane_obligation_id")
            ):
                if recheck_admission is not None:
                    recheck_admission()
                result_kind = str(result.get("result_kind") or "")
                if result_kind not in {"validated_progress", "replan_required", "repair_required"}:
                    return {
                        "status": "failed", "validator_kind": "work_lane", "recovery_kind": "repair_required",
                        "summary": f"unsupported result_kind for operator inbox material review work lane: {result_kind}",
                    }
                plan_page_ref, _ = operator_inbox_material_review_lane_fields(plan)
                mat_src = route.get("material_review_source") if isinstance(route.get("material_review_source"), Mapping) else {}
                expected_ref = str(mat_src.get("material_review_page_ref") or plan_page_ref or "").strip()
                return verify_work_lane(captured_material_page_state, expected_ref)

            selected = (
                turn_host_lineage(plan)
                if "work_contract" in plan or plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION
                else selected_turn_todo(plan.get("turn_envelope") or {})
            )
            basis = self.validation_basis
            if not basis or basis["plan"]["todo_id"] != selected["todo_id"]:
                raise ValueError("the original task validation source was not captured before model work")
            if not self.task_validator:
                if not (self.observing_undeclared_task and self.allow_undeclared_progress):
                    raise ValueError("the original task validation source was not captured before model work")
                if recheck_admission is not None:
                    recheck_admission()
                fresh = self.recheck_observation()
                result_kind = str(result.get("result_kind") or "")
                if result_kind == "validated_completion":
                    from ..work_items.delivery_outcome import ACCOUNTABLE_DELIVERY_OUTCOMES

                    # The executor already bounded and checked the host evidence.
                    # Re-read the independent lifecycle authority before the normal
                    # Todo writer checks the lease, revision and continuation.
                    if (self._managed_completion_basis and recheck_admission is not None
                            and fresh.get("task_basis_sha256") == self._managed_completion_basis
                            and result.get("work_evidence")
                            and result.get("delivery_outcome") in ACCOUNTABLE_DELIVERY_OUTCOMES):
                        return {
                            "status": "passed", "validator_kind": "todo_lifecycle",
                            "summary": "Verified the original open task and claim. Agent supplied work evidence. No command applied.",
                        }
                    return {
                        "status": "failed", "validator_kind": "undeclared_progress_boundary",
                        "summary": "Completion requires the original managed task and work evidence or independent completion validation.",
                    }
                if result_kind in {"validated_progress", "replan_required", "repair_required"}:
                    return {
                        "status": "passed", "validator_kind": "undeclared_progress_boundary",
                        "summary": "Recorded progress without certifying task completion.",
                    }
                return {
                    "status": "failed", "validator_kind": "undeclared_progress_boundary",
                    "summary": f"unsupported result_kind for undeclared task settlement: {result_kind}",
                }

            def current() -> None:
                if recheck_admission is not None:
                    recheck_admission()
                fresh = self.read_source(selected["todo_id"])
                if (
                    fresh["plan"]["task_basis_sha256"] != basis["plan"]["task_basis_sha256"]
                    or fresh["plan"]["observation"]["basis_sha256"] != basis["plan"]["observation"]["basis_sha256"]
                ):
                    raise ValueError("the selected task's validation source or work changed")

            current()
            receipt = self.task_validator(plan, result)
            current()
            return receipt

        return validate
