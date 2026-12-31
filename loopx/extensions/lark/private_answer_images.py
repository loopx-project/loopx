"""Answer-image follow-up and historical image repair delivery for private Lark chat."""
from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from datetime import timezone
import hashlib
import http.client
from importlib import import_module
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from ...capabilities.native_chat.conversation_bindings import ChatConversationBindings
    from ...capabilities.native_chat.external_conversations import ChatExternalConversations
    from .cli_transport import CommandRunner
    from .inbox_reply import SourceAuthorityVerifier
    from .private_source_verification import Payload, PayloadView

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "reply_image_workspace": ("loopx.capabilities.native_chat.file_discovery", "reply_image_workspace"),
    "CHAT_IMAGE_MAX_COUNT": ("loopx.control_plane.chat_turn_acceptance", "CHAT_IMAGE_MAX_COUNT"),
    "exclusive_file_lock": ("loopx.file_lock", "exclusive_file_lock"),
    "CommandRunner": ("loopx.extensions.lark.cli_transport", "CommandRunner"),
    "call": ("loopx.extensions.lark.goal_channel_transport", "call"),
    "json_payload": ("loopx.extensions.lark.goal_channel_transport", "json_payload"),
    "lark_args": ("loopx.extensions.lark.goal_channel_transport", "lark_args"),
    "_reconcile_outbound_input_reactions": ("loopx.extensions.lark.inbox_reactions", "_reconcile_outbound_input_reactions"),
    "SourceAuthorityVerifier": ("loopx.extensions.lark.inbox_reply", "SourceAuthorityVerifier"),
    "_message": ("loopx.extensions.lark.inbox_reply", "_message"),
    "answer_image_retry_delay": ("loopx.extensions.lark.private_delivery_discovery", "answer_image_retry_delay"),
    "private_delivery_hint": ("loopx.extensions.lark.private_delivery_discovery", "private_delivery_hint"),
    "answer_image_source_matches": ("loopx.extensions.lark.private_delivery_discovery", "answer_image_source_matches"),
    "historical_image_source": ("loopx.extensions.lark.private_delivery_discovery", "historical_image_source"),
    "load_historical_image_plan": ("loopx.extensions.lark.private_delivery_discovery", "load_historical_image_plan"),
    "private_answer_images": ("loopx.extensions.lark.private_delivery_discovery", "private_answer_images"),
    "remote_answer_image_urls_plausible": ("loopx.extensions.lark.private_delivery_discovery", "remote_answer_image_urls_plausible"),
    "Payload": ("loopx.extensions.lark.private_source_verification", "Payload"),
    "PayloadView": ("loopx.extensions.lark.private_source_verification", "PayloadView"),
    "_ensure_dict": ("loopx.extensions.lark.private_source_verification", "_ensure_dict"),
    "_mapping": ("loopx.extensions.lark.private_source_verification", "_mapping"),
    "_pc": ("loopx.extensions.lark.private_source_verification", "_pc"),
    "_str_field": ("loopx.extensions.lark.private_source_verification", "_str_field"),
    "_same_fields": ("loopx.extensions.lark.private_web_projection", "_same_fields"),
    "image_post_matches": ("loopx.extensions.lark.return_files", "image_post_matches"),
    "read_answer_images": ("loopx.extensions.lark.return_files", "read_answer_images"),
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

ANSWER_IMAGE_RETRY_SECONDS = 300
ANSWER_IMAGE_SOURCE_TIMEOUT = 5


def _bump_image_retry(path: Path, record: Payload, state: Payload, now: float) -> None:
    raw_count = state.get("retry_count")
    retry_count = (int(raw_count) if isinstance(raw_count, int) and not isinstance(raw_count, bool) else 0) + 1
    state.update(
        status="pending",
        retry_count=retry_count,
        next_check_at=now + _resolve("answer_image_retry_delay")(retry_count, base_seconds=ANSWER_IMAGE_RETRY_SECONDS),
    )
    _resolve("_pc")()._atomic_write_json(path, record)


