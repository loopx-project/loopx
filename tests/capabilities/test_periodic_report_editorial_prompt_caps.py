from __future__ import annotations

from pathlib import Path

from loopx.capabilities.periodic_report.private_generation import report_prompt


def test_editorial_prompt_and_templates_state_per_item_details_cap(tmp_path: Path) -> None:
    prompt = report_prompt(
        {
            "destination": "original_managed_session_full_body",
            "request_digest": "sha256:" + "a" * 64,
            "reporting": "# Reporting rules",
        },
        tmp_path,
    )
    assert "every item may include at most 4 details" in prompt
    assert "causal items require 2-4 details" in prompt
    assert "2-4 Chinese highlights" in prompt

    repo_root = Path(__file__).resolve().parents[2]
    for rel in (
        "loopx/capabilities/manager_context/templates/SESSION_REPORTING.md",
        "loopx/capabilities/manager_context/templates/REPORTING.md",
    ):
        content = (repo_root / rel).read_text(encoding="utf-8")
        assert "最多 4 条" in content, rel
        assert "超出 4 条必须拆成独立 `item`" in content, rel
