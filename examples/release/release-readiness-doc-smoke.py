#!/usr/bin/env python3
"""Validate the public release-readiness doc wiring."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import re
import tempfile


ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "product" / "release-readiness.md"
TEMPLATE = ROOT / "docs" / "product" / "release-note-template.md"
README = ROOT / "README.md"
DOCS_INDEX = ROOT / "docs" / "README.md"
PRODUCT_INDEX = ROOT / "docs" / "product" / "README.md"
INSTALL_GUIDE = ROOT / "docs" / "guides" / "installing-loopx.md"

FORBIDDEN_PUBLIC_STRINGS = [
    "/Users/",
    "/private/tmp/",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "raw_thread",
    "session_history",
    "verifier_output_tail",
    "ACTIVE_GOAL_STATE.md:",
]

ENGLISH_USAGE_HEADING = "## Optional Capability Activation & Use"
CHINESE_USAGE_HEADING = "### 可选能力启用与使用"
ENGLISH_DECISION_HEADING = "## Release Decision"
CHINESE_DECISION_HEADING = "### 升级决策"
ENGLISH_STABILITY_HEADING = "## Stability & Quality Improvements"
CHINESE_STABILITY_HEADING = "### 稳定性与质量改进"
ENGLISH_DECISION_FIELDS = (
    "**Who should upgrade:**",
    "**What this release solves:**",
    "**Breaking changes:**",
    "**How to verify:**",
    "**Contributors:**",
)
CHINESE_DECISION_FIELDS = (
    "**谁需要升级：**",
    "**解决了什么：**",
    "**是否有破坏性变更：**",
    "**如何验证：**",
    "**贡献者：**",
)
ENGLISH_NO_CHANGES = "No new optional capability activation is introduced in this release."
CHINESE_NO_CHANGES = "本版本未新增可选能力启用入口。"
ENGLISH_USAGE_FIELDS = (
    "**Activation:**",
    "**Validation:**",
    "**Disable / rollback:**",
    "**Authority boundary:**",
    "**Docs:**",
)
CHINESE_USAGE_FIELDS = (
    "**启用：**",
    "**验证：**",
    "**停用 / 回退：**",
    "**权限边界：**",
    "**文档：**",
)


def read(path: Path) -> str:
    if not path.exists():
        raise AssertionError(f"missing expected file: {path.relative_to(ROOT)}")
    return path.read_text(encoding="utf-8")


def compact(text: str) -> str:
    return " ".join(text.split())


def assert_contains(text: str, needle: str, label: str) -> None:
    if needle not in text:
        raise AssertionError(f"{label} missing {needle!r}")


def read_public(path: Path) -> str:
    text = read(path)
    try:
        label = str(path.relative_to(ROOT))
    except ValueError:
        label = path.name
    for forbidden in FORBIDDEN_PUBLIC_STRINGS:
        if forbidden in text:
            raise AssertionError(f"{label} contains forbidden string {forbidden!r}")
    return text


def heading_level(line: str) -> int | None:
    match = re.match(r"^(#+)\s+", line)
    return len(match.group(1)) if match else None


def section(text: str, heading: str) -> str:
    lines = text.splitlines()
    level = heading_level(heading)
    assert level is not None
    start: int | None = None
    fence: tuple[str, int] | None = None
    for index, line in enumerate(lines):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker:
            delimiter, suffix = marker.groups()
            if fence is None:
                if delimiter[0] != "`" or "`" not in suffix:
                    fence = (delimiter[0], len(delimiter))
            elif delimiter[0] == fence[0] and len(delimiter) >= fence[1] and not suffix.strip():
                fence = None
            continue
        if fence is not None:
            continue
        if start is None:
            if line == heading:
                start = index
            continue
        candidate_level = heading_level(line)
        if candidate_level is not None and candidate_level <= level:
            return "\n".join(lines[start + 1 : index])
    if start is None:
        raise AssertionError(f"release notes missing heading {heading!r}")
    return "\n".join(lines[start + 1 :])


def validate_surface_entry(
    *,
    usage_section: str,
    heading: str,
    required_fields: tuple[str, ...],
    language: str,
) -> None:
    entry = section(usage_section, heading)
    for field in required_fields:
        assert_contains(entry, field, f"{language} usage entry {heading!r}")
    if "```bash" not in entry:
        raise AssertionError(f"{language} usage entry {heading!r} has no runnable bash example")
    docs_field = re.escape(required_fields[-1])
    if not re.search(rf"{docs_field}[^\n]*https://[^)\s]+", entry):
        raise AssertionError(
            f"{language} usage entry {heading!r} has no canonical link in its docs field"
        )


def decision_field_value(decision: str, field: str, language: str) -> str:
    match = re.search(rf"^{re.escape(field)}\s*(.+)$", decision, re.MULTILINE)
    if not match:
        raise AssertionError(f"{language} release decision missing a value for {field!r}")
    value = match.group(1).strip()
    if len(value) < 8 or "<" in value or ">" in value:
        raise AssertionError(
            f"{language} release decision has an empty or placeholder value for {field!r}"
        )
    return value


def validate_release_decision(body: str) -> None:
    english = section(body, ENGLISH_DECISION_HEADING)
    english_values = {
        field: decision_field_value(english, field, "English")
        for field in ENGLISH_DECISION_FIELDS
    }
    breaking = english_values["**Breaking changes:**"].casefold()
    if not re.match(r"^(no|yes)\b", breaking):
        raise AssertionError("English breaking decision must start with 'No.' or 'Yes.'")
    contributors = english_values["**Contributors:**"].casefold()
    if "@" not in contributors and "no community contribution" not in contributors:
        raise AssertionError(
            "English contributors decision must name a handle or explicitly state "
            "that there was no community contribution"
        )
    if "```bash" not in english:
        raise AssertionError("English release decision has no runnable verification block")

    chinese_summary = section(body, "## 中文摘要")
    chinese = section(chinese_summary, CHINESE_DECISION_HEADING)
    chinese_values = {
        field: decision_field_value(chinese, field, "Chinese")
        for field in CHINESE_DECISION_FIELDS
    }
    breaking_zh = chinese_values["**是否有破坏性变更：**"]
    if not breaking_zh.startswith(("无", "有", "否", "是")):
        raise AssertionError("Chinese breaking decision must start with 无/有/否/是")
    contributors_zh = chinese_values["**贡献者：**"]
    if "@" not in contributors_zh and not any(
        phrase in contributors_zh for phrase in ("无社区贡献", "没有社区贡献")
    ):
        raise AssertionError(
            "Chinese contributors decision must name a handle or explicitly state "
            "that there was no community contribution"
        )


def _pr_reference_pattern(pr_number: int) -> re.Pattern[str]:
    return re.compile(rf"(?<!\d)#{pr_number}\b|/pull/{pr_number}(?!\d)")


def _matching_outcome_lines(section_text: str, pr_number: int) -> list[str]:
    pattern = _pr_reference_pattern(pr_number)
    matches: list[str] = []
    for raw_line in section_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("| ---"):
            continue
        if pattern.search(line):
            matches.append(line)
    return matches


def _meaningful_outcome_chars(line: str) -> int:
    stripped = re.sub(r"\[#\d+\]\([^)]+\)", "", line)
    stripped = re.sub(r"https?://\S+", "", stripped)
    stripped = re.sub(r"#\d+\b", "", stripped)
    stripped = re.sub(r"[\|\-\*`_\s:：,，.。;；()（）\[\]]+", "", stripped)
    return len(stripped)


def validate_material_fix_coverage(
    body: str,
    *,
    material_fixes: Sequence[Mapping[str, object]],
    channel_bodies: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Verify final-range material user-visible fixes are surfaced in both languages.

    Prevents post-prep candidate churn from silently dropping fixes or burying
    them in Contributors / bare PR links / opaque technical bullets.
    """
    surfaced_prs: list[int] = []
    excluded_prs: list[int] = []
    for index, raw_fix in enumerate(material_fixes):
        if not isinstance(raw_fix, Mapping):
            raise AssertionError(f"material_fixes[{index}] must be an object")
        pr_number = raw_fix.get("pr_number")
        if type(pr_number) is not int or pr_number <= 0:
            raise AssertionError(f"material_fixes[{index}].pr_number must be a positive int")
        disposition = str(raw_fix.get("disposition") or "").strip()
        if disposition == "excluded":
            reason = str(raw_fix.get("exclusion_reason") or "").strip()
            if len(reason) < 12:
                raise AssertionError(
                    f"material fix #{pr_number} excluded without concrete exclusion_reason"
                )
            excluded_prs.append(pr_number)
        elif disposition == "surfaced":
            surfaced_prs.append(pr_number)
        else:
            raise AssertionError(
                f"material fix #{pr_number} has unsupported disposition {disposition!r}"
            )

    if not surfaced_prs:
        return {
            "surfaced_prs": [],
            "excluded_prs": excluded_prs,
            "channels_checked": sorted(channel_bodies or {}),
        }

    # Verify placement right after Release Decision / 升级决策
    english_decision_pos = body.find(ENGLISH_DECISION_HEADING)
    english_stability_pos = body.find(ENGLISH_STABILITY_HEADING)
    if english_stability_pos == -1:
        missing_all = [
            f"missing_from_release_notes:#{pr}"
            if not _pr_reference_pattern(pr).search(body)
            else f"buried_in_contributors_or_technical_section:#{pr}"
            for pr in surfaced_prs
        ]
        raise AssertionError(
            f"release notes missing {ENGLISH_STABILITY_HEADING!r} for surfaced material fixes: "
            + ", ".join(missing_all)
        )
    if english_decision_pos != -1 and english_stability_pos < english_decision_pos:
        raise AssertionError(
            f"{ENGLISH_STABILITY_HEADING!r} must appear after {ENGLISH_DECISION_HEADING!r}"
        )

    chinese_summary = section(body, "## 中文摘要")
    chinese_decision_pos = chinese_summary.find(CHINESE_DECISION_HEADING)
    chinese_stability_pos = chinese_summary.find(CHINESE_STABILITY_HEADING)
    if chinese_stability_pos == -1:
        raise AssertionError(
            f"Chinese summary missing {CHINESE_STABILITY_HEADING!r} for surfaced material fixes"
        )
    if chinese_decision_pos != -1 and chinese_stability_pos < chinese_decision_pos:
        raise AssertionError(
            f"{CHINESE_STABILITY_HEADING!r} must appear after {CHINESE_DECISION_HEADING!r}"
        )

    english_stability = section(body, ENGLISH_STABILITY_HEADING)
    chinese_stability = section(chinese_summary, CHINESE_STABILITY_HEADING)
    errors: list[str] = []
    for pr in surfaced_prs:
        en_lines = _matching_outcome_lines(english_stability, pr)
        zh_lines = _matching_outcome_lines(chinese_stability, pr)
        in_body = bool(_pr_reference_pattern(pr).search(body))
        if not en_lines and not zh_lines:
            if not in_body:
                errors.append(f"missing_from_release_notes:#{pr}")
            else:
                errors.append(f"buried_in_contributors_or_technical_section:#{pr}")
            continue
        if not en_lines:
            errors.append(f"missing_from_english_stability_section:#{pr}")
        elif max(_meaningful_outcome_chars(line) for line in en_lines) < 16:
            errors.append(f"insufficient_user_outcome_text:en:#{pr}")
        if not zh_lines:
            errors.append(f"missing_from_chinese_stability_section:#{pr}")
        elif max(_meaningful_outcome_chars(line) for line in zh_lines) < 12:
            errors.append(f"insufficient_user_outcome_text:zh:#{pr}")

    for channel_name, channel_text in sorted((channel_bodies or {}).items()):
        for pr in surfaced_prs:
            ch_lines = _matching_outcome_lines(channel_text, pr)
            if not ch_lines:
                errors.append(f"channel_omission:{channel_name}:#{pr}")
            elif max(_meaningful_outcome_chars(line) for line in ch_lines) < 12:
                errors.append(f"channel_bare_link_only:{channel_name}:#{pr}")

    if errors:
        raise AssertionError(
            "material fix coverage check failed: " + ", ".join(errors)
        )
    return {
        "surfaced_prs": surfaced_prs,
        "excluded_prs": excluded_prs,
        "channels_checked": sorted(channel_bodies or {}),
    }


