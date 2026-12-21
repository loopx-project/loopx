from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .git_hook import (
        EnforcementLevel as EnforcementLevel,
        git_hook_provider_status as git_hook_provider_status,
        hook_runtime_contract as hook_runtime_contract,
        install_git_hook_provider as install_git_hook_provider,
        run_git_hook_provider as run_git_hook_provider,
        uninstall_git_hook_provider as uninstall_git_hook_provider,
        verify_git_hook_provider as verify_git_hook_provider,
    )
    from .interaction_hook import (
        repository_delivery_interaction_hook as repository_delivery_interaction_hook,
    )
    from .policy import (
        BlockedWindow as BlockedWindow,
        ChangeWindowPolicy as ChangeWindowPolicy,
        Weekday as Weekday,
        build_policy as build_policy,
        evaluate_policy as evaluate_policy,
    )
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
_EXPORTS: dict[str, str] = {
    "BlockedWindow": ".policy",
    "ChangeWindowPolicy": ".policy",
    "Weekday": ".policy",
    "build_policy": ".policy",
    "evaluate_policy": ".policy",
    "EnforcementLevel": ".git_hook",
    "git_hook_provider_status": ".git_hook",
    "hook_runtime_contract": ".git_hook",
    "install_git_hook_provider": ".git_hook",
    "run_git_hook_provider": ".git_hook",
    "uninstall_git_hook_provider": ".git_hook",
    "verify_git_hook_provider": ".git_hook",
    "repository_delivery_interaction_hook": ".interaction_hook",
    **{name: ".ledger" for name in _LEDGER_EXPORTS},
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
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
