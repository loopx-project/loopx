"""Regression replay for v2.4.5 release-value underestimation and patch re-eval trigger."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from loopx.control_plane.testing.release_evaluation_gate import (
    validate_release_evaluation_gate,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SMOKE_PATH = REPO_ROOT / "examples" / "release" / "release-readiness-doc-smoke.py"


def _load_smoke_module():
    spec = importlib.util.spec_from_file_location("release_readiness_doc_smoke", SMOKE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V245_SIX_FIXES = [
    {"pr_number": 12215, "disposition": "surfaced"},
    {"pr_number": 12170, "disposition": "surfaced"},
    {"pr_number": 12197, "disposition": "surfaced"},
    {"pr_number": 12226, "disposition": "surfaced"},
    {"pr_number": 12238, "disposition": "surfaced"},
    {"pr_number": 12207, "disposition": "surfaced"},
]


def _base_notes(*, en_stability: str = "", zh_stability: str = "", tech_extra: str = "", contrib_extra: str = "") -> str:
    return f"""# LoopX v2.4.5

## Release Decision
**Who should upgrade:** Operators running long-horizon Workbench and Steward loops should upgrade now.
**What this release solves:** Fixes quiet-turn interruption, queued message recovery, rolling upgrades, multi-host session separation, handoff replay, and replan progress retention.
**Breaking changes:** No. Existing persisted state remains compatible.
**How to verify:** Run the identity and health checks after updating.
**Contributors:** Maintainer @example with @enonnay.
```bash
loopx --version
loopx doctor
```

{en_stability}

## State Kernel & Control Plane
- Unified startup and recovery details. {tech_extra}

## Community Contributors
- @enonnay — Workbench recovery and multi-host fixes. {contrib_extra}

## Optional Capability Activation & Use
No new optional capability activation is introduced in this release.

## 中文摘要

### 升级决策
**谁需要升级：**运行长程 Workbench 与管家循环的维护者应立即升级。
**解决了什么：**修复静默超时中断、重启排队丢失、连续升级中断、多宿主会话混淆、交接误报缺证与重规划进展丢失。
**是否有破坏性变更：**无。已有持久状态保持兼容。
**如何验证：**升级后运行上方版本与健康检查。
**贡献者：**由 @example 发布，感谢 @enonnay 贡献。

{zh_stability}

### 状态内核与控制面
- 启动与恢复技术细节。{tech_extra}

### 社区贡献者
- @enonnay — Workbench 恢复与多宿主修复。{contrib_extra}

### 可选能力启用与使用
本版本未新增可选能力启用入口。
"""


_COMPLETE_EN_STABILITY = """## Stability & Quality Improvements

