"""Filesystem boundary for canonical LoopX Turn journals."""

from __future__ import annotations

from typing import Any, cast

import json
import hashlib
import logging
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from pathlib import Path

from ...authority import validate_public_safe_text
from ...file_lock import exclusive_cross_runtime_file_lock, write_json_atomic
from ...release_manifest import RUNTIME_IDENTITY_SCHEMA_VERSION, installed_source_runtime_identity
from ..content_digest import BARE_SHA256_PATTERN
from ..coordination.shadow_management import (
    runtime_artifact_lock_target,
    shadow_maintenance_lock_target,
)
from ..effect_runtime import (
    EffectRuntimeConflict,
    EffectRuntimeRejected,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from ..quota.codex_session_usage import CODEX_USAGE_PROVIDER
from ..quota.usage_collector import build_compact_usage_row
from ..runtime.file_paths import open_binary_read_sharing_delete
from .turn_journal_runtime import (
    write_turn_journal,
)


LOOPX_TURN_JOURNAL_SCHEMA_VERSION = "loopx_turn_journal_v0"
TURN_KEY_RE = re.compile(r"^sha256:(?P<digest>[0-9a-f]{64})$")
_FOLD_APPLICATION_FIELDS = frozenset({
    "goal_id", "agent_id", "todo_id", "turn_instance_id", "turn_key",
    "folded_todo_id", "folded_turn_instance_id", "receipt_sha256",
})
_FOLD_APPLICATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,159}")
_RECENT_FOLDS_BYTES = 16 * 1024
_RECENT_FOLDS_LIMIT = 8
logger = logging.getLogger(__name__)


def turn_journal_path(runtime_root: Path, *, goal_id: str, turn_key: str) -> Path:
    match = TURN_KEY_RE.fullmatch(turn_key)
    if not match:
        raise ValueError("turn_key must be a sha256 digest")
    return runtime_root / "goals" / goal_id / "turns" / f"{match.group('digest')}.json"


def load_turn_journal(path: Path) -> dict[str, Any] | None:
    """Read one published snapshot while allowing the writer to replace it."""
    try:
        with open_binary_read_sharing_delete(path) as stream:
            data = stream.read()
    except FileNotFoundError:
        return None
    value = json.loads(data.decode("utf-8"))
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != LOOPX_TURN_JOURNAL_SCHEMA_VERSION
    ):
        raise ValueError("LoopX Turn journal has an unsupported schema")
    return value


def _controller_turn_locator(session_id: str) -> Path:
    # The native profile identifies the session even when its Goal source is unavailable.
    native_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    return native_home / "loopx" / "controller-sessions" / f"{hashlib.sha256(session_id.encode()).hexdigest()}.json"


def remember_controller_turn(
    journal_path: Path, session_id: str, *, goal_id: str, agent_id: str, turn_key: str,
) -> None:
    """Index only a previously published native Controller observation."""
    route = _turn_journal_goal_route(journal_path)
    if route is None or route[1] != goal_id:
        raise ValueError("Original Controller Turn route is invalid")
    with turn_runtime_artifact_mutation(journal_path):
        write_json_atomic(
            _controller_turn_locator(session_id),
            {"goal_id": goal_id, "agent_id": agent_id, "turn_key": turn_key},
            directory_mode=0o700, fsync_directory=True,
        )


def find_controller_turn(session_id: str) -> dict[str, str] | None:
    try:
        with open_binary_read_sharing_delete(_controller_turn_locator(session_id)) as stream:
            record = json.loads(stream.read(4096).decode("utf-8"))
    except FileNotFoundError:
        return None
    if (not isinstance(record, dict) or set(record) != {"goal_id", "agent_id", "turn_key"}
            or not all(isinstance(value, str) and value for value in record.values())):
        raise ValueError("Original Controller Turn locator is invalid")
    return record


