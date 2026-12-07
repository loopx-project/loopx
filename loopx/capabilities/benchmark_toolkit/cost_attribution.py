"""Deterministic API token-to-cost attribution and KV-cache savings calculator."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import math
import re
import statistics
from typing import Any

BENCHMARK_COST_ATTRIBUTION_SCHEMA_VERSION = "benchmark_cost_attribution_v0"
BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION = "benchmark_pricing_catalog_v0"
BENCHMARK_COST_USAGE_SCHEMA_VERSION = "benchmark_cost_usage_v0"
DEFAULT_BENCHMARK_PRICING_CATALOG_VERSION = "2026-12-07"

INPUT_ACCOUNTING_MODES = ("cache_miss_only", "total_prompt")
BILLING_WINDOWS = ("peak", "off_peak", "standard")
BILLING_WINDOW_SELECTORS = (*BILLING_WINDOWS, "auto")
BILLING_WINDOW_SOURCES = (
    "catalog_default_window",
    "explicit_window",
    "explicit_shared_window",
    "per_arm_explicit_window",
    "per_arm_observed_at",
    "per_arm_mixed",
)

COST_ATTRIBUTION_NON_NEGATIVE_EFFORT_FLOAT_FIELDS = (
    "billed_cost_cny",
    "uncached_counterfactual_cost_cny",
)
COST_ATTRIBUTION_SIGNED_EFFORT_FLOAT_FIELDS = (
    "cache_discount_savings_cny",
)
COST_ATTRIBUTION_EFFORT_FLOAT_FIELDS = (
    *COST_ATTRIBUTION_NON_NEGATIVE_EFFORT_FLOAT_FIELDS,
    *COST_ATTRIBUTION_SIGNED_EFFORT_FLOAT_FIELDS,
)
COST_ATTRIBUTION_EFFORT_INT_FIELDS = (
    "cache_miss_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "total_prompt_tokens",
    "output_tokens",
)

_MAX_TOKEN_VALUE = 10**15
_ONE_MILLION = Decimal(1_000_000)
_BEIJING_TZ = timezone(timedelta(hours=8))
_MODEL_ID_PATTERN = re.compile(r"[A-Za-z0-9._:/@-]{1,128}\Z")
_CURRENCY_PATTERN = re.compile(r"[A-Z]{3,8}\Z")
_CATALOG_VERSION_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,64}\Z")

_RATE_FIELDS = (
    "cache_hit_per_1m",
    "cache_miss_per_1m",
    "cache_write_per_1m",
    "output_per_1m",
)
_MODEL_ENTRY_ALLOWED_FIELDS = {
    "model_id",
    "aliases",
    "underlying_model",
    "currency",
    "default_input_accounting",
    "default_billing_window",
    "billing_windows",
    *_RATE_FIELDS,
}
_CATALOG_ALLOWED_FIELDS = {
    "schema_version",
    "catalog_version",
    "models",
}
_USAGE_ALLOWED_FIELDS = {
    "schema_version",
    "model",
    "billing_window",
    "observed_at",
    "input_accounting",
    "input_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "output_tokens",
}


class BenchmarkCostAttributionError(ValueError):
    """Fail-closed validation error carrying a public-safe reason code."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


def _reject_unknown_keys(
    mapping: Mapping[str, Any],
    *,
    allowed: set[str],
    reason_code: str,
) -> None:
    if any(not isinstance(key, str) or key not in allowed for key in mapping):
        raise BenchmarkCostAttributionError(reason_code)


def _validate_model_token(value: Any, *, reason_code: str) -> str:
    if not isinstance(value, str):
        raise BenchmarkCostAttributionError(reason_code)
    cleaned = value.strip()
    if (
        not cleaned
        or ".." in cleaned
        or "\\" in cleaned
        or cleaned.startswith("/")
        or not _MODEL_ID_PATTERN.fullmatch(cleaned)
    ):
        raise BenchmarkCostAttributionError(reason_code)
    return cleaned