| User symptom | Fix in v2.4.5 | PR |
| --- | --- | --- |
| Quiet long-running turns interrupted prematurely | Fixed quiet-turn idle timeout handling and recovered blank model settings. | [#12215](https://github.com/loopx-project/loopx/pull/12215) |
| Queued Workbench messages lost across restart | Restored accepted queued user text after restart without duplicate execution. | [#12170](https://github.com/loopx-project/loopx/pull/12170) |
| Consecutive rolling upgrades disrupted running turns | Let older turns finish while upgraded services accept new turns. | [#12197](https://github.com/loopx-project/loopx/pull/12197) |
| Same-named sessions across hosts mixed in sidebar | Scoped sidebar session identity by host and session id. | [#12226](https://github.com/loopx-project/loopx/pull/12226) |
| Confirmed handoffs kept reporting missing evidence | Stopped re-flagging already confirmed handoff receipts. | [#12238](https://github.com/loopx-project/loopx/pull/12238) |
| Evidenced progress lost when next step needed replanning | Preserved evidenced task progress across replan transitions. | [#12207](https://github.com/loopx-project/loopx/pull/12207) |
"""

_COMPLETE_ZH_STABILITY = """### 稳定性与质量改进

| 用户遇到的问题 | v2.4.5 的改进 | PR |
| --- | --- | --- |
| 长任务暂时无输出即被中断 | 修复静默超时处理并恢复空白模型配置。 | [#12215](https://github.com/loopx-project/loopx/pull/12215) |
| Workbench 重启后排队消息丢失 | 恢复已接收排队文本且避免重复执行。 | [#12170](https://github.com/loopx-project/loopx/pull/12170) |
| 连续升级影响正在运行的任务 | 旧任务继续完成，新任务由升级后服务接管。 | [#12197](https://github.com/loopx-project/loopx/pull/12197) |
| 多台机器同名会话混淆 | 按宿主与会话身份隔离侧栏记录。 | [#12226](https://github.com/loopx-project/loopx/pull/12226) |
| 已确认交接仍反复提示缺证 | 修复已确认交接回执的重复判定。 | [#12238](https://github.com/loopx-project/loopx/pull/12238) |
| 下一步需重规划时已有进展丢失 | 重规划切换时保留有证据支撑的任务进展。 | [#12207](https://github.com/loopx-project/loopx/pull/12207) |
"""


def test_release_checks_one_snapshot_and_rereads_on_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    smoke = _load_smoke_module()
    notes = tmp_path / "notes.md"
    notes.write_text("incomplete", encoding="utf-8")
    read = smoke.read

    def replace_after_read(path: Path) -> str:
        body = read(path)
        notes.write_text(_base_notes(), encoding="utf-8")
        return body

    monkeypatch.setattr(smoke, "read", replace_after_read)
    with pytest.raises(AssertionError, match="Release Decision"):
        smoke.validate_release_notes(notes, surfaces=[], expect_no_optional_capability_changes=True)
    smoke.validate_release_notes(notes, surfaces=[], expect_no_optional_capability_changes=True)


def test_v245_six_fix_replay_catches_post_prep_omissions_and_buried_fixes(tmp_path: Path) -> None:
    smoke = _load_smoke_module()
    # Replay the exact pre-fix v2.4.5 tag shape:
    # - #12226 and #12238 merged after last release-note prep and are completely missing;
    # - #12215, #12170, #12197, #12207 exist only in buried technical prose / Contributors.
    pre_fix_path = tmp_path / "v2.4.5-pre-fix.md"
    pre_fix_path.write_text(
        _base_notes(
            tech_extra="[#12215](https://github.com/loopx-project/loopx/pull/12215) "
            "[#12197](https://github.com/loopx-project/loopx/pull/12197) "
            "[#12207](https://github.com/loopx-project/loopx/pull/12207)",
            contrib_extra="[#12170](https://github.com/loopx-project/loopx/pull/12170)",
        ),
        encoding="utf-8",
    )

    # Legacy check (without material_fixes) passes blindly -> reproduces before-fix miss.
    smoke.validate_release_notes(
        pre_fix_path,
        surfaces=[],
        expect_no_optional_capability_changes=True,
    )

    # New check catches BOTH missing post-prep fixes and buried/contributors-only fixes.
    with pytest.raises(AssertionError) as exc_info:
        smoke.validate_release_notes(
            pre_fix_path,
            surfaces=[],
            expect_no_optional_capability_changes=True,
            material_fixes=V245_SIX_FIXES,
        )
    msg = str(exc_info.value)
    assert "missing_from_release_notes:#12226" in msg
    assert "missing_from_release_notes:#12238" in msg
    for buried in (12215, 12170, 12197, 12207):
        assert f"buried_in_contributors_or_technical_section:#{buried}" in msg


def test_contributors_only_bare_links_bilingual_and_channel_omissions_are_rejected(tmp_path: Path) -> None:
    smoke = _load_smoke_module()

    # 1. Stability section exists, but #12226 is missing, #12170 is only in Contributors,
    #    and #12215 is a bare PR link without user outcome prose.
    broken = tmp_path / "broken.md"
    broken.write_text(
        _base_notes(
            en_stability=(
                "## Stability & Quality Improvements\n\n"
                "- [#12215](https://github.com/loopx-project/loopx/pull/12215)\n"
                "- Rolling upgrades keep running turns safe. [#12197](https://github.com/loopx-project/loopx/pull/12197)\n"
            ),
            zh_stability=(
                "### 稳定性与质量改进\n\n"
                "- 静默超时不再误中断长任务。[#12215](https://github.com/loopx-project/loopx/pull/12215)\n"
            ),
            contrib_extra="[#12170](https://github.com/loopx-project/loopx/pull/12170)",
        ),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError) as exc_info:
        smoke.validate_release_notes(
            broken,
            surfaces=[],
            expect_no_optional_capability_changes=True,
            material_fixes=[
                {"pr_number": 12215, "disposition": "surfaced"},
                {"pr_number": 12170, "disposition": "surfaced"},
                {"pr_number": 12197, "disposition": "surfaced"},
                {"pr_number": 12226, "disposition": "surfaced"},
            ],
        )
    err = str(exc_info.value)
    assert "insufficient_user_outcome_text:en:#12215" in err
    assert "buried_in_contributors_or_technical_section:#12170" in err
    assert "missing_from_chinese_stability_section:#12197" in err
    assert "missing_from_release_notes:#12226" in err

    # 2. Complete bilingual notes pass, but omitting #12238 from a synced channel body fails.
    complete_path = tmp_path / "complete.md"
    complete_body = _base_notes(
        en_stability=_COMPLETE_EN_STABILITY,
        zh_stability=_COMPLETE_ZH_STABILITY,
    )
    complete_path.write_text(complete_body, encoding="utf-8")
    smoke.validate_release_notes(
        complete_path,
        surfaces=[],
        expect_no_optional_capability_changes=True,
        material_fixes=V245_SIX_FIXES,
        channel_bodies={
            "github_release": complete_body,
            "feishu_guide": _COMPLETE_ZH_STABILITY,
        },
    )

    feishu_missing_12238 = "\n".join(
        line for line in _COMPLETE_ZH_STABILITY.splitlines() if "12238" not in line
    )
    with pytest.raises(AssertionError, match="channel_omission:feishu_guide:#12238"):
        smoke.validate_release_notes(
            complete_path,
            surfaces=[],
            expect_no_optional_capability_changes=True,
            material_fixes=V245_SIX_FIXES,
            channel_bodies={"feishu_guide": feishu_missing_12238},
        )

    # 3. Trivial hotfix (empty material_fixes) and evidenced exclusion pass cleanly.
    trivial_path = tmp_path / "trivial.md"
    trivial_path.write_text(_base_notes(), encoding="utf-8")
    smoke.validate_release_notes(
        trivial_path,
        surfaces=[],
        expect_no_optional_capability_changes=True,
        material_fixes=[],
    )
    smoke.validate_release_notes(
        trivial_path,
        surfaces=[],
        expect_no_optional_capability_changes=True,
        material_fixes=[
            {
                "pr_number": 12299,
                "disposition": "excluded",
                "exclusion_reason": "Internal CI fixture cleanup with no user-facing impact.",
            }
        ],
    )

    # 4. Real CLI invocation with --material-fix-manifest and --channel-body passes.
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({"material_fixes": V245_SIX_FIXES}), encoding="utf-8")
    feishu_path = tmp_path / "feishu.md"
    feishu_path.write_text(_COMPLETE_ZH_STABILITY, encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(SMOKE_PATH),
            "--release-notes",
            str(complete_path),
            "--expect-no-optional-capability-changes",
            "--material-fix-manifest",
            str(manifest_path),
            "--channel-body",
            f"feishu_guide={feishu_path}",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_patch_cumulative_reevaluation_trigger_distinguishes_hotfix_from_large_patch(
    tmp_path: Path,
) -> None:
    evals = tmp_path / "evaluations"
    shutil.copytree(REPO_ROOT / "docs" / "product" / "releases" / "evaluations", evals)
    candidate_commit = "d5e3479fa6d6c68a538ff6b02253d6659c5184d7"
    candidate = {
        "package_version": "2.4.5",
        "git_commit": candidate_commit,
        "git_tree": "1" * 40,
    }

    # 1. Trivial hotfix (2 PRs, 1 bugfix): inherits v2.4.0 baseline with zero false positives or uplift.
    trivial = validate_release_evaluation_gate(
        evaluations_dir=evals,
        candidate_source=candidate,
        prior_stable_version="2.4.4",
        patch_change_summary={"merged_pr_count": 2, "material_fix_count": 1},
    )
    assert trivial["ready"] is True, trivial
    assert trivial["a_scale_score"] == 52.3
    assert trivial["b_scale_score"] == 60.1
    assert trivial["patch_reevaluation"]["triggered"] is False
    assert trivial["patch_reevaluation"]["mode"] == "trivial_hotfix_parent_inheritance"

    # 2. v2.4.5-scale cumulative patch (257 PRs, 6 material fixes) without fresh eval or rationale -> fails closed.
    blocked = validate_release_evaluation_gate(
        evaluations_dir=evals,
        candidate_source=candidate,
        prior_stable_version="2.4.4",
        patch_change_summary={"merged_pr_count": 257, "material_fix_count": 6},
    )
    assert blocked["ready"] is False
    assert "patch_cumulative_reevaluation_required:v2.4.5" in blocked["issues"]

    # 3. Malformed rationale claiming uplift -> rejected (never auto-inflates score).
    bad_rationale = validate_release_evaluation_gate(
        evaluations_dir=evals,
        candidate_source=candidate,
        prior_stable_version="2.4.4",
        patch_change_summary={
            "merged_pr_count": 257,
            "material_fix_count": 6,
            "patch_inheritance_rationale": {
                "reason": "Lots of PRs merged so score should stay.",
                "reviewed_pr_range": "v2.4.4..v2.4.5",
                "no_capability_uplift_claimed": False,
            },
        },
    )
    assert bad_rationale["ready"] is False
    assert "patch_inheritance_rationale_must_confirm_no_uplift" in bad_rationale["issues"]

    # 4. Explicit structured inheritance rationale -> passes cleanly while preserving parent baseline score.
    explicit_inherit = validate_release_evaluation_gate(
        evaluations_dir=evals,
        candidate_source=candidate,
        prior_stable_version="2.4.4",
        patch_change_summary={
            "merged_pr_count": 257,
            "material_fix_count": 6,
            "patch_inheritance_rationale": {
                "reason": "Audited all merged PRs; strictly bugfixes with no net rubric_v1 capability uplift.",
                "reviewed_pr_range": "v2.4.4..v2.4.5",
                "no_capability_uplift_claimed": True,
            },
        },
    )
    assert explicit_inherit["ready"] is True, explicit_inherit
    assert explicit_inherit["a_scale_score"] == 52.3
    assert explicit_inherit["patch_reevaluation"]["mode"] == "explicit_parent_inheritance_rationale"

    # 5. Candidate-matched fresh rubric_v1 rolling_main_context on current.json -> passes with fresh_candidate_reevaluation.
    current_path = evals / "current.json"
    current = json.loads(current_path.read_text(encoding="utf-8"))
    current["rolling_main_context"] = {
        "target_commit": candidate_commit,
        "rubric_version": "rubric_v1",
        "a_scale": {"score": 55.5},
        "b_scale": {"score": 63.8},
    }
    current_path.write_text(json.dumps(current, indent=2), encoding="utf-8")
    fresh = validate_release_evaluation_gate(
        evaluations_dir=evals,
        candidate_source=candidate,
        prior_stable_version="2.4.4",
        patch_change_summary={"merged_pr_count": 257, "material_fix_count": 6},
    )
    assert fresh["ready"] is True, fresh
    assert fresh["patch_reevaluation"]["mode"] == "fresh_candidate_reevaluation"