def _mark_image_delivery_complete(path: Path, record: Payload, state: Payload) -> None:
    state.update(status="delivered")
    state.pop("attachments", None)
    state.pop("retry_count", None)
    _resolve("_pc")()._atomic_write_json(path, record)


class PrivateAnswerImageMixin:
    """Deferred answer-image verification and historical repair delivery."""

    if TYPE_CHECKING:
        root: Path
        runtime_root: Path
        cli_bin: str
        runner: CommandRunner
        reaction_feedback: bool
        core: ChatExternalConversations
        bindings: ChatConversationBindings
        _planned_repairs_stamp: tuple[bool, int | None] | None
        _planned_repairs_names: frozenset[str]

        def _inbox(
            self, record: Payload, *, observation: PayloadView | None = None, reuse_display_name: bool = False,
        ) -> Path: ...
        def _reply_runner(self, args: Sequence[str]) -> PayloadView: ...
        def _source_authority(
            self, record: Payload, profile: str, chat_id: str, message_id: str, *, expected_text: str | None = None,
        ) -> tuple[str | None, bool]: ...
        def _original_message_pair(
            self, profile: str, message_id: str, other_id: str, *, runner: CommandRunner | None = None,
        ) -> tuple[PayloadView | None, PayloadView | None]: ...
        def _resolve_binding(
            self, binding_id: str, source: PayloadView, *, include_observation: bool = False,
            session: PayloadView | None = None, session_context: PayloadView | None = None,
        ) -> Payload: ...
        def _deliver(
            self, path: Path, record: Payload, phase: str, text: str, *, inbox: Callable[[], Path],
            edit_only: bool = False, authorization_check: Callable[[], bool] | None = None,
            source_authority_verifier: SourceAuthorityVerifier | None = None,
            reply_placement: str | None = None, delivery_id: str | None = None,
            finalize_source: bool = True, image_attachments: Sequence[Payload] | None = None,
            historical_source_check: Callable[[], bool] | None = None,
        ) -> bool: ...

    def _read_answer_image_source(self, args: list[str], cwd: Path | None, _timeout: float | None) -> Payload:
        return self.runner(args, cwd, ANSWER_IMAGE_SOURCE_TIMEOUT)

    def _ensure_answer_images(
        self, path: Path, record: Payload, phase: str, origin: str,
        targets: Sequence[str | PayloadView | None], state: Payload, *,
        verification_key: str = "source_urls_verified",
        local_scope: tuple[Path, str] | None | Callable[[], tuple[Path, str] | None] = None,
        expected_digests: list[str] | None = None,
    ) -> list[Payload] | None:
        mapping_fn = _resolve("_mapping")
        str_field_fn = _resolve("_str_field")
        raw_images = state.get("attachments")
        images: list[Payload] | None = (
            [dict(item) for item in raw_images if isinstance(item, Mapping)]
            if isinstance(raw_images, list) else None
        )
        recheck = images is None or state.get(verification_key) is not True
        if recheck:
            scope = local_scope() if callable(local_scope) else local_scope
            raw_targets: list[str | dict[str, object] | None] = [
                dict(target) if isinstance(target, Mapping) else target for target in targets
            ]
            deliveries = mapping_fn(record.get("deliveries"))
            phase_delivery = mapping_fn(deliveries.get(phase))
            images = cast(
                "list[Payload]",
                _resolve("read_answer_images")(origin, raw_targets, images, phase_delivery, local_scope=scope),
            )
        if images is None:
            return None
        if expected_digests is not None and [
            hashlib.sha256(base64.b64decode(str_field_fn(pic, "data_url").split(",", 1)[1], validate=True)).hexdigest()
            for pic in images
        ] != expected_digests:
            return None
        if recheck:
            state.update(attachments=images, **{verification_key: True})
            _resolve("_pc")()._atomic_write_json(path, record)
        return images

    def _deliver_completed_answer(
        self, path: Path, record: Payload, text: str, *, inbox: Callable[[], Path],
        answer_image_plan: Sequence[str | PayloadView | None] | None = None,
    ) -> bool:
        from .private_progress import presentation_phase

        ensure_dict_fn = _resolve("_ensure_dict")
        mapping_fn = _resolve("_mapping")
        str_field_fn = _resolve("_str_field")
        same_fields_fn = _resolve("_same_fields")
        phase_name = presentation_phase(record, "terminal")
        media_phase = "answer_images." + phase_name
        deliveries = ensure_dict_fn(record, "deliveries")
        old = mapping_fn(deliveries.get(phase_name))
        event = mapping_fn(record.get("event"))
        source = mapping_fn(record.get("source"))
        if ((old.get("started") and not record.get("answer_images"))
                or event.get("chat_type") != "p2p"
                or source.get("private_human_message") is not True):
            return self._deliver(path, record, "terminal", text, inbox=inbox)
        body, remote_targets = _resolve("private_answer_images")(text)
        if not remote_targets and answer_image_plan is None:
            return self._deliver(path, record, "terminal", text, inbox=inbox)
        targets: Sequence[str | PayloadView | None] = remote_targets if answer_image_plan is None else answer_image_plan
        pc = _resolve("_pc")()

        def local_scope(session: PayloadView | None, turn: PayloadView | None) -> tuple[Path, str] | None:
            if session is None or turn is None:
                return None
            workspace = _resolve("reply_image_workspace")(dict(session), dict(turn))
            if workspace is None:
                return None
            project_ref = mapping_fn(session.get("project_context")).get("project_ref")
            current = self.core.controller.project_contexts.available()
            if any(row["project_ref"] == project_ref and row["workspace_path"] == str(workspace)
                   and row["grant"] == "workspace_write" for row in current):
                return workspace, str_field_fn(turn, "turn_id")
            return None

        def authorized() -> bool:
            request_ref = str_field_fn(record, "request_ref")
            native = self.core.read_request(request_ref)
            same_request = same_fields_fn(native, record, "binding_id", "source", "session_id", "turn_id")
            if native.get("status") != "accepted" or not same_request:
                return False
            turn = self.core.controller.store.load_turn(str_field_fn(native, "session_id"), str_field_fn(native, "turn_id"))
            session = pc.resumable_answer_image_session(self.core, native, turn)
            return session is not None and (answer_image_plan is None or (
                local_scope(session, turn) is not None
                and mapping_fn(mapping_fn(turn).get("response")).get("answer_image_plan") == list(answer_image_plan)))

        state = ensure_dict_fn(record, "answer_images")
        # Hold the source and the exact completed body fixed across retries.
        digest = hashlib.sha256(text.encode()).hexdigest()
        if state.setdefault("answer_sha256", digest) != digest:
            return False
        if answer_image_plan is not None:
            plan_digest = hashlib.sha256(json.dumps(list(answer_image_plan), sort_keys=True).encode()).hexdigest()
            if state.setdefault("image_plan_sha256", plan_digest) != plan_digest:
                return False
        if old.get("verified") is not True:
            state.setdefault("status", "pending")
            pc._atomic_write_json(path, record)
            caption = ("图片将单独核验和发送。" if answer_image_plan is not None
                       else "原图会另发；有链接的图名可打开原始来源。")
            self._deliver(path, record, "terminal", body + "\n\n" + caption, inbox=inbox, finalize_source=False)
            # Release the body worker before the pending image work.
            return False
        if state.get("status") == "delivered" and mapping_fn(deliveries.get(media_phase)).get("images_verified") is True:
            return True
        now = pc.datetime.now(timezone.utc).timestamp()
        if _resolve("private_delivery_hint")(record, now).wait:
            return False
        _bump_image_retry(path, record, state, now)
        try:
            origin = event.get("content")
            if (not isinstance(targets, Sequence) or isinstance(targets, (str, bytes))
                    or not 1 <= len(targets) <= _resolve("CHAT_IMAGE_MAX_COUNT")
                    or event.get("message_type") != "text" or not isinstance(origin, str)):
                raise ValueError("answer image source unavailable or not authorized")
            if answer_image_plan is None and not _resolve("remote_answer_image_urls_plausible")(origin, list(targets)):
                raise ValueError("answer image targets are not verifiable remote URLs")
            profile = str_field_fn(record, "profile")
            chat_id = str_field_fn(event, "chat_id")
            message_id = str_field_fn(event, "message_id")
            if not authorized() or not self._source_authority(record, profile, chat_id, message_id, expected_text=origin)[1]:
                raise ValueError("answer image source unavailable or not authorized")
            if answer_image_plan is not None and (
                    None in targets or [target for target in targets if isinstance(target, str)] != remote_targets):
                raise ValueError("the completed answer contains an unavailable image")

            def plan_scope() -> tuple[Path, str] | None:
                if answer_image_plan is None:
                    return None
                store = self.core.controller.store
                sid, tid = str_field_fn(record, "session_id"), str_field_fn(record, "turn_id")
                return local_scope(store.load_session(sid), store.load_turn(sid, tid))

            images = self._ensure_answer_images(path, record, media_phase, origin, targets, state, local_scope=plan_scope)
            if images is None:
                raise ValueError("answer images unavailable")
            if self._deliver(path, record, media_phase, "原图（按正文顺序）", inbox=inbox,
                             authorization_check=authorized, finalize_source=False, image_attachments=images):
                if self.reaction_feedback and not _resolve("_reconcile_outbound_input_reactions")(
                        project=self.runtime_root, config_path=inbox(), message_id=message_id,
                        processing=False, complete=True, before_write=authorized, runner=self._reply_runner).get("ok"):
                    return False
                _mark_image_delivery_complete(path, record, state)
                return True
        except (KeyError, ValueError, OSError, http.client.HTTPException):
            pass
        state["status"] = "unverified"
        pc._atomic_write_json(path, record)
        notice_phase = "answer_image_notice." + phase_name
        if mapping_fn(deliveries.get(notice_phase)).get("verified") is not True:
            notice = ("正文已送达，图片尚未核验送达。"
                      if answer_image_plan is not None else "正文已送达，图片尚未核验送达。有链接的图名可打开原始来源。")
            self._deliver(path, record, notice_phase, notice,
                          inbox=inbox, authorization_check=authorized, finalize_source=False)
        return False

    def _load_historical_image_plan(self, path: Path, record: Payload) -> Payload | None:
        had_state = record.get("historical_answer_images") is not None
        state = _resolve("load_historical_image_plan")(self.root, self.core, path, record)
        if state is not None and not had_state:
            _resolve("_pc")()._atomic_write_json(path, record)
        return state

    def _reconcile_historical_answer_images(self, path: Path) -> int:
        pc = _resolve("_pc")()
        mapping_fn = _resolve("_mapping")
        str_field_fn = _resolve("_str_field")
        image_post_matches_fn = _resolve("image_post_matches")
        with _resolve("exclusive_file_lock")(path, operation="deliver_private_chat_request"):
            record = pc._read_json(path)
            try:
                state = self._load_historical_image_plan(path, record)
            except (KeyError, ValueError, OSError):
                return 0
            now = pc.datetime.now(timezone.utc).timestamp()
            next_check = state.get("next_check_at") if state else None
            next_check_ts = float(next_check) if isinstance(next_check, (int, float)) else 0.0
            if not state or state.get("status") != "pending" or next_check_ts > now:
                return 0
            _bump_image_retry(path, record, state, now)
            plan = mapping_fn(state.get("plan"))
            try:
                session = _resolve("historical_image_source")(self.core, record, plan)
                source = mapping_fn(record.get("source"))
                raw_ctx = session.get("project_context") or session.get("steward_context")
                session_ctx = raw_ctx if isinstance(raw_ctx, Mapping) else None
                selected = self._resolve_binding(
                    str_field_fn(plan, "binding_id"), source,
                    include_observation=True, session=session, session_context=session_ctx,
                )
                event = mapping_fn(record.get("event"))
                observation = mapping_fn(selected.get("observation"))
                if mapping_fn(selected.get("binding")).get("transport_ref") != record.get("profile"):
                    return 0
                profile = str_field_fn(record, "profile")
                message_id = str_field_fn(event, "message_id")
                chat_id = str_field_fn(event, "chat_id")
                plan_message_id = str_field_fn(plan, "message_id")
                terminal_text = str_field_fn(mapping_fn(mapping_fn(record.get("deliveries")).get("terminal")), "text")
                bot_ids = (str_field_fn(observation, "bot_app_id"), str_field_fn(observation, "bot_open_id"))

                def original_pair_matches() -> bool:
                    source_msg, reply_msg = self._original_message_pair(
                        profile, message_id, plan_message_id, runner=self._read_answer_image_source,
                    )
                    return _resolve("answer_image_source_matches")(source_msg, event) and image_post_matches_fn(
                        reply_msg, chat_id, terminal_text, (), bot_ids=bot_ids,
                    )

                if not original_pair_matches():
                    return 0
                phase = "answer_images.historical"
                raw_snapshots = plan.get("captured_images")
                targets: Sequence[str | PayloadView | None]
                if raw_snapshots is None:
                    raw_images = plan.get("images")
                    if not isinstance(raw_images, list):
                        return 0
                    images = [mapping_fn(item) for item in raw_images]
                    targets = [str_field_fn(item, "url") for item in images]
                    local_scope = None
                    verification_key = "source_urls_verified"
                else:
                    if not isinstance(raw_snapshots, list):
                        return 0
                    # The operator stages the exact Turn's snapshots in this private host
                    # directory. Paths from the project and model text are never opened here.
                    images = [mapping_fn(item) for item in raw_snapshots]
                    targets = images
                    local_scope = (self.root / "historical-answer-images", str_field_fn(plan, "turn_id"))
                    verification_key = "captured_images_verified"
                attachments = self._ensure_answer_images(
                    path, record, phase, str_field_fn(event, "content"), targets, state,
                    verification_key=verification_key, local_scope=local_scope,
                    expected_digests=[str_field_fn(item, "sha256") for item in images],
                )
                if attachments is None:
                    return 0

                def authorized() -> bool:
                    try:
                        return (selected["binding"] in self.bindings.read()["bindings"]
                                and bool(_resolve("historical_image_source")(self.core, record, plan)))
                    except (KeyError, OSError, ValueError):
                        return False

                if not self._deliver(path, record, phase, "原图（按原文顺序）",
                                     inbox=lambda: self._inbox(record, observation=observation),
                                     authorization_check=authorized, historical_source_check=original_pair_matches,
                                     finalize_source=False, reply_placement="chat_root", image_attachments=attachments):
                    return 0
                media = mapping_fn(mapping_fn(record.get("deliveries")).get(phase))
                sent_ref = str_field_fn(mapping_fn(media.get("attempt")), "message_ref")
                output = _resolve("call")(self.runner, _resolve("lark_args")(cli_bin=self.cli_bin, profile=profile, tail=[
                    "im", "+messages-mget", "--message-ids", sent_ref, "--as", "bot", "--no-reactions", "--format", "json",
                ]))
                sent = _resolve("_message")(_resolve("json_payload")(output), sent_ref) if output.get("returncode") == 0 else None
                raw_keys = media.get("image_keys")
                keys = tuple(str(k) for k in raw_keys) if isinstance(raw_keys, list) else ()
                if not image_post_matches_fn(sent, chat_id, str_field_fn(media, "text"), keys, bot_ids=bot_ids):
                    return 0
            except (KeyError, ValueError, OSError, http.client.HTTPException):
                return 0
            _mark_image_delivery_complete(path, record, state)
            return 1

    def _planned_historical_repairs(self) -> frozenset[str]:
        repairs_dir = self.root / "historical-answer-images"
        try:
            stamp: tuple[bool, int | None] = (True, repairs_dir.stat().st_mtime_ns)
        except OSError:
            stamp = (False, None)
        if stamp == getattr(self, "_planned_repairs_stamp", None):
            cached = getattr(self, "_planned_repairs_names", None)
            if isinstance(cached, frozenset):
                return cached
        if not stamp[0]:
            names: frozenset[str] = frozenset()
        else:
            names = frozenset(item.name for item in repairs_dir.glob("*.json"))
            try:
                stamp = (True, repairs_dir.stat().st_mtime_ns)
            except OSError:
                stamp = (False, None)
                names = frozenset()
        self._planned_repairs_stamp = stamp
        self._planned_repairs_names = names
        return names
