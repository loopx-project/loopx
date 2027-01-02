"""Bind one original managed Codex conversation to a native model subscription."""
from __future__ import annotations

from importlib import import_module
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Protocol

from ...control_plane.content_digest import BARE_SHA256_PATTERN
from ...hosts.errors import CodexChatAgentError

if TYPE_CHECKING:
    from ...chat.agent import CodexChatAgentSession


class ModelSubscription(Protocol):
    slot: str
    account_ref: str

    @property
    def epoch(self) -> tuple[str, str]: ...

    def read(self, *, refresh: bool = False, previous_account_id: str | None = None) -> dict[str, str]: ...


def valid_slot(value: object) -> bool:
    return isinstance(value, str) and value != "openai-api" and bool(re.fullmatch("[a-z][a-z0-9-]{0,23}", value))


def binding(value: object) -> dict[str, str]:
    if (not isinstance(value, dict) or set(value) != {"slot", "account_ref"}
            or not valid_slot(value["slot"]) or not isinstance(value["account_ref"], str)
            or not BARE_SHA256_PATTERN.fullmatch(value["account_ref"])):
        raise ValueError("Invalid managed subscription binding.")
    return {"slot": value["slot"], "account_ref": value["account_ref"]}


def started_slot(session: CodexChatAgentSession, saved: object, upstream_id: str) -> dict[str, str]:
    """Private dispatch evidence from the authenticated process, without a route lookup."""
    if saved is None or getattr(session, "current_turn_id", None) != upstream_id:
        return {}
    try:
        pin = binding(saved)
        broker = session._host_model_auth
        if broker.slot != pin["slot"] or broker.account_ref != pin["account_ref"]:
            return {}
        # Older providers expose only an opaque epoch. Never infer a label from it.
        slot = getattr(broker, "effective_slot", None)
        return {"_managed_subscription_slot": slot} if valid_slot(slot) else {}
    except Exception:
        # Missing provider metadata cannot invalidate an accepted upstream start.
        return {}


def available_slots(controller: Any) -> list[str]:
    """Missing optional packages and an offline owner do not disable ordinary Chat."""
    from .machine_defaults import codex_profile_home, load_codex_chat_defaults

    try:
        NativeAccounts = import_module("loopx_codex_provider_routing.native").NativeAccounts
        home = codex_profile_home(controller.codex_home, load_codex_chat_defaults(controller.store.root.parent))
        slots = NativeAccounts(controller.coordination_runtime_root).conversation_subscriptions(codex_home=home)
        if isinstance(slots, list) and len(slots) <= 16 and all(valid_slot(item) for item in slots):
            return list(dict.fromkeys(slots))
    except Exception:
        pass
    return []


def resolve(runtime: Path, home: Path, slot: object, *, expected: str | None = None) -> ModelSubscription:
    if not valid_slot(slot):
        raise ValueError("Select an approved native subscription.")
    try:
        NativeAccounts = import_module("loopx_codex_provider_routing.native").NativeAccounts
        broker: ModelSubscription = NativeAccounts(runtime).conversation_subscription(
            codex_home=home, slot=slot, account_ref=expected)
        binding({"slot": broker.slot, "account_ref": broker.account_ref})
        if broker.slot != slot or expected is not None and broker.account_ref != expected:
            raise ValueError()
        return broker
    except Exception:
        raise CodexChatAgentError(
            "The selected subscription is unavailable. Check the original account and its allowance.",
            error_code="model_auth_unavailable", gate=None) from None


def resolve_saved(runtime: Path, home: Path, session: Mapping[str, Any]) -> ModelSubscription:
    """Observe the original pin without creating an authenticated process or changing login."""
    saved = binding(session["managed_subscription"])
    return resolve(runtime, home, saved["slot"], expected=saved["account_ref"])


def prepare(environment: dict[str, str], config: dict[str, Any], *, eligible: bool) -> dict[str, Any]:
    if not eligible or config.get("model_provider") or config.get("model_providers") or config.get("openai_base_url"):
        raise CodexChatAgentError("A selected subscription requires the native Codex transport.",
                                  error_code="model_auth_unavailable", gate=None)
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "CHATGPT_BASE_URL", "CODEX_CHATGPT_BASE_URL"):
        environment.pop(name, None)
    return {**config, "model_provider": "openai"}