def _host_attempt_usage_row(
    turn_key: str, attempt: int, measurement: Mapping[str, Any],
) -> dict[str, Any] | None:
    raw_counts = [measurement.get("input_tokens"), measurement.get("output_tokens")]
    if "cache_tokens" in measurement:
        raw_counts.append(measurement["cache_tokens"])
    counts: list[int] = []
    for count in raw_counts:
        if type(count) is not int or not 0 <= count <= 2**53 - 1:
            return None
        counts.append(count)
    if not (counts[0] or counts[1]) or (len(counts) == 3 and counts[2] > counts[0]):
        return None
    model = measurement.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", model):
        return None
    raw_provider = measurement.get("provider")
    provider = CODEX_USAGE_PROVIDER if raw_provider is None else raw_provider
    if not isinstance(provider, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", provider):
        return None
    try:
        validate_public_safe_text("Host usage provider", provider)
        validate_public_safe_text("Host usage model", model)
        return build_compact_usage_row(
            input_tokens=counts[0],
            output_tokens=counts[1],
            cache_tokens=measurement.get("cache_tokens"),
            provider=provider,
            model=model,
            source_snapshot_id=f"{turn_key}:host-attempt:{attempt}",
        )
    except ValueError:
        return None


def record_host_attempt_usage(
    journal: dict[str, Any], measurement: Mapping[str, Any] | None,
) -> None:
    """Attach an observation to the reserved Host attempt before its next checkpoint."""
    observations = journal.get("host_attempt_usage")
    if measurement is None or not isinstance(observations, dict):
        return
    attempt = journal["host_attempt_count"]
    row = _host_attempt_usage_row(journal["turn_key"], attempt, measurement)
    if row is not None:
        observations.setdefault(str(attempt), row)


def _host_attempt_observations(
    journal: Mapping[str, Any], field: str,
) -> tuple[int, list[tuple[int, Mapping[str, Any]]]] | None:
    observations = journal.get(field)
    total = journal.get("host_attempt_count")
    if not isinstance(observations, Mapping) or type(total) is not int or not 1 <= total <= 2**53 - 1:
        return None
    rows = []
    for key, observation in observations.items():
        if not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", key):
            continue
        attempt = int(key)
        if attempt <= total and isinstance(observation, Mapping):
            rows.append((attempt, observation))
    return total, sorted(rows, key=lambda row: row[0])


def project_host_attempt_usage(journal: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project exact, content-free measurements from a lineage-checked journal."""
    observations = _host_attempt_observations(journal, "host_attempt_usage")
    if observations is None:
        return None
    total, rows = observations
    measurements = []
    for attempt, observation in rows:
        row = _host_attempt_usage_row(journal["turn_key"], attempt, observation)
        if row is not None and row == observation:
            measurements.append({"attempt": attempt, "usage": row})
    return {
        "recorded_attempts": total,
        "measurements": measurements,
        "unobserved_attempts": total - len(measurements),
    }


def _host_attempt_runtime_identity(value: Mapping[str, Any]) -> dict[str, str] | None:
    schema = value.get("schema_version")
    version, release, revision = (value.get(key) for key in ("package_version", "release_id", "source_revision"))
    if (
        schema != RUNTIME_IDENTITY_SCHEMA_VERSION
        or not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+!-]{0,63}", version)
        or not isinstance(release, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", release)
        or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", revision)
    ):
        return None
    try:
        validate_public_safe_text("LoopX package version", version)
        validate_public_safe_text("LoopX release id", release)
    except ValueError:
        return None
    return {
        "schema_version": RUNTIME_IDENTITY_SCHEMA_VERSION,
        "package_version": version,
        "release_id": release,
        "source_revision": revision,
    }


def record_host_attempt_runtime(journal: dict[str, Any]) -> None:
    """Bind an observation to the reservation before the Host can be launched."""
    identity = installed_source_runtime_identity()
    row = _host_attempt_runtime_identity(identity) if identity is not None else None
    if row is None:
        return
    observations = journal.setdefault("host_attempt_runtime", {})
    if isinstance(observations, dict):
        observations.setdefault(str(journal["host_attempt_count"]), row)


def project_host_attempt_runtime(journal: Mapping[str, Any]) -> dict[str, Any] | None:
    """Read stored provenance without consulting the inspecting LoopX process."""
    observations = _host_attempt_observations(journal, "host_attempt_runtime")
    if observations is None:
        return None
    total, rows = observations
    identities = []
    for attempt, observation in rows:
        identity = _host_attempt_runtime_identity(observation)
        if identity is not None and identity == observation:
            identities.append({"attempt": attempt, "runtime_identity": identity})
    return {
        "recorded_attempts": total,
        "identities": identities,
        "unidentified_attempts": total - len(identities),
    }


def _journal_settlement_identity(journal: Mapping[str, Any]) -> Mapping[str, Any] | None:
    stored_plan = journal.get("plan")
    if not isinstance(stored_plan, Mapping):
        return None
    transaction = stored_plan.get("transaction")
    if not isinstance(transaction, Mapping):
        return None
    settlement_plan = transaction.get("settlement_plan")
    if not isinstance(settlement_plan, Mapping):
        return None
    identity = settlement_plan.get("identity")
    return identity if isinstance(identity, Mapping) else None


def journal_committed_effect_id(journal: Mapping[str, Any]) -> str | None:
    """Return the typed settlement effect when this is not a legacy journal."""
    identity = _journal_settlement_identity(journal)
    if identity is None:
        return None
    effect_id = str(identity.get("effect_id") or "").strip()
    return effect_id or None


def fold_application_for_host_request(
    journal: Mapping[str, Any],
    dispatched_request: Mapping[str, Any],
) -> dict[str, str] | None:
    """Select the compact lineage of a prepared fold in the finalized request."""
    fold = dispatched_request.get("semantic_unit_fold")
    if (
        not isinstance(fold, Mapping)
        or fold.get("operator") != "FoldToReceipt"
        or fold.get("status") != "committed"
        or fold.get("preserves_raw_state") is not False
        or not isinstance(fold.get("replacement_text"), str)
        or not fold["replacement_text"]
    ):
        return None
    prepared = journal.get("semantic_unit_fold")
    if not isinstance(prepared, Mapping) or prepared.get("operator") != "FoldToReceipt" or any(
        prepared.get(field) != fold.get(field)
        for field in ("receipt_sha256", "todo_id", "turn_instance_id")
    ):
        return None
    identity = _journal_settlement_identity(journal)
    turn_key = journal.get("turn_key")
    if (
        identity is None
        or turn_key != dispatched_request.get("turn_key")
        or identity.get("goal_id") != journal.get("goal_id")
        or identity.get("todo_id") == fold.get("todo_id")
    ):
        return None
    return _public_fold_application({
        "goal_id": journal.get("goal_id"),
        "agent_id": identity.get("agent_id"),
        "todo_id": identity.get("todo_id"),
        "turn_instance_id": identity.get("turn_instance_id"),
        "turn_key": turn_key,
        "folded_todo_id": fold.get("todo_id"),
        "folded_turn_instance_id": fold.get("turn_instance_id"),
        "receipt_sha256": fold.get("receipt_sha256"),
    }, goal_id=journal.get("goal_id"))


def _public_fold_application(value: Any, *, goal_id: object) -> dict[str, str] | None:
    if (
        not isinstance(value, Mapping)
        or set(value) != _FOLD_APPLICATION_FIELDS
        or value["goal_id"] != goal_id
        or any(not isinstance(item, str) or not _FOLD_APPLICATION_ID.fullmatch(item)
               for item in value.values())
        or not TURN_KEY_RE.fullmatch(value["turn_key"])
        or not BARE_SHA256_PATTERN.fullmatch(value["receipt_sha256"])
    ):
        return None
    try:
        for key, item in value.items():
            validate_public_safe_text(str(key), item)
    except ValueError:
        return None
    return dict(value)


def project_turn_fold_application(journal: Mapping[str, Any]) -> dict[str, str] | None:
    if "typed_result" not in (journal.get("completed_phases") or ()):
        return None
    value = _public_fold_application(
        journal.get("semantic_unit_fold_application"), goal_id=journal.get("goal_id"),
    )
    identity = _journal_settlement_identity(journal)
    if (
        value is None or identity is None
        or value["turn_key"] != journal.get("turn_key")
        or value["folded_todo_id"] == value["todo_id"]
        or any(value[field] != identity.get(field) for field in (
            "goal_id", "agent_id", "todo_id", "turn_instance_id",
        ))
    ):
        return None
    return value


def _read_fold_application_index(path: Path, goal_id: str) -> list[dict[str, str]]:
    try:
        with open_binary_read_sharing_delete(path) as stream:
            data = stream.read(_RECENT_FOLDS_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(data) > _RECENT_FOLDS_BYTES:
        raise ValueError("Fold application index exceeds its read budget")
    payload = json.loads(data)
    if not isinstance(payload, dict) or payload.get("goal_id") != goal_id:
        raise ValueError("Fold application index belongs to another Goal")
    rows = payload.get("applications")
    if not isinstance(rows, list) or len(rows) > _RECENT_FOLDS_LIMIT:
        raise ValueError("Fold application index has invalid coverage")
    result = []
    for row in rows:
        application = _public_fold_application(row, goal_id=goal_id)
        if application is None:
            raise ValueError("Fold application index has invalid lineage")
        result.append(application)
    return result


def read_recent_turn_fold_applications(
    runtime_root: Path, *, goal_id: str,
) -> list[dict[str, str]] | None:
    path = runtime_root / "goals" / goal_id / "turns" / "recent_fold_applications.json"
    try:
        return _read_fold_application_index(path, goal_id)
    except (OSError, ValueError):
        return None


def read_indexed_turn_fold_application(
    runtime_root: Path, *, goal_id: str, turn_key: str,
) -> dict[str, str] | None:
    """Recheck a selected index entry against its one canonical Turn."""
    indexed = next((
        item for item in read_recent_turn_fold_applications(runtime_root, goal_id=goal_id) or ()
        if item["turn_key"] == turn_key
    ), None)
    if indexed is None:
        return None
    journal = load_turn_journal(turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key))
    if journal is None or journal.get("status") != "committed":
        return None
    actual = project_turn_fold_application(journal)
    return actual if actual == indexed else None


def _index_committed_fold_application(path: Path, journal: Mapping[str, Any]) -> None:
    if journal.get("status") != "committed":
        return
    application = project_turn_fold_application(journal)
    if application is None:
        return
    # While holding the Goal's journal lock, publish a compact derivative of
    # the accepted journal. Failure here cannot roll back an executed Turn.
    index = path.with_name("recent_fold_applications.json")
    goal_id = application["goal_id"]
    route = _turn_journal_goal_route(path)
    if route is None or route[1] != goal_id:
        return
    try:
        previous = _read_fold_application_index(index, goal_id)
        if any(item["turn_key"] == application["turn_key"] for item in previous):
            return
        write_json_atomic(
            index, {"goal_id": goal_id, "applications": [application, *previous][:_RECENT_FOLDS_LIMIT]},
            mode=0o600, fsync_directory=True, separators=(",", ":"),
        )
    except (OSError, ValueError):
        logger.warning("Turn committed but the fold application index could not be refreshed")


def _turn_journal_goal_route(path: Path) -> tuple[Path, str] | None:
    resolved = path.expanduser().resolve()
    turns_dir = resolved.parent
    goal_dir = turns_dir.parent
    goals_dir = goal_dir.parent
    if turns_dir.name != "turns" or goals_dir.name != "goals":
        return None
    return goals_dir.parent, goal_dir.name


@contextmanager
def turn_runtime_artifact_mutation(path: Path, *, source_admitted: bool = False) -> Iterator[None]:
    route = _turn_journal_goal_route(path)
    if route is None:
        yield
        return
    runtime_root, goal_id = route
    guard = nullcontext() if source_admitted else exclusive_cross_runtime_file_lock(
        runtime_artifact_lock_target(runtime_root, goal_id), operation="turn_journal_runtime_artifact_guard",
    )
    with guard, exclusive_cross_runtime_file_lock(
        shadow_maintenance_lock_target(runtime_root, goal_id), operation="turn_journal_runtime_artifact_commit",
    ):
        yield


def write_turn_journal_checkpoint(
    path: Path, journal: Mapping[str, Any], *, source_admission: Mapping[str, Any] | None = None,
) -> None:
    with effect_runtime_request_scope(), turn_runtime_artifact_mutation(path, source_admitted=source_admission is not None):
        write_turn_journal(
            str(path),
            journal,
            expected_effect_id=journal_committed_effect_id(journal),
            source_admission=source_admission,
        )
        _index_committed_fold_application(path, journal)

def load_loopx_turn_plan_from_journal(
    runtime_root: Path,
    *,
    goal_id: str,
    turn_key: str,
    agent_id: str | None = None,
) -> dict[str, Any]:
    plan, _ = load_loopx_turn_resume_source(
        runtime_root, goal_id=goal_id, turn_key=turn_key, agent_id=agent_id, prepare_execution=False,
    )
    return plan


def load_loopx_turn_resume_source(
    runtime_root: Path, *, goal_id: str, turn_key: str, agent_id: str | None, prepare_execution: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    with effect_runtime_request_scope():
        return _load_loopx_turn_plan_from_journal_in_scope(
            runtime_root, goal_id=goal_id, turn_key=turn_key,
            agent_id=agent_id, prepare_execution=prepare_execution,
        )


def _load_loopx_turn_plan_from_journal_in_scope(
    runtime_root: Path,
    *,
    goal_id: str,
    turn_key: str,
    agent_id: str | None,
    prepare_execution: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    path = turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key)
    journal = load_turn_journal(path)
    if journal is None:
        raise ValueError("LoopX Turn resume journal does not exist")
    plan = journal.get("plan")
    if not isinstance(plan, dict):
        raise TypeError("LoopX Turn resume journal does not contain a plan")
    transaction = (
        cast(dict[str, Any], plan.get("transaction")) if isinstance(plan.get("transaction"), dict) else {}
    )
    if transaction.get("turn_key") != turn_key or journal.get("turn_key") != turn_key:
        raise ValueError("LoopX Turn resume journal has mismatched turn lineage")
    from ..quota.turn_envelope import COMPLETE_TURN_PLAN_SCHEMA_VERSION, read_recorded_turn_plan_lineage

    try:
        identity = read_recorded_turn_plan_lineage(
            plan, execution_goal_id=goal_id if prepare_execution else None, agent_id=agent_id,
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    if identity.get("goal_id") != goal_id or journal.get("goal_id") != goal_id:
        raise ValueError("LoopX Turn resume journal belongs to another goal")
    if agent_id is not None and identity.get("agent_id") != agent_id:
        raise ValueError("LoopX Turn resume journal belongs to another agent")
    context = identity.get("execution_context")
    if prepare_execution and plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION:
        if not isinstance(context, dict) or (context.get("sha256") is not None and not isinstance(context["sha256"], str)):
            raise RuntimeError("Recorded Turn execution context is invalid")
        return dict(plan), context
    return dict(plan), None


def find_loopx_turn_key_by_settlement_identity(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    todo_id: str | None,
    turn_instance_id: str,
    request_subject: Mapping[str, Any] | None = None,
    work_lane_obligation_id: str | None = None,
) -> str | None:
    """Find one validated history; unreadable or conflicting history blocks retry."""

    return _find_turn_key("turn_journal.find_settlement", {
        "runtime_root": str(runtime_root.resolve()),
        "goal_id": goal_id,
        "agent_id": agent_id,
        "todo_id": todo_id,
        "turn_instance_id": turn_instance_id,
        **({"request_subject": dict(request_subject)} if request_subject is not None else {}),
        **({"work_lane_obligation_id": work_lane_obligation_id} if work_lane_obligation_id is not None else {}),
    })


def find_loopx_turn_key_by_instance(
    runtime_root: Path, *, goal_id: str, agent_id: str, turn_instance_id: str,
    receipt_todo_id: str | None = None, receipt_goal_ref: Mapping[str, object] | None = None,
) -> str | None:
    """Recover a unique original journal locator after a lost reply."""
    return _find_turn_key("turn_journal.find_instance", {
        "runtime_root": str(runtime_root.resolve()),
        "goal_id": goal_id, "agent_id": agent_id, "turn_instance_id": turn_instance_id,
        **({"receipt_todo_id": receipt_todo_id} if receipt_todo_id is not None else {}),
        **({"receipt_goal_ref": dict(receipt_goal_ref)} if receipt_goal_ref is not None else {}),
    })


def find_loopx_turn_keys_by_instance(
    runtime_root: Path, *, goal_id: str, agent_id: str, turn_instance_ids: list[str],
) -> dict[str, str | None]:
    """Locate attempted and retained Turns and replans without accepting partial replies."""
    payload = _journal_lookup("turn_journal.find_instances", {
        "runtime_root": str(runtime_root.resolve()), "goal_id": goal_id, "agent_id": agent_id,
        "turn_instance_ids": turn_instance_ids,
    })
    rows = payload.get("instances") if isinstance(payload, dict) and set(payload) == {"instances"} else None
    if not isinstance(rows, list) or len(rows) != len(turn_instance_ids):
        raise RuntimeError("TypeScript Turn journal lookup count mismatch")
    matches: dict[str, str | None] = {}
    for instance, row in zip(turn_instance_ids, rows, strict=True):
        if (not isinstance(row, dict) or set(row) != {"turn_instance_id", "turn_key"}
                or row["turn_instance_id"] != instance or instance in matches):
            raise RuntimeError("TypeScript Turn journal lookup address mismatch")
        key = _lookup_key(row["turn_key"])
        if key is not None and key in matches.values():
            raise RuntimeError("TypeScript Turn journal lookup key reused")
        matches[instance] = key
    return matches


def _journal_lookup(method: str, params: dict[str, Any]) -> object:
    try:
        return effect_runtime_result(method, params)
    except EffectRuntimeConflict as exc:
        # Preserve the public ambiguity exception; the native owner also
        # rejects incomplete history rather than authorizing a fresh Turn.
        raise ValueError(str(exc)) from exc


def _find_turn_key(method: str, params: dict[str, Any]) -> str | None:
    payload = _journal_lookup(method, params)
    if not isinstance(payload, dict) or set(payload) != {"turn_key"}:
        raise RuntimeError("TypeScript Turn journal lookup shape mismatch")
    return _lookup_key(payload["turn_key"])


def _lookup_key(key: object) -> str | None:
    if key is not None and (not isinstance(key, str) or not TURN_KEY_RE.fullmatch(key)):
        raise RuntimeError("TypeScript Turn journal lookup key mismatch")
    return key


def turn_journal_observed_capabilities(
    runtime_root: Path,
    *,
    settlement_identity: Mapping[str, Any],
    goal_ref: Mapping[str, Any] | None = None,
) -> list[str] | None:
    """Read exact terminal Turn evidence through the native journal owner.

    Missing, unreadable, contradictory, or ambiguous history lends no
    capabilities. Historical evidence never grants current execution authority.
    """

    request = {
        "runtime_root": str(runtime_root.resolve()),
        "settlement_identity": dict(settlement_identity),
    }
    if goal_ref is not None:
        request["goal_ref"] = dict(goal_ref)
    try:
        payload = effect_runtime_result("turn_journal.observed_capabilities", request)
    except (RuntimeError, ValueError):
        return None
    if not isinstance(payload, dict) or set(payload) != {"observed_capabilities"}:
        return None
    observed = payload["observed_capabilities"]
    if not isinstance(observed, list) or not all(isinstance(item, str) for item in observed):
        return None
    return observed
