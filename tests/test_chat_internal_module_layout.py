"""M1 keeps ``loopx.chat`` public while nesting internal-only helpers."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

import loopx.chat as public_chat
from loopx.chat.acp import ACPStdioAdapter
from loopx.chat.actions import ChatActionService
from loopx.chat.agent import CodexChatAgentSession
from loopx.chat.attachments import normalize_chat_attachments
from loopx.chat.automation_cadence_api import AutomationCadenceRequestMixin
from loopx.chat.codex_goal import CodexGoalDriver
from loopx.chat.dsh import DshChatAdapter
from loopx.chat.endpoints import AgentEndpointRegistry
from loopx.chat.event_cache import ChatEventCache
from loopx.chat.goal_configuration_api import GoalConfigurationRequestMixin
from loopx.chat.ingress import ChatIngressStore
from loopx.chat.lark_api import LarkChatRequestMixin
from loopx.chat.machine_configuration_api import MachineConfigurationRequestMixin
from loopx.chat.manager import open_manager_session
from loopx.chat.monitor_actions import ChatMonitorActionMixin
from loopx.chat.operator_provider_api import OperatorProviderRequestMixin
from loopx.chat.providers import ClaudeCodeAdapter
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.session_open import open_chat_session
from loopx.chat.store import ChatSessionStore
from loopx.chat.ssh_source_api import SshSourceRequestMixin
from loopx.chat.status_api import ChatStatusRequestMixin, goal_read_runtime_root
from loopx.chat.todo_actions import ChatTodoActionMixin
from loopx.chat.todo_detail import TodoDetailRequestMixin
from loopx.chat.usage_statistics_api import UsageStatisticsRequestMixin
from loopx.chat.workspace_directory import workspace_goal_directory


def test_chat_internal_helpers_load_below_the_public_chat_namespace() -> None:
    namespace_root = Path(public_chat.__file__).with_suffix("").resolve()
    assert [Path(entry).resolve() for entry in public_chat.__path__] == [namespace_root]
    assert ACPStdioAdapter.__module__ == "loopx.chat.acp"
    assert ChatActionService.__module__ == "loopx.chat.actions"
    assert CodexChatAgentSession.__module__ == "loopx.chat.agent"
    assert normalize_chat_attachments.__module__ == "loopx.chat.attachments"
    assert (
        AutomationCadenceRequestMixin.__module__
        == "loopx.chat.automation_cadence_api"
    )
    assert CodexGoalDriver.__module__ == "loopx.chat.codex_goal"
    assert DshChatAdapter.__module__ == "loopx.chat.dsh"
    assert AgentEndpointRegistry.__module__ == "loopx.chat.endpoints"
    assert ChatEventCache.__module__ == "loopx.chat.event_cache"
    assert GoalConfigurationRequestMixin.__module__ == "loopx.chat.goal_configuration_api"
    assert ChatIngressStore.__module__ == "loopx.chat.ingress"
    assert LarkChatRequestMixin.__module__ == "loopx.chat.lark_api"
    assert (
        MachineConfigurationRequestMixin.__module__
        == "loopx.chat.machine_configuration_api"
    )
    assert open_manager_session.__module__ == "loopx.chat.manager"
    assert ChatMonitorActionMixin.__module__ == "loopx.chat.monitor_actions"
    assert OperatorProviderRequestMixin.__module__ == "loopx.chat.operator_provider_api"
    assert ClaudeCodeAdapter.__module__ == "loopx.chat.providers"
    assert ChatRuntimeController.__module__ == "loopx.chat.runtime"
    assert ChatSessionStore.__module__ == "loopx.chat.store"
    assert open_chat_session.__module__ == "loopx.chat.session_open"
    assert SshSourceRequestMixin.__module__ == "loopx.chat.ssh_source_api"
    assert ChatTodoActionMixin.__module__ == "loopx.chat.todo_actions"
    assert TodoDetailRequestMixin.__module__ == "loopx.chat.todo_detail"
    assert UsageStatisticsRequestMixin.__module__ == "loopx.chat.usage_statistics_api"
    assert workspace_goal_directory.__module__ == "loopx.chat.workspace_directory"


def test_chat_internal_helpers_have_no_top_level_compatibility_shims() -> None:
    for old_module in (
        "loopx.chat_acp",
        "loopx.chat_actions",
        "loopx.chat_agent",
        "loopx.chat_attachments",
        "loopx.chat_codex_goal",
        "loopx.chat_dsh",
        "loopx.chat_endpoints",
        "loopx.chat_ingress",
        "loopx.chat_lark_api",
        "loopx.chat_operator_provider_api",
        "loopx.chat_providers",
        "loopx.chat_status_api",
        "loopx.chat_event_cache",
        "loopx.chat_automation_cadence_api",
        "loopx.chat_goal_configuration_api",
        "loopx.chat_machine_configuration_api",
        "loopx.chat_manager",
        "loopx.chat_monitor_actions",
        "loopx.chat_runtime",
        "loopx.chat_session_open",
        "loopx.chat_store",
        "loopx.chat_ssh_source_api",
        "loopx.chat_todo_actions",
        "loopx.chat_todo_detail",
        "loopx.chat_usage_statistics_api",
        "loopx.chat_workspace_directory",
    ):
        assert importlib.util.find_spec(old_module) is None


def test_public_status_owner_is_nested_without_a_top_level_shim() -> None:
    assert ChatStatusRequestMixin.__module__ == "loopx.chat.status_api"
    assert goal_read_runtime_root.__module__ == "loopx.chat.status_api"
    assert importlib.util.find_spec("loopx.chat_status_api") is None


def test_chat_launcher_forwards_once_in_both_import_orders() -> None:
    for first in ("loopx.chat_server", "loopx.chat.server"):
        subprocess.run(
            [sys.executable, "-c", """
import importlib
import pickle
import sys
import warnings

with warnings.catch_warnings(record=True) as seen:
    warnings.simplefilter("always", DeprecationWarning)
    importlib.import_module(sys.argv[1])
    if sys.argv[1] == "loopx.chat.server":
        assert "loopx.chat_server" not in sys.modules
    from loopx.chat_server import serve_chat
    from loopx.chat import server
    from loopx import chat_server
    legacy, current = {}, {}
    exec("from loopx.chat_server import *", {}, legacy)
    exec("from loopx.chat.server import *", {}, current)
    assert legacy.keys() == current.keys()
    assert legacy["ChatHTTPServer"] is server.ChatHTTPServer
    assert all(legacy[name] is value for name, value in current.items())
    assert serve_chat is server.serve_chat
    assert importlib.reload(chat_server).serve_chat is serve_chat
    assert pickle.loads(b"cloopx.chat_server\\nChatRequestHandler\\n.") is server.ChatRequestHandler
    notices = [w for w in seen if w.category is DeprecationWarning and "loopx.chat_server" in str(w.message)]
    assert len(notices) == 1 and "loopx.chat.server" in str(notices[0].message)
""", first],
            check=True,
            timeout=30,
        )
