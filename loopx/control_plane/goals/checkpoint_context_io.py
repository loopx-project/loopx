"""Source/receipt I/O only; checkpoint_read_context.ts owns decision semantics."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from ...file_lock import cross_runtime_lock_witness, exclusive_cross_runtime_file_lock
from ...history import load_index, load_registry
from ...paths import resolve_runtime_root
from ...registry import atomic_write_json
from ...runtime import validate_goal_id_path_segment
from ...turn_identity import normalize_turn_instance_id
from ..coordination.legacy_writer_fence import legacy_coordination_todo_lock_path
from ..coordination.shadow_management import shadow_maintenance_lock_target, require_shadow_primary_write_allowed
from ..effect_runtime import effect_runtime_result, EffectRuntimeRejected
from ..quota.accounting_admission import quota_accounting_admission
from ..quota.settlement import SettlementIdentity, read_heartbeat_settlement
from ..todos.active_state_todo_parser import parse_todo_source
from ..todos.machine_region import find_todo_source_regions
from .active_state_metadata import split_state_frontmatter
from .goal_frontier import latest_agent_vision_from_runs


class CheckpointReadContextRejected(ValueError):
    def __init__(self, result: Mapping[str, object]) -> None:
        super().__init__(str(result["error"]))
        self.code = result["error_code"]
        self.payload: dict[str, object] = {"checkpoint_read_context": dict(result)}


@dataclass(frozen=True, slots=True)
class ValidatedCheckpointInputs:
    registry_path: Path
    runtime_root_override: str | None
    goal_id: str
    agent_id: str
    todo_id: str | None
    turn_instance_id: str
    replan_obligation_id: str | None
    project: Path | None
    state_file: Path | None
    dependency_todo_ids: list[str]
    goal_instance_id: str | None = None


def validate_checkpoint_context_inputs(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
    goal_id: object,
    agent_id: object,
    todo_id: object,
    turn_instance_id: object,
    replan_obligation_id: object = None,
    project: object = None,
    state_file: object = None,
    dependency_todo_ids: Sequence[object] | None = None,
    goal_instance_id: object = None,
) -> ValidatedCheckpointInputs:
    validated_goal_id = validate_goal_id_path_segment(
        validate_checkpoint_text_arg(goal_id, flag="--goal-id")
    )
    validated_agent_id = validate_checkpoint_text_arg(agent_id, flag="--agent-id")
    validated_turn = normalize_turn_instance_id(
        validate_checkpoint_text_arg(turn_instance_id, flag="--turn-instance-id")
    )
    if validated_turn is None:
        raise ValueError("--turn-instance-id must be non-empty")
    validated_todo_id = (
        validate_checkpoint_text_arg(todo_id, flag="--todo-id")
        if todo_id is not None
        else None
    )
    validated_replan_id = (
        validate_checkpoint_text_arg(
            replan_obligation_id, flag="--replan-obligation-id"
        )
        if replan_obligation_id is not None
        else None
    )
    if validated_todo_id is None and validated_replan_id is None:
        raise ValueError(
            "checkpoint-context requires --todo-id or --replan-obligation-id"
        )
    if validated_todo_id is not None and validated_replan_id is not None:
        raise ValueError("--todo-id cannot be combined with --replan-obligation-id")
    validated_goal_instance_id = (
        validate_checkpoint_text_arg(goal_instance_id, flag="--goal-instance-id")
        if goal_instance_id is not None
        else None
    )
    validated_dependencies = [
        validate_checkpoint_text_arg(item, flag="--dependency-todo-id")
        for item in (dependency_todo_ids or [])
    ]
    validated_registry = validate_checkpoint_registry_path(registry_path)
    validated_runtime = (
        str(
            validate_checkpoint_optional_directory(
                expand_checkpoint_path(runtime_root_override, flag="--runtime-root"),
                flag="--runtime-root",
            )
        )
        if runtime_root_override is not None
        else None
    )
    validated_project = (
        validate_checkpoint_existing_directory(
            expand_checkpoint_path(project, flag="--project"),
            flag="--project",
        )
        if project is not None
        else None
    )
    validated_state_file = (
        expand_checkpoint_path(state_file, flag="--state-file")
        if state_file is not None
        else None
    )
    return ValidatedCheckpointInputs(
        registry_path=validated_registry,
        runtime_root_override=validated_runtime,
        goal_id=validated_goal_id,
        agent_id=validated_agent_id,
        todo_id=validated_todo_id,
        turn_instance_id=validated_turn,
        replan_obligation_id=validated_replan_id,
        project=validated_project,
        state_file=validated_state_file,
        dependency_todo_ids=validated_dependencies,
        goal_instance_id=validated_goal_instance_id,
    )


def validate_checkpoint_text_arg(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must be non-empty")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{flag} contains invalid control characters")
    if value != value.strip():
        raise ValueError(f"{flag} must not have leading or trailing whitespace")
    return value


def expand_checkpoint_path(raw: object, *, flag: str) -> Path:
    text = str(raw) if isinstance(raw, Path) else raw
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    if "\x00" in text:
        raise ValueError(f"{flag} contains an invalid NUL byte")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be expanded") from exc


def _check_existing_ancestors(path: Path, *, flag: str) -> None:
    for ancestor in path.parents:
        try:
            lst = ancestor.lstat()
        except FileNotFoundError:
            continue
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} parent path must be a directory") from exc
        except OSError as exc:
            raise ValueError(f"{flag} parent directory is not accessible") from exc
        if stat.S_ISLNK(lst.st_mode):
            try:
                st = ancestor.stat()
            except FileNotFoundError as exc:
                raise ValueError(f"{flag} parent path contains a broken symlink") from exc
            except NotADirectoryError as exc:
                raise ValueError(f"{flag} parent path must be a directory") from exc
            except OSError as exc:
                raise ValueError(f"{flag} parent directory is not accessible") from exc
        else:
            st = lst
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"{flag} parent path must be a directory")
        break


def _stat_path_if_present(path: Path, *, flag: str) -> os.stat_result | None:
    _check_existing_ancestors(path, flag=flag)
    try:
        lst = path.lstat()
    except FileNotFoundError:
        return None
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc
    if not stat.S_ISLNK(lst.st_mode):
        return lst
    try:
        return path.stat()
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} must not be a broken symlink") from exc
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc


def validate_checkpoint_existing_directory(path: Path, *, flag: str) -> Path:
    st = _stat_path_if_present(path, flag=flag)
    if st is None or not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"{flag} must point to an existing directory")
    return path


def validate_checkpoint_optional_directory(path: Path, *, flag: str) -> Path:
    st = _stat_path_if_present(path, flag=flag)
    if st is not None and not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"{flag} must be a directory")
    return path


def validate_checkpoint_existing_regular_file(path: Path, *, flag: str) -> Path:
    st = _stat_path_if_present(path, flag=flag)
    if st is None:
        raise ValueError(f"{flag} must point to an existing regular file")
    if stat.S_ISDIR(st.st_mode):
        raise ValueError(f"{flag} must be a regular file, not a directory")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{flag} must be a regular file")
    return path


def validate_checkpoint_registry_path(registry_path: Path) -> Path:
    expanded = expand_checkpoint_path(registry_path, flag="--registry")
    st = _stat_path_if_present(expanded, flag="--registry")
    if st is None:
        return expanded
    if stat.S_ISDIR(st.st_mode):
        raise ValueError("--registry must be a regular file, not a directory")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("--registry must be a regular file")
    return expanded


def _read_regular_utf8_text(path: Path, *, label: str) -> str:
    validate_checkpoint_existing_regular_file(path, flag=label)
    try:
        with path.open("rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError(f"{label} must be a regular file")
            raw = handle.read()
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError(f"{label} could not be read") from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} must be valid UTF-8") from exc


def _checkpoint_effect(method: str, request: dict[str, object]) -> object:
    try:
        # The complete Goal prose and archived Todo basis can exceed the 2 MiB
        # RPC wire. Only this locked local checkpoint path opts into the exact,
        # digest-bound same-UID snapshot transport; default effects stay bounded.
        return effect_runtime_result(method, request, large_local_snapshot=True)
    except EffectRuntimeRejected as error:
        raise CheckpointReadContextRejected({
            "ok": False,
            "error": str(error),
            "error_code": error.diagnostic_code,
            "reread_required": False,
        }) from error


def _resolve(runtime_root: Path, **request: object) -> dict[str, object]:
    result = _checkpoint_effect("goal.checkpoint_read_context.resolve", {
        "runtime_root": str(runtime_root.resolve()),
        **request,
    })
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise RuntimeError("invalid typed checkpoint read context result")
    if not result["ok"]:
        raise CheckpointReadContextRejected(result)
    return dict(result)


def _receipt_path(root: Path, identity: SettlementIdentity) -> Path:
    digest = hashlib.sha256(identity.effect_id.encode()).hexdigest()
    return root / "goals" / identity.goal_id / "checkpoint-contexts" / f"{digest}.json"


def require_complete_checkpoint_index(index: Path) -> None:
    """Framing check before replay too; typed settlement validates the rows."""
    try:
        with index.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size <= 0:
                return
            handle.seek(-1, os.SEEK_END)
            trailing = handle.read(1)
    except FileNotFoundError:
        return
    if trailing != b"\n":
        raise CheckpointReadContextRejected({
            "ok": False,
            "error_code": "checkpoint_commit_unknown",
            "reread_required": False,
            "error": "checkpoint index has an incomplete tail; inspect the original Turn before retrying",
        })


@contextmanager
def _source_guard(root: Path, goal_id: str, state_file: Path) -> Iterator[None]:
    """Caller holds runs/index first. Match promotion's M -> Todo -> state order.

    M prevents source cutover; it does not exclude canonical provider commits.
    The native commit additionally fences the real provider through its append.
    Do not run projection sync or a new state mutation inside this guard.
    """
    with ExitStack() as locks:
        for target in (
            shadow_maintenance_lock_target(root, goal_id),
            legacy_coordination_todo_lock_path(runtime_root=root, goal_id=goal_id),
            state_file,
        ):
            locks.enter_context(exclusive_cross_runtime_file_lock(target, operation="checkpoint-read-context"))
        require_shadow_primary_write_allowed(root, goal_id)
        yield


def _local_source_facts(
    root: Path,
    registry_path: Path,
    state_file: Path,
    identity: SettlementIdentity,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    text = _read_regular_utf8_text(state_file, label="active goal state file")
    metadata, body = split_state_frontmatter(text)
    lines = body.splitlines()
    regions = find_todo_source_regions(lines)
    owned = {i for region in regions for i in range(region.start, region.end)}
    prose = "\n".join(line for i, line in enumerate(lines) if i not in owned).strip()
    active, archived, _ = parse_todo_source(text)
    todos = [*active["user"], *active["agent"], *archived]
    runs, _ = load_index(root / "goals" / identity.goal_id / "runs" / "index.jsonl")
    runs = [
        run
        for run in runs
        if (
            run.get("goal_ref") == dict(goal_ref)
            if goal_ref is not None
            else "goal_ref" not in run
        )
    ]
    newest = [
        run
        for _, run in sorted(
            enumerate(runs),
            key=lambda pair: (str(pair[1].get("generated_at") or ""), pair[0]),
            reverse=True,
        )
    ]
    return {
        "todos": todos,
        "frontmatter": metadata,
        "goal_prose": prose,
        "acceptance": None,
        "agent_vision": latest_agent_vision_from_runs(newest, goal_id=identity.goal_id, agent_id=identity.agent_id),
        "source": {
            "state_file": str(state_file.resolve()),
            "runtime_root": str(root.resolve()),
            "authority": "legacy_markdown",
        },
    }


def read_checkpoint_context(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
    goal_id: str,
    agent_id: str,
    todo_id: str | None,
    turn_instance_id: str,
    replan_obligation_id: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    dependency_todo_ids: list[str] | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    # Local import avoids a cycle with refresh-state's persistence adapter.
    from ...state_refresh import resolve_goal_state, registered_agents_for_goal

    validated = validate_checkpoint_context_inputs(
        registry_path=registry_path,
        runtime_root_override=runtime_root_override,
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id=todo_id,
        turn_instance_id=turn_instance_id,
        replan_obligation_id=replan_obligation_id,
        project=project,
        state_file=state_file,
        dependency_todo_ids=dependency_todo_ids,
    )
    goal_id = validated.goal_id
    agent_id = validated.agent_id
    todo_id = validated.todo_id
    turn_instance_id = validated.turn_instance_id
    replan_obligation_id = validated.replan_obligation_id
    validated_dependencies = validated.dependency_todo_ids
    registry_path = validated.registry_path
    validated_runtime_override = validated.runtime_root_override
    validated_project = validated.project
    validated_state_file = validated.state_file
    try:
        registry = load_registry(registry_path)
    except json.JSONDecodeError as exc:
        raise ValueError("--registry must contain valid JSON") from exc
    except UnicodeDecodeError as exc:
        raise ValueError("--registry must be valid UTF-8") from exc
    except OSError as exc:
        raise ValueError("--registry could not be read") from exc
    if not isinstance(registry, dict):
        raise ValueError("--registry must contain a JSON object")
    try:
        root = resolve_runtime_root(
            registry, validated_runtime_override, registry_path=registry_path
        )
    except RuntimeError as exc:
        raise ValueError("runtime root home directory could not be expanded") from exc
    root = validate_checkpoint_optional_directory(root, flag="--runtime-root")
    try:
        goal, resolved_project, path = resolve_goal_state(
            registry=registry,
            goal_id=goal_id,
            project_override=validated_project,
            state_file_override=validated_state_file,
        )
    except RuntimeError as exc:
        raise ValueError("goal state home directory could not be expanded") from exc
    except ValueError as exc:
        if "escapes project root" in str(exc):
            raise ValueError("--state-file must stay within the project root") from exc
        raise
    if validated_state_file is not None:
        raw_state_candidate = (
            validated_state_file
            if validated_state_file.is_absolute() or resolved_project is None
            else resolved_project / validated_state_file
        )
        validate_checkpoint_existing_regular_file(
            raw_state_candidate, flag="--state-file"
        )
    if agent_id not in registered_agents_for_goal(goal):
        raise ValueError("checkpoint-context requires a registered Agent")
    validate_checkpoint_existing_regular_file(path, flag="--state-file")
    with quota_accounting_admission(
        runtime_root=root,
        registry_path=registry_path,
        goal_id=goal_id,
        goal_ref=goal_ref,
        operation="checkpoint-context",
        handoff_legacy_index=True,
    ) as source_admission:
        require_complete_checkpoint_index(root / "goals" / goal_id / "runs" / "index.jsonl")
        readback = read_heartbeat_settlement(
            root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            replan_obligation_id=replan_obligation_id,
            registry_path=registry_path,
            goal_ref=goal_ref,
            source_admission=source_admission,
            borrow_source_admission=source_admission is not None,
        )
        if readback is None or readback.identity.value is None or readback.writeback_run is None:
            raise ValueError("checkpoint-context requires the original committed Turn writeback")
        identity = readback.identity.value
        with _source_guard(root, goal_id, path):
            result = _resolve(
                root,
                phase="read",
                identity=identity.as_dict(),
                prior=readback.writeback_run,
                writeback_committed=readback.writeback.failure is None,
                quota_spend_committed=readback.spend_run is not None or readback.spend_event is not None,
                semantic_replan_guard=readback.semantic_replan_guard,
                read_context_id=uuid4().hex,
                dependency_todo_ids=validated_dependencies,
                facts=_local_source_facts(root, registry_path, path, identity, goal_ref),
            )
            raw_receipt = result.pop("receipt")
            receipt = dict(raw_receipt) if isinstance(raw_receipt, Mapping) else {}
            atomic_write_json(_receipt_path(root, identity), receipt)
    return {
        **result,
        "read_context_id": receipt["read_context_id"],
        "settlement_identity": identity.as_dict(),
        "instructions": "Read this basis and judge the direction again. Echo read_context_id as "
        "--checkpoint-read-context in the checkpoint-only refresh for this exact Turn. "
        "A new checkpoint-context read replaces this receipt; do not run parallel confirmations "
        "for the same Turn. On stale/replaced context, reread and rejudge; do not repeat task mutations or spend.",
    }


@contextmanager
def checkpoint_commit_guard(
    *,
    runtime_root: Path,
    registry_path: Path,
    state_file: Path,
    identity: SettlementIdentity,
    read_context_id: str | None,
    goal_ref: Mapping[str, object] | None = None,
) -> Iterator[dict[str, object]]:
    """Capture/preview under source locks. The native save repeats the check
    under the real provider fence; this preliminary check is not the commit."""
    with _source_guard(runtime_root, identity.goal_id, state_file):
        try:
            receipt: object = json.loads(_receipt_path(runtime_root, identity).read_text(encoding="utf-8"))
        except FileNotFoundError:
            receipt = None
        result = _resolve(
            runtime_root,
            phase="check",
            identity=identity.as_dict(),
            read_context_id=read_context_id,
            receipt=receipt,
            facts=_local_source_facts(
                runtime_root,
                registry_path,
                state_file,
                identity,
                goal_ref,
            ),
        )
        yield result


def _file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def commit_checkpoint_run(
    *,
    runtime_root: Path,
    registry_path: Path,
    state_file: Path,
    identity: SettlementIdentity,
    refresh_retry: Mapping[str, object],
    record: Mapping[str, object],
    index_record: Mapping[str, object],
    markdown: str,
    goal_ref: Mapping[str, object] | None = None,
    source_admission: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Handoff the held locks and parsed bytes to one native save operation."""
    root = runtime_root.resolve()
    index = root / "goals" / identity.goal_id / "runs" / "index.jsonl"
    targets = (
        index,
        shadow_maintenance_lock_target(root, identity.goal_id),
        legacy_coordination_todo_lock_path(runtime_root=root, goal_id=identity.goal_id),
        state_file,
    )
    result = _checkpoint_effect("goal.checkpoint_read_context.commit", {
        "runtime_root": str(root),
        "state_file": str(state_file.resolve()),
        "identity": identity.as_dict(),
        "locks": [cross_runtime_lock_witness(target) for target in targets],
        "state_sha256": _file_sha256(state_file),
        "index_sha256": _file_sha256(index),
        "facts": _local_source_facts(
            root,
            registry_path,
            state_file,
            identity,
            goal_ref,
        ),
        "refresh_retry": dict(refresh_retry),
        "record": dict(record),
        "index_record": dict(index_record),
        "markdown": markdown,
        **({"goal_ref": dict(goal_ref)} if goal_ref is not None else {}),
        **(
            {"source_admission": dict(source_admission)}
            if source_admission is not None
            else {}
        ),
    })
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise RuntimeError("invalid typed checkpoint commit result")
    if not result["ok"]:
        raise CheckpointReadContextRejected(result)
    return dict(result)


def inspect_checkpoint_replay(
    runtime_root: Path,
    goal_id: str,
    prior: Mapping[str, object],
) -> dict[str, object] | None:
    checkpoint = prior.get("vision_checkpoint")
    if not isinstance(checkpoint, Mapping) or not checkpoint.get("read_context"):
        return None
    result = _checkpoint_effect("goal.checkpoint_read_context.inspect_replay", {
        "runtime_root": str(runtime_root.resolve()),
        "goal_id": goal_id,
        "prior": dict(prior),
    })
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise RuntimeError("invalid typed checkpoint replay result")
    if not result["ok"]:
        raise CheckpointReadContextRejected(result)
    return dict(result)


def render_checkpoint_context(payload: Mapping[str, object]) -> str:
    # The decision basis is private local state, not a public/global projection.
    return "# LoopX Checkpoint Context\n\n```json\n" + json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n```"