def validate_release_notes(
    path: Path,
    *,
    surfaces: list[str],
    expect_no_optional_capability_changes: bool,
    material_fixes: Sequence[Mapping[str, object]] | None = None,
    channel_bodies: Mapping[str, str] | None = None,
) -> None:
    body = read_public(path)
    if body.count("```") % 2:
        raise AssertionError("release notes contain an unbalanced fenced code block")

    validate_release_decision(body)
    if material_fixes is not None:
        validate_material_fix_coverage(
            body,
            material_fixes=material_fixes,
            channel_bodies=channel_bodies,
        )
    english = section(body, ENGLISH_USAGE_HEADING)
    chinese_summary = section(body, "## 中文摘要")
    chinese = section(chinese_summary, CHINESE_USAGE_HEADING)

    if expect_no_optional_capability_changes:
        if surfaces:
            raise AssertionError(
                "--expect-no-optional-capability-changes cannot be combined with --surface"
            )
        assert_contains(english, ENGLISH_NO_CHANGES, "English no-change declaration")
        assert_contains(chinese, CHINESE_NO_CHANGES, "Chinese no-change declaration")
        return

    if not surfaces:
        raise AssertionError(
            "release-note validation requires at least one --surface or "
            "--expect-no-optional-capability-changes"
        )

    if len(set(surfaces)) != len(surfaces):
        raise AssertionError("release-note validation received duplicate --surface values")

    for surface in surfaces:
        validate_surface_entry(
            usage_section=english,
            heading=f"### {surface}",
            required_fields=ENGLISH_USAGE_FIELDS,
            language="English",
        )
        validate_surface_entry(
            usage_section=chinese,
            heading=f"#### {surface}",
            required_fields=CHINESE_USAGE_FIELDS,
            language="Chinese",
        )


