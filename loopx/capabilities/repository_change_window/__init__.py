from importlib import import_module
from typing import TYPE_CHECKING, Any

from .git_hook import (
    EnforcementLevel,
    git_hook_provider_status,
    hook_runtime_contract,
    install_git_hook_provider,
    run_git_hook_provider,
    uninstall_git_hook_provider,
    verify_git_hook_provider,
)
from .interaction_hook import repository_delivery_interaction_hook
from .policy import (
    BlockedWindow,
    ChangeWindowPolicy,
    Weekday,
    build_policy,
    evaluate_policy,
)

if TYPE_CHECKING:
    from .ledger import (
        list_pending_changes as list_pending_changes,
        reconcile_pending_changes as reconcile_pending_changes,
        record_pending_change as record_pending_change,
        resolve_pending_change as resolve_pending_change,
        verify_pending_change as verify_pending_change,
    )

# The repository delivery projection can inspect the provider without its ledger.
_LEDGER_EXPORTS = (
    "list_pending_changes",
    "reconcile_pending_changes",
    "record_pending_change",
    "resolve_pending_change",
    "verify_pending_change",
)


def __getattr__(name: str) -> Any:
    if name not in _LEDGER_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".ledger", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "BlockedWindow",
    "ChangeWindowPolicy",
    "EnforcementLevel",
    "Weekday",
    "build_policy",
    "evaluate_policy",
    "git_hook_provider_status",
    "hook_runtime_contract",
    "install_git_hook_provider",
    "repository_delivery_interaction_hook",
    "run_git_hook_provider",
    "uninstall_git_hook_provider",
    "verify_git_hook_provider",
    *_LEDGER_EXPORTS,
]
