"""Private context consumption; never creates or reprioritizes Todos."""

import json
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..agent_registry import registered_agent_ids_for_goal
from ..control_plane.collaboration.inbox import acknowledge
from ..control_plane.projects.registry_codec import load_project_registry
from ..control_plane.collaboration.peers import InboxReadResponseAmbiguous
from ..file_lock import lock_timeout_error_fields
from ..presentation.answer_instruction import collaboration_answer_instruction

if TYPE_CHECKING:
    from ..control_plane.turn_driver.session_context import InboxDelivery


_MAX_MANAGER_INBOX_JSON_BYTES = 128_000

_ACTION_OPTION_RULES: tuple[tuple[str, str, frozenset[str], bool], ...] = (
    ("peer_agent_id", "--peer-agent-id", frozenset({"request", "control"}), False),
    ("require_host_route", "--require-host-route", frozenset({"request"}), True),
    ("peer_thread_link", "--peer-thread-link", frozenset({"request"}), False),
    ("peer_host_surface", "--peer-host-surface", frozenset({"request"}), False),
    ("brief_file", "--brief-file", frozenset({"request"}), False),
    ("parent_request_id", "--parent-request-id", frozenset({"request"}), False),
    ("operation_id", "--operation-id", frozenset({"request", "control"}), False),
    ("decision", "--decision", frozenset({"acknowledge"}), False),
    ("reason", "--reason", frozenset({"acknowledge"}), False),
    ("reply_text", "--reply-text", frozenset({"report"}), False),
    ("phase", "--phase", frozenset({"report"}), False),
    ("related_todo_id", "--related-todo-id", frozenset({"link"}), True),
    ("evidence_id", "--evidence-id", frozenset({"link"}), True),
    (
        "channel_id",
        "--channel-id",
        frozenset({
            "configure-read-scope",
            "configure-delivery-scope",
            "configure-ssh-read-scope",
            "grant-delivery-target",
            "revoke-delivery-target",
        }),
        False,
    ),
    ("ssh_host", "--ssh-host", frozenset({"configure-ssh-read-scope"}), False),
    (
        "read_goal_id",
        "--read-goal-id",
        frozenset({"configure-read-scope", "configure-ssh-read-scope"}),
        True,
    ),
    ("offset", "--offset", frozenset({"status", "reconciliation"}), False),
    ("limit", "--limit", frozenset({"status", "reconciliation"}), False),
    (
        "request_id",
        "--request-id",
        frozenset({
            "read",
            "acknowledge-return",
            "acknowledge",
            "link",
            "report",
            "status",
            "reconciliation",
            "control",
        }),
        False,
    ),
)

_NON_EMPTY_IDENTIFIER_FLAGS: tuple[tuple[str, str], ...] = (
    ("goal_id", "--goal-id"),
    ("agent_id", "--agent-id"),
    ("peer_agent_id", "--peer-agent-id"),
    ("goal_instance_id", "--goal-instance-id"),
    ("request_id", "--request-id"),
    ("operation_id", "--operation-id"),
    ("parent_request_id", "--parent-request-id"),
    ("request_digest", "--request-digest"),
    ("channel_id", "--channel-id"),
    ("ssh_host", "--ssh-host"),
    ("sender_id", "--sender-id"),
    ("confirm_read", "--confirm-read"),
    ("update_id", "--update-id"),
    ("result_key", "--result-key"),
    ("read_token", "--read-token"),
    ("turn_instance_id", "--turn-instance-id"),
    ("cursor", "--cursor"),
    ("operation_cursor", "--operation-cursor"),
    ("peer_thread_link", "--peer-thread-link"),
    ("chat_url", "--chat-url"),
)

_NON_EMPTY_LIST_FLAGS: tuple[tuple[str, str], ...] = (
    ("read_goal_id", "--read-goal-id"),
    ("related_todo_id", "--related-todo-id"),
    ("evidence_id", "--evidence-id"),
    ("attachment_ref", "--attachment-ref"),
)

_READ_ONLY_ACTIONS = frozenset({"read", "status", "reconciliation"})


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_non_empty_text(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip() or _has_control_chars(value):
        raise ValueError(f"{flag} must be a non-empty value without control characters")
    return value


def _expand_user_path(raw_path: object, *, flag: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip() or _has_control_chars(raw_path):
        raise ValueError(f"{flag} must be a non-empty path without control characters")
    try:
        return Path(raw_path).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} contains an unexpandable home directory") from exc


def _validate_directory_option(raw_path: object, *, flag: str) -> str | None:
    if raw_path is None:
        return None
    expanded = _expand_user_path(raw_path, flag=flag)
    try:
        st = os.lstat(expanded)
    except FileNotFoundError:
        for ancestor in expanded.parents:
            try:
                anc_st = os.lstat(ancestor)
            except FileNotFoundError:
                continue
            except NotADirectoryError as exc:
                raise ValueError(f"{flag} parent path must be a directory") from exc
            except OSError as exc:
                raise ValueError(f"{flag} cannot be accessed") from exc
            if stat.S_ISLNK(anc_st.st_mode):
                try:
                    target_st = os.stat(ancestor)
                except FileNotFoundError as exc:
                    raise ValueError(f"{flag} parent path is a broken symlink") from exc
                except OSError as exc:
                    raise ValueError(f"{flag} cannot be accessed") from exc
                if not stat.S_ISDIR(target_st.st_mode):
                    raise ValueError(f"{flag} parent path must be a directory")
            elif not stat.S_ISDIR(anc_st.st_mode):
                raise ValueError(f"{flag} parent path must be a directory")
            break
        return str(expanded)
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} cannot be accessed") from exc

    if stat.S_ISLNK(st.st_mode):
        try:
            target_st = os.stat(expanded)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} is a broken symlink") from exc
        except OSError as exc:
            raise ValueError(f"{flag} cannot be accessed") from exc
        if not stat.S_ISDIR(target_st.st_mode):
            raise ValueError(f"{flag} must be a directory")
    elif not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"{flag} must be a directory")
    return str(expanded)