def _native_configuration(result: Mapping[str, Any]) -> bool:
    cfg = result.get("config") or {}
    if (cfg.get("cli_auth_credentials_store") != "ephemeral" or cfg.get("model_provider") != "openai"
            or not isinstance(result.get("layers"), list)):
        return False
    for layer in [result, *result["layers"]]:
        if layer.get("disabledReason"):
            continue
        value = layer["config"]
        if (value.get("model_provider") not in (None, "openai") or "openai" in (value.get("model_providers") or {})
                or value.get("openai_base_url") or value.get("chatgpt_base_url", "").rstrip("/")
                not in ("", "https://chatgpt.com", "https://chatgpt.com/backend-api")):
            return False
    return True


def authenticate(session: CodexChatAgentSession, broker: ModelSubscription,
                 config: Mapping[str, Any], model: str | None, effort: str | None) -> Mapping[str, Any]:
    """Use only a new ephemeral process and the native model-only login RPC."""
    # Keep each stage with its public explanation. Never reflect RPC or broker data.
    stage = "configuration"
    message = "Check the native configuration for the selected subscription."
    try:
        if not _native_configuration(config):
            raise ValueError()
        stage = "account_check"
        message = "Could not verify the initial account state for the selected subscription."
        if session._request("account/read", {"refreshToken": False}, request_id=40).get("account") is not None:
            raise ValueError()
        stage = "subscription_read"
        message = "Could not read the selected subscription."
        credentials = broker.read()
        stage = "login"
        message = "Could not log in with the selected subscription."
        try:
            login = session._request("account/login/start", {"type": "chatgptAuthTokens", **credentials}, request_id=41)
        finally:
            del credentials
        if login.get("type") != "chatgptAuthTokens":
            raise ValueError()
        session._host_model_auth = broker
        stage = "account_confirmation"
        message = "Could not confirm the account after subscription login."
        try:
            observed = session._request("account/read", {"refreshToken": False}, request_id=42)
        except CodexChatAgentError as exc:
            if not exc.native_routing_timeout:
                raise
            # Recheck only the route in this pinned process, before any thread or Turn.
            stage = "account_route_recheck"
            message = "Could not confirm the subscription account after rechecking workspace routing."
            observed = session._request("account/read", {"refreshToken": False}, request_id=44)
        if (observed.get("account") or {}).get("type") != "chatgpt":
            raise ValueError()
        stage = "model_list"
        message = "Could not read the model catalog for the selected subscription."
        catalog = session._request("model/list", {"includeHidden": False, "limit": 100}, request_id=43)
    except Exception:
        # Never log RPC details, provider exceptions or account identifiers.
        logging.getLogger(__name__).warning("Managed subscription preparation failed stage=%s", stage)
        raise _unavailable(message) from None
    if model is not None:
        require_available(catalog, model, effort)
    return catalog


def require_available(catalog: Mapping[str, Any], model: str | None, effort: str | None) -> None:
    """Validate the resolved selection against this process's subscription before inference."""
    rows = catalog.get("data") if isinstance(catalog, Mapping) else None
    if not isinstance(rows, list):
        raise _unavailable("The subscription returned an invalid model catalog.")
    matched = False
    if model:
        for row in rows:
            if not isinstance(row, Mapping) or model not in (row.get("model"), row.get("id")):
                continue
            matched = True
            options = row.get("supportedReasoningEfforts")
            if effort is None or (isinstance(options, list) and any(
                isinstance(option, Mapping) and option.get("reasoningEffort") == effort for option in options
            )):
                return
    if matched:
        raise _unavailable("The subscription catalog did not confirm the requested reasoning effort.")
    raise _unavailable("The subscription catalog did not confirm the selected model.")


def _unavailable(message: str) -> CodexChatAgentError:
    return CodexChatAgentError(message, error_code="model_auth_unavailable", gate=None)
