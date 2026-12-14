from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import TYPE_CHECKING, Any, Callable, cast

from ..capabilities.explore.result_log import NODE_STATUSES
from ..extensions.lark.cli_transport import DEFAULT_CLI_BIN
from ..extensions.lark.presentation.explore_singleflight import (
    DEFAULT_EXPLORE_BASE_NAME,
    EXPLORE_TABLE_KEYS,
)
from ..extensions.lark.presentation.sink_visibility import SINK_VISIBILITY_OWNER_ONLY, SINK_VISIBILITIES

if TYPE_CHECKING:
    from ..extensions.lark.presentation.explore_results import LarkExploreConfig


SubcommandArg = Callable[[argparse.ArgumentParser], None]
ProjectionFor = Callable[..., dict[str, object]]

FEISHU_SINK_EXPLORE_COMMANDS = frozenset(
    {"feishu-setup", "feishu-visual-configure", "feishu-sync", "feishu-card"}
)


def register_explore_feishu_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: SubcommandArg,
    add_config_path_arg: SubcommandArg,
    add_projection_limit_args: SubcommandArg,
) -> None:
    setup = subparsers.add_parser(
        "feishu-setup",
        help="Create the Nodes/Edges/Findings Lark Base tables. Dry-run unless --execute.",
    )
    add_subcommand_format(setup)
    add_config_path_arg(setup)
    setup.add_argument("--base-name", default=DEFAULT_EXPLORE_BASE_NAME)
    setup.add_argument("--base-url", help="Reuse an existing shared Base URL.")
    setup.add_argument("--base-token", help="Reuse an existing Base token.")
    setup.add_argument("--cli-bin", default=DEFAULT_CLI_BIN)
    setup.add_argument("--as", dest="identity", default="user", choices=["bot", "user", "auto"])
    setup.add_argument("--execute", action="store_true", help="Actually run lark-cli write commands.")

    visual = subparsers.add_parser(
        "feishu-visual-configure",
        help="Configure an optional owner-facing Explore whiteboard. Dry-run unless --execute.",
    )
    add_subcommand_format(visual)
    add_config_path_arg(visual)
    visual.add_argument(
        "--whiteboard-token",
        help=(
            "Existing Stage 01 whiteboard token. Optional when --docx-token "
            "is set; missing stage boards are created in the document."
        ),
    )
    visual.add_argument("--docx-token")
    visual.add_argument(
        "--status",
        dest="visual_statuses",
        action="append",
        choices=sorted(NODE_STATUSES),
        default=[],
    )
    visual.add_argument("--tag", dest="visual_tags", action="append", default=[])
    visual.add_argument(
        "--projection-mode",
        choices=[
            "canonical_filtered",
            "issue_fix_two_lane",
            "canonical_full",
            "executive_auto",
        ],
    )
    visual.add_argument(
        "--view-role",
        choices=["canonical", "executive"],
        help="Configure one role in a same-source dual-view presentation.",
    )
    visual.add_argument(
        "--include-ancestors",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    visual.add_argument("--mermaid-node-limit", type=int, default=100)
    visual.add_argument(
        "--board-style",
        choices=["auto_flow", "semantic_lane_columns"],
        help=(
            "Whiteboard layout style. auto_flow uses Mermaid's generic graph "
            "layout; semantic_lane_columns fixes semantic lanes into "
            "left/right columns while retaining real directed edges. Omit to "
            "preserve an existing role's style; new roles default to auto_flow."
        ),
    )
    visual.add_argument(
        "--stage-capacity",
        type=int,
        default=14,
        help="Maximum topology nodes per Evidence Stage whiteboard (10-20).",
    )
    visual.add_argument(
        "--stage-whiteboard-token",
        action="append",
        default=[],
        help=(
            "Existing whiteboard token for one Evidence Stage, in stage order. "
            "Repeat for multiple stages; the primary --whiteboard-token remains "
            "the Stage 01 compatibility fallback."
        ),
    )
    visual.add_argument(
        "--auto-create",
        action="store_true",
        help=(
            "Create the hosting document and both overview boards "
            "(executive topology + canonical global) on first run; stage boards "
            "are created by feishu-sync. No manual whiteboard tokens needed."
        ),
    )
    visual.add_argument("--execute", action="store_true")

    sync = subparsers.add_parser(
        "feishu-sync",
        help="Upsert the goal's result projection into the Lark board. Dry-run unless --execute.",
    )
    add_subcommand_format(sync)
    add_config_path_arg(sync)
    sync.add_argument("--goal-id", required=True)
    sync.add_argument("--agent-id", help="Registered agent whose live research lineage is displayed.")
    add_projection_limit_args(sync)
    sync.add_argument("--base-token")
    for table_key in EXPLORE_TABLE_KEYS:
        sync.add_argument(f"--table-id-{table_key}", dest=f"table_id_{table_key}")
    sync.add_argument("--cli-bin")
    sync.add_argument("--as", dest="identity", default="user", choices=["bot", "user", "auto"])
    sync.add_argument(
        "--sink-visibility",
        choices=sorted(SINK_VISIBILITIES),
        default=SINK_VISIBILITY_OWNER_ONLY,
        help="Use shared to redact private links and external ids before writing rows.",
    )
    sync.add_argument(
        "--execute",
        action="store_true",
        help="Actually upsert records and remember record ids.",
    )

    card = subparsers.add_parser(
        "feishu-card",
        help="Build the result-card content for a gateway to send or update.",
    )
    add_subcommand_format(card)
    add_config_path_arg(card)
    card.add_argument("--goal-id", required=True)
    card.add_argument("--agent-id", help="Registered agent whose live research lineage is displayed.")
    add_projection_limit_args(card)
    card.add_argument("--title")
    card.add_argument("--template", default="blue")
    card.add_argument("--message-id", help="Existing card message id (om_...) for updates.")
    card.add_argument(
        "--remember-message-id",
        action="store_true",
        help="Persist --message-id in the local board config.",
    )
    card.add_argument("--card-file", help="Also write the card JSON to this local file.")


def _require_non_empty_text(value: object, *, flag: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{flag} must be a non-empty string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{flag} must not contain control characters")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{flag} must not be empty")
    return stripped


def _optional_non_empty_text(value: object, *, flag: str) -> str | None:
    if value is None:
        return None
    return _require_non_empty_text(value, flag=flag)


def _validate_bounded_int(
    value: object,
    *,
    flag: str,
    min_value: int,
    max_value: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{flag} must be an integer")
    if value < min_value:
        raise ValueError(f"{flag} must be >= {min_value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{flag} must be <= {max_value}")
    return value


def _validate_projection_limits(args: argparse.Namespace) -> None:
    finding_limit = getattr(args, "finding_limit", None)
    if finding_limit is not None:
        _validate_bounded_int(finding_limit, flag="--finding-limit", min_value=0)
    mermaid_node_limit = getattr(args, "mermaid_node_limit", None)
    if mermaid_node_limit is not None:
        _validate_bounded_int(mermaid_node_limit, flag="--mermaid-node-limit", min_value=1)


def _validate_regular_file_target(
    path: Path,
    *,
    flag: str,
    raw_value: object = None,
) -> Path:
    if raw_value is not None:
        raw_text = _require_non_empty_text(raw_value, flag=flag)
        candidate = Path(raw_text)
    else:
        candidate = path
    try:
        resolved = candidate.expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} contains an unresolvable user home directory") from exc
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in str(resolved)):
        raise ValueError(f"{flag} must not contain control characters")
    # Validate existing parent ancestors before touching the leaf so files
    # cannot be treated as directories and local paths are not leaked.
    for ancestor in reversed(resolved.parents):
        try:
            ancestor_lstat = os.lstat(ancestor)
        except FileNotFoundError:
            break
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} parent must be a directory") from exc
        except OSError as exc:
            raise ValueError(f"{flag} parent is not accessible") from exc
        if stat.S_ISLNK(ancestor_lstat.st_mode):
            try:
                ancestor_stat = os.stat(ancestor)
            except FileNotFoundError as exc:
                raise ValueError(f"{flag} parent must not be a broken symlink") from exc
            except OSError as exc:
                raise ValueError(f"{flag} parent is not accessible") from exc
        else:
            ancestor_stat = ancestor_lstat
        if not stat.S_ISDIR(ancestor_stat.st_mode):
            raise ValueError(f"{flag} parent must be a directory")
    try:
        lstat_info = os.lstat(resolved)
    except FileNotFoundError:
        return resolved
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc
    if stat.S_ISLNK(lstat_info.st_mode):
        try:
            stat_info = os.stat(resolved)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} must not be a broken symlink") from exc
        except OSError as exc:
            raise ValueError(f"{flag} is not accessible") from exc
    else:
        stat_info = lstat_info
    if stat.S_ISDIR(stat_info.st_mode):
        raise ValueError(f"{flag} must reference a regular file, not a directory")
    if not stat.S_ISREG(stat_info.st_mode):
        raise ValueError(f"{flag} must reference a regular file")
    return resolved


