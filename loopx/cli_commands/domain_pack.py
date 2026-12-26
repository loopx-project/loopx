"""Native CLI subcommands for neutral Standard Loop Packs and Domain Pack manifests."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def _render_domain_pack_markdown(payload: dict[str, object]) -> str:
    lines = ["# LoopX Domain Packs", ""]
    for key in (
        "operation",
        "ok",
        "qualified",
        "template",
        "pack_id",
        "pack_version",
        "title",
        "manifest_digest",
        "receipt_digest",
        "byoc_observation_mode",
        "verify_tree_status",
        "destination",
        "dry_run",
        "executed",
        "smoke_relpath",
        "error",
    ):
        if key in payload and payload[key] is not None:
            lines.append(f"- {key}: `{payload[key]}`")

    packs = payload.get("packs")
    if isinstance(packs, list):
        lines.append("")
        lines.append("| Slug | Pack ID | Smoke | Digest |")
        lines.append("| --- | --- | --- | --- |")
        for item in packs:
            if isinstance(item, dict):
                digest = str(item.get("manifest_digest", ""))[:12]
                lines.append(
                    f"| `{item.get('slug')}` | `{item.get('pack_id')}` | "
                    f"`{item.get('smoke_relpath')}` | `{digest}` |"
                )

    pack = payload.get("pack")
    if isinstance(pack, dict):
        lines.append("")
        lines.append(f"## {pack.get('title')} (`{pack.get('slug')}`)")
        lines.append("")
        lines.append(str(pack.get("summary", "")))
        lines.append("")
        lines.append(f"- pack_id: `{pack.get('pack_id')}`")
        lines.append(f"- manifest_digest: `{pack.get('manifest_digest')}`")
        lines.append(f"- smoke_relpath: `{pack.get('smoke_relpath')}`")
        lines.append(f"- guide_relpath: `{pack.get('guide_relpath')}`")

    for list_key in ("planned_files", "written_files"):
        items = payload.get(list_key)
        if isinstance(items, list) and items:
            lines.append(
                f"- {list_key}: " + ", ".join(f"`{entry}`" for entry in items)
            )

    violations = payload.get("violations")
    if isinstance(violations, list) and violations:
        lines.append("")
        lines.append("## Violations")
        lines.append("")
        for entry in violations:
            if isinstance(entry, dict):
                lines.append(
                    f"- `{entry.get('code')}` (`{entry.get('field')}`): {entry.get('message')}"
                )
    return "\n".join(lines) + "\n"


def register_domain_pack_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "domain-pack",
        help="List, scaffold, validate, and qualify neutral LoopX Domain Packs.",
    )
    commands = parser.add_subparsers(dest="domain_pack_command", required=True)

    list_cmd = commands.add_parser(
        "list",
        help="List the neutral Standard Loop Packs built on the LoopX microkernel.",
    )
    add_subcommand_format(list_cmd)

    show_cmd = commands.add_parser(
        "show",
        help="Show one Standard Loop Pack manifest, digest, and verification smoke.",
    )
    add_subcommand_format(show_cmd)
    show_cmd.add_argument(
        "slug",
        help="Standard Loop Pack slug (issue-fix, exact-head-pr-review, or long-horizon-ablation).",
    )

    init_cmd = commands.add_parser(
        "init",
        help="Preview or materialize a neutral Standard Loop Pack starter.",
    )
    add_subcommand_format(init_cmd)
    init_cmd.add_argument(
        "template",
        help="Standard Loop Pack template slug (issue-fix, exact-head-pr-review, or long-horizon-ablation).",
    )
    init_cmd.add_argument(
        "--destination",
        help="Target directory (defaults to packages/loopx-pack-<template>).",
    )
    init_cmd.add_argument(
        "--pack-id",
        help="Optional custom pack_id override (validated by manifest.ts).",
    )
    init_cmd.add_argument(
        "--title",
        help="Optional custom human-readable title.",
    )
    init_cmd.add_argument(
        "--pack-version",
        help="Optional SemVer override (default: 0.1.0).",
    )
    init_cmd.add_argument(
        "--execute",
        action="store_true",
        help="Write the scaffolded files (dry-run preview when omitted).",
    )

    validate_cmd = commands.add_parser(
        "validate",
        help="Validate a loopx_domain_pack_manifest_v0 JSON file via TypeScript manifest.ts.",
    )
    add_subcommand_format(validate_cmd)
    validate_cmd.add_argument(
        "--manifest",
        required=True,
        help="Path to a regular manifest.json file.",
    )

    qualify_cmd = commands.add_parser(
        "qualify",
        help="Qualify a Domain Pack manifest against BYOC zero-egress and VerifyTree policy.",
    )
    add_subcommand_format(qualify_cmd)
    qualify_cmd.add_argument(
        "--manifest",
        required=True,
        help="Path to a regular manifest.json file.",
    )
    qualify_cmd.add_argument(
        "--allow-capability",
        action="append",
        dest="allow_capabilities",
        default=None,
        help="Explicitly declare an available capability_id (repeatable).",
    )
    qualify_cmd.add_argument(
        "--offline-preview",
        action="store_true",
        help="Use a clearly labeled synthetic offline BYOC guard preview instead of the live host probe.",
    )


def handle_domain_pack_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "domain-pack":
        return None

    from ..control_plane.domain_pack_catalog import (
        list_standard_loop_packs,
        qualify_domain_pack_manifest_file,
        scaffold_standard_loop_pack,
        show_standard_loop_pack,
        validate_domain_pack_manifest_file,
    )

    fmt = output_format(args)
    subcommand = str(getattr(args, "domain_pack_command", ""))
    try:
        if subcommand == "list":
            payload = list_standard_loop_packs()
        elif subcommand == "show":
            payload = show_standard_loop_pack(str(args.slug))
        elif subcommand == "init":
            payload = scaffold_standard_loop_pack(
                template=str(args.template),
                destination=getattr(args, "destination", None),
                pack_id=getattr(args, "pack_id", None),
                title=getattr(args, "title", None),
                pack_version=getattr(args, "pack_version", None),
                execute=bool(getattr(args, "execute", False)),
            )
        elif subcommand == "validate":
            payload = validate_domain_pack_manifest_file(
                Path(str(args.manifest)).expanduser()
            )
        elif subcommand == "qualify":
            from ..capabilities import catalog as capability_catalog

            obs_helper = getattr(
                capability_catalog, "domain_pack_capability_observations", None
            )
            registered_caps = obs_helper() if callable(obs_helper) else None
            payload = qualify_domain_pack_manifest_file(
                Path(str(args.manifest)).expanduser(),
                available_capabilities=getattr(args, "allow_capabilities", None),
                registered_capabilities=registered_caps,
                offline_preview=bool(getattr(args, "offline_preview", False)),
            )
        else:
            raise ValueError(f"unsupported domain-pack command: {subcommand}")
    except (ValueError, RuntimeError, OSError) as exc:
        error_payload: dict[str, object] = {
            "ok": False,
            "operation": subcommand or "domain-pack",
            "error": str(exc),
        }
        print_payload(error_payload, fmt, _render_domain_pack_markdown)
        return 1

    print_payload(payload, fmt, _render_domain_pack_markdown)
    return 0 if bool(payload.get("ok")) else 1