def validate_release_notes_gate_self_test() -> None:
    def fixture(english_usage: str, chinese_usage: str) -> str:
        return f"""# Example

{ENGLISH_DECISION_HEADING}
**Who should upgrade:** Operators affected by the scheduler fix should upgrade now.
**What this release solves:** It prevents a due monitor from missing its next wake.
**Breaking changes:** No. Existing persisted state remains compatible.
**How to verify:** Run the following identity and behavior checks after updating.
**Contributors:** Maintainer @example prepared this release; no community contribution was included.
```bash
loopx --version
loopx doctor
```

{ENGLISH_USAGE_HEADING}

{english_usage}

## Validation

## 中文摘要

{CHINESE_DECISION_HEADING}
**谁需要升级：**受 scheduler 修复影响的 operator 应立即升级。
**解决了什么：**本版本避免到期 monitor 错过下一次唤醒。
**是否有破坏性变更：**无。已有持久状态保持兼容。
**如何验证：**升级后运行上方 identity 与 behavior 检查。
**贡献者：**由 maintainer @example 准备，本版本无社区贡献。

{CHINESE_USAGE_HEADING}

{chinese_usage}

### 验证
"""
    valid = fixture(
        """### Example Surface
**Activation:** Enable the example.
**Validation:** Read it back.
**Disable / rollback:** Disable the example.
**Authority boundary:** No authority is granted.
**Docs:** https://example.com/docs.
```bash
loopx example --check
```""",
        """#### Example Surface
**启用：**启用示例。
**验证：**读回示例。
**停用 / 回退：**停用示例。
**权限边界：**不授予额外权限。
**文档：**https://example.com/docs。
```bash
loopx example --check
```""",
    )
    no_changes = fixture(ENGLISH_NO_CHANGES, CHINESE_NO_CHANGES)

    def assert_rejected(path: Path, body: str, message: str) -> None:
        path.write_text(body, encoding="utf-8")
        try:
            validate_release_notes(
                path,
                surfaces=["Example Surface"],
                expect_no_optional_capability_changes=False,
            )
        except AssertionError:
            return
        raise AssertionError(message)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        valid_path = tmp_path / "valid.md"
        no_changes_path = tmp_path / "no-changes.md"
        valid_path.write_text(valid, encoding="utf-8")
        no_changes_path.write_text(no_changes, encoding="utf-8")
        validate_release_notes(
            valid_path,
            surfaces=["Example Surface"],
            expect_no_optional_capability_changes=False,
        )
        code_comments_path = tmp_path / "code-comments.md"
        code_comments_path.write_text(
            valid.replace(
                "loopx example --check",
                "# Prepare the readback\n## Validation\nloopx example --check",
            ),
            encoding="utf-8",
        )
        validate_release_notes(
            code_comments_path,
            surfaces=["Example Surface"],
            expect_no_optional_capability_changes=False,
        )
        assert_rejected(
            tmp_path / "code-only-surface.md",
            valid.replace("### Example Surface", "```bash\n### Example Surface\n```", 1),
            "release-note gate accepted a surface heading inside a code fence",
        )
        validate_release_notes(
            no_changes_path,
            surfaces=[],
            expect_no_optional_capability_changes=True,
        )
        assert_rejected(
            tmp_path / "missing-rollback.md",
            valid.replace("**Disable / rollback:**", "", 1),
            "release-note gate accepted a missing rollback field",
        )
        assert_rejected(
            tmp_path / "ambiguous-breaking.md",
            valid.replace(
                "**Breaking changes:** No.",
                "**Breaking changes:** Review compatibility notes.",
                1,
            ),
            "release-note gate accepted an ambiguous breaking decision",
        )
        assert_rejected(
            tmp_path / "missing-contributors.md",
            valid.replace(
                "**Contributors:** Maintainer @example prepared this release; "
                "no community contribution was included.",
                "**Contributors:** See the commit history.",
                1,
            ),
            "release-note gate accepted an unspecified contributor decision",
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--release-notes",
        type=Path,
        help="Validate an exact final GitHub release body stored in this file.",
    )
    parser.add_argument(
        "--surface",
        action="append",
        default=[],
        help="New or materially changed optional capability/workflow/host surface. Repeatable.",
    )
    parser.add_argument(
        "--expect-no-optional-capability-changes",
        action="store_true",
        help="Require explicit bilingual declarations that this release adds no optional surface.",
    )
    parser.add_argument(
        "--material-fix-manifest",
        type=Path,
        help="Optional JSON manifest declaring final-range material user-visible fixes to reconcile.",
    )
    parser.add_argument(
        "--channel-body",
        action="append",
        default=[],
        metavar="CHANNEL=PATH",
        help="Optional synced channel body (e.g. github_release=..., feishu_guide=...) to check against surfaced material fixes.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    paths = (DOC, TEMPLATE, README, DOCS_INDEX, PRODUCT_INDEX, INSTALL_GUIDE)
    checked = {path: read_public(path) for path in paths}

    doc = compact(checked[DOC])
    for required in [
        "Status: stable maintainer contract.",
        "## Supported Install And Update Paths",
        "loopx update check",
        "loopx update plan",
        "loopx update apply",
        "package acquisition, host-material delivery, core runtime activation",
        "installation guide's active-layer checklist",
        "## Atomic Local Promotion Failure Matrix",
        "examples/release/release-promotion-concurrency-smoke.py",
        "examples/release/local-install-promotion-boundary-smoke.py",
        "Before default symlink swap?",
        "canary_only_untrusted_checkout",
        "explicit_override",
        "## Named Version Contract",
        "LoopX releases are tagged and built from GitHub",
        "when its Trusted Publisher gate passes, PyPI",
        "The version source is `loopx.__version__`, mirrored by `pyproject.toml`",
        "examples/release/release-version-contract-smoke.py",
        "### Improve tests during every release",
        "每次发布同步精简测试并提速",
        "## Compatibility Gate",
        "examples/release/codex-cli-no-clone-release-verification-smoke.py",
        "examples/release/release-readiness-doc-smoke.py",
        "loopx canary release-qualification",
        "exact_release_commit_qualification_manifest_v0",
        "--verify-tree-repo",
        "--verify-tree-revision",
        "receipt-verify-tree.json",
        "qualifications.verify_tree",
        "same Git commit, Git tree id, package version, and version tag",
        "## Canary Model",
        "catalog-informed readiness slice",
        "near-E2E",
        "do not add new IPs solely to describe a validation bundle",
        "examples/canary/canary-promotion-readiness-smoke.py --no-write-evidence",
        "python3 -m loopx.cli canary smoke-suite --profile public-smoke-watch --jobs 4 --timeout-seconds 60",
        "python3 examples/run-smokes.py --suite full-public --jobs 4 --timeout-seconds 60",
        "## What Is Safe To Depend On",
        "loopx doctor",
        "quota should-run",
        "/loopx-global-summary",
        "benchmark runner behavior, scoring, upload",
        "## Release Note Checklist",
        "[release note template](release-note-template.md)",
        "### Personal Feishu Release Guide",
        "Select illustrations from merged PR descriptions",
        "Match downloaded images to the selected originals",
        "`## Release Decision`",
        "`**Who should upgrade:**`",
        "`**What this release solves:**`",
        "`**Breaking changes:**`",
        "`**How to verify:**`",
        "`**Contributors:**`",
        "`### 升级决策`",
        "`**谁需要升级：**`",
        "`**解决了什么：**`",
        "`**是否有破坏性变更：**`",
        "`**如何验证：**`",
        "`**贡献者：**`",
        "`## Stability & Quality Improvements`",
        "`### 稳定性与质量改进`",
        "Final-Range Material-Fix Reconciliation & Channel Parity",
        "patch_inheritance_rationale",
        "prominent `## Community Contributors` section",
        "after the English product groups",
        "tag-to-tag Git range and merged pull-request metadata",
        "external or first-time contributors",
        "Do not list or thank `@huangruiteng`",
        "founder stewardship is implicit",
        "Omit the section when the tag range contains no eligible community contribution",
        "`### 社区贡献者` after the Chinese product groups",
        "Omit both language sections together",
        "same people, pull-request links, and concrete contribution scope",
        "Optional capability activation",
        "If no persistent switch exists",
        "final GitHub release body",
        "--release-notes <final-release-body.md>",
        "--expect-no-optional-capability-changes",
        "**Activation:**",
        "**Validation:**",
        "**Disable / rollback:**",
        "**Authority boundary:**",
        "**Docs:**",
        "**启用：**",
        "**验证：**",
        "**停用 / 回退：**",
        "**权限边界：**",
        "**文档：**",
        "### Capability Narrative Gate",
        "**User outcome**",
        "**Shipped layer**",
        "**Last-mile boundary**",
        "A built-in capability is not an optional extension",
        "Do not overclaim a complete workflow",
        "public/private scan",
        "## 中文摘要",
        "Bilingual releases must preserve these same group boundaries",
        "mirrors the English group structure and material claims",
    ]:
        assert_contains(doc, required, "release-readiness doc")

    install_guide = compact(checked[INSTALL_GUIDE])
    for required in [
        "### Verify The Active Layers",
        "loopx update check",
        "skill_delivery.status",
        "loopx doctor --deep",
        "loopx extension doctor --all-enabled --execute --format json",
        "runtime_activation_qualification",
        "ordinary pip and pipx users should stay on the tagged package channel",
    ]:
        assert_contains(install_guide, required, "installation guide")

    root_readme = checked[README]
    docs_index = checked[DOCS_INDEX]
    product_index = checked[PRODUCT_INDEX]
    assert_contains(root_readme, "docs/product/release-readiness.md", "root README")
    assert_contains(docs_index, "product/release-readiness.md", "docs index")
    assert_contains(product_index, "release-readiness.md", "product index")
    assert_contains(product_index, "release-note-template.md", "product index")

    template = checked[TEMPLATE]
    for required in [
        "release-readiness.md#personal-feishu-release-guide",
        ENGLISH_DECISION_HEADING,
        *ENGLISH_DECISION_FIELDS,
        "## State Kernel & Control Plane",
        "## Capabilities & Workflows",
        "## Quality & Testing",
        "## Benchmarks & Integrations",
        "## Documentation & Compatibility",
        "## Community Contributors",
        ENGLISH_USAGE_HEADING,
        *ENGLISH_USAGE_FIELDS,
        ENGLISH_NO_CHANGES,
        "## Install / Update",
        "## 中文摘要",
        CHINESE_DECISION_HEADING,
        *CHINESE_DECISION_FIELDS,
        CHINESE_USAGE_HEADING,
        *CHINESE_USAGE_FIELDS,
        CHINESE_NO_CHANGES,
        "### 发布验证",
    ]:
        assert_contains(template, required, "release-note template")

    validate_release_notes_gate_self_test()
    if args.release_notes is not None:
        material_fixes = None
        if args.material_fix_manifest is not None:
            raw_manifest = json.loads(read(args.material_fix_manifest))
            if not isinstance(raw_manifest, Mapping) or not isinstance(
                raw_manifest.get("material_fixes"), list
            ):
                raise AssertionError(
                    "--material-fix-manifest must be a JSON object with a material_fixes list"
                )
            material_fixes = raw_manifest["material_fixes"]
        channel_bodies: dict[str, str] = {}
        for spec in args.channel_body:
            if "=" not in spec:
                raise AssertionError(f"--channel-body must use CHANNEL=PATH, got {spec!r}")
            channel_name, raw_channel_path = spec.split("=", 1)
            channel_bodies[channel_name.strip()] = read(Path(raw_channel_path.strip()))
        validate_release_notes(
            args.release_notes,
            surfaces=args.surface,
            expect_no_optional_capability_changes=(
                args.expect_no_optional_capability_changes
            ),
            material_fixes=material_fixes,
            channel_bodies=channel_bodies or None,
        )
    elif args.surface or args.expect_no_optional_capability_changes or args.material_fix_manifest or args.channel_body:
        raise AssertionError(
            "--surface, --expect-no-optional-capability-changes, --material-fix-manifest, and --channel-body require --release-notes"
        )

    print("release-readiness-doc-smoke ok")


if __name__ == "__main__":
    main()
