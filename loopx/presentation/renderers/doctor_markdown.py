"""Render-only Markdown presenter for ``loopx doctor`` payloads."""
from __future__ import annotations

import json
from typing import Any, cast


def render_doctor_markdown(payload: dict[str, Any]) -> str:
    release_provenance = payload.get("release_provenance") or {}
    default_release = release_provenance.get("default_release") or {}
    typescript_control_plane = (
        cast(dict[str, Any], payload.get("typescript_control_plane"))
        if isinstance(payload.get("typescript_control_plane"), dict)
        else {}
    )
    typescript_runtime_lifecycle = (
        cast(dict[str, Any], typescript_control_plane.get("runtime_lifecycle"))
        if isinstance(typescript_control_plane.get("runtime_lifecycle"), dict)
        else {}
    )
    # Installation-only scope never reads host state, so the section is absent
    # there rather than rendered as an empty value a reader would misread.
    host_prompt_delivery = (
        payload.get("host_prompt_delivery")
        if isinstance(payload.get("host_prompt_delivery"), dict)
        else None
    )
    host_prompt_delivery_lines: list[str] = []
    if host_prompt_delivery:
        stale_ticks = [
            str(lane.get("last_observed_at"))
            for lane in host_prompt_delivery.get("lanes") or []
            if isinstance(lane, dict) and lane.get("window_state") == "stale"
        ]
        host_prompt_delivery_lines = [
            f"- host_prompt_delivery: `{host_prompt_delivery.get('status')}`"
            f" (reason=`{host_prompt_delivery.get('reason')}`,"
            f" lanes=`{host_prompt_delivery.get('lane_count')}`,"
            f" stale=`{(host_prompt_delivery.get('counts') or {}).get('stale')}`)"
            f" last_ticks=`{','.join(stale_ticks) or 'none'}`"
            f" labels_withheld=`{bool(host_prompt_delivery.get('labels_withheld'))}`"
        ]
    lines = [
        "# LoopX Doctor",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- agent_type: `{payload.get('agent_type')}`",
        f"- loopx: `{(payload.get('path') or {}).get('loopx')}`",
        f"- loopx_realpath: `{(payload.get('path') or {}).get('loopx_realpath')}`",
        f"- loopx_canary: `{(payload.get('path') or {}).get('loopx_canary')}`",
        f"- loopx_canary_realpath: `{(payload.get('path') or {}).get('loopx_canary_realpath')}`",
        f"- release_root: `{(payload.get('package') or {}).get('release_root')}`",
        f"- canary_root: `{(payload.get('package') or {}).get('canary_root')}`",
        f"- default_promotion_mode: `{default_release.get('promotion_mode')}`",
        f"- installed_skill: `{(payload.get('skill') or {}).get('path')}`",
        f"- installed_skill_delivery_hints: `{(payload.get('skill') or {}).get('delivery_hints')}`",
        f"- installed_required_skills: `{','.join(sorted((payload.get('skills') or {}).keys()))}`",
        f"- skill_delivery_mode: `{(payload.get('skill_delivery') or {}).get('mode')}`",
        f"- skill_delivery_status: `{(payload.get('skill_delivery') or {}).get('status')}`",
        f"- global_registry_writable: `{(payload.get('global_registry_writability') or {}).get('ok')}`",
        f"- local_state_route: `{(payload.get('local_state_route') or {}).get('status')}`"
        f" (selected=`{(payload.get('local_state_route') or {}).get('selected_runtime_root')}`;"
        f" target=`{(payload.get('local_state_route') or {}).get('target_runtime_root')}`)",
        f"- runtime_projection_routes_healthy: `{(payload.get('runtime_projection_routes') or {}).get('healthy')}`"
        f" (registry=`{(payload.get('runtime_projection_routes') or {}).get('registry')}`,"
        f" goals=`{(payload.get('runtime_projection_routes') or {}).get('goal_count')}`,"
        f" counts=`{json.dumps((payload.get('runtime_projection_routes') or {}).get('counts') or {}, sort_keys=True)}`)",
        *host_prompt_delivery_lines,
        f"- decision_context_capture_hosts_healthy: `{(payload.get('decision_context_capture') or {}).get('healthy')}`"
        f" (hosts=`{(payload.get('decision_context_capture') or {}).get('host_count')}`,"
        f" unhealthy=`{(payload.get('decision_context_capture') or {}).get('unhealthy_count')}`)",
        f"- user_local_bin_on_path: `{(payload.get('path') or {}).get('user_local_bin_on_path')}`",
        f"- python: `{(payload.get('python') or {}).get('executable')}`",
        f"- typescript_control_plane: `{typescript_control_plane.get('status')}`",
        f"- oar_runtime: `ready={(payload.get('oar_runtime') or {}).get('ready')}`"
        f" (version=`{(payload.get('oar_runtime') or {}).get('oar_version')}`,"
        f" engine_selected=`{(payload.get('oar_runtime') or {}).get('engine_selected')}`)",
        f"- typescript_runtime_state: `{typescript_runtime_lifecycle.get('state')}`",
        f"- typescript_runtime_diagnostic: `{typescript_runtime_lifecycle.get('diagnostic_code')}`",
        "- typescript_runtime_locator_state: "
        f"`{(typescript_runtime_lifecycle or {}).get('locator_state')}`",
        "- typescript_runtime_recorded_pid_alive: "
        f"`{(typescript_runtime_lifecycle or {}).get('recorded_pid_alive')}`",
        "",
        "## Checks",
    ]
    for check in payload.get("checks") or []:
        required = "required" if check.get("required") else "optional"
        lines.append(f"- {check.get('id')} ({required}): `{check.get('ok')}` - {check.get('detail')}")
    companions = payload.get("companion_distributions")
    if isinstance(companions, list) and companions:
        lines.extend(["", "## Companion Distributions"])
        for item in companions:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- {item.get('distribution')}: version=`{item.get('version')}`, "
                f"core_version=`{item.get('core_version')}`, ready=`{item.get('ready')}`, "
                f"reason=`{item.get('reason')}`"
            )
    verify_tree_packs = payload.get("verify_tree_packs")
    if isinstance(verify_tree_packs, list) and verify_tree_packs:
        lines.extend(["", "## VerifyTree Packs"])
        for pack in verify_tree_packs:
            if not isinstance(pack, dict):
                continue
            lines.append(
                f"- `{pack.get('pack_id')}` (`{pack.get('repository')}`): "
                f"status=`{pack.get('status')}`, access_mode=`{pack.get('access_mode')}`, "
                f"tiers=`{','.join(pack.get('tiers') or [])}`"
            )
    provenance = cast(dict[str, Any], payload.get("release_provenance")) if isinstance(payload.get("release_provenance"), dict) else {}
    if provenance:
        default_release = cast(dict[str, Any], provenance.get("default_release")) if isinstance(provenance.get("default_release"), dict) else {}
        live_canary = cast(dict[str, Any], provenance.get("live_canary")) if isinstance(provenance.get("live_canary"), dict) else {}
        current = cast(dict[str, Any], provenance.get("current_invocation")) if isinstance(provenance.get("current_invocation"), dict) else {}
        readiness = (
            cast(dict[str, Any], provenance.get("promotion_readiness"))
            if isinstance(provenance.get("promotion_readiness"), dict)
            else {}
        )
        lines.extend(
            [
                "",
                "## Release Provenance",
                (
                    "- default_release: "
                    f"root=`{default_release.get('root')}`, "
                    f"release_id=`{default_release.get('release_id')}`, "
                    f"is_release_snapshot=`{default_release.get('is_release_snapshot')}`"
                ),
                (
                    "- live_canary: "
                    f"root=`{live_canary.get('root')}`, "
                    f"separate_from_default=`{live_canary.get('separate_from_default')}`"
                ),
                (
                    "- current_invocation: "
                    f"source=`{current.get('source')}`, "
                    f"repo_root=`{current.get('repo_root')}`"
                ),
                (
                    "- latest_promotion_readiness: "
                    f"available=`{readiness.get('available')}`, "
                    f"goal=`{readiness.get('goal_id')}`, "
                    f"generated_at=`{readiness.get('generated_at')}`, "
                    f"classification=`{readiness.get('classification')}`, "
                    f"outcome=`{readiness.get('delivery_outcome')}`, "
                    f"freshness=`{readiness.get('freshness_status')}`, "
                    f"age_hours=`{readiness.get('age_hours')}`, "
                    f"requires_readiness_run=`{readiness.get('requires_readiness_run')}`"
                ),
            ]
        )
    freshness = cast(dict[str, Any], payload.get("install_freshness")) if isinstance(payload.get("install_freshness"), dict) else {}
    if freshness:
        manifest_source_repo = freshness.get("manifest_source_repo") or freshness.get("manifest_source_kind")
        manifest_source_ref = (
            freshness.get("manifest_source_git_ref")
            or freshness.get("manifest_source_ref")
            or freshness.get("manifest_source_git_commit_short")
            or "n/a"
        )
        lines.extend(
            [
                "",
                "## Install Freshness",
                f"- schema_version: `{freshness.get('schema_version')}`",
                f"- status: `{freshness.get('status')}`",
                f"- install_kind: `{freshness.get('install_kind')}`",
                f"- requires_upgrade: `{freshness.get('requires_upgrade')}`",
                f"- current_version: `{freshness.get('current_version')}`",
                f"- current_version_tag: `{freshness.get('current_version_tag')}`",
                f"- python_distribution_version: `{freshness.get('python_distribution_version')}`",
                f"- python_distribution_installer: `{freshness.get('python_distribution_installer')}`",
                f"- manifest_package_version: `{freshness.get('manifest_package_version')}`",
                f"- manifest_package_version_tag: `{freshness.get('manifest_package_version_tag')}`",
                f"- manifest_package_version_matches_runtime: `{freshness.get('manifest_package_version_matches_runtime')}`",
                f"- release_id: `{freshness.get('release_id')}`",
                f"- release_age_hours: `{freshness.get('release_age_hours')}`",
                f"- reason: `{freshness.get('reason')}`",
                f"- release_manifest_available: `{freshness.get('release_manifest_available')}`",
                f"- manifest_source: `{manifest_source_repo}` @ `{manifest_source_ref}`",
                f"- manifest_source_git_commit: `{freshness.get('manifest_source_git_commit_short')}`",
                f"- manifest_source_git_dirty: `{freshness.get('manifest_source_git_dirty')}`",
                f"- comparison_source: `{freshness.get('comparison_source_label')}` @ `{freshness.get('comparison_source_git_commit_short')}`",
                f"- manifest_source_matches_comparison: `{freshness.get('manifest_source_matches_comparison')}`",
                f"- manifest_source_comparison_relation: `{freshness.get('manifest_source_comparison_relation')}`",
                f"- freshness_source: `{freshness.get('freshness_source_label')}` @ `{freshness.get('freshness_source_git_commit_short')}`",
                f"- manifest_source_matches_freshness_source: `{freshness.get('manifest_source_matches_freshness_source')}`",
                f"- manifest_source_freshness_relation: `{freshness.get('manifest_source_freshness_relation')}`",
                f"- manifest_archive_sha256: `{freshness.get('manifest_archive_sha256')}`",
                f"- manifest_skills_digest: `{freshness.get('manifest_skills_digest')}`",
            ]
        )
        if freshness.get("upgrade_guidance"):
            lines.append(f"- Upgrade: {freshness['upgrade_guidance']}")
        else:
            lines.extend([
                "- upgrade_command:",
                "```bash",
                str(freshness.get("upgrade_command") or ""),
                "```",
            ])
    if typescript_control_plane:
        lines.extend(
            [
                "",
                "## TypeScript Control Plane",
                f"- status: `{typescript_control_plane.get('status')}`",
                f"- ready: `{typescript_control_plane.get('ready')}`",
                f"- required_for: `{','.join(typescript_control_plane.get('required_for') or [])}`",
                f"- default_cli_blocking: `{typescript_control_plane.get('default_cli_blocking')}`",
                f"- minimum_node_version: `{typescript_control_plane.get('minimum_node_version')}`",
                f"- detected_node_version: `{typescript_control_plane.get('detected_node_version')}`",
                f"- semantic_probe: `{typescript_control_plane.get('semantic_probe')}`",
                "- locator_state: "
                f"`{(typescript_runtime_lifecycle or {}).get('locator_state')}`",
                "- recorded_pid_alive: "
                f"`{(typescript_runtime_lifecycle or {}).get('recorded_pid_alive')}`",
            ]
        )
        runtime_identity = typescript_control_plane.get("runtime_identity")
        if isinstance(runtime_identity, dict):
            lines.append(
                "- runtime_identity: "
                f"node=`{runtime_identity.get('node_version')}`, "
                f"sqlite=`{runtime_identity.get('sqlite_version')}`, "
                "sqlite_authority_qualified="
                f"`{runtime_identity.get('sqlite_authority_qualified')}`"
            )
        recommended_action = typescript_control_plane.get("recommended_action")
        if recommended_action:
            lines.append(f"- recommended_action: {recommended_action}")
    if payload.get("agent_type") == "zcode":
        lines.extend(["", "## ZCode Skill Delivery"])
        for name, skill in sorted((payload.get("skills") or {}).items()):
            lines.append(
                f"- {name}: `{skill.get('readback_status')}` — {skill.get('reason')} "
                f"(`{skill.get('path')}`)"
            )
        repair_command = (payload.get("skill_delivery") or {}).get("repair_command")
        if repair_command:
            lines.extend([
                "", "Refresh managed facades (user files are preserved):",
                "```", str(repair_command), "```",
            ])
        zcode = payload.get("zcode")
        if isinstance(zcode, dict):
            from ...zcode_goal_mode.diagnostics import render_zcode_diagnostics_markdown

            lines.extend(render_zcode_diagnostics_markdown(zcode))
    restart = payload.get("effect_runtime_restart")
    if isinstance(restart, dict):
        previous = restart.get("previous_runtime_identity")
        previous_text = (
            f"Node {previous.get('node_version')} / SQLite "
            f"{previous.get('sqlite_version')}"
            if isinstance(previous, dict)
            else "no runtime was serving"
        )
        lines.extend(
            [
                "",
                "## Effect Runtime Restart",
                f"- status: `{restart.get('status')}`",
                f"- stopped_runtime: {previous_text}",
            ]
        )
    if not payload.get("ok"):
        lines.extend(["", "## Fix", str(payload.get("fix"))])
        writable = payload.get("global_registry_writability")
        if isinstance(writable, dict) and not writable.get("ok") and writable.get("recommended_action"):
            lines.append(str(writable.get("recommended_action")))
    return "\n".join(lines)
