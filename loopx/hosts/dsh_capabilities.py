"""DSH host descriptor, readable without loading the Turn adapter."""

from __future__ import annotations

from .capabilities import HostHarnessCapabilities, NativeSessionFile, _register_builtin_host_capabilities

# The SDK shell can clip longer command results. This caps the encoded
# recovery response, including JSON escaping and the next-page command.
DSH_CONTEXT_READ_OUTPUT_BYTES = 22_000

# The ordinary SDK binding has always used this profiled file. Managed
# operation tools have a separate legacy record even for the same Todo.
DSH_SDK_SESSION_FILE = NativeSessionFile(".dsh-sdk.json", profile_host="dsh")

DSH_HOST_CAPABILITIES: HostHarnessCapabilities = _register_builtin_host_capabilities(
    HostHarnessCapabilities(
        host_id="dsh",
        ordinary_session_file=DSH_SDK_SESSION_FILE,
        integration_tier="in_tree_codesigned",
        adapter_module="loopx.hosts.dsh",
        supported_capabilities=(
            "epoch_reset",
            "local_file_pointer_read",
            "session_identity_binding",
        ),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description=(
            "DeepSeek Harness in-tree Turn adapter with fresh-epoch session transitions, "
            "native workspace file reads, lineage-bound local sessions, typed failure mapping, "
            "and a per-request max_tokens output limit."
        ),
    )
)

DSH_LOOPX_PLUGIN_HOST_CAPABILITIES: HostHarnessCapabilities = _register_builtin_host_capabilities(
    HostHarnessCapabilities(
        host_id="dsh-loopx-plugin",
        integration_tier="in_tree_codesigned",
        adapter_module="dsh_loopx_plugin",
        supported_capabilities=(
            "epoch_reset",
            "local_file_pointer_read",
            "session_identity_binding",
            "in_tree_span_fold",
        ),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description=(
            "DeepSeek Harness Cordis plugin (@deepseek-ai/dsh-loopx-plugin) with in-tree "
            "Todo-unit span folding, fresh-epoch transitions, native workspace file reads, "
            "and lineage-bound local sessions."
        ),
    )
)