def _write_card_file_atomic(card_file: Path, card_payload: object) -> None:
    card_file.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(card_payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".loopx-card-", suffix=".tmp", dir=str(card_file.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(content)
        os.replace(tmp_name, card_file)
    except Exception:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _target_config(
    args: argparse.Namespace,
    *,
    config_path: Path,
    base_token_override: str | None,
    table_overrides: dict[str, str | None],
    cli_bin_override: str | None,
) -> LarkExploreConfig:
    from ..extensions.lark.presentation.explore_results import (
        LarkExploreConfig,
        lark_explore_config_from_payload,
        read_lark_explore_local_config,
    )

    local = read_lark_explore_local_config(config_path)
    if local.get("ok") is False:
        raise ValueError(f"invalid --config-path: {local.get('error')}")
    stored = lark_explore_config_from_payload(local)
    base_token = base_token_override or (stored.base_token if stored else None)
    table_ids = dict(stored.table_ids) if stored else {}
    for table_key in EXPLORE_TABLE_KEYS:
        override = table_overrides.get(table_key)
        if override:
            table_ids[table_key] = override
    if not base_token or not all(table_ids.get(key) for key in EXPLORE_TABLE_KEYS):
        raise ValueError("explore feishu target requires --base-token/--table-id-* or local config from feishu-setup")
    return LarkExploreConfig(
        **{"base_" + "token": base_token},
        table_ids=table_ids,
        cli_bin=cli_bin_override or (stored.cli_bin if stored else DEFAULT_CLI_BIN),
        identity=args.identity or (stored.identity if stored else "user"),
    )


def handle_explore_feishu_command(
    args: argparse.Namespace,
    *,
    config_path: Path,
    runtime_root: Path,
    projection_for: ProjectionFor,
) -> dict[str, object]:
    from ..extensions.lark.presentation.explore_results import (
        build_explore_result_card,
        configure_lark_explore_visual_sink,
        explore_visual_semantic_digest,
        read_lark_explore_local_config,
        setup_lark_explore_board,
        sync_explore_results_to_lark,
        sync_explore_visual_to_lark,
        sync_explore_visuals_to_lark,
        write_lark_explore_local_config,
    )
    from ..extensions.lark.presentation.explore_singleflight import (
        explore_feishu_sync_busy_packet,
        explore_feishu_sync_singleflight,
    )

    validated_config_path = _validate_regular_file_target(
        config_path,
        flag="--config-path",
        raw_value=getattr(args, "config_path", None),
    )

    if args.explore_command == "feishu-setup":
        base_name = _require_non_empty_text(args.base_name, flag="--base-name")
        base_url = _optional_non_empty_text(args.base_url, flag="--base-url")
        base_token = _optional_non_empty_text(args.base_token, flag="--base-token")
        cli_bin = _require_non_empty_text(args.cli_bin, flag="--cli-bin")
        return setup_lark_explore_board(
            config_path=validated_config_path,
            base_name=base_name,
            base_url=base_url,
            cli_bin=cli_bin,
            identity=args.identity,
            execute=bool(args.execute),
            **cast(dict[str, Any], {"base_" + "token": base_token}),
        )
    if args.explore_command == "feishu-visual-configure":
        whiteboard_token = _optional_non_empty_text(args.whiteboard_token, flag="--whiteboard-token")
        docx_token = _optional_non_empty_text(args.docx_token, flag="--docx-token")
        visual_tags = [
            _require_non_empty_text(item, flag="--tag")
            for item in (args.visual_tags or [])
        ]
        stage_whiteboard_tokens = [
            _require_non_empty_text(item, flag="--stage-whiteboard-token")
            for item in (args.stage_whiteboard_token or [])
        ]
        mermaid_node_limit = _validate_bounded_int(
            args.mermaid_node_limit,
            flag="--mermaid-node-limit",
            min_value=1,
        )
        stage_capacity = _validate_bounded_int(
            args.stage_capacity,
            flag="--stage-capacity",
            min_value=10,
            max_value=20,
        )
        return configure_lark_explore_visual_sink(
            config_path=validated_config_path,
            whiteboard_token=whiteboard_token,
            docx_token=docx_token,
            statuses=args.visual_statuses,
            tags=visual_tags,
            projection_mode=args.projection_mode
            or {
                "canonical": "canonical_full",
                "executive": "executive_auto",
            }.get(args.view_role, "canonical_filtered"),
            include_ancestors=bool(args.include_ancestors),
            mermaid_node_limit=mermaid_node_limit,
            stage_capacity=stage_capacity,
            stage_whiteboard_tokens=stage_whiteboard_tokens,
            board_style=args.board_style,
            view_role=args.view_role,
            auto_create=bool(args.auto_create),
            execute=bool(args.execute),
        )
    if args.explore_command == "feishu-sync":
        args.goal_id = _require_non_empty_text(args.goal_id, flag="--goal-id")
        agent_id = _optional_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        if hasattr(args, "agent_id") or agent_id is not None:
            args.agent_id = agent_id
        _validate_projection_limits(args)
        base_token = _optional_non_empty_text(args.base_token, flag="--base-token")
        table_overrides = {
            table_key: _optional_non_empty_text(
                getattr(args, f"table_id_{table_key}", None),
                flag=f"--table-id-{table_key}",
            )
            for table_key in EXPLORE_TABLE_KEYS
        }
        sync_cli_bin = _optional_non_empty_text(args.cli_bin, flag="--cli-bin")
        with explore_feishu_sync_singleflight(
            config_path=validated_config_path,
            execute=bool(args.execute),
        ) as acquired:
            if not acquired:
                payload = explore_feishu_sync_busy_packet()
                payload["visual_sync"] = {
                    "ok": False,
                    "status": "not_attempted_sync_busy",
                    "execute": True,
                    "published": False,
                    "external_write_performed": False,
                }
                return payload
            target = _target_config(
                args,
                config_path=validated_config_path,
                base_token_override=base_token,
                table_overrides=table_overrides,
                cli_bin_override=sync_cli_bin,
            )
            projection = projection_for(args, runtime_root=runtime_root)
            payload = sync_explore_results_to_lark(
                target,
                projection=projection,
                config_path=validated_config_path,
                sink_visibility=args.sink_visibility,
                execute=bool(args.execute),
            )
            local = read_lark_explore_local_config(validated_config_path)
            visual_sinks = local.get("visual_sinks")
            if isinstance(visual_sinks, dict) and visual_sinks:
                visual_projection = projection_for(
                    args,
                    runtime_root=runtime_root,
                    finding_limit_override=-1,
                )
                visual_sync_payload: dict[str, Any] = sync_explore_visuals_to_lark(
                    target,
                    projection=visual_projection,
                    visual_sinks=visual_sinks,
                    config_path=validated_config_path,
                    sink_visibility=args.sink_visibility,
                    execute=bool(args.execute),
                )
            else:
                raw_visual_sink = local.get("visual_sink")
                visual_sync_payload = sync_explore_visual_to_lark(
                    target,
                    projection=projection,
                    visual_sink=raw_visual_sink if isinstance(raw_visual_sink, dict) else None,
                    config_path=validated_config_path,
                    semantic_digest=explore_visual_semantic_digest(projection),
                    sink_visibility=args.sink_visibility,
                    execute=bool(args.execute),
                )
            payload["visual_sync"] = visual_sync_payload
            payload["ok"] = bool(payload.get("ok")) and bool(
                visual_sync_payload.get("ok")
            )
            return payload
    if args.explore_command == "feishu-card":
        args.goal_id = _require_non_empty_text(args.goal_id, flag="--goal-id")
        agent_id = _optional_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        if hasattr(args, "agent_id") or agent_id is not None:
            args.agent_id = agent_id
        _validate_projection_limits(args)
        title = _optional_non_empty_text(args.title, flag="--title")
        template = _require_non_empty_text(args.template, flag="--template")
        explicit_message_id = _optional_non_empty_text(args.message_id, flag="--message-id")
        if args.remember_message_id and not explicit_message_id:
            raise ValueError("--remember-message-id requires --message-id")
        card_file = (
            _validate_regular_file_target(
                Path(args.card_file),
                flag="--card-file",
                raw_value=args.card_file,
            )
            if args.card_file is not None
            else None
        )
        local = read_lark_explore_local_config(validated_config_path)
        if local.get("ok") is False:
            raise ValueError(f"invalid --config-path: {local.get('error')}")
        projection = projection_for(args, runtime_root=runtime_root)
        raw_card = local.get("card")
        stored_card: dict[str, Any] = dict(raw_card) if isinstance(raw_card, dict) else {}
        message_id = explicit_message_id or str(stored_card.get("message_id") or "") or None
        payload = build_explore_result_card(
            projection,
            title=title,
            template=template,
            message_id=message_id,
        )
        if args.remember_message_id and explicit_message_id:
            write_lark_explore_local_config(
                validated_config_path,
                {
                    **{key: value for key, value in local.items() if key not in {"ok", "exists", "path"}},
                    "card": {**stored_card, "message_id": explicit_message_id},
                },
            )
            payload["message_id_remembered"] = True
        if card_file is not None:
            _write_card_file_atomic(card_file, payload["card"])
            payload["card_file"] = str(card_file)
        return payload
    raise ValueError(f"unknown explore feishu command: {args.explore_command}")