def _validate_token_int(value: object, *, reason_code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BenchmarkCostAttributionError(reason_code)
    if value > _MAX_TOKEN_VALUE:
        raise BenchmarkCostAttributionError(reason_code)
    return value


def _validate_non_negative_rate_decimal(
    value: Any, *, reason_code: str
) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchmarkCostAttributionError(reason_code)
    if not math.isfinite(float(value)) or float(value) < 0:
        raise BenchmarkCostAttributionError(reason_code)
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise BenchmarkCostAttributionError(reason_code) from exc
    if not dec.is_finite() or dec < 0:
        raise BenchmarkCostAttributionError(reason_code)
    return dec


def _validate_finite_metric_decimal(
    value: Any, *, reason_code: str
) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchmarkCostAttributionError(reason_code)
    if not math.isfinite(float(value)):
        raise BenchmarkCostAttributionError(reason_code)
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise BenchmarkCostAttributionError(reason_code) from exc
    if not dec.is_finite():
        raise BenchmarkCostAttributionError(reason_code)
    return dec


def _decimal_to_finite_float(
    value: Decimal,
    *,
    reason_code: str = "cost_value_overflow",
) -> float:
    if not value.is_finite():
        raise BenchmarkCostAttributionError(reason_code)
    try:
        as_float = float(value)
    except (OverflowError, ValueError) as exc:
        raise BenchmarkCostAttributionError(reason_code) from exc
    if not math.isfinite(as_float):
        raise BenchmarkCostAttributionError(reason_code)
    return as_float


def _assert_rfc8259_json_safe(
    payload: Mapping[str, Any],
    *,
    reason_code: str = "cost_value_overflow",
) -> None:
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise BenchmarkCostAttributionError(reason_code) from exc


def _validate_input_accounting(
    value: Any, *, reason_code: str = "input_accounting_invalid"
) -> str:
    if not isinstance(value, str):
        raise BenchmarkCostAttributionError(reason_code)
    cleaned = value.strip()
    if cleaned not in INPUT_ACCOUNTING_MODES:
        raise BenchmarkCostAttributionError(reason_code)
    return cleaned


def _validate_billing_window_selector(
    value: Any, *, allow_auto: bool, reason_code: str = "billing_window_invalid"
) -> str:
    if not isinstance(value, str):
        raise BenchmarkCostAttributionError(reason_code)
    cleaned = value.strip()
    allowed = BILLING_WINDOW_SELECTORS if allow_auto else BILLING_WINDOWS
    if cleaned not in allowed:
        raise BenchmarkCostAttributionError(reason_code)
    return cleaned


def resolve_beijing_billing_window(observed_at: str | datetime) -> str:
    """Classify an ISO-8601 timestamp into Beijing (UTC+8) peak vs off_peak.

    Beijing UTC+8 Monday-Friday [09:00, 12:00) and [14:00, 18:00) is ``peak``;
    all other weekday hours and Saturday/Sunday are ``off_peak``.
    """

    if isinstance(observed_at, datetime):
        parsed = observed_at
    elif isinstance(observed_at, str):
        text = observed_at.strip()
        if not text:
            raise BenchmarkCostAttributionError("observed_at_invalid")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise BenchmarkCostAttributionError("observed_at_invalid") from exc
    else:
        raise BenchmarkCostAttributionError("observed_at_invalid")

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BenchmarkCostAttributionError("observed_at_timezone_required")

    bjt = parsed.astimezone(_BEIJING_TZ)
    if bjt.weekday() >= 5:
        return "off_peak"
    tod = (bjt.hour, bjt.minute, bjt.second, bjt.microsecond)
    if (9, 0, 0, 0) <= tod < (12, 0, 0, 0) or (14, 0, 0, 0) <= tod < (18, 0, 0, 0):
        return "peak"
    return "off_peak"


def _normalize_rate_table(
    raw_rates: Mapping[str, Any],
    *,
    strict_keys: bool = True,
) -> dict[str, float]:
    if not isinstance(raw_rates, Mapping):
        raise BenchmarkCostAttributionError("pricing_rate_table_invalid")
    if strict_keys:
        _reject_unknown_keys(
            raw_rates,
            allowed=set(_RATE_FIELDS),
            reason_code="pricing_rate_table_unknown_field",
        )
    normalized: dict[str, float] = {}
    for field in _RATE_FIELDS:
        if field not in raw_rates:
            raise BenchmarkCostAttributionError("pricing_rate_table_incomplete")
        dec = _validate_non_negative_rate_decimal(
            raw_rates[field],
            reason_code="pricing_rate_value_invalid",
        )
        normalized[field] = float(dec)
    return normalized


def _normalize_pricing_model_entry(
    raw_entry: Mapping[str, Any],
    *,
    fallback_model_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(raw_entry, Mapping):
        raise BenchmarkCostAttributionError("pricing_model_entry_invalid")
    _reject_unknown_keys(
        raw_entry,
        allowed=_MODEL_ENTRY_ALLOWED_FIELDS,
        reason_code="pricing_model_unknown_field",
    )
    raw_model_id = raw_entry.get("model_id", fallback_model_id)
    model_id = _validate_model_token(
        raw_model_id, reason_code="pricing_model_id_invalid"
    )
    if fallback_model_id is not None and model_id != fallback_model_id:
        raise BenchmarkCostAttributionError("pricing_model_id_key_mismatch")

    raw_aliases = raw_entry.get("aliases", [])
    if not isinstance(raw_aliases, list):
        raise BenchmarkCostAttributionError("pricing_model_aliases_invalid")
    aliases: list[str] = []
    seen_aliases = {model_id.lower()}
    for item in raw_aliases:
        alias = _validate_model_token(
            item, reason_code="pricing_model_alias_invalid"
        )
        lowered = alias.lower()
        if lowered in seen_aliases:
            raise BenchmarkCostAttributionError("pricing_model_duplicate_alias")
        seen_aliases.add(lowered)
        aliases.append(alias)

    raw_currency = raw_entry.get("currency")
    if not isinstance(raw_currency, str) or not _CURRENCY_PATTERN.fullmatch(
        raw_currency.strip()
    ):
        raise BenchmarkCostAttributionError("pricing_currency_invalid")
    currency = raw_currency.strip()

    default_accounting = _validate_input_accounting(
        raw_entry.get("default_input_accounting", "cache_miss_only"),
        reason_code="pricing_default_input_accounting_invalid",
    )

    has_flat_rates = any(field in raw_entry for field in _RATE_FIELDS)
    has_windows = "billing_windows" in raw_entry and raw_entry["billing_windows"] is not None
    if not has_flat_rates and not has_windows:
        raise BenchmarkCostAttributionError("pricing_rates_missing")

    windows: dict[str, dict[str, float]] = {}
    if has_windows:
        raw_windows = raw_entry["billing_windows"]
        if not isinstance(raw_windows, Mapping) or not raw_windows:
            raise BenchmarkCostAttributionError("pricing_billing_windows_invalid")
        for window_name, window_rates in raw_windows.items():
            checked_window = _validate_billing_window_selector(
                window_name,
                allow_auto=False,
                reason_code="pricing_billing_window_invalid",
            )
            windows[checked_window] = _normalize_rate_table(window_rates)

    flat_rates: dict[str, float] | None = None
    if has_flat_rates:
        flat_rates = _normalize_rate_table(raw_entry, strict_keys=False)

    if "default_billing_window" in raw_entry and raw_entry["default_billing_window"] is not None:
        default_window = _validate_billing_window_selector(
            raw_entry["default_billing_window"],
            allow_auto=False,
            reason_code="pricing_default_billing_window_invalid",
        )
    elif "peak" in windows:
        default_window = "peak"
    elif "standard" in windows:
        default_window = "standard"
    elif windows:
        default_window = next(iter(windows))
    else:
        default_window = "standard"

    if not has_windows:
        assert flat_rates is not None
        windows = {default_window: dict(flat_rates)}
        if default_window == "standard":
            windows.setdefault("peak", dict(flat_rates))
        elif default_window == "peak":
            windows.setdefault("standard", dict(flat_rates))
    else:
        if default_window not in windows:
            raise BenchmarkCostAttributionError(
                "pricing_default_billing_window_missing"
            )
        if flat_rates is not None and flat_rates != windows[default_window]:
            raise BenchmarkCostAttributionError("pricing_flat_rates_mismatch")

    default_rates = windows[default_window]
    normalized_entry: dict[str, Any] = {
        "model_id": model_id,
        "aliases": aliases,
        "currency": currency,
        "default_input_accounting": default_accounting,
        "default_billing_window": default_window,
        **default_rates,
        "billing_windows": windows,
    }
    if "underlying_model" in raw_entry and raw_entry["underlying_model"] is not None:
        normalized_entry["underlying_model"] = _validate_model_token(
            raw_entry["underlying_model"],
            reason_code="pricing_underlying_model_invalid",
        )
    return normalized_entry


def normalize_benchmark_pricing_catalog(
    catalog: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and normalize a versioned benchmark pricing catalog."""

    if not isinstance(catalog, Mapping):
        raise BenchmarkCostAttributionError("pricing_catalog_invalid")
    _reject_unknown_keys(
        catalog,
        allowed=_CATALOG_ALLOWED_FIELDS,
        reason_code="pricing_catalog_unknown_field",
    )
    if catalog.get("schema_version") != BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION:
        raise BenchmarkCostAttributionError("pricing_catalog_schema_mismatch")

    raw_version = catalog.get("catalog_version", "custom")
    if not isinstance(raw_version, str) or not _CATALOG_VERSION_PATTERN.fullmatch(
        raw_version.strip()
    ):
        raise BenchmarkCostAttributionError("pricing_catalog_version_invalid")
    catalog_version = raw_version.strip()

    raw_models = catalog.get("models")
    entries: list[dict[str, Any]] = []
    if isinstance(raw_models, list):
        if not raw_models:
            raise BenchmarkCostAttributionError("pricing_catalog_models_empty")
        for item in raw_models:
            entries.append(_normalize_pricing_model_entry(item))
    elif isinstance(raw_models, Mapping):
        if not raw_models:
            raise BenchmarkCostAttributionError("pricing_catalog_models_empty")
        for key, item in raw_models.items():
            checked_key = _validate_model_token(
                key, reason_code="pricing_model_id_invalid"
            )
            entries.append(
                _normalize_pricing_model_entry(item, fallback_model_id=checked_key)
            )
    else:
        raise BenchmarkCostAttributionError("pricing_catalog_models_invalid")

    claimed_tokens: set[str] = set()
    for entry in entries:
        tokens = [entry["model_id"], *entry["aliases"]]
        for token in tokens:
            lowered = token.lower()
            if lowered in claimed_tokens:
                raise BenchmarkCostAttributionError(
                    "pricing_catalog_duplicate_model"
                )
            claimed_tokens.add(lowered)

    return {
        "schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
        "catalog_version": catalog_version,
        "models": entries,
    }


DEFAULT_BENCHMARK_PRICING_CATALOG: dict[str, Any] = (
    normalize_benchmark_pricing_catalog(
        {
            "schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
            "catalog_version": DEFAULT_BENCHMARK_PRICING_CATALOG_VERSION,
            "models": [
                {
                    "model_id": "deepseek-official/deepseek-flash",
                    "aliases": [
                        "deepseek/deepseek-flash",
                        "deepseek-flash",
                    ],
                    "underlying_model": "DeepSeek-V4.1-Flash",
                    "currency": "CNY",
                    "default_input_accounting": "cache_miss_only",
                    "default_billing_window": "peak",
                    "billing_windows": {
                        "peak": {
                            "cache_hit_per_1m": 0.04,
                            "cache_miss_per_1m": 2.00,
                            "cache_write_per_1m": 2.00,
                            "output_per_1m": 8.00,
                        },
                        "standard": {
                            "cache_hit_per_1m": 0.04,
                            "cache_miss_per_1m": 2.00,
                            "cache_write_per_1m": 2.00,
                            "output_per_1m": 8.00,
                        },
                        "off_peak": {
                            "cache_hit_per_1m": 0.02,
                            "cache_miss_per_1m": 1.00,
                            "cache_write_per_1m": 1.00,
                            "output_per_1m": 4.00,
                        },
                    },
                },
                {
                    "model_id": "deepseek-official/deepseek-v4-pro",
                    "aliases": [
                        "deepseek/deepseek-v4-pro",
                        "deepseek-official/deepseek-chat",
                        "deepseek/deepseek-chat",
                        "deepseek-official/deepseek-reasoner",
                        "deepseek/deepseek-reasoner",
                        "deepseek-v4-pro",
                        "deepseek-chat",
                        "deepseek-reasoner",
                    ],
                    "underlying_model": "DeepSeek-V4-Pro",
                    "currency": "CNY",
                    "default_input_accounting": "cache_miss_only",
                    "default_billing_window": "peak",
                    "billing_windows": {
                        "peak": {
                            "cache_hit_per_1m": 0.30,
                            "cache_miss_per_1m": 9.00,
                            "cache_write_per_1m": 9.00,
                            "output_per_1m": 27.00,
                        },
                        "standard": {
                            "cache_hit_per_1m": 0.30,
                            "cache_miss_per_1m": 9.00,
                            "cache_write_per_1m": 9.00,
                            "output_per_1m": 27.00,
                        },
                        "off_peak": {
                            "cache_hit_per_1m": 0.15,
                            "cache_miss_per_1m": 4.50,
                            "cache_write_per_1m": 4.50,
                            "output_per_1m": 13.50,
                        },
                    },
                },
                {
                    "model_id": "volcengine-ark/deepseek-v4-1-flash-260910",
                    "aliases": [
                        "ark/deepseek-v4-1-flash-260910",
                        "deepseek-v4-1-flash-260910",
                    ],
                    "underlying_model": "DeepSeek-V4.1-Flash",
                    "currency": "CNY",
                    "default_input_accounting": "cache_miss_only",
                    "default_billing_window": "standard",
                    "billing_windows": {
                        "standard": {
                            "cache_hit_per_1m": 0.20,
                            "cache_miss_per_1m": 2.00,
                            "cache_write_per_1m": 2.00,
                            "output_per_1m": 8.00,
                        },
                        "peak": {
                            "cache_hit_per_1m": 0.20,
                            "cache_miss_per_1m": 2.00,
                            "cache_write_per_1m": 2.00,
                            "output_per_1m": 8.00,
                        },
                        "off_peak": {
                            "cache_hit_per_1m": 0.04,
                            "cache_miss_per_1m": 1.00,
                            "cache_write_per_1m": 1.00,
                            "output_per_1m": 4.00,
                        },
                    },
                },
            ],
        }
    )
)


def merge_benchmark_pricing_catalog(
    base_catalog: Mapping[str, Any],
    override_catalog: Mapping[str, Any],
) -> dict[str, Any]:
    """Overlay custom model pricing entries onto a base catalog cleanly."""

    normalized_base = normalize_benchmark_pricing_catalog(base_catalog)
    normalized_override = normalize_benchmark_pricing_catalog(override_catalog)
    override_claims = {
        token.lower()
        for entry in normalized_override["models"]
        for token in (entry["model_id"], *entry["aliases"])
    }
    merged_models: list[dict[str, Any]] = []
    for base_entry in normalized_base["models"]:
        if base_entry["model_id"].lower() in override_claims:
            continue
        retained_entry = copy.deepcopy(base_entry)
        retained_entry["aliases"] = [
            alias
            for alias in retained_entry["aliases"]
            if alias.lower() not in override_claims
        ]
        merged_models.append(retained_entry)
    merged_models.extend(copy.deepcopy(normalized_override["models"]))
    return normalize_benchmark_pricing_catalog(
        {
            "schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
            "catalog_version": normalized_override["catalog_version"],
            "models": merged_models,
        }
    )


def resolve_benchmark_pricing_model(
    model: str,
    *,
    catalog: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Look up one model entry by canonical model_id or alias."""

    requested = _validate_model_token(model, reason_code="model_invalid")
    normalized = (
        DEFAULT_BENCHMARK_PRICING_CATALOG
        if catalog is None
        else normalize_benchmark_pricing_catalog(catalog)
    )
    target = requested.lower()
    for entry in normalized["models"]:
        if entry["model_id"].lower() == target or any(
            alias.lower() == target for alias in entry["aliases"]
        ):
            return copy.deepcopy(entry)
    raise BenchmarkCostAttributionError("pricing_model_not_found")


def normalize_benchmark_cost_usage(
    usage: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate a compact token-usage mapping."""

    if not isinstance(usage, Mapping):
        raise BenchmarkCostAttributionError("usage_must_be_object")
    _reject_unknown_keys(
        usage,
        allowed=_USAGE_ALLOWED_FIELDS,
        reason_code="usage_unknown_field",
    )
    if (
        "schema_version" in usage
        and usage["schema_version"] is not None
        and usage["schema_version"] != BENCHMARK_COST_USAGE_SCHEMA_VERSION
    ):
        raise BenchmarkCostAttributionError("usage_schema_mismatch")
    if "input_tokens" not in usage:
        raise BenchmarkCostAttributionError("input_tokens_missing")

    normalized: dict[str, Any] = {
        "input_tokens": _validate_token_int(
            usage["input_tokens"], reason_code="input_tokens_invalid"
        ),
        "cache_read_tokens": _validate_token_int(
            usage["cache_read_tokens"] if "cache_read_tokens" in usage else 0,
            reason_code="cache_read_tokens_invalid",
        ),
        "cache_write_tokens": _validate_token_int(
            usage["cache_write_tokens"] if "cache_write_tokens" in usage else 0,
            reason_code="cache_write_tokens_invalid",
        ),
        "output_tokens": _validate_token_int(
            usage["output_tokens"] if "output_tokens" in usage else 0,
            reason_code="output_tokens_invalid",
        ),
    }
    if "model" in usage and usage["model"] is not None:
        normalized["model"] = _validate_model_token(
            usage["model"], reason_code="model_invalid"
        )
    if "input_accounting" in usage and usage["input_accounting"] is not None:
        normalized["input_accounting"] = _validate_input_accounting(
            usage["input_accounting"]
        )
    if "billing_window" in usage and usage["billing_window"] is not None:
        normalized["billing_window"] = _validate_billing_window_selector(
            usage["billing_window"], allow_auto=True
        )
    if "observed_at" in usage and usage["observed_at"] is not None:
        if not isinstance(usage["observed_at"], str):
            raise BenchmarkCostAttributionError("observed_at_invalid")
        # Validate ISO-8601 + timezone immediately so malformed timestamps fail closed.
        resolve_beijing_billing_window(usage["observed_at"])
        normalized["observed_at"] = usage["observed_at"].strip()
    return normalized


def _compute_single_cost(
    *,
    model: str,
    input_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
    output_tokens: int,
    input_accounting: str | None,
    billing_window: str | None,
    observed_at: str | None,
    resolved_catalog: Mapping[str, Any],
    explicit_window_source: str = "explicit_window",
    missing_auto_timestamp_reason: str = "auto_billing_window_requires_observed_at",
) -> tuple[dict[str, Any], Decimal, Decimal]:
    requested_model = _validate_model_token(model, reason_code="model_invalid")
    checked_input = _validate_token_int(
        input_tokens, reason_code="input_tokens_invalid"
    )
    checked_cache_read = _validate_token_int(
        cache_read_tokens, reason_code="cache_read_tokens_invalid"
    )
    checked_cache_write = _validate_token_int(
        cache_write_tokens, reason_code="cache_write_tokens_invalid"
    )
    checked_output = _validate_token_int(
        output_tokens, reason_code="output_tokens_invalid"
    )

    model_entry = resolve_benchmark_pricing_model(
        requested_model, catalog=resolved_catalog
    )
    accounting = (
        _validate_input_accounting(input_accounting)
        if input_accounting is not None
        else str(model_entry["default_input_accounting"])
    )

    if observed_at is not None:
        auto_window = resolve_beijing_billing_window(observed_at)
    else:
        auto_window = None

    if billing_window is None:
        selected_window = str(model_entry["default_billing_window"])
        billing_window_source = "catalog_default_window"
    else:
        checked_selector = _validate_billing_window_selector(
            billing_window, allow_auto=True
        )
        if checked_selector == "auto":
            if auto_window is None:
                raise BenchmarkCostAttributionError(
                    missing_auto_timestamp_reason
                )
            selected_window = auto_window
            billing_window_source = "per_arm_observed_at"
        else:
            selected_window = checked_selector
            billing_window_source = explicit_window_source

    windows = model_entry["billing_windows"]
    if selected_window not in windows:
        raise BenchmarkCostAttributionError("billing_window_not_configured")
    rates = windows[selected_window]

    if accounting == "cache_miss_only":
        cache_miss_tokens = checked_input
        total_prompt_tokens = (
            cache_miss_tokens + checked_cache_read + checked_cache_write
        )
    else:
        cache_miss_tokens = (
            checked_input - checked_cache_read - checked_cache_write
        )
        if cache_miss_tokens < 0:
            raise BenchmarkCostAttributionError(
                "total_prompt_tokens_less_than_cached_tokens"
            )
        total_prompt_tokens = checked_input

    total_tokens = total_prompt_tokens + checked_output
    cache_hit_ratio = (
        checked_cache_read / total_prompt_tokens
        if total_prompt_tokens > 0
        else None
    )

    hit_rate = Decimal(str(rates["cache_hit_per_1m"]))
    miss_rate = Decimal(str(rates["cache_miss_per_1m"]))
    write_rate = Decimal(str(rates["cache_write_per_1m"]))
    out_rate = Decimal(str(rates["output_per_1m"]))

    cache_read_cost_dec = (Decimal(checked_cache_read) * hit_rate) / _ONE_MILLION
    cache_miss_cost_dec = (Decimal(cache_miss_tokens) * miss_rate) / _ONE_MILLION
    cache_write_cost_dec = (
        Decimal(checked_cache_write) * write_rate
    ) / _ONE_MILLION
    output_cost_dec = (Decimal(checked_output) * out_rate) / _ONE_MILLION

    billed_cost_dec = (
        cache_read_cost_dec
        + cache_miss_cost_dec
        + cache_write_cost_dec
        + output_cost_dec
    )
    uncached_cost_dec = (
        (Decimal(total_prompt_tokens) * miss_rate) / _ONE_MILLION
        + output_cost_dec
    )
    savings_dec = uncached_cost_dec - billed_cost_dec
    cache_savings_ratio = (
        _decimal_to_finite_float(
            savings_dec / uncached_cost_dec,
            reason_code="cost_value_overflow",
        )
        if uncached_cost_dec > 0
        else None
    )

    summary: dict[str, Any] = {
        "requested_model": requested_model,
        "resolved_model_id": model_entry["model_id"],
        "billing_window": selected_window,
        "billing_window_source": billing_window_source,
        "currency": model_entry["currency"],
        "input_accounting": accounting,
        "unit_rates_per_1m": {
            "cache_hit_per_1m": _decimal_to_finite_float(
                hit_rate, reason_code="pricing_rate_value_invalid"
            ),
            "cache_miss_per_1m": _decimal_to_finite_float(
                miss_rate, reason_code="pricing_rate_value_invalid"
            ),
            "cache_write_per_1m": _decimal_to_finite_float(
                write_rate, reason_code="pricing_rate_value_invalid"
            ),
            "output_per_1m": _decimal_to_finite_float(
                out_rate, reason_code="pricing_rate_value_invalid"
            ),
        },
        "cache_miss_tokens": cache_miss_tokens,
        "cache_read_tokens": checked_cache_read,
        "cache_write_tokens": checked_cache_write,
        "total_prompt_tokens": total_prompt_tokens,
        "output_tokens": checked_output,
        "total_tokens": total_tokens,
        "cache_hit_ratio": cache_hit_ratio,
        "cost_components": {
            "cache_read_cost": _decimal_to_finite_float(cache_read_cost_dec),
            "cache_miss_cost": _decimal_to_finite_float(cache_miss_cost_dec),
            "cache_write_cost": _decimal_to_finite_float(cache_write_cost_dec),
            "output_cost": _decimal_to_finite_float(output_cost_dec),
        },
        "billed_cost": _decimal_to_finite_float(billed_cost_dec),
        "uncached_counterfactual_cost": _decimal_to_finite_float(
            uncached_cost_dec
        ),
        "cache_discount_savings": _decimal_to_finite_float(savings_dec),
        "cache_savings_ratio": cache_savings_ratio,
    }
    return summary, billed_cost_dec, uncached_cost_dec


def compute_paired_metric_cost_efficiency(
    *,
    baseline_billed_cost: int | float | Decimal,
    treatment_billed_cost: int | float | Decimal,
    baseline_metric: int | float,
    treatment_metric: int | float,
    higher_is_better: bool = True,
) -> dict[str, Any]:
    """Compute direction-adjusted metric gain and marginal cost per unit gain.

    Returns ``marginal_cost_per_metric_gain = None`` whenever
    ``direction_adjusted_metric_gain <= 0`` so flat or regressed arms never
    produce misleading negative cost-per-gain ratios.
    """

    if not isinstance(higher_is_better, bool):
        raise BenchmarkCostAttributionError("higher_is_better_invalid")
    base_cost_dec = (
        baseline_billed_cost
        if isinstance(baseline_billed_cost, Decimal)
        else _validate_non_negative_rate_decimal(
            baseline_billed_cost, reason_code="baseline_cost_invalid"
        )
    )
    treat_cost_dec = (
        treatment_billed_cost
        if isinstance(treatment_billed_cost, Decimal)
        else _validate_non_negative_rate_decimal(
            treatment_billed_cost, reason_code="treatment_cost_invalid"
        )
    )
    base_metric_dec = _validate_finite_metric_decimal(
        baseline_metric, reason_code="baseline_metric_invalid"
    )
    treat_metric_dec = _validate_finite_metric_decimal(
        treatment_metric, reason_code="treatment_metric_invalid"
    )

    cost_delta_dec = treat_cost_dec - base_cost_dec
    raw_delta_dec = treat_metric_dec - base_metric_dec
    gain_dec = raw_delta_dec if higher_is_better else -raw_delta_dec
    marginal_cost = (
        _decimal_to_finite_float(
            cost_delta_dec / gain_dec,
            reason_code="cost_value_overflow",
        )
        if gain_dec > 0
        else None
    )
    result = {
        "higher_is_better": higher_is_better,
        "baseline_metric": _decimal_to_finite_float(
            base_metric_dec, reason_code="paired_metric_overflow"
        ),
        "treatment_metric": _decimal_to_finite_float(
            treat_metric_dec, reason_code="paired_metric_overflow"
        ),
        "raw_metric_delta": _decimal_to_finite_float(
            raw_delta_dec, reason_code="paired_metric_overflow"
        ),
        "direction_adjusted_metric_gain": _decimal_to_finite_float(
            gain_dec, reason_code="paired_metric_overflow"
        ),
        "cost_delta": _decimal_to_finite_float(cost_delta_dec),
        "marginal_cost_per_metric_gain": marginal_cost,
        "dominates_baseline": bool(gain_dec > 0 and cost_delta_dec <= 0),
    }
    _assert_rfc8259_json_safe(result)
    return result


def build_benchmark_cost_attribution(
    *,
    model: str | None = None,
    input_tokens: int | None = None,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    output_tokens: int = 0,
    usage: Mapping[str, Any] | None = None,
    input_accounting: str | None = None,
    billing_window: str | None = None,
    observed_at: str | None = None,
    pricing_catalog: Mapping[str, Any] | None = None,
    baseline_usage: Mapping[str, Any] | None = None,
    baseline_observed_at: str | None = None,
    baseline_metric: int | float | None = None,
    treatment_metric: int | float | None = None,
    higher_is_better: bool = True,
) -> dict[str, Any]:
    """Build a deterministic, path-free cost attribution and cache-savings receipt."""

    if not isinstance(higher_is_better, bool):
        raise BenchmarkCostAttributionError("higher_is_better_invalid")

    if usage is not None and input_tokens is not None:
        raise BenchmarkCostAttributionError("usage_source_ambiguous")

    shared_window_arg = billing_window
    shared_accounting_arg = input_accounting
    primary_usage_has_own_window = False

    if usage is not None:
        normalized_usage = normalize_benchmark_cost_usage(usage)
        resolved_model = (
            model if model is not None else normalized_usage.get("model")
        )
        if resolved_model is None:
            raise BenchmarkCostAttributionError("model_missing")
        if observed_at is not None:
            if not isinstance(observed_at, str):
                raise BenchmarkCostAttributionError("observed_at_invalid")
            if (
                "observed_at" in normalized_usage
                and observed_at.strip() != normalized_usage["observed_at"]
            ):
                raise BenchmarkCostAttributionError(
                    "observed_at_source_ambiguous"
                )
        primary_usage_has_own_window = "billing_window" in normalized_usage
        if (
            shared_window_arg is not None
            and shared_window_arg != "auto"
            and primary_usage_has_own_window
            and normalized_usage["billing_window"] != shared_window_arg
        ):
            raise BenchmarkCostAttributionError(
                "billing_window_source_ambiguous"
            )
        resolved_input = int(normalized_usage["input_tokens"])
        resolved_cache_read = int(normalized_usage["cache_read_tokens"])
        resolved_cache_write = int(normalized_usage["cache_write_tokens"])
        resolved_output = int(normalized_usage["output_tokens"])
        resolved_accounting = (
            shared_accounting_arg
            if shared_accounting_arg is not None
            else normalized_usage.get("input_accounting")
        )
        if primary_usage_has_own_window and (
            shared_window_arg is None or shared_window_arg == "auto"
        ):
            resolved_window = normalized_usage.get("billing_window")
        else:
            resolved_window = shared_window_arg
        resolved_observed_at = (
            observed_at.strip()
            if observed_at is not None
            else normalized_usage.get("observed_at")
        )
    else:
        if model is None:
            raise BenchmarkCostAttributionError("model_missing")
        if input_tokens is None:
            raise BenchmarkCostAttributionError("input_tokens_missing")
        resolved_model = model
        resolved_input = input_tokens
        resolved_cache_read = cache_read_tokens
        resolved_cache_write = cache_write_tokens
        resolved_output = output_tokens
        resolved_accounting = shared_accounting_arg
        resolved_window = shared_window_arg
        resolved_observed_at = observed_at

    if (baseline_metric is None) != (treatment_metric is None):
        raise BenchmarkCostAttributionError("paired_metric_incomplete")
    if baseline_observed_at is not None and baseline_usage is None:
        raise BenchmarkCostAttributionError("paired_baseline_usage_missing")
    if baseline_metric is not None and baseline_usage is None:
        raise BenchmarkCostAttributionError("paired_baseline_usage_missing")

    if pricing_catalog is None:
        effective_catalog = DEFAULT_BENCHMARK_PRICING_CATALOG
        catalog_source = "builtin_default"
    else:
        effective_catalog = merge_benchmark_pricing_catalog(
            DEFAULT_BENCHMARK_PRICING_CATALOG,
            pricing_catalog,
        )
        catalog_source = "custom_override"

    normalized_baseline: dict[str, Any] | None = None
    baseline_has_own_window = False
    if baseline_usage is not None:
        normalized_baseline = normalize_benchmark_cost_usage(baseline_usage)
        baseline_has_own_window = "billing_window" in normalized_baseline

    shared_explicit_window = bool(
        baseline_usage is not None
        and shared_window_arg is not None
        and shared_window_arg != "auto"
        and not baseline_has_own_window
        and not primary_usage_has_own_window
    )
    primary_explicit_source = (
        "explicit_shared_window"
        if shared_explicit_window
        else (
            "per_arm_explicit_window"
            if baseline_usage is not None
            else "explicit_window"
        )
    )

    primary_summary, primary_billed_dec, primary_uncached_dec = (
        _compute_single_cost(
            model=resolved_model,
            input_tokens=resolved_input,
            cache_read_tokens=resolved_cache_read,
            cache_write_tokens=resolved_cache_write,
            output_tokens=resolved_output,
            input_accounting=resolved_accounting,
            billing_window=resolved_window,
            observed_at=resolved_observed_at,
            resolved_catalog=effective_catalog,
            explicit_window_source=primary_explicit_source,
        )
    )

    paired_comparison: dict[str, Any] | None = None
    if normalized_baseline is not None:
        if baseline_observed_at is not None:
            if not isinstance(baseline_observed_at, str):
                raise BenchmarkCostAttributionError(
                    "baseline_observed_at_invalid"
                )
            resolve_beijing_billing_window(baseline_observed_at)
            if (
                "observed_at" in normalized_baseline
                and baseline_observed_at.strip()
                != normalized_baseline["observed_at"]
            ):
                raise BenchmarkCostAttributionError(
                    "baseline_observed_at_source_ambiguous"
                )
            base_observed_at: str | None = baseline_observed_at.strip()
        else:
            # Never inherit treatment observed_at across paired arms.
            base_observed_at = normalized_baseline.get("observed_at")

        base_model = str(normalized_baseline.get("model") or resolved_model)
        base_accounting = (
            normalized_baseline.get("input_accounting")
            if "input_accounting" in normalized_baseline
            else shared_accounting_arg
        )
        base_window = (
            normalized_baseline.get("billing_window")
            if baseline_has_own_window
            else shared_window_arg
        )
        base_explicit_source = (
            "explicit_shared_window"
            if shared_explicit_window
            else "per_arm_explicit_window"
        )
        base_summary, base_billed_dec, base_uncached_dec = _compute_single_cost(
            model=base_model,
            input_tokens=int(normalized_baseline["input_tokens"]),
            cache_read_tokens=int(normalized_baseline["cache_read_tokens"]),
            cache_write_tokens=int(normalized_baseline["cache_write_tokens"]),
            output_tokens=int(normalized_baseline["output_tokens"]),
            input_accounting=base_accounting,
            billing_window=base_window,
            observed_at=base_observed_at,
            resolved_catalog=effective_catalog,
            explicit_window_source=base_explicit_source,
            missing_auto_timestamp_reason=(
                "paired_baseline_auto_billing_window_requires_observed_at"
            ),
        )
        if base_summary["currency"] != primary_summary["currency"]:
            raise BenchmarkCostAttributionError("paired_currency_mismatch")

        primary_source = str(primary_summary["billing_window_source"])
        base_source = str(base_summary["billing_window_source"])
        if primary_source == base_source:
            paired_window_resolution = primary_source
        else:
            paired_window_resolution = "per_arm_mixed"

        cost_delta_dec = primary_billed_dec - base_billed_dec
        uncached_delta_dec = primary_uncached_dec - base_uncached_dec
        paired_comparison = {
            "currency": primary_summary["currency"],
            "billing_window_resolution": paired_window_resolution,
            "baseline": base_summary,
            "cost_delta": _decimal_to_finite_float(cost_delta_dec),
            "uncached_counterfactual_cost_delta": _decimal_to_finite_float(
                uncached_delta_dec
            ),
            "token_delta": (
                int(primary_summary["total_tokens"])
                - int(base_summary["total_tokens"])
            ),
            "higher_is_better": None,
            "baseline_metric": None,
            "treatment_metric": None,
            "raw_metric_delta": None,
            "direction_adjusted_metric_gain": None,
            "marginal_cost_per_metric_gain": None,
            "dominates_baseline": None,
        }
        if baseline_metric is not None and treatment_metric is not None:
            efficiency = compute_paired_metric_cost_efficiency(
                baseline_billed_cost=base_billed_dec,
                treatment_billed_cost=primary_billed_dec,
                baseline_metric=baseline_metric,
                treatment_metric=treatment_metric,
                higher_is_better=higher_is_better,
            )
            paired_comparison.update(efficiency)

    receipt = {
        "ok": True,
        "schema_version": BENCHMARK_COST_ATTRIBUTION_SCHEMA_VERSION,
        "pricing_catalog_schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
        "pricing_catalog_version": effective_catalog["catalog_version"],
        "pricing_catalog_source": catalog_source,
        **primary_summary,
        "paired_comparison": paired_comparison,
        "public_boundary": {
            "pricing_catalog_path_recorded": False,
            "usage_path_recorded": False,
            "network_access_performed": False,
        },
        "write_performed": False,
    }
    _assert_rfc8259_json_safe(receipt)
    return receipt


def build_cost_attribution_effort_fields(
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    """Project a CNY or USD cost-attribution receipt into experiment-board effort fields."""

    if (
        not isinstance(receipt, Mapping)
        or receipt.get("schema_version") != BENCHMARK_COST_ATTRIBUTION_SCHEMA_VERSION
        or not receipt.get("ok")
    ):
        raise BenchmarkCostAttributionError("cost_attribution_receipt_invalid")
    projected: dict[str, Any] = {
        "token_count": _validate_token_int(
            receipt.get("total_tokens"), reason_code="total_tokens_invalid"
        ),
        "cache_miss_tokens": _validate_token_int(
            receipt.get("cache_miss_tokens"),
            reason_code="cache_miss_tokens_invalid",
        ),
        "cache_read_tokens": _validate_token_int(
            receipt.get("cache_read_tokens"),
            reason_code="cache_read_tokens_invalid",
        ),
        "cache_write_tokens": _validate_token_int(
            receipt.get("cache_write_tokens"),
            reason_code="cache_write_tokens_invalid",
        ),
        "total_prompt_tokens": _validate_token_int(
            receipt.get("total_prompt_tokens"),
            reason_code="total_prompt_tokens_invalid",
        ),
        "output_tokens": _validate_token_int(
            receipt.get("output_tokens"),
            reason_code="output_tokens_invalid",
        ),
    }
    if receipt.get("currency") == "CNY":
        projected["billed_cost_cny"] = _decimal_to_finite_float(
            _validate_non_negative_rate_decimal(
                receipt.get("billed_cost"), reason_code="billed_cost_invalid"
            ),
            reason_code="billed_cost_invalid",
        )
        projected["uncached_counterfactual_cost_cny"] = _decimal_to_finite_float(
            _validate_non_negative_rate_decimal(
                receipt.get("uncached_counterfactual_cost"),
                reason_code="uncached_counterfactual_cost_invalid",
            ),
            reason_code="uncached_counterfactual_cost_invalid",
        )
        # Savings can be negative when cache-write surcharges exceed cache-miss rates.
        projected["cache_discount_savings_cny"] = _decimal_to_finite_float(
            _validate_finite_metric_decimal(
                receipt.get("cache_discount_savings"),
                reason_code="cache_discount_savings_invalid",
            ),
            reason_code="cache_discount_savings_invalid",
        )
    elif receipt.get("currency") == "USD":
        projected["estimated_cost_usd"] = _decimal_to_finite_float(
            _validate_non_negative_rate_decimal(
                receipt.get("billed_cost"), reason_code="billed_cost_invalid"
            ),
            reason_code="billed_cost_invalid",
        )
    _assert_rfc8259_json_safe(projected)
    return projected


def aggregate_cost_attribution_effort(
    rows: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """Aggregate optional cost-attribution effort fields when present on rows."""

    output: dict[str, object] = {}
    for field in (
        *COST_ATTRIBUTION_EFFORT_FLOAT_FIELDS,
        *COST_ATTRIBUTION_EFFORT_INT_FIELDS,
    ):
        values = [
            float(val)
            for row in rows
            if isinstance(effort := row.get("effort"), Mapping)
            and isinstance(val := effort.get(field), (int, float))
            and not isinstance(val, bool)
            and math.isfinite(float(val))
        ]
        if values:
            try:
                raw_sum = sum(values)
                finite_sum = raw_sum if math.isfinite(raw_sum) else None
            except OverflowError:
                finite_sum = None
            try:
                raw_mean = statistics.fmean(values)
                finite_mean = raw_mean if math.isfinite(raw_mean) else None
            except OverflowError:
                finite_mean = None
            output[field] = {
                "denominator": len(values),
                "sum": finite_sum,
                "mean": finite_mean,
                "median": statistics.median(values),
            }
    return output
