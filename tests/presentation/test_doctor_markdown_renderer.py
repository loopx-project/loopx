from __future__ import annotations

from loopx import doctor
from loopx.presentation.renderers import doctor_markdown


def test_doctor_reexports_presentation_markdown_renderer_with_exact_identity() -> None:
    assert doctor.render_doctor_markdown is doctor_markdown.render_doctor_markdown


def test_render_doctor_markdown_projects_sections_and_fix_boundary() -> None:
    ok_rendered = doctor_markdown.render_doctor_markdown(
        {
            "ok": True,
            "agent_type": "codex",
            "checks": [{"id": "oar_runtime", "required": True, "ok": True, "detail": "ready"}],
            "verify_tree_packs": [
                {
                    "pack_id": "core",
                    "repository": "example/pack",
                    "status": "loaded",
                    "access_mode": "read_only",
                    "tiers": ["L0", "L1"],
                }
            ],
            "effect_runtime_restart": {
                "status": "restarted",
                "previous_runtime_identity": {"node_version": "24.21.0", "sqlite_version": "3.50.0"},
            },
        }
    )
    assert "# LoopX Doctor" in ok_rendered
    assert "## VerifyTree Packs" in ok_rendered
    assert "## Effect Runtime Restart" in ok_rendered
    assert "## Fix" not in ok_rendered

    failed_rendered = doctor_markdown.render_doctor_markdown(
        {
            "ok": False,
            "fix": "Run local repair",
            "global_registry_writability": {"ok": False, "recommended_action": "Fix permissions"},
        }
    )
    assert "## Fix" in failed_rendered
    assert "Run local repair" in failed_rendered
    assert "Fix permissions" in failed_rendered


def test_render_doctor_markdown_renders_upgrade_guidance_or_command() -> None:
    guided = doctor_markdown.render_doctor_markdown(
        {
            "ok": True,
            "install_freshness": {
                "status": "stale",
                "upgrade_guidance": "Install in a separate environment and verify with doctor.",
                "upgrade_command": "unused-command",
            },
        }
    )
    assert "## Install Freshness" in guided
    assert "- Upgrade: Install in a separate environment and verify with doctor." in guided
    assert "- upgrade_command:" not in guided

    commanded = doctor_markdown.render_doctor_markdown(
        {
            "ok": True,
            "install_freshness": {
                "status": "stale",
                "upgrade_command": "uv tool upgrade loopx",
            },
        }
    )
    assert "- upgrade_command:" in commanded
    assert "uv tool upgrade loopx" in commanded
    assert "- Upgrade:" not in commanded
