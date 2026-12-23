from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.capabilities.native_chat.managed_handoff",
        [
            "loopx.attached_session",
            "loopx.chat.oar_chat_adapter",
            "loopx.chat.endpoint_catalog",
            "loopx.chat.session_open",
            "loopx.chat.store",
            "loopx.capabilities.native_chat.codex_adapter",
            "loopx.capabilities.native_chat.steward_managed_mode",
        ],
        "handoff_managed_executor",
    ),
    (
        "loopx.extensions.lark.steward_reports",
        [
            "loopx.file_lock",
            "loopx.registry",
            "loopx.capabilities.native_chat.steward_monitor",
            "loopx.capabilities.native_chat.steward_reports",
            "loopx.capabilities.native_chat.steward_turn",
            "loopx.capabilities.periodic_report.cadence_journal",
        ],
        "LarkStewardReports",
    ),
    (
        "loopx.extensions.lark.private_answer_images",
        [
            "loopx.file_lock",
            "loopx.chat.attachments",
            "loopx.extensions.lark.goal_channel_transport",
            "loopx.extensions.lark.inbox_reactions",
            "loopx.extensions.lark.private_delivery_discovery",
            "loopx.extensions.lark.private_source_verification",
            "loopx.extensions.lark.return_files",
        ],
        "PrivateAnswerImageMixin",
    ),
]


def test_cap_and_lark_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {attr_name!r})),
    "leaked": [item for item in {forbidden!r} if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
}}))
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["callable"] is True
        assert data["leaked"] == [], f"{module_name} eagerly loaded {data['leaked']}"
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_cap_and_lark_lazy_getattr_exports_resolve() -> None:
    from loopx.capabilities.native_chat import managed_handoff
    from loopx.extensions.lark import private_answer_images, steward_reports

    assert callable(managed_handoff.admitted_executor)
    assert hasattr(managed_handoff.managed_subscription, "valid_slot")
    assert callable(steward_reports.read_cadence_journal)
    assert callable(private_answer_images.read_answer_images)