def _load_bounded_json_object(
    raw_path: object,
    *,
    flag: str,
    size_error: str,
    non_object_error: str,
    max_bytes: int = _MAX_MANAGER_INBOX_JSON_BYTES,
) -> dict[str, Any]:
    expanded = _expand_user_path(raw_path, flag=flag)
    try:
        st = os.lstat(expanded)
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} does not exist") from exc
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} cannot be accessed") from exc

    if stat.S_ISLNK(st.st_mode):
        try:
            target_st = os.stat(expanded)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} is a broken symlink") from exc
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} parent path must be a directory") from exc
        except OSError as exc:
            raise ValueError(f"{flag} cannot be accessed") from exc
        if not stat.S_ISREG(target_st.st_mode):
            raise ValueError(f"{flag} must be a regular file")
    elif not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{flag} must be a regular file")

    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(expanded, open_flags)
    except OSError as exc:
        raise ValueError(f"{flag} cannot be read") from exc
    try:
        fd_stat = os.fstat(fd)
        if not stat.S_ISREG(fd_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(max_bytes + 1)
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError(f"{flag} cannot be read") from exc
    finally:
        if fd >= 0:
            os.close(fd)

    if len(raw) > max_bytes:
        raise ValueError(size_error)
    try:
        parsed = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{flag} must contain valid UTF-8 JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError(non_object_error)
    return parsed


def _public_safe_os_error(exc: OSError) -> str:
    if exc.filename is not None or exc.filename2 is not None:
        return exc.strerror or "filesystem operation failed"
    return str(exc) or "filesystem operation failed"


def _validate_manager_inbox_inputs(args: Any) -> tuple[str | None, str | None]:
    action = args.manager_inbox_action
    for attr, flag, allowed, truthy_only in _ACTION_OPTION_RULES:
        value = getattr(args, attr, None)
        present = bool(value) if truthy_only else value is not None
        if present and action not in allowed:
            raise ValueError(f"{flag} is not supported for manager-inbox {action}")
    if getattr(args, "execute", False) and action in _READ_ONLY_ACTIONS:
        raise ValueError(f"--execute is not supported for manager-inbox {action}")
    for attr, flag in _NON_EMPTY_IDENTIFIER_FLAGS:
        value = getattr(args, attr, None)
        if value is not None:
            _validate_non_empty_text(value, flag=flag)
    for attr, flag in _NON_EMPTY_LIST_FLAGS:
        values = getattr(args, attr, None)
        if values:
            for item in values:
                _validate_non_empty_text(item, flag=flag)
    request_revision = getattr(args, "request_revision", None)
    if request_revision is not None and (isinstance(request_revision, bool) or request_revision <= 0):
        raise ValueError("--request-revision must be positive")
    context_directory = _validate_directory_option(
        getattr(args, "codex_context_dir", None), flag="--codex-context-dir",
    )
    context_root = _validate_directory_option(
        getattr(args, "codex_context_root", None), flag="--codex-context-root",
    )
    return context_directory, context_root


class ManagerInboxCommandError(ValueError):
    """Typed refusal whose recovery details must remain visible to the caller."""

    def __init__(self, message: str, *, error_code: str, **details: object) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = details


def _same_goal_peer_refusal(
    goal_id: str, sender_agent_id: str, peer_agent_id: str,
) -> ManagerInboxCommandError:
    return ManagerInboxCommandError(
        "peer requests require both Agents to be registered to the same Goal; "
        "no request was recorded",
        error_code="peer_request_same_goal_required",
        host_delivery={"status": "not_attempted"},
        goal_id=goal_id,
        sender_agent_id=sender_agent_id,
        peer_agent_id=peer_agent_id,
        recommended_action=(
            "Resolve the peer's exact Codex task link with resolve-agent-thread. "
            "If it is bound to another Goal, use an authorized host task-message tool "
            "and require its submission receipt; the receiver may consume the message "
            "on its next Turn. Do not register either Agent to another Goal solely to "
            "send a message."
        ),
    )


def _confirms_foreign_peer_link(
    registry_path: Path,
    *,
    goal_id: str,
    peer_agent_id: str,
    thread_link: str,
    host_surface: str | None,
) -> bool:
    from ..thread_agent_binding import (
        ANTIGRAVITY_THREAD_HOST_SURFACES,
        CODEX_THREAD_HOST_SURFACES,
        ThreadBindingRequestError,
        resolve_registry_thread_agent_binding,
    )

    # Route selection compares the raw surface. Binding lookup normalizes it.
    if host_surface is not None and host_surface not in (
        CODEX_THREAD_HOST_SURFACES | ANTIGRAVITY_THREAD_HOST_SURFACES
    ):
        return False
    try:
        binding = resolve_registry_thread_agent_binding(
            registry_path=registry_path,
            thread_link=thread_link,
            host_surface=host_surface,
        )
    except ThreadBindingRequestError:
        return False
    return (
        binding["status"] == "bound"
        and binding["goal_id"] != goal_id
        and binding["agent_id"] == peer_agent_id
    )


def _share_item_guidance(result: dict) -> dict:
    items = result.get("items")
    shared = {}
    if isinstance(items, list) and len(items) > 1 and all(isinstance(item, dict) for item in items):
        for key in ("instruction", "next_action"):
            text = items[0].get(key)
            if isinstance(text, str) and text and all(item.get(key) == text for item in items[1:]):
                shared[key] = text
        # Share a parent only within its sibling page. Preserve JSON types
        # (including true vs 1), revisions and every child-specific field.
        parent = items[0].get("parent_request_id")
        siblings = isinstance(parent, str) and parent and all(item.get("parent_request_id") == parent for item in items)
        for key in ("receiver_followthrough", "inherited_context"):
            if key == "inherited_context" and not siblings:
                continue
            value = items[0].get(key)
            if isinstance(value, dict) and value:
                encoded = json.dumps(value, ensure_ascii=False)
                if all(json.dumps(item.get(key), ensure_ascii=False) == encoded for item in items[1:]):
                    shared[key] = value

    if shared and "shared_item_guidance" not in result:
        return {
            "shared_item_guidance": shared,
            **result,
            "items": [{key: value for key, value in item.items() if key not in shared} for item in items],
        }
    return result


def _render_read_markdown(result: dict) -> str:
    lines = ["# Manager Inbox"]
    if result.get("shared_item_guidance"):
        lines.append("Apply the exact fields in `shared_item_guidance` to every item on this page.")
    body = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    return "\n\n".join(lines) + "\n\n```json\n" + body + "\n```"


def _markdown_with_first_page(opening: dict, *, path: Path, reader: Path, reader_argv: list[str],
                              limit: int) -> str:
    """Budget the digest-bound page and its Markdown wrapper together."""
    from ..control_plane.turn_driver.decision_capture import read_context_capture_file
    from .quota_context_reader import _capture_page

    candidate = {**opening, "first_page": {}, "instruction": (
        "Start with first_page and follow its next_command. " + opening["instruction"])}
    framing = len((_render_read_markdown(candidate) + os.linesep).encode("utf-8")) - len(b"{}")
    if framing < limit:
        try:
            _, raw, _ = read_context_capture_file(str(path), opening["sha256"], private=True)
            candidate["first_page"] = _capture_page(path, raw, opening["sha256"], offset=0, size=limit,
                output_limit=limit - framing, instruction=False, next_page_bytes=limit,
                next_page_output_bytes=limit, reference_file=reader, reader_argv=reader_argv, compact_reader=True)
        except (OSError, ValueError):
            pass
        else:
            return _render_read_markdown(candidate)
    return _render_read_markdown(opening)


def _read_markdown(
    result: dict,
    *,
    runtime_root: Path,
    max_inline_output_bytes: int | None = None,
    cursors_followed: bool = False,
    bulk_context_reader: bool | None = None,
    prepare_context: "InboxDelivery | None" = None,
) -> tuple[str, bool]:
    """Deliver the already-recorded scoped read without repeating its effects."""
    from ..control_plane.turn_driver.native_context_profile import (
        NATIVE_CONTEXT_OUTPUT_ENV, NATIVE_CONTEXT_OUTPUT_GUIDANCE,
        NATIVE_INBOX_MARKDOWN_OUTPUT_BYTES,
        native_context_page_budget,
    )

    limit = NATIVE_INBOX_MARKDOWN_OUTPUT_BYTES
    page_bytes, output_bytes = native_context_page_budget()
    # The Chat Core process did not start in the worker shell. Only a
    # qualified local reader may supply the missing native declaration.
    declared = os.environ.get(NATIVE_CONTEXT_OUTPUT_ENV)
    if bulk_context_reader is False or (declared != str(output_bytes) and not (declared is None and bulk_context_reader)):
        page_bytes = output_bytes = limit

    view = ({"pages": [_share_item_guidance(page) for page in result["pages"]]}
            if cursors_followed and "pages" in result else _share_item_guidance(result))
    body = _render_read_markdown(view)
    size = len((body + os.linesep).encode("utf-8"))
    inline_limit = limit if max_inline_output_bytes is None else max_inline_output_bytes
    if size <= min(inline_limit, output_bytes):
        return body, True

    from ..command_invocation import current_loopx_cli_argv
    from ..control_plane.effect_runtime import MAX_REQUEST_BYTES
    from ..control_plane.turn_driver.decision_capture import (
        CONTEXT_CAPTURE_CODE_MODE_GUIDANCE,
        context_capture_read_command,
        private_capture_supported,
        write_context_read_reference,
    )
    from .context_machine import capture_context_recovery

    if size <= MAX_REQUEST_BYTES:
        prepared = prepare_context(view, output_bytes) if prepare_context and cursors_followed else None
        if prepared is None:
            reference = capture_context_recovery(view, runtime_root=runtime_root, index_and_select=False)
        else:
            reference, delta = prepared
            if delta is not None:
                compact = _render_read_markdown(delta)
                compact_bytes = len((compact + os.linesep).encode("utf-8"))
                if compact_bytes <= min(inline_limit, output_bytes):
                    return compact, True
                # A progressive view and its source are both immutable. Never
                # publish a paged comparison over the new file baseline.
                if compact_bytes < size:
                    from ..control_plane.turn_driver.decision_capture import capture_context_projection

                    try:
                        reference = capture_context_projection(delta, directory=Path(reference["path"]).parent,
                            filename="delivery.json", max_page_output_bytes=output_bytes)
                    except (OSError, ValueError):
                        pass  # Read the exact current snapshot instead.
        if reference.get("available") is not False:
            path = Path(reference["path"])
            digest = reference["sha256"]
            reader_argv = current_loopx_cli_argv()
            direct_command = context_capture_read_command(path, digest,
                page_bytes=page_bytes, max_page_output_bytes=output_bytes, reader_argv=reader_argv)
            opening = {"ok": True, "read_complete": False, "sha256": digest, "command": direct_command,
                "instruction": "The command field reads this exact Inbox page from offset zero. Do not call manager-inbox read again for it. "
                    "Follow next_command through eof in UTF-8 byte-offset order. Compare each reported digest with "
                    "this opening's SHA-256. Check each "
                    "page's content length against its offsets, and complete coverage through total_bytes. "
                    "If output is missing or truncated, reread that range of the same capture with smaller "
                    "--page-bytes and --max-page-output-bytes. "
                    + (NATIVE_CONTEXT_OUTPUT_GUIDANCE if output_bytes > limit else "")
                    + CONTEXT_CAPTURE_CODE_MODE_GUIDANCE
                    + "Apply any shared_item_guidance to the items on its own page. "
                    + ("The host already followed the Inbox cursors. " if cursors_followed else
                       "After the page is complete, follow its next_cursor, operation_handoff_next_cursor, peer_returns.next_cursor, or native_child_results.next_cursor with the original Inbox command. ")
                    + "A captured page is not request adoption, result consumption or completion."}
            if private_capture_supported():
                try:
                    reader = write_context_read_reference(path, digest)
                except (OSError, ValueError):
                    reader = None
                if reader is not None:
                    short_command = context_capture_read_command(path, digest, reference_file=reader,
                        page_bytes=page_bytes, max_page_output_bytes=output_bytes, reader_argv=reader_argv)
                    short_view = {**opening, "command": short_command,
                        "recovery_command": direct_command,
                        "instruction": opening["instruction"] + " If the reader reference is unavailable or the "
                            "digest differs, restart this same capture "
                            "with recovery_command."}
                    short_opening = (_markdown_with_first_page(short_view, path=path, reader=reader,
                        reader_argv=reader_argv, limit=limit) if output_bytes == limit else _render_read_markdown(short_view))
                    if len((short_opening + os.linesep).encode("utf-8")) <= limit:
                        return short_opening, True
            direct_opening = _render_read_markdown(opening)
            if len((direct_opening + os.linesep).encode("utf-8")) <= limit:
                return direct_opening, True

    return _render_read_markdown({"ok": False, "read_complete": False,
        "error": "The Inbox page could not be published within the reader limits.",
        "instruction": "This read may already have recorded request or result delivery receipts. Keep the same "
            "scope and cursor; this is not an empty Inbox. Inspect existing receipts before retrying this read "
            "after repairing private capture storage. Use the JSON view only in a tool that can retain its full "
            "output. Do not rerun the Turn guard or skip to another cursor."}), False


def register_manager_inbox(subparsers, add_format):
    parser = subparsers.add_parser(
        "manager-inbox",
        help="Read context handed to an Agent and record its replan decision.",
    )
    add_format(parser)
    parser.add_argument(
        "manager_inbox_action",
        choices=(
            "read",
            "request",
            "acknowledge-return",
            "acknowledge",
            "link",
            "report",
            "status",
            "reconciliation",
            "control",
            "configure-read-scope",
            "configure-delivery-scope",
            "configure-ssh-read-scope",
            "grant-delivery-target",
            "revoke-delivery-target",
            "original-conversation",
        ),
    )
    parser.add_argument("--peer-agent-id", help="For request: a registered peer of the same Goal.")
    parser.add_argument("--conversation-operation", choices=("discover", "request", "control"),
                        help="For original-conversation: discover an explicit recipient, request help, or control the retained request.")
    parser.add_argument("--conversation-file", help="For original-conversation: bounded JSON parameters; source identity comes from --goal-id/--agent-id.")
    parser.add_argument("--chat-url", help="For original-conversation: intended local Chat service URL (default http://127.0.0.1:8767).")
    parser.add_argument(
        "--require-host-route", action="store_true",
        help="For request: require an observed exact host task before recording a peer request.",
    )
    parser.add_argument(
        "--peer-thread-link",
        help="For request: select the peer's canonical Codex task link when bindings are ambiguous.",
    )
    parser.add_argument(
        "--peer-host-surface",
        help="For request: narrow a task link to one bound host surface.",
    )
    parser.add_argument("--operation-id", help="For request: stable retry identity; use a new id for another review round.")
    parser.add_argument("--brief-file", help="For request: collaboration_brief_v0 JSON file.")
    parser.add_argument("--parent-request-id", help="For request: an inbox request received by the sender.")
    parser.add_argument("--goal-id")
    parser.add_argument("--goal-instance-id", help="Exact source Goal instance for request control or original-conversation.")
    parser.add_argument("--control-operation", choices=("inspect", "revise", "cancel", "recover"),
                        help="For control: inspect, correct, cancel or recover this original request.")
    parser.add_argument("--control-file", help="For control: bounded JSON operation parameters; no source or effect facts.")
    parser.add_argument("--request-revision", type=int, help="For acknowledge/report: the supplied request revision; omitted means original revision 1.")
    parser.add_argument("--request-digest", help="For acknowledge: the supplied request revision digest.")
    parser.add_argument("--agent-id", help="Agent identity; for delivery grants, omit to cover all current/future Agents in --goal-id.")
    parser.add_argument("--channel-id")
    parser.add_argument("--ssh-host")
    parser.add_argument("--read-goal-id", action="append", default=[])
    parser.add_argument("--read-goal-scope", choices=("all_registered", "selected"),
                        help="Read scope only: all current/future registered Goals, or explicit --read-goal-id entries.")
    parser.add_argument("--local-delivery-scope", choices=("all_registered", "selected"))
    parser.add_argument("--sender-id", help="For configuring a new delivery source: its independently verified sender.")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--request-id", help="For read: inspect this exact current or concluded request instead of the pending inbox.")
    parser.add_argument("--confirm-read", help="Confirm the last complete attention read for this native Turn.")
    parser.add_argument("--attention-only", action="store_true",
                        help="For read: page through incoming briefs, summaries of partial conclusions and open sent requests.")
    parser.add_argument(
        "--phase", choices=("decision", "conclusion"), default=None
    )
    parser.add_argument("--reply-text")
    parser.add_argument("--remaining-work", help="For report: accepted work still owed after this partial conclusion; pair with --resume-when. No Todo or execution is created.")
    parser.add_argument("--resume-when", help="For report: concrete continuation condition for --remaining-work; descriptive only, not a scheduler rule.")
    parser.add_argument("--attachment-ref", action="append", default=[],
                        help="For report: explicit relative file in the registered Goal workspace; bound-owner App only, at most four files.")
    parser.add_argument("--update-id", help="For report: stable identity for a later conclusion; retry the same id and text.")
    parser.add_argument("--result-key", help="For acknowledge-return: the exact peer result read; defaults to the initial conclusion.")
    parser.add_argument("--read-token", help="For acknowledge-return: the read_token supplied with the peer result, if present.")
    parser.add_argument("--turn-instance-id", help=(
        "For read: restrict a verified native read to this Turn. For acknowledge-return: identify the "
        "work Turn that already received the peer result."))
    native_location = parser.add_mutually_exclusive_group()
    native_location.add_argument("--codex-context-dir", help="For read: native session directory supplied by the guard.")
    native_location.add_argument("--codex-context-root", help="For read: native session root supplied by the guard.")
    parser.add_argument("--disposition", choices=("accepted", "deferred", "rejected"),
                        help="For acknowledge-return: whether this Turn used, deferred, or rejected the peer result.")
    parser.add_argument("--related-todo-id", action="append", default=[])
    parser.add_argument("--evidence-id", action="append", default=[])
    parser.add_argument("--escalate-after-seconds", type=int, help="For reconciliation: flag cases at or beyond this age in seconds.")
    parser.add_argument(
        "--max-inline-output-bytes",
        type=int,
        help="For Markdown read: verified per-call tool output budget for an inline page. "
             "The host's native declaration also limits it.",
    )
    parser.add_argument("--offset", type=int, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--cursor", help="For read: continue with a request, peer result or native child result cursor.")
    parser.add_argument("--operation-cursor", help="For read: continue the independent original-operation page.")
    parser.add_argument("--decision", choices=("adopt", "defer", "reject", "no_change"))
    parser.add_argument("--reason")


def _read_guidance(result: dict, *, exact: bool) -> None:
    result["instruction"] += " " + collaboration_answer_instruction()
    if not exact:
        result["followthrough"] += (
            " CLI: record assessment with manager-inbox acknowledge; optionally associate existing work "
            "with manager-inbox link. Return audience-ready results with manager-inbox report "
            "--phase conclusion --reply-text; use --phase decision for meaningful interim news."
        )
    if any(item.get("request_revision") is not None for item in result.get("items", [])):
        result["followthrough"] += (
            " When request_revision is supplied, acknowledge with --request-revision and --request-digest, "
            "and report with --request-revision. Omitted revision stays bound to original revision 1."
        )


def _native_opening(args, registry_path, runtime_root, *, session, confirmation, **read_scope):
    """Read a verified native Turn through the same complete Inbox view as managed work."""
    from ..control_plane.collaboration.goal_instance_scope import collaboration_goal_scope
    from ..capabilities.manager_context.inbox_delivery import InboxOpening, confirm_read, read_pages
    from ..control_plane.collaboration.peers import read_inbox
    from .context_machine import capture_context_recovery

    goal, agent = args.goal_id, args.agent_id
    with collaboration_goal_scope(registry_path, goal_id=goal, agents=(agent,)) as scope:
        instance = scope.goal.get("goal_instance_id")
        reference = scope.current_goal_ref
        if confirmation is not None:
            confirm_read(runtime_root, session=session, goal_instance_id=instance, goal_id=goal,
                         agent_id=agent, turn=args.turn_instance_id, token=confirmation)
            return {"ok": True, "read_confirmed": True}
    pages = read_pages(
        read_inbox, root=runtime_root, registry=registry_path, goal_id=goal, agent_id=agent, attention_only=True,
        workspace=Path.cwd(), caller_goal_ref=reference, **read_scope,
    )
    opening = InboxOpening(session)
    view = opening.opening(pages, runtime_root=runtime_root, capture=capture_context_recovery,
        actor={"goal_id": goal, "agent_id": agent, "goal_instance_id": instance, "session_id": session},
        turn=args.turn_instance_id)
    for page in view:
        if "instruction" not in page or "followthrough" not in page:
            continue
        _read_guidance(page, exact=False)
    if opening.read_confirmation or "previously_read" in view[0] or len(view) > 1:
        view[0]["read_guidance"] = (
            "All cursors were followed. Read new and changed messages and reconcile outstanding work. "
            "For previously_read use select_command with index_pointer, then select the full current row "
            "before acting. Reading never adopts a request or consumes a result. "
            "Only after reading through the last page, repeat the original manager-inbox read command with --confirm-read "
            "<read_confirmation> if supplied. Omit when unsure."
        )
    return view[0] if len(view) == 1 else {"pages": view, "ok": True}


def handle_manager_inbox(args, registry_path, runtime_root):
    fmt = getattr(args, "subcommand_format", None) or getattr(args, "format", None)
    session = None
    max_inline_output_bytes = None
    try:
        context_directory = getattr(args, "codex_context_dir", None)
        context_root = getattr(args, "codex_context_root", None)
        if args.manager_inbox_action != "read" and (context_directory is not None or context_root is not None):
            raise ValueError("Codex context location is only supported for read")
        context_directory, context_root = _validate_manager_inbox_inputs(args)
        remainder = getattr(args, "remaining_work", None)
        resume = getattr(args, "resume_when", None)
        attention_only = getattr(args, "attention_only", False)
        confirmation = getattr(args, "confirm_read", None)
        opening = (args.manager_inbox_action == "read" and fmt == "markdown" and attention_only
                   and getattr(args, "turn_instance_id", None) and getattr(args, "request_id", None) is None
                   and getattr(args, "cursor", None) is None and getattr(args, "operation_cursor", None) is None)
        if confirmation is not None and not opening:
            raise ValueError("--confirm-read requires the original native Markdown attention command")
        max_inline_output_bytes = getattr(args, "max_inline_output_bytes", None)
        if max_inline_output_bytes is not None:
            if args.manager_inbox_action != "read" or fmt != "markdown":
                raise ValueError("--max-inline-output-bytes requires a Markdown read")
            if max_inline_output_bytes <= 0:
                raise ValueError("--max-inline-output-bytes must be positive")
        if getattr(args, "escalate_after_seconds", None) is not None and args.manager_inbox_action != "reconciliation":
            raise ValueError("--escalate-after-seconds requires reconciliation")
        if attention_only and (args.manager_inbox_action != "read" or getattr(args, "request_id", None) is not None):
            raise ValueError("--attention-only requires read without --request-id")
        if remainder is not None or resume is not None:
            if args.manager_inbox_action != "report" or remainder is None or resume is None:
                raise ValueError("--remaining-work and --resume-when require report and each other")
        if args.manager_inbox_action == "original-conversation":
            from ..control_plane.collaboration.peers import original_conversation_request
            if not args.conversation_operation or getattr(args, "conversation_file", None) is None:
                raise ValueError("--conversation-operation and --conversation-file are required")
            caller_goal_ref = None
            if args.goal_instance_id is not None:
                from ..control_plane.goals.goal_ref_validation import exact_goal_ref
                if not args.goal_id:
                    raise ValueError("--goal-instance-id requires --goal-id")
                caller_goal_ref = exact_goal_ref(args.goal_id, args.goal_instance_id)
            parameters = _load_bounded_json_object(
                args.conversation_file,
                flag="--conversation-file",
                size_error="original conversation parameters are too large",
                non_object_error="conversation parameters cannot assert source identity or routing",
            )
            if any(key in parameters for key in ("operation", "requester", "coordination_runtime_root")):
                raise ValueError("conversation parameters cannot assert source identity or routing")
            result = original_conversation_request(runtime_root, registry_path, args.goal_id, args.agent_id,
                operation=args.conversation_operation, parameters=parameters, caller_goal_ref=caller_goal_ref,
                **({"chat_url": args.chat_url} if getattr(args, "chat_url", None) is not None else {}))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if any(getattr(args, key, None) is not None for key in ("conversation_operation", "conversation_file", "chat_url")):
            raise ValueError("original conversation options require manager-inbox original-conversation")
        if getattr(args, "read_goal_scope", None) is not None and args.manager_inbox_action != "configure-read-scope":
            raise ValueError("--read-goal-scope is only supported for configure-read-scope")
        if args.manager_inbox_action != "control" and any(getattr(args, key, None) is not None for key in ("control_operation", "control_file", "goal_instance_id")):
            raise ValueError("request control routing flags require the control action")
        if getattr(args, "request_revision", None) is not None and args.manager_inbox_action not in {"acknowledge", "report"}:
            raise ValueError("--request-revision is only supported for acknowledge/report")
        if getattr(args, "request_digest", None) is not None and args.manager_inbox_action != "acknowledge":
            raise ValueError("--request-digest is only supported for acknowledge")
        if args.manager_inbox_action == "control":
            from ..control_plane.collaboration.request_amendment import control_request
            from ..control_plane.goals.goal_ref_validation import exact_goal_ref

            if not args.goal_instance_id or not args.request_id or not args.control_operation:
                raise ValueError("control requires --goal-instance-id, --request-id and --control-operation")
            receiver = args.peer_agent_id or args.agent_id
            if not receiver:
                raise ValueError("control requires the original receiver in --peer-agent-id")
            parameters = {}
            if getattr(args, "control_file", None) is not None:
                parameters = _load_bounded_json_object(
                    args.control_file,
                    flag="--control-file",
                    size_error="request control parameters are too large",
                    non_object_error="control parameters must be an object; use --operation-id for retry identity",
                )
                if "operation_id" in parameters:
                    raise ValueError("control parameters must be an object; use --operation-id for retry identity")
            if args.control_operation in {"revise", "cancel"}:
                parameters["operation_id"] = args.operation_id

            result = control_request(registry_path=registry_path, runtime_root=runtime_root,
                goal_ref=exact_goal_ref(args.goal_id, args.goal_instance_id), receiver_agent_id=receiver,
                request_id=args.request_id, actor_agent_id=args.agent_id, operation=args.control_operation,
                parameters=parameters, execute=args.execute)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 1
        local_delivery_scope = getattr(args, "local_delivery_scope", None)
        sender_id = getattr(args, "sender_id", None)
        if args.manager_inbox_action != "configure-delivery-scope" and (local_delivery_scope is not None or sender_id is not None):
            raise ValueError("--local-delivery-scope and --sender-id are only supported for configure-delivery-scope")
        if args.manager_inbox_action == "configure-delivery-scope":
            from ..capabilities.manager_context import configure_delivery_scope

            result = configure_delivery_scope(runtime_root, channel=args.channel_id or "",
                local_delivery_scope=local_delivery_scope or "", sender_id=sender_id,
                execute=args.execute)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if getattr(args, "update_id", None) is not None and args.manager_inbox_action != "report":
            raise ValueError("--update-id is only supported for report")
        if getattr(args, "attachment_ref", None) and args.manager_inbox_action != "report":
            raise ValueError("--attachment-ref is only supported for report")
        if getattr(args, "result_key", None) is not None and args.manager_inbox_action != "acknowledge-return":
            raise ValueError("--result-key is only supported for acknowledge-return")
        if getattr(args, "read_token", None) is not None and args.manager_inbox_action != "acknowledge-return":
            raise ValueError("--read-token is only supported for acknowledge-return")
        if getattr(args, "turn_instance_id", None) is not None and args.manager_inbox_action not in {"read", "acknowledge-return"}:
            raise ValueError("--turn-instance-id is only supported for read/acknowledge-return")
        if getattr(args, "disposition", None) is not None and args.manager_inbox_action != "acknowledge-return":
            raise ValueError("--disposition is only supported for acknowledge-return")
        cursor = getattr(args, "cursor", None)
        operation_cursor = getattr(args, "operation_cursor", None)
        if cursor is not None and args.manager_inbox_action != "read":
            raise ValueError("--cursor is only supported for read")
        if operation_cursor is not None and args.manager_inbox_action != "read":
            raise ValueError("--operation-cursor is only supported for read")
        if args.manager_inbox_action == "configure-ssh-read-scope":
            from ..capabilities.manager_context.ssh_evidence import configure
            result = configure(runtime_root, channel=args.channel_id or "", host=args.ssh_host,
                               goal_ids=args.read_goal_id, execute=args.execute)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.manager_inbox_action == "configure-read-scope":
            from ..capabilities.manager_context import configure_evidence_scope

            result = configure_evidence_scope(
                runtime_root,
                registry_path,
                channel=args.channel_id or "",
                goal_ids=args.read_goal_id,
                goal_scope=args.read_goal_scope or "selected",
                execute=args.execute,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.manager_inbox_action in {"grant-delivery-target", "revoke-delivery-target"}:
            from ..capabilities.manager_context import configure_delivery_target

            result = configure_delivery_target(
                runtime_root,
                registry_path,
                channel=args.channel_id or "",
                goal_id=args.goal_id or "",
                agent_id=args.agent_id,
                grant=args.manager_inbox_action == "grant-delivery-target",
                execute=args.execute,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        registry = load_project_registry(registry_path)
        goal = next(
            (g for g in registry.get("goals", []) if g.get("id") == args.goal_id), None
        )
        if not goal or args.agent_id not in registered_agent_ids_for_goal(goal):
            raise ValueError("recipient is not registered")
        if args.manager_inbox_action == "request":
            from ..control_plane.collaboration.peers import request
            from ..control_plane.collaboration.peer_host_route import resolve_peer_host_route
            if getattr(args, "brief_file", None) is None:
                raise ValueError("--brief-file is required for a peer request")
            if args.peer_agent_id not in registered_agent_ids_for_goal(goal):
                raise _same_goal_peer_refusal(args.goal_id, args.agent_id, args.peer_agent_id)
            if (args.peer_thread_link is not None or args.peer_host_surface is not None) and not args.require_host_route:
                raise ValueError("peer host selection requires --require-host-route")
            route = None
            if args.require_host_route:
                route = resolve_peer_host_route(
                    registry_path,
                    goal_id=args.goal_id,
                    agent_id=args.peer_agent_id,
                    thread_link=args.peer_thread_link,
                    host_surface=args.peer_host_surface,
                )
                if route["status"] != "resolved":
                    if (
                        route["reason"] == "thread_not_bound_to_peer"
                        and args.peer_thread_link
                        and _confirms_foreign_peer_link(
                            registry_path,
                            goal_id=args.goal_id,
                            peer_agent_id=args.peer_agent_id,
                            thread_link=args.peer_thread_link,
                            host_surface=args.peer_host_surface,
                        )
                    ):
                        raise _same_goal_peer_refusal(
                            args.goal_id, args.agent_id, args.peer_agent_id,
                        )
                    raise ValueError(
                        f"peer host route {route['status']}: {route['reason']}; "
                        "no request was recorded"
                    )
            brief_payload = _load_bounded_json_object(
                args.brief_file,
                flag="--brief-file",
                size_error="peer brief file is too large",
                non_object_error="brief must be an object",
            )
            result = request(runtime_root, registry_path, args.goal_id, args.agent_id,
                             args.peer_agent_id, args.operation_id, brief_payload, args.parent_request_id,
                             host_route=route["selected_route"] if route is not None else None)
            if route is not None:
                selected = route["selected_route"]
                result["host_delivery"] = {
                    "status": "not_attempted",
                    "host_surface": selected["host_surface"],
                    "thread_id": selected["thread_id"],
                    "message": (
                        f"LoopX peer request {result['request_id']} for Goal {args.goal_id} "
                        f"is waiting in the inbox for Agent {args.peer_agent_id}. "
                        "Read it with manager-inbox read, decide adopt/defer/reject, "
                        "and return the result with manager-inbox report."
                    ),
                }
        elif args.manager_inbox_action == "acknowledge-return":
            from ..control_plane.collaboration.peers import consume_return
            if not args.turn_instance_id or not args.disposition:
                raise ValueError("acknowledge-return requires --turn-instance-id and --disposition")
            result = consume_return(
                runtime_root,
                args.goal_id,
                args.agent_id,
                args.request_id,
                registry=registry_path,
                result_key=getattr(args, "result_key", None) or "conclusion",
                turn_instance_id=args.turn_instance_id,
                disposition=args.disposition,
                read_token=getattr(args, "read_token", None),
            )
        elif args.manager_inbox_action == "read":
            from ..control_plane.collaboration.peers import read_inbox
            from ..control_plane.turn_driver.codex_context import native_inbox_read_scope

            request_id = getattr(args, "request_id", None)
            native_read = native_inbox_read_scope(
                registry_path=registry_path, runtime_root=runtime_root,
                goal_id=args.goal_id, agent_id=args.agent_id,
                requested_turn_id=getattr(args, "turn_instance_id", None),
                context_directory=context_directory, context_root=context_root,
            )
            turn_id = native_read.turn_instance_id if native_read else None
            if native_read is None and context_directory is None:
                from ..hosts.agy.thread_activity import antigravity_inbox_read_turn

                turn_id = antigravity_inbox_read_turn(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                    requested_turn_id=getattr(args, "turn_instance_id", None),
                    context_root=context_root,
                )
            # Return reconciliation and assessed summaries belong to the
            # original reader. Pagination must preserve its observation scope.
            read_scope = dict(turn_instance_id=turn_id, summarize_assessed_requests=bool(
                native_read and native_read.summarize_assessed_requests))
            session = None
            if opening and native_read is not None:
                session = "codex-app:" + os.environ["CODEX_THREAD_ID"]
            elif opening and turn_id:
                from ..hosts.agy import ANTIGRAVITY_CONVERSATION_ID_ENV
                from ..hosts.agy.thread_activity import normalize_thread_id

                session = "antigravity:" + normalize_thread_id(os.environ[ANTIGRAVITY_CONVERSATION_ID_ENV])
            if session:
                result = _native_opening(args, registry_path, runtime_root, session=session,
                                         confirmation=confirmation, **read_scope)
            elif confirmation is not None:
                raise ValueError("Inbox confirmation requires a current bound native Turn")
            else:
                result = read_inbox(runtime_root, registry_path, args.goal_id, args.agent_id,
                                    workspace=Path.cwd(), cursor=cursor, operation_cursor=operation_cursor,
                                    request_id=request_id, attention_only=attention_only, **read_scope)
                _read_guidance(result, exact=request_id is not None)
        elif args.manager_inbox_action == "report":
            from ..capabilities.manager_context.roundtrip import report

            result = report(
                runtime_root,
                args.goal_id,
                args.agent_id,
                args.request_id or "",
                getattr(args, "phase", None) or "conclusion",
                args.reply_text or "",
                update_id=getattr(args, "update_id", None),
                attachment_refs=getattr(args, "attachment_ref", None),
                request_revision=getattr(args, "request_revision", None),
                remaining_work={"summary": remainder, "resume_when": resume} if remainder is not None else None,
                workspace=Path.cwd(),
                registry=registry_path,
            )
        elif args.manager_inbox_action == "link":
            from ..control_plane.collaboration.links import link

            result = link(
                runtime_root,
                registry_path,
                args.goal_id,
                args.agent_id,
                args.request_id or "",
                args.related_todo_id,
                args.evidence_id,
            )
        elif args.manager_inbox_action == "reconciliation":
            from ..control_plane.collaboration.goal_instance_scope import (
                collaboration_goal_scope,
            )
            from ..control_plane.collaboration.inbox import read_inbox_transaction

            raw_offset = getattr(args, "offset", None)
            raw_limit = getattr(args, "limit", None)
            with collaboration_goal_scope(registry_path, goal_id=args.goal_id, agents=(args.agent_id,)) as scope:
                result = read_inbox_transaction(runtime_root, {
                    "operation": "reconciliation", "goal_id": args.goal_id, "agent_id": args.agent_id,
                    "request_id": args.request_id,
                    "offset": 0 if raw_offset is None else raw_offset,
                    "limit": 8 if raw_limit is None else raw_limit,
                    "escalate_after_seconds": args.escalate_after_seconds,
                }, scope=scope)
        elif args.manager_inbox_action == "status":
            from ..capabilities.manager_context.tracking import followthrough_page, query

            raw_offset = getattr(args, "offset", None)
            raw_limit = getattr(args, "limit", None)
            result = {
                "ok": True,
                **query(
                    runtime_root,
                    registry_path,
                    goal_ids=[args.goal_id],
                    owner_scope=True,
                    request_id=args.request_id,
                    agent_id=args.agent_id,
                    offset=0 if raw_offset is None else raw_offset,
                    limit=8 if raw_limit is None else raw_limit,
                ),
            }
            result["rows"] = followthrough_page(runtime_root, result)
        else:
            result = acknowledge(
                runtime_root,
                args.goal_id,
                args.agent_id,
                args.request_id or "",
                args.decision or "",
                args.reason or "",
                registry=registry_path,
                request_revision=getattr(args, "request_revision", None),
                request_revision_digest=getattr(args, "request_digest", None),
            )
    except InboxReadResponseAmbiguous as exc:
        result = exc.result
    except ManagerInboxCommandError as exc:
        result = {
            "ok": False,
            "error": str(exc),
            "error_code": exc.error_code,
            **exc.details,
        }
    except OSError as exc:
        lock_fields = lock_timeout_error_fields(exc)
        result = {
            "ok": False,
            "error": str(exc) if lock_fields else _public_safe_os_error(exc),
            **lock_fields,
        }
    except (ValueError, RuntimeError) as exc:
        result = {"ok": False, "error": str(exc)}
    if args.manager_inbox_action == "read" and fmt == "markdown" and result["ok"]:
        body, ok = _read_markdown(
            result,
            runtime_root=runtime_root,
            max_inline_output_bytes=max_inline_output_bytes, cursors_followed=bool(session),
        )
        print(body)
        return 0 if ok else 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1
