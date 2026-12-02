"""DSH host descriptor, readable without loading the Turn adapter."""

from __future__ import annotations

from .capabilities import HostHarnessCapabilities, NativeSessionFile, _register_builtin_host_capabilities

DSH_HOST_CAPABILITIES: HostHarnessCapabilities = _register_builtin_host_capabilities(
    HostHarnessCapabilities(
        host_id="dsh",
        integration_tier="in_tree_codesigned",
        adapter_module="loopx.hosts.dsh",
        supported_capabilities=("local_file_pointer_read", "session_identity_binding"),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description=(
            "DeepSeek Harness in-tree Turn adapter with native workspace file reads, "
            "lineage-bound local sessions, typed failure mapping, and a per-request "
            "max_tokens output limit."
        ),
    )
)

# The ordinary SDK binding has always used this profiled file. Managed
# operation tools have a separate legacy record even for the same Todo.
DSH_SDK_SESSION_FILE = NativeSessionFile(".dsh-sdk.json", profile_host=DSH_HOST_CAPABILITIES.host_id)
