"""Python validation facade for the generated coordination-state contract."""

from __future__ import annotations

from collections.abc import Mapping

from .coordination_state_contract_generated import COORDINATION_STATE_CONTRACT


COORDINATION_STATE_CONTRACT_SCHEMA_VERSION = "loopx_coordination_state_contract_v0"


class CoordinationStateContractError(ValueError):
    """A record or bundled contract violates the coordination-state schema."""


if COORDINATION_STATE_CONTRACT.get("schema_version") != (
    COORDINATION_STATE_CONTRACT_SCHEMA_VERSION
):
    raise CoordinationStateContractError("coordination state contract schema mismatch")


_TODO_READ_RECORD = COORDINATION_STATE_CONTRACT.get("todo_read_record")
if not isinstance(_TODO_READ_RECORD, Mapping):
    raise CoordinationStateContractError("Todo record contract must be an object")

TODO_CANONICAL_READ_RECORD_SCHEMA_VERSION = _TODO_READ_RECORD.get("schema_version")
TODO_ITEM_SCHEMA_VERSION = _TODO_READ_RECORD.get("item_schema_version")
if (
    not isinstance(TODO_CANONICAL_READ_RECORD_SCHEMA_VERSION, str)
    or not TODO_CANONICAL_READ_RECORD_SCHEMA_VERSION
    or not isinstance(TODO_ITEM_SCHEMA_VERSION, str)
    or not TODO_ITEM_SCHEMA_VERSION
):
    raise CoordinationStateContractError("Todo record schema versions must be strings")
TODO_CANONICAL_READ_RECORD_FIELDS = tuple(_TODO_READ_RECORD["fields"])
TODO_CANONICAL_REQUIRED_READ_FIELDS = tuple(_TODO_READ_RECORD["required_fields"])

_DOMAIN = COORDINATION_STATE_CONTRACT["todo_domain_record"]
_PROJECTION = COORDINATION_STATE_CONTRACT["todo_projection_metadata"]
if (
    _DOMAIN.get("fields_from") != "todo_read_record"
    or _DOMAIN.get("exclude_fields_from") != "todo_projection_metadata"
):
    raise CoordinationStateContractError("Todo domain contract mismatch")
TODO_PROJECTION_METADATA_FIELDS = tuple(_PROJECTION["fields"])
TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION: str = _DOMAIN["schema_version"]
TODO_DOMAIN_ITEM_SCHEMA_VERSION: str = _DOMAIN["item_schema_version"]
TODO_DOMAIN_RECORD_FIELDS = tuple(
    field for field in TODO_CANONICAL_READ_RECORD_FIELDS
    if field not in TODO_PROJECTION_METADATA_FIELDS
)
TODO_DOMAIN_REQUIRED_FIELDS = tuple(_DOMAIN["required_fields"])
if not set(TODO_DOMAIN_REQUIRED_FIELDS) <= set(TODO_DOMAIN_RECORD_FIELDS):
    raise CoordinationStateContractError("Todo domain required fields are not declared")

_CANONICAL_FIELD_SET_CACHE: dict[
    tuple[tuple[str, ...], tuple[str, ...]], frozenset[str]
] = {
    (TODO_CANONICAL_READ_RECORD_FIELDS, TODO_CANONICAL_REQUIRED_READ_FIELDS): frozenset(
        TODO_CANONICAL_READ_RECORD_FIELDS
    ),
    (TODO_DOMAIN_RECORD_FIELDS, TODO_DOMAIN_REQUIRED_FIELDS): frozenset(
        TODO_DOMAIN_RECORD_FIELDS
    ),
}


def canonical_record_fields(
    value: Mapping[str, object],
    *,
    fields: tuple[str, ...],
    required_fields: tuple[str, ...],
    label: str,
    reject_unknown: bool,
) -> dict[str, object]:
    """Copy one record through the shared field contract.

    ``reject_unknown`` is mandatory for provider-bound projections.  The false
    mode exists only for legacy status callers that may carry presentation-only
    fields outside the machine-owned coordination record.
    """

    cache_key = (fields, required_fields)
    allowed_fields = _CANONICAL_FIELD_SET_CACHE.get(cache_key)
    if allowed_fields is None:
        allowed_fields = frozenset(fields)
        unknown_required = sorted(set(required_fields).difference(allowed_fields))
        if unknown_required:
            raise CoordinationStateContractError(
                f"{label} required fields are absent from fields: "
                + ", ".join(unknown_required)
            )
        if len(_CANONICAL_FIELD_SET_CACHE) < 32:
            _CANONICAL_FIELD_SET_CACHE[cache_key] = allowed_fields
    if reject_unknown:
        if not allowed_fields.issuperset(value):
            unexpected = sorted(set(value).difference(allowed_fields))
            raise CoordinationStateContractError(
                f"{label} has unversioned fields: {', '.join(unexpected)}"
            )
    get = value.get
    record: dict[str, object] = {}
    for field in fields:
        field_value = get(field)
        if field_value is not None:
            record[field] = field_value
    for field in required_fields:
        if field not in record:
            missing = [req for req in required_fields if req not in record]
            raise CoordinationStateContractError(
                f"{label} omits required fields: {', '.join(missing)}"
            )
    return record


__all__ = [
    "COORDINATION_STATE_CONTRACT",
    "COORDINATION_STATE_CONTRACT_SCHEMA_VERSION",
    "CoordinationStateContractError",
    "TODO_CANONICAL_READ_RECORD_FIELDS",
    "TODO_CANONICAL_READ_RECORD_SCHEMA_VERSION",
    "TODO_CANONICAL_REQUIRED_READ_FIELDS",
    "TODO_ITEM_SCHEMA_VERSION",
    "TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION",
    "TODO_DOMAIN_ITEM_SCHEMA_VERSION",
    "TODO_DOMAIN_RECORD_FIELDS",
    "TODO_DOMAIN_REQUIRED_FIELDS",
    "TODO_PROJECTION_METADATA_FIELDS",
    "canonical_record_fields",
]
