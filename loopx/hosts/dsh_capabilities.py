"""DSH host descriptor, readable without loading the Turn adapter."""

from __future__ import annotations

from collections.abc import Mapping

from .capabilities import HostHarnessCapabilities, NativeSessionFile, _register_builtin_host_capabilities

# The SDK shell can clip longer command results. This caps the encoded
# recovery response, including JSON escaping and the next-page command.
DSH_CONTEXT_READ_OUTPUT_BYTES = 22_000

# The ordinary SDK binding has always used this profiled file. Managed
# operation tools have a separate legacy record even for the same Todo.
DSH_SDK_SESSION_FILE = NativeSessionFile(".dsh-sdk.json", profile_host="dsh")


def _supports_epoch_reset(options: Mapping[str, object]) -> bool:
    # A custom runner owns its session independently of the installed SDK.
    if options.get("dsh_runner") or options.get("dsh_runtime_bin"):
        return False
    from .dsh.session_profile import restorable_sdk_versions

    return restorable_sdk_versions() is not None


DSH_HOST_CAPABILITIES: HostHarnessCapabilities = _register_builtin_host_capabilities(
    HostHarnessCapabilities(
        host_id="dsh",
        epoch_reset_probe=_supports_epoch_reset,
        ordinary_session_file=DSH_SDK_SESSION_FILE,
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
