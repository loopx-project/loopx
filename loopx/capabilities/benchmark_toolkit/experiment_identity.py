"""Shared benchmark experiment vocabulary, identity, and row field validation.

An arm role and a public-safe token are validated at the package boundary, at
the study projection, at the concurrency envelope and at the CLI that admits a
case slot.  Each of those places restated the answer, so widening a token in one
file left the others rejecting the same value, and the CLI's ``--arm-role``
choices could disagree with the envelope that admits the run.

``ARM_ROLES`` is the set every checker compares against.  ``ARM_ROLE_CHOICES``
is the same four names in the order ``argparse`` shows them to a human; the
order is part of the help text, so it is stated rather than derived.

``experiment_token_text`` is the reject path that goes with the token shape.
Five modules carried a byte-identical private ``_token`` helper, so the shape and
its rejection message travelled together in five copies.

``experiment_run_key`` preserves the ledger's benchmark/study/case/run identity
when normalized rows, anchors, provenance and insights are joined.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import math
import re

Payload = dict[str, object]
PayloadView = Mapping[str, object]

ARM_ROLES = frozenset({"baseline", "control", "treatment", "explore"})
ARM_ROLE_CHOICES = ("baseline", "control", "treatment", "explore")

EXPERIMENT_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}$")
_INSIGHT_STATUSES = {"pending", "complete", "not_required"}


def experiment_run_key(
    row: PayloadView, *, run_id: str | None = None
) -> tuple[str, str, str, str]:
    """Identify a normalized board row or insight; anchors inherit the same scope."""
    return (
        str(row["benchmark_id"]),
        str(row["study_id"]),
        str(row["case_id"]),
        str(row["run_id"]) if run_id is None else run_id,
    )


def experiment_token_text(value: object, *, field: str) -> str:
    text = str(value or "").strip()
    if not EXPERIMENT_TOKEN_PATTERN.fullmatch(text):
        raise ValueError(f"{field} must be a compact public-safe token")
    return text


def _as_map(value: object) -> Payload:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def _as_list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _strip_domain_state_key(payload: PayloadView) -> Payload:
    row = dict(payload)
    row.pop("domain_state_key", None)
    return row


def _reject_unknown_fields(
    value: PayloadView,
    *,
    allowed: set[str],
    field: str,
) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(f"{field} contains unsupported fields: {', '.join(unknown)}")


def _optional_token(value: object, *, field: str) -> str | None:
    if value in (None, ""):
        return None
    return experiment_token_text(value, field=field)


def _artifact_ref(value: object, *, field: str) -> str:
    text = experiment_token_text(value, field=field)
    if "/" in text or "\\" in text or "://" in text:
        raise ValueError(f"{field} must be a basename or public handle, not a path")
    return text


def _finite_number(
    value: object, *, field: str, non_negative: bool = False
) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be finite")
    if non_negative and number < 0:
        raise ValueError(f"{field} must be non-negative")
    return value


def _non_negative_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _timestamp(value: object, *, field: str) -> str:
    text = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.isoformat()


def _metric_map(value: object) -> dict[str, Payload]:
    if not isinstance(value, Mapping):
        raise TypeError("metrics must be an object")
    if len(value) > 16:
        raise ValueError("metrics must contain at most 16 entries")
    metrics: dict[str, Payload] = {}
    for raw_name, raw_metric in value.items():
        name = experiment_token_text(raw_name, field="metrics name")
        if not isinstance(raw_metric, Mapping):
            raise TypeError(f"metrics.{name} must be an object")
        metric_view = _as_map(raw_metric)
        _reject_unknown_fields(
            metric_view,
            allowed={"value", "total", "unit", "higher_is_better"},
            field=f"metrics.{name}",
        )
        if "value" not in metric_view:
            raise ValueError(f"metrics.{name}.value is required")
        metric: Payload = {
            "value": _finite_number(metric_view["value"], field=f"metrics.{name}.value")
        }
        if "total" in metric_view:
            metric["total"] = _finite_number(
                metric_view["total"],
                field=f"metrics.{name}.total",
                non_negative=True,
            )
        if metric_view.get("unit") not in (None, ""):
            metric["unit"] = experiment_token_text(
                metric_view["unit"], field=f"metrics.{name}.unit"
            )
        if "higher_is_better" in metric_view:
            flag = metric_view["higher_is_better"]
            if not isinstance(flag, bool):
                raise ValueError(f"metrics.{name}.higher_is_better must be boolean")
            metric["higher_is_better"] = flag
        metrics[name] = metric
    return dict(sorted(metrics.items()))


def _countability(value: object) -> dict[str, bool]:
    if not isinstance(value, Mapping):
        raise TypeError("countability must be an object")
    allowed = {"integrity_qualified", "official_result_present", "score_countable"}
    view = _as_map(value)
    _reject_unknown_fields(view, allowed=allowed, field="countability")
    result: dict[str, bool] = {}
    for field in sorted(allowed):
        field_value = view.get(field)
        if not isinstance(field_value, bool):
            raise TypeError(f"countability.{field} must be boolean")
        result[field] = field_value
    return result


def _insight(value: object) -> Payload:
    if value in (None, {}):
        return {"status": "pending"}
    if not isinstance(value, Mapping):
        raise TypeError("insight must be an object")
    view = _as_map(value)
    _reject_unknown_fields(
        view,
        allowed={"status", "classification", "artifact_ref"},
        field="insight",
    )
    status = experiment_token_text(view.get("status"), field="insight.status")
    if status not in _INSIGHT_STATUSES:
        raise ValueError("insight.status is unsupported")
    result: Payload = {"status": status}
    if view.get("classification") not in (None, ""):
        result["classification"] = experiment_token_text(
            view["classification"], field="insight.classification"
        )
    if view.get("artifact_ref") not in (None, ""):
        result["artifact_ref"] = _artifact_ref(
            view["artifact_ref"], field="insight.artifact_ref"
        )
    return result


def _orchestrator_runtime(value: object) -> dict[str, str] | None:
    if value in (None, {}):
        return None
    if not isinstance(value, Mapping):
        raise TypeError("orchestrator_runtime must be an object")
    view = _as_map(value)
    _reject_unknown_fields(
        view,
        allowed={"provider_id", "version", "revision"},
        field="orchestrator_runtime",
    )
    result = {
        "provider_id": experiment_token_text(
            view.get("provider_id"), field="orchestrator_runtime.provider_id"
        ),
        "revision": experiment_token_text(
            view.get("revision"), field="orchestrator_runtime.revision"
        ),
    }
    version = _optional_token(
        view.get("version"), field="orchestrator_runtime.version"
    )
    if version is not None:
        result["version"] = version
    return result


def _orchestrator_runtime_key(row: PayloadView) -> str:
    runtime = row.get("orchestrator_runtime")
    if not isinstance(runtime, Mapping):
        return "none"
    provider_id = str(runtime.get("provider_id") or "unknown")
    version = str(runtime.get("version") or "unversioned")
    revision = str(runtime.get("revision") or "unknown")
    return f"{provider_id}@{version}@{revision}"
