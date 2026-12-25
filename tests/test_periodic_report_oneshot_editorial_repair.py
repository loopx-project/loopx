"""Regression tests for pre-freeze periodic-report editorial prevalidation and 1-shot repair."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.native_chat.steward_turn_execution import (
    _maybe_repair_periodic_report_editorial_response,
)
from loopx.capabilities.periodic_report.cadence_journal import (
    admit_cadence_window,
    cadence_intent,
)
from loopx.capabilities.periodic_report.machine_defaults import (
    resolve_goal_periodic_report_subscription,
)
from loopx.capabilities.periodic_report.pending_intent import (
    EDITORIAL_RESPONSE_SCHEMA,
    EditorialResponseValidationError,
    _build_editorial_request,
    _canonical_digest,
)
from loopx.capabilities.periodic_report.private_generation import (
    attempt_directory,
    freeze_private_report,
    prevalidate_private_report,
)
from loopx.registry import atomic_write_json


def _valid_editorial_response(request: dict[str, Any]) -> dict[str, Any]:
    facts = request["facts"]
    ref = facts[0]["source_ref"]
    def _d(label: str, value: str) -> dict[str, str]:
        return {"label": label, "text": value}
    return {
        "schema_version": EDITORIAL_RESPONSE_SCHEMA,
        "request_digest": request["request_digest"],
        "language": "zh-CN",
        "title": "阶段进展与系统稳定性复盘报告",
        "kicker": "阶段分析周报",
        "highlights": [
            {"highlight_id": "closed_items", "value": "6项", "label": "窗内闭环", "detail": "主链路回归全部通过验证"},
            {"highlight_id": "zero_blockers", "value": "0次", "label": "阻断故障", "detail": "核心调度与交付运行平稳"},
        ],
        "sections": [
            {
                "section_id": "overview",
                "title": "全景判断",
                "items": [
                    {
                        "title": "整体交付保持稳定推进",
                        "summary": "本周期内所有核心任务均按计划完成验证与回读确认，系统运行状态稳定。",
                        "source_ref": ref,
                        "details": [_d("健康检查", "核心服务健康检查通过"), _d("告警状态", "无未结阻断性告警")],
                    }
                ],
            },
            {
                "section_id": "problem_map",
                "title": "问题版图",
                "items": [
                    {
                        "title": "长尾格式校验失败风险",
                        "summary": "少量结构化字段超界会导致整轮报告直接中断，需要前置校验兜底。",
                        "source_ref": ref,
                        "details": [_d("边界风险", "详情条数超上限触发异常"), _d("重试影响", "跨边界校验缺失导致重试受阻")],
                    }
                ],
            },
            {
                "section_id": "causal_analysis",
                "title": "重点因果下钻",
                "items": [
                    {
                        "title": "写盘前置校验缺失导致整轮失败",
                        "summary": "此前在冻结阶段先落盘再校验，导致微小格式偏差直接触发终态失败。",
                        "source_ref": ref,
                        "details": [
                            _d("复现证据", "复现表明第五条详情会触发边界报错"),
                            _d("修复机制", "前置纯内存预检可零副作用暴露精确错误"),
                        ],
                    },
                    {
                        "title": "单次无工具修复边界清晰",
                        "summary": "在同回合内限定一次无工具修正即可保留全部调研成果并维持反证不变量。",
                        "source_ref": ref,
                        "details": [
                            _d("反证保留", "修正失败时仍回退原载荷落盘作为反证"),
                            _d("权限边界", "窗口变更等权限错误不会触发二次模型调用"),
                        ],
                    },
                ],
            },
            {
                "section_id": "coverage_and_actions",
                "title": "版本覆盖与处置",
                "items": [
                    {
                        "title": "全量测试与边界契约已覆盖",
                        "summary": "已补充内存预检与单次修复正反例单测，确保所有失败分支保持安全关闭。",
                        "source_ref": ref,
                        "details": [_d("正向验证", "正向修复路径通过"), _d("反证验证", "双次失败回退反证路径通过")],
                    }
                ],
            },
            {
                "section_id": "next_actions",
                "title": "下一步",
                "items": [
                    {
                        "title": "持续观测后续周期报告成功率",
                        "summary": "将在下一个周期窗口验证自动修复链路并观察端到端送达稳定性。",
                        "source_ref": ref,
                        "details": [_d("日常跟踪", "跟踪每日定时报告回读"), _d("安全边界", "保持公共安全边界零告警")],
                    }
                ],
            },
        ],
    }


def _prepare_attempt(tmp_path: Path) -> tuple[Path, dict[str, Any], Path, dict[str, Any]]:
    root = tmp_path / "runtime"
    root.mkdir()
    window = admit_cadence_window(
        runtime_root=root,
        goal_id="goal-editorial-repair",
        agent_id="agent-editorial-repair",
        subscription=resolve_goal_periodic_report_subscription(
            {
                "id": "goal-editorial-repair",
                "control_plane": {
                    "periodic_report": {
                        "enabled": True,
                        "profile_preset": "portfolio-progress",
                        "route_ref": "report-channel",
                        "timezone": "UTC",
                        "schedule": {
                            "schema_version": "periodic_report_schedule_v0",
                            "schedule_id": "daily-report",
                            "timezone": "UTC",
                            "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
                            "start_date": "2001-01-01",
                        },
                    }
                },
            },
            None,
        ),
        now=datetime(2026, 12, 24, 12, tzinfo=timezone.utc),
    )["window"]
    fact = {
        "fact_id": "portfolio_coverage",
        "title": "本期来源覆盖",
        "summary": "已读取本期授权组合来源，缺失和未验证项在报告中单独披露。",
        "status": "read",
        "content_kind": "coverage",
        "source_ref": "sha256:" + "a" * 64,
    }
    request = _build_editorial_request(
        intent=cadence_intent(window),
        runtime_root=root,
        goal_id="goal-editorial-repair",
        agent_id="agent-editorial-repair",
        completed_at=window["due_at"],
        facts=[fact],
    )
    folder = attempt_directory(root, window)
    folder.mkdir(parents=True, exist_ok=True)
    source = {
        "goal_ids": ["goal-editorial-repair"],
        "rows": [],
        "gaps": [],
    }
    atomic_write_json(folder / "source.json", source)
    request.update(
        window=window,
        authorization_scope_id="scope-example",
        authorization_goal_ids=["goal-editorial-repair"],
        reporting="Use the established overview-to-depth report contract.",
        source_artifact=str(folder / "source.json"),
        source_artifact_sha256=_canonical_digest(source),
    )
    request["request_digest"] = _canonical_digest({k: v for k, v in request.items() if k != "request_digest"})
    atomic_write_json(folder / "editorial-request.json", request)
    return root, window, folder, request


def test_prevalidate_private_report_rejects_editorial_errors_without_disk_write(tmp_path: Path) -> None:
    root, window, folder, request = _prepare_attempt(tmp_path)
    valid = _valid_editorial_response(request)

    # 1. Valid payload succeeds without writing editorial-response.json.
    prevalidate_private_report(root=root, window=window, response=valid, require_current_window=True)
    assert not (folder / "editorial-response.json").exists()
    assert not (folder / "private-generation.json").exists()

    # 2. >4 details raises EditorialResponseValidationError with zero disk writes.
    too_many_details = copy.deepcopy(valid)
    too_many_details["sections"][0]["items"][0]["details"] = [
        {"label": f"要点{idx}", "text": f"校验说明{idx}"} for idx in range(1, 6)
    ]
    with pytest.raises(EditorialResponseValidationError):
        prevalidate_private_report(
            root=root, window=window, response=too_many_details, require_current_window=True,
        )
    assert not (folder / "editorial-response.json").exists()

    # 3. Unknown/truncated source_ref raises EditorialResponseValidationError with zero disk writes.
    bad_ref = copy.deepcopy(valid)
    bad_ref["sections"][0]["items"][0]["source_ref"] = "todo:truncated_missing_ref"
    with pytest.raises(EditorialResponseValidationError):
        prevalidate_private_report(
            root=root, window=window, response=bad_ref, require_current_window=True,
        )
    assert not (folder / "editorial-response.json").exists()

    # 4. Retired/non-active window raises plain ValueError (NOT EditorialResponseValidationError).
    cadence_path = root / "goals" / window["goal_id"] / "periodic_reports" / "cadence.json"
    saved_cadence = cadence_path.read_text(encoding="utf-8")
    cadence_path.unlink()
    with pytest.raises(ValueError, match="no longer the active window") as exc_info:
        prevalidate_private_report(
            root=root, window=window, response=valid, require_current_window=True,
        )
    assert not isinstance(exc_info.value, EditorialResponseValidationError)
    cadence_path.write_text(saved_cadence, encoding="utf-8")

    # 5. Freezing the valid payload still works cleanly afterwards.
    receipt = freeze_private_report(root=root, window=window, response=valid, require_current_window=True)
    assert receipt["generation_complete"] is True
    assert (folder / "private-generation.json").is_file()


def test_oneshot_editorial_repair_recovers_valid_fix_and_fails_closed_otherwise(tmp_path: Path) -> None:
    root, window, folder, request = _prepare_attempt(tmp_path)
    valid = _valid_editorial_response(request)
    bad = copy.deepcopy(valid)
    bad["sections"][0]["items"][0]["details"] = [
        {"label": f"条目{idx}", "text": f"超界详情{idx}"} for idx in range(1, 6)
    ]
    turn_key = "sha256:" + "1" * 64

    def wrap(editorial: dict[str, Any], *, key: str = turn_key) -> dict[str, object]:
        payload = {
            "turn_key": key,
            "result_kind": "validated_completion",
            "summary": "已完成周期报告正文编制。",
            "next_action": "等待冻结校验。",
            "editorial_response": editorial,
        }
        return {"message": json.dumps(payload, ensure_ascii=False)}

    def prevalidate_candidate(candidate: dict[str, Any]) -> None:
        ed = candidate.get("editorial_response")
        if not isinstance(ed, dict):
            raise EditorialResponseValidationError("missing editorial_response")
        prevalidate_private_report(root=root, window=window, response=ed, require_current_window=True)

    # Positive control: first response fails prevalidation, single repair fixes it.
    prompts: list[str] = []
    rechecks = 0

    def recheck() -> None:
        nonlocal rechecks
        rechecks += 1

    recovered = _maybe_repair_periodic_report_editorial_response(
        response=wrap(bad),
        expected_turn_key=turn_key,
        prevalidate_candidate=prevalidate_candidate,
        repair_call=lambda prompt: (prompts.append(prompt), wrap(valid))[1],
        recheck_current=recheck,
    )
    assert len(prompts) == 1
    assert "Do NOT call any tools" in prompts[0]
    assert rechecks == 1
    assert json.loads(str(recovered["message"]))["editorial_response"] == valid
    assert not (folder / "editorial-response.json").exists()

    # Negative control 1: repair also fails -> returns original response (max 1 repair call).
    prompts.clear()
    original = wrap(bad)
    fallback = _maybe_repair_periodic_report_editorial_response(
        response=original,
        expected_turn_key=turn_key,
        prevalidate_candidate=prevalidate_candidate,
        repair_call=lambda prompt: (prompts.append(prompt), wrap(bad))[1],
        recheck_current=recheck,
    )
    assert len(prompts) == 1
    assert fallback is original

    # Negative control 2: wrong turn_key in repair -> rejected, returns original response.
    prompts.clear()
    wrong_key = _maybe_repair_periodic_report_editorial_response(
        response=original,
        expected_turn_key=turn_key,
        prevalidate_candidate=prevalidate_candidate,
        repair_call=lambda prompt: (prompts.append(prompt), wrap(valid, key="sha256:" + "9" * 64))[1],
        recheck_current=recheck,
    )
    assert len(prompts) == 1
    assert wrong_key is original

    # Negative control 3: authority/window plain ValueError -> 0 repair calls, propagates immediately.
    prompts.clear()
    with pytest.raises(ValueError, match="window changed"):
        _maybe_repair_periodic_report_editorial_response(
            response=original,
            expected_turn_key=turn_key,
            prevalidate_candidate=lambda _c: (_ for _ in ()).throw(ValueError("window changed")),
            repair_call=lambda prompt: (prompts.append(prompt), wrap(valid))[1],
            recheck_current=recheck,
        )
    assert prompts == []
