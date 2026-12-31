"""Full-body report return through the existing original private reply owner.

Only the existing outbound pool calls this adapter. It never creates a model
Turn, source event, listener, recipient or report subscription.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from importlib import import_module
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from ...capabilities.native_chat.steward_reports import StewardReports
    from ...capabilities.native_chat.steward_turn_common import (
        StewardBindingsProtocol,
        StewardControllerProtocol,
    )

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "_read_json": ("loopx.control_plane.collaboration.source_chat_observation", "_read_json"),
    "exclusive_file_lock": ("loopx.file_lock", "exclusive_file_lock"),
    "try_exclusive_file_lock": ("loopx.file_lock", "try_exclusive_file_lock"),
    "atomic_write_json": ("loopx.registry", "atomic_write_json"),
    "steward_monitor_delivery_dir": ("loopx.capabilities.native_chat.steward_monitor", "steward_monitor_delivery_dir"),
    "StewardReports": ("loopx.capabilities.native_chat.steward_reports", "StewardReports"),
    "report_turn": ("loopx.capabilities.native_chat.steward_turn", "report_turn"),
    "StewardBindingsProtocol": ("loopx.capabilities.native_chat.steward_turn_common", "StewardBindingsProtocol"),
    "StewardControllerProtocol": ("loopx.capabilities.native_chat.steward_turn_common", "StewardControllerProtocol"),
    "as_dict": ("loopx.capabilities.native_chat.steward_turn_common", "as_dict"),
    "as_dict_list": ("loopx.capabilities.native_chat.steward_turn_common", "as_dict_list"),
    "as_mapping": ("loopx.capabilities.native_chat.steward_turn_common", "as_mapping"),
    "as_optional_dict": ("loopx.capabilities.native_chat.steward_turn_common", "as_optional_dict"),
    "has_committed_steward_result": ("loopx.capabilities.native_chat.steward_turn_common", "has_committed_steward_result"),
    "read_cadence_journal": ("loopx.capabilities.periodic_report.cadence_journal", "read_cadence_journal"),
    "commit_periodic_report_publication_cursor": (
        "loopx.capabilities.periodic_report.incremental",
        "commit_periodic_report_publication_cursor",
    ),
    "attempt_directory": ("loopx.capabilities.periodic_report.private_generation", "attempt_directory"),
    "validate_private_generation": ("loopx.capabilities.periodic_report.private_generation", "validate_private_generation"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


class _LarkOwnerAttentionProtocol(Protocol):
    def _route(
        self,
        binding: dict[str, object],
        saved: dict[str, object] | None = None,
        *,
        session_id: str | None = None,
        source_ref: str | None = None,
    ) -> dict[str, object]: ...


class _LarkCoreProtocol(Protocol):
    @property
    def controller(self) -> StewardControllerProtocol: ...

    def read_request(self, request_ref: str) -> dict[str, object]: ...


class _LarkTransportProtocol(Protocol):
    @property
    def root(self) -> Path: ...

    @property
    def core(self) -> _LarkCoreProtocol: ...

    @property
    def bindings(self) -> StewardBindingsProtocol: ...

    @property
    def owner_attention(self) -> _LarkOwnerAttentionProtocol: ...

    def _inbox(self, record: dict[str, object]) -> Path: ...

    def _deliver(
        self,
        path: Path,
        record: dict[str, object],
        phase: str,
        text: str,
        *,
        inbox: Callable[[], Path],
        authorization_check: Callable[[], bool] | None = None,
        reply_placement: str | None = None,
        delivery_id: str | None = None,
        finalize_source: bool = True,
    ) -> bool: ...


class LarkStewardReports:
    def __init__(self, transport: _LarkTransportProtocol) -> None:
        self.transport: _LarkTransportProtocol = transport
        self.controller: StewardControllerProtocol = transport.core.controller
        self.reports: StewardReports = _resolve("StewardReports")(self.controller)

    def _original_route(
        self,
        binding: Mapping[str, object],
        actor: Mapping[str, object],
        saved: object = None,
    ) -> dict[str, object]:
        to_dict = _resolve("as_dict")
        to_mapping = _resolve("as_mapping")
        saved_dict = to_dict(saved) if saved is not None else None
        route = to_dict(
            self.transport.owner_attention._route(
                to_dict(binding),
                saved_dict,
                session_id=str(actor["session_id"]),
                source_ref=str(actor["source_ref"]),
            )
        )
        native = to_mapping(self.transport.core.read_request(str(route["request_ref"])))
        if (
            native.get("session_id") != actor["session_id"]
            or to_mapping(route.get("source")).get("source_ref") != actor["source_ref"]
        ):
            raise ValueError("the private source does not belong to the original reporting steward")
        return cast("dict[str, object]", route)

    def route_proof(self, binding: Mapping[str, object], actor: Mapping[str, object]) -> dict[str, object]:
        self._original_route(binding, actor)
        return {
            "binding_id": binding["binding_id"],
            "source_ref": actor["source_ref"],
            "session_id": actor["session_id"],
            "provider_ref": binding["provider_ref"],
            "operator_ref": binding["operator_ref"],
        }

    def _pending_monitor_report_paths(self, actor: Mapping[str, object]) -> list[Path]:
        goal_id = str(actor.get("goal_id") or "").strip()
        if not goal_id:
            return []
        try:
            delivery_dir = _resolve("steward_monitor_delivery_dir")(self.reports.root, goal_id)
        except ValueError:
            return []
        if not delivery_dir.is_dir():
            return []
        pending: list[Path] = []
        for path in sorted(delivery_dir.glob("*.json")):
            try:
                item = _resolve("_read_json")(path)
            except (OSError, ValueError):
                continue
            if (
                isinstance(item, dict)
                and item.get("schema_version") == "steward_monitor_report_delivery_v0"
                and item.get("goal_id") == goal_id
                and item.get("agent_id") == actor.get("agent_id")
                and item.get("session_id") == actor.get("session_id")
                and item.get("delivery_status") in {"pending", "unconfirmed"}
                and str(item.get("markdown") or "").strip()
            ):
                pending.append(path)
        return pending

    def pending(self) -> bool:
        to_mapping = _resolve("as_mapping")
        to_dict_list = _resolve("as_dict_list")
        return any(
            row.get("managed_actor")
            and (
                self.reports.health(str(row["binding_id"])).get("enabled")
                or self._pending_monitor_report_paths(to_mapping(row["managed_actor"]))
            )
            for row in to_dict_list(self.transport.bindings.read().get("bindings"))
        )

    def _committed_turn(self, actor: Mapping[str, object], window: Mapping[str, object]) -> dict[str, object] | None:
        # Same stable client identity as the original native host. Reading a
        # retained completion/event never replays an unknown or failed Turn.
        turn = _resolve("report_turn")(self.controller.store, actor, window)
        if not turn:
            return None
        request = _resolve("as_mapping")(turn.get("loopx_request"))
        if (
            request.get("work_kind") != "report"
            or request.get("actor") != actor
            or request.get("report_window_id") != window["window_id"]
            or request.get("report_subscription_revision") != window["subscription_revision"]
        ):
            raise ValueError("the original report Turn changed identity")
        if _resolve("has_committed_steward_result")(self.controller.store, turn, runtime_root=self.reports.root, include_response=True):
            return cast("dict[str, object]", turn)
        return None

    def _reconcile_monitor_reports(self, binding: Mapping[str, object], actor: dict[str, object]) -> int:
        try_lock = _resolve("try_exclusive_file_lock")
        read_json = _resolve("_read_json")
        to_mapping = _resolve("as_mapping")
        has_committed = _resolve("has_committed_steward_result")
        write_json = _resolve("atomic_write_json")
        verified = 0
        session_id = str(actor["session_id"])
        binding_id = str(binding["binding_id"])
        for path in self._pending_monitor_report_paths(actor):
            try:
                with try_lock(path.with_suffix(".lock"), operation="return_steward_monitor_report") as acquired:
                    if not acquired or not path.exists():
                        continue
                    item = read_json(path)
                    if (
                        not isinstance(item, dict)
                        or item.get("delivery_status") not in {"pending", "unconfirmed"}
                        or item.get("goal_id") != actor.get("goal_id")
                        or item.get("agent_id") != actor.get("agent_id")
                        or item.get("session_id") != session_id
                        or not str(item.get("markdown") or "").strip()
                    ):
                        continue
                    turn_id = str(item.get("turn_id") or "").strip()
                    if not turn_id or path.stem != turn_id:
                        continue
                    turn = self.controller.store.load_turn(session_id, turn_id)
                    if not turn:
                        continue
                    req = to_mapping(turn.get("loopx_request"))
                    if (
                        turn.get("origin") != "native_loopx"
                        or turn.get("loopx_execution") is not True
                        or req.get("actor") != actor
                        or not req.get("turn_instance_id")
                        or req["turn_instance_id"] != item.get("turn_instance_id")
                    ):
                        raise ValueError("the monitor report Turn changed identity")
                    # Pre-upgrade attempts retain their original provider identity.
                    # New reports bind identical text from distinct Turns to distinct intents.
                    delivery_id = None
                    if "report_sha256" in item:
                        body = item["markdown"]
                        if not isinstance(body, str) or hashlib.sha256(body.encode("utf-8")).hexdigest() != item["report_sha256"]:
                            raise ValueError("the frozen monitor report body changed")
                        delivery_id = f"steward_monitor_report.{turn_id}"
                    if not has_committed(
                        self.controller.store, turn, runtime_root=self.reports.root, include_response=True,
                    ):
                        continue

                    def current(b_id: str = binding_id, expected_actor: dict[str, object] = actor) -> bool:
                        try:
                            selected = self.reports.selected(b_id)
                        except (OSError, ValueError, KeyError, TypeError):
                            return False
                        return bool(to_mapping(selected.get("binding")).get("enabled") is True and selected.get("actor") == expected_actor)

                    if not current():
                        continue
                    saved_route = item.get("original_route")
                    route = self._original_route(binding, actor, saved_route)
                    if saved_route is not None and saved_route != route:
                        raise ValueError("the frozen monitor report changed its original audience")
                    if "source" not in item or "event" not in item or "original_route" not in item:
                        original = read_json(self.transport.root / (str(route["request_ref"]) + ".json"))
                        base = {
                            k: deepcopy(v)
                            for k, v in original.items()
                            if k not in {"deliveries", "stream", "recovery_streams", "context_recovery"}
                        }
                        record: dict[str, object] = {**base, **item}
                        record["deliveries"] = dict(to_mapping(item.get("deliveries")))
                        record["original_route"] = route
                        write_json(path, record)
                    else:
                        record = item
                    phase = f"steward_monitor_report.{turn_id}"

                    def make_inbox(rec: dict[str, object] = record) -> Path:
                        return self.transport._inbox(rec)

                    delivered = self.transport._deliver(
                        path,
                        record,
                        phase,
                        str(record["markdown"]),
                        inbox=make_inbox,
                        authorization_check=current,
                        reply_placement="chat_root",
                        delivery_id=delivery_id,
                        finalize_source=False,
                    )
                    record["delivery_status"] = "delivered" if delivered else "unconfirmed"
                    write_json(path, record)
                    if not delivered or not current():
                        continue
                    proof = to_mapping(to_mapping(record.get("deliveries")).get(phase))
                    if proof.get("verified") is not True:
                        raise ValueError("the monitor report reply has no verified provider receipt")
                    verified += 1
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                continue
        return verified

    def reconcile(self) -> int:
        to_dict_list = _resolve("as_dict_list")
        to_optional_dict = _resolve("as_optional_dict")
        to_dict = _resolve("as_dict")
        to_mapping = _resolve("as_mapping")
        read_journal = _resolve("read_cadence_journal")
        attempt_dir = _resolve("attempt_directory")
        try_lock = _resolve("try_exclusive_file_lock")
        validate_gen = _resolve("validate_private_generation")
        read_json = _resolve("_read_json")
        write_json = _resolve("atomic_write_json")
        lock_file = _resolve("exclusive_file_lock")
        commit_cursor = _resolve("commit_periodic_report_publication_cursor")
        verified = 0
        for binding in to_dict_list(self.transport.bindings.read().get("bindings")):
            actor = to_optional_dict(binding.get("managed_actor"))
            if not actor:
                continue
            verified += self._reconcile_monitor_reports(binding, actor)
            try:
                binding_id = str(binding["binding_id"])
                subscription = self.reports.subscription(binding_id)
                if subscription is None:
                    continue
                journal = to_optional_dict(read_journal(runtime_root=self.reports.root, goal_id=str(actor["goal_id"])))
                if not journal or journal.get("publication"):
                    continue
                window = to_dict(journal["window"])
                window_id = str(window["window_id"])
                folder = attempt_dir(self.reports.root, window)
                if not (folder / "private-generation.json").exists():
                    continue
                path = folder / "private-delivery.json"
                with try_lock(folder / "delivery.lock", operation="return_private_periodic_report") as acquired:
                    if not acquired:
                        continue
                    if not self._committed_turn(actor, window):
                        continue
                    generation = to_mapping(validate_gen(folder))

                    def current(b_id: str = binding_id, win: dict[str, object] = window) -> bool:
                        return bool(self.reports.delivery_current(b_id, win))

                    if not current():
                        continue
                    if path.exists():
                        record: dict[str, object] = read_json(path)
                        if record.get("publication_cursor"):
                            continue
                        route = self._original_route(binding, actor, record["original_route"])
                    else:
                        route = self._original_route(binding, actor)
                        original = read_json(self.transport.root / (str(route["request_ref"]) + ".json"))
                        # Preserve the original Core correlation and provider
                        # source; only this report's reply receipt is separate.
                        record = {
                            k: deepcopy(v)
                            for k, v in original.items()
                            if k not in {"deliveries", "stream", "recovery_streams", "context_recovery"}
                        }
                        record.update(
                            deliveries={},
                            original_route=route,
                            report_window_id=window_id,
                            report_generation_id=generation["generation_id"],
                            delivery_status="pending",
                            reply_placement="chat_root",
                        )
                        write_json(path, record)
                    if (
                        record["report_window_id"] != window_id
                        or record["report_generation_id"] != generation["generation_id"]
                        or record["original_route"] != route
                    ):
                        raise ValueError("the frozen report return changed its original audience")
                    body = (folder / "report.md").read_text(encoding="utf-8")
                    # A route's captured message proves the original audience;
                    # it is not the parent of a newly scheduled result. Missing
                    # placement denotes a retained pre-upgrade delivery intent.
                    placement_raw = record.get("reply_placement")
                    if placement_raw not in (None, "chat_root"):
                        raise ValueError("the frozen private report placement changed")
                    placement = str(placement_raw) if placement_raw is not None else None
                    phase = "periodic_report." + window_id

                    def make_inbox(rec: dict[str, object] = record) -> Path:
                        return self.transport._inbox(rec)

                    delivered = self.transport._deliver(
                        path,
                        record,
                        phase,
                        body,
                        inbox=make_inbox,
                        authorization_check=current,
                        reply_placement=placement,
                    )
                    record["delivery_status"] = "delivered" if delivered else "unconfirmed"
                    write_json(path, record)
                    if not delivered or not current():
                        continue
                    proof = to_mapping(to_mapping(record.get("deliveries")).get(phase))
                    if proof.get("verified") is not True:
                        raise ValueError("the complete report reply has no verified provider receipt")
                    publication_id = "private-report-" + hashlib.sha256(
                        json.dumps(
                            [window_id, generation["generation_id"], proof],
                            sort_keys=True,
                            ensure_ascii=False,
                        ).encode()
                    ).hexdigest()
                    candidate = read_json(folder / "publication-candidate.json")
                    with self.controller.lock, lock_file(
                        self.transport.bindings.path,
                        operation="commit_original_report_publication",
                    ):
                        if not current():
                            continue
                        cursor = commit_cursor(
                            runtime_root=self.reports.root,
                            candidate=candidate,
                            publication_id=publication_id,
                            delivered_at=datetime.now(timezone.utc).isoformat(),
                            covered_until=str(window["due_at"]),
                        )
                    record.update(publication_cursor=cursor, delivery_status="delivered")
                    write_json(path, record)
                    verified += 1
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                # Existing generation, failed/unknown sends and source failures
                # remain visible. No alternate App, route or model is selected.
                continue
        return verified
