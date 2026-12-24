"""Zero-dependency canonical constants shared by start-goal CLI and bootstrap owners."""
from __future__ import annotations

START_GOAL_CAPABILITY_ROUTES: tuple[str, ...] = ("issue-fix",)
START_GOAL_HOST_SURFACES: tuple[str, ...] = (
    "codex-app",
    "trae_app",
    "codex-app-ssh",
    "codex-ide-plugin",
    "codex-cli-tui",
    "claude-code",
    "opencode",
    "opencode2",
    "traex-cli",
    "pi",
    "gemini-cli",
    "cursor-agent",
    "zcode",
    "agy",
    "antigravity-app",
    "kiro-cli",
    "deepseek-harness",
    "deepseek-harness-native",
    "shell",
    "other-agent",
)
DEFAULT_HANDOFF_ADAPTER_KIND = "read_only_project_map_v0"
DEFAULT_HANDOFF_ADAPTER_STATUS = "connected-read-only"
