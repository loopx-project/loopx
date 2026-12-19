"""Extension manifests and lifecycle-facing registration helpers."""

# Keep the SDK contract available even when the installed module is missing.
PROGRESS_REVIEW_EXPORTS = (
    "AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW",
    "PROGRESS_REVIEW_PENDING_REASON",
    "PROGRESS_REVIEW_RECEIPT_SCHEMA_VERSION",
    "PROGRESS_REVIEW_SIGNAL_RULE_VERSION",
    "EffectRuntimeRejected",
    "ProgressResultClass",
    "autonomous_replan_ack_recorded",
    "choice_drift_signal",
    "completion_requirements",
    "criterion_basis",
    "external_progress_review_trigger",
    "normalize_progress_observation",
    "noul_drift_signal",
    "typed_progress_repeat_trigger",
    "validate_evidence_scope",
    "write_progress_review_receipt",
)
