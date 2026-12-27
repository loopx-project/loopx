"""Generated from coordination_state_contract_v0.json; do not edit."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Final

def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value

COORDINATION_STATE_CONTRACT: Final = _freeze({'schema_version': 'loopx_coordination_state_contract_v0',
 'todo_read_record': {'schema_version': 'loopx_todo_canonical_read_record_v0',
                      'item_schema_version': 'todo_item_v0',
                      'fields': ['index',
                                 'done',
                                 'text',
                                 'schema_version',
                                 'todo_id',
                                 'role',
                                 'status',
                                 'priority',
                                 'title',
                                 'archive_state',
                                 'source_section',
                                 'task_class',
                                 'action_kind',
                                 'task_domain',
                                 'capability_binding_ref',
                                 'task_repository',
                                 'continuation_policy',
                                 'removed_continuation_policy',
                                 'required_write_scopes',
                                 'required_capabilities',
                                 'target_capabilities',
                                 'explore_result_node_refs',
                                 'decision_scope',
                                 'required_decision_scopes',
                                 'decision_outcome',
                                 'decision_scope_outcomes',
                                 'supervise_recommendation',
                                 'claimed_by',
                                 'created_by',
                                 'last_actor_agent_id',
                                 'bound_agent',
                                 'goal_bound',
                                 'blocks_agent',
                                 'excluded_agents',
                                 'global_gate',
                                 'unblocks_todo_id',
                                 'resume_when',
                                 'resume_monitor_generation',
                                 'resume_condition',
                                 'resume_ready',
                                 'no_followup',
                                 'successor_todo_ids',
                                 'completion_continuation',
                                 'completion_recovery',
                                 'completion_receipt_id',
                                 'replan_obligation_id',
                                 'target_key',
                                 'cadence',
                                 'next_due_at',
                                 'expires_at',
                                 'watch_only',
                                 'last_checked_at',
                                 'result_hash',
                                 'consecutive_no_change',
                                 'material_change',
                                 'material_change_generation',
                                 'material_change_scope',
                                 'material_change_scope_generations',
                                 'max_no_change_before_replan',
                                 'monitor_effect_id',
                                 'note',
                                 'evidence',
                                 'reason',
                                 'created_at',
                                 'completed_at',
                                 'completion_turn_key',
                                 'completion_result',
                                 'updated_at',
                                 'superseded_by',
                                 'completion_validation_required',
                                 'completion_validation_sha256',
                                 'completion_validation_revision',
                                 'completion_validation_revision_history',
                                 'handoff_note'],
                      'required_fields': ['schema_version',
                                          'todo_id',
                                          'role',
                                          'status',
                                          'done',
                                          'text',
                                          'archive_state',
                                          'source_section']},
 'todo_domain_record': {'schema_version': 'loopx_todo_domain_read_record_v0',
                        'item_schema_version': 'todo_domain_record_v0',
                        'fields_from': 'todo_read_record',
                        'exclude_fields_from': 'todo_projection_metadata',
                        'required_fields': ['schema_version',
                                            'todo_id',
                                            'role',
                                            'status',
                                            'done',
                                            'text',
                                            'archive_state']},
 'todo_priority': {'values': ['P0', 'P1', 'P2', 'P3', 'P4'],
                   'legacy_prefix_pattern': '^\\s*\\[(P[0-4](?:[-\\s][^\\]]*)?)\\]\\s*(.+)$',
                   'legacy_label_pattern': '^(P[0-4])(?:$|[-\\s])',
                   'missing_rank': 50},
 'todo_projection_metadata': {'fields': ['source_section', 'index'],
                              'required_fields': ['source_section']},
 'local_authority_protocol': {'todo_read_request_schema': 'loopx_local_coordination_todo_read_request_v0',
                              'todo_read_result_schema': 'loopx_local_coordination_todo_read_result_v0',
                              'todo_list_request_schema': 'loopx_local_coordination_todo_list_request_v0',
                              'todo_list_result_schema': 'loopx_local_coordination_todo_list_result_v0',
                              'todo_snapshot_page_request_schema': 'loopx_canonical_snapshot_page_request_v0',
                              'todo_snapshot_page_result_schema': 'loopx_canonical_snapshot_page_result_v0',
                              'promotion_request_schema': 'loopx_local_coordination_promotion_request_v0',
                              'promotion_result_schema': 'loopx_local_coordination_promotion_result_v0',
                              'promotion_receipt_schema': 'loopx_local_coordination_promotion_receipt_v0',
                              'promotion_review_request_schema': 'loopx_local_coordination_promotion_review_request_v0',
                              'promotion_review_result_schema': 'loopx_local_coordination_promotion_review_result_v0'},
 'runtime_shadow_protocol': {'commit_request_schema': 'loopx_coordination_runtime_shadow_commit_v0',
                             'commit_result_schema': 'loopx_coordination_runtime_shadow_result_v0',
                             'receipt_schema': 'loopx_coordination_runtime_shadow_receipt_v0',
                             'inspect_request_schema': 'loopx_coordination_runtime_shadow_inspect_v0',
                             'inspect_result_schema': 'loopx_coordination_runtime_shadow_inspection_v0',
                             'bootstrap_request_schema': 'loopx_coordination_runtime_shadow_bootstrap_v0',
                             'exact_bootstrap_request_schema': 'loopx_coordination_runtime_shadow_bootstrap_v1',
                             'bootstrap_result_schema': 'loopx_coordination_runtime_shadow_bootstrap_result_v0',
                             'rollback_request_schema': 'loopx_coordination_runtime_shadow_rollback_v0',
                             'rollback_result_schema': 'loopx_coordination_runtime_shadow_rollback_result_v0',
                             'qualify_request_schema': 'loopx_coordination_runtime_shadow_qualify_v0',
                             'qualify_result_schema': 'loopx_coordination_runtime_shadow_qualification_v0',
                             'todo_read_request_schema': 'loopx_coordination_runtime_shadow_todo_read_v0',
                             'todo_read_result_schema': 'loopx_coordination_runtime_shadow_todo_read_result_v0'},
 'local_authority_shadow_protocol': {'binding_schema': 'loopx_coordination_runtime_shadow_binding_v0',
                                     'exact_binding_schema': 'loopx_coordination_runtime_shadow_binding_v1',
                                     'config_schema': 'loopx_local_authority_shadow_config_v0',
                                     'request_schema': 'loopx_local_authority_shadow_request_v0',
                                     'projection_schema': 'loopx_local_authority_shadow_projection_v0',
                                     'evidence_schema': 'loopx_local_authority_shadow_evidence_v0',
                                     'observation_receipt_schema': 'loopx_local_authority_shadow_observation_receipt_v0',
                                     'outbox_entry_schema': 'loopx_local_authority_shadow_outbox_entry_v1',
                                     'outbox_commit_schema': 'loopx_local_authority_shadow_outbox_commit_v1',
                                     'drain_cursor_schema': 'loopx_local_authority_shadow_drain_cursor_v0',
                                     'transaction_projection_schema': 'loopx_coordination_runtime_shadow_projection_v0',
                                     'commit_entry_request_schema': 'loopx_shadow_entry_delivery_request_v0',
                                     'exact_commit_entry_request_schema': 'loopx_shadow_entry_delivery_request_v1',
                                     'commit_entry_result_schema': 'loopx_coordination_runtime_shadow_commit_entry_result_v0',
                                     'read_request_schema': 'loopx_coordination_runtime_shadow_outbox_read_v0',
                                     'read_result_schema': 'loopx_coordination_runtime_shadow_outbox_read_result_v0',
                                     'event_schema': 'loopx_coordination_runtime_shadow_outbox_event_v1',
                                     'transaction_receipt_schema': 'loopx_coordination_runtime_shadow_outbox_receipt_v1',
                                     'transaction_evidence_schema': 'loopx_local_authority_shadow_evidence_v1'},
 'shadow_management_protocol': {'state_schema': 'loopx_shadow_management_state_v1',
                                'exact_state_schema': 'loopx_shadow_management_state_v2',
                                'manifest_schema': 'loopx_shadow_management_manifest_v1',
                                'exact_manifest_schema': 'loopx_shadow_management_manifest_v2',
                                'outbox_manifest_schema': 'loopx_shadow_outbox_manifest_v1',
                                'exact_outbox_manifest_schema': 'loopx_shadow_outbox_manifest_v2'},
 'legacy_writer_fence_protocol': {'fence_schema': 'loopx_legacy_coordination_writer_fence_v0',
                                  'creation_fence_schema': 'loopx_new_goal_writer_fence_v0',
                                  'engage_request_schema': 'loopx_legacy_coordination_writer_fence_engage_request_v0',
                                  'result_schema': 'loopx_legacy_coordination_writer_fence_result_v0',
                                  'write_check_request_schema': 'loopx_legacy_coordination_write_check_request_v0',
                                  'write_check_result_schema': 'loopx_legacy_coordination_write_check_result_v0'},
 'delivery_continuity_protocol': {'continuity_result_schema': 'loopx_delivery_continuity_result_v0',
                                  'boundary_result_schema': 'loopx_delivery_boundary_result_v0',
                                  'routing_request_schema': 'loopx_delivery_routing_request_v0',
                                  'routing_result_schema': 'loopx_delivery_routing_result_v0'},
 'delivery_workspace_protocol': {'causality_schema': 'delivery_workspace_causality_v0',
                                 'causality_request_schema': 'loopx_delivery_workspace_causality_request_v0',
                                 'causality_result_schema': 'loopx_delivery_workspace_causality_result_v0',
                                 'resolution_schema': 'delivery_workspace_resolution_v0',
                                 'settlement_requirement_schema': 'settlement_workspace_requirement_v0',
                                 'legacy_receipt_evidence_schema': 'legacy_settlement_receipt_evidence_v0'},
 'delivery_workspace_snapshot_protocol': {'snapshot_schema': 'delivery_workspace_v1',
                                          'legacy_snapshot_schema': 'delivery_workspace_v0',
                                          'request_schema': 'loopx_delivery_workspace_request_v0',
                                          'result_schema': 'loopx_delivery_workspace_result_v0'},
 'task_lease_protocol': {'acquire_request_schema': 'loopx_task_lease_acquire_native_v0',
                         'canonical_acquire_request_schema': 'loopx_canonical_task_lease_acquire_request_v0',
                         'lifecycle_request_schema': 'loopx_task_lease_lifecycle_native_v0',
                         'canonical_renew_request_schema': 'loopx_canonical_task_lease_renew_request_v0',
                         'canonical_lifecycle_request_schema': 'loopx_canonical_task_lease_lifecycle_request_v0',
                         'canonical_claim_transfer_request_schema': 'loopx_canonical_task_lease_claim_transfer_request_v0'},
 'capability_hook_protocol': {'registration_schema': 'loopx_capability_hook_registration_v0',
                              'interaction_result_schema': 'loopx_interaction_projection_hook_result_v0',
                              'turn_start_registration_schema': 'loopx_turn_start_capability_hook_registration_v1',
                              'turn_start_result_schema': 'loopx_turn_start_capability_hook_result_v0',
                              'post_writeback_registration_schema': 'loopx_post_writeback_capability_hook_registration_v0',
                              'post_writeback_input_schema': 'loopx_post_writeback_capability_hook_input_v0',
                              'post_writeback_result_schema': 'loopx_post_writeback_capability_hook_result_v0',
                              'post_writeback_receipt_schema': 'loopx_post_writeback_capability_hook_receipt_v0',
                              'intent_schema': 'loopx_capability_intent_v0'},
 'action_portfolio_protocol': {'selection_request_schema': 'action_selection_qualification_request_v0',
                               'selection_result_schema': 'action_selection_qualification_v0',
                               'planning_packet_request_schema': 'quota_planning_packet_request_v0',
                               'planning_packet_result_schema': 'quota_planning_packet_v0'},
 'todo_resume_protocol': {'normalize_request_schema': 'todo_resume_normalize_request_v0',
                          'evaluation_request_schema': 'todo_resume_evaluation_request_v0',
                          'evaluation_result_schema': 'todo_resume_evaluation_v0',
                          'external_wait_request_schema': 'todo_external_wait_request_v0',
                          'external_wait_result_schema': 'todo_external_wait_transition_v0'},
 'replan_settlement_protocol': {'request_schema': 'loopx_replan_settlement_request_v0',
                                'result_schema': 'replan_settlement_contract_v0',
                                'lifecycle_reentry_request_schema': 'loopx_todo_lifecycle_reentry_request_v0',
                                'lifecycle_reentry_result_schema': 'todo_lifecycle_settlement_reentry_v0'},
 'compatibility': {'unknown_field_policy': 'reject',
                   'field_removal_policy': 'maintainer_approval_required',
                   'markdown_role': 'human_workbench_and_compatibility_projection'},
 'source_transfer_protocol': {'request_schema': 'loopx_coordination_source_transfer_v0',
                              'result_schema': 'loopx_coordination_source_transfer_result_v0'},
 'source_transfer_limits': {'max_bytes': 16777216},
 'legacy_writer_fence_storage': {'authority_transition_dir': 'authority-transition',
                                 'file_store_dir': 'file-v0',
                                 'goal_digest_hex_length': 16,
                                 'fence_file_prefix': 'legacy-writer-fence',
                                 'todo_lock_key': 'legacy-todo-writer',
                                 'lease_lock_key': 'legacy-task-lease-writer',
                                 'fenced_remediation_template': 'legacy coordination '
                                                                'writer is fenced; use '
                                                                'the promoted '
                                                                'canonical authority '
                                                                '({authority_mode}) '
                                                                'for goal {goal_id}; '
                                                                'fence {fence_id}; the '
                                                                'primary record was '
                                                                'not changed'},
 'todo_resume_grammar': {'kinds': ['todo_done',
                                   'pr_merged',
                                   'capacity_available',
                                   'monitor_changed',
                                   'resume_at'],
                         'pr_merged_event_kinds': ['pr_merge',
                                                   'pr_merged',
                                                   'pull_request_merge',
                                                   'pull_request_merged'],
                         'todo_id_pattern': '^todo_[a-z0-9_-]{3,64}$',
                         'capability_pattern': '^[a-z][a-z0-9_:-]{0,63}$',
                         'resume_when_pattern': '^[a-z][a-z0-9_-]{0,31}(?::[a-z0-9_.:@#/-]{1,181})?$',
                         'pr_merged_pattern': '^pr_merged:(?:[a-z0-9_.-]{1,80}/[a-z0-9_.-]{1,100})?#[1-9][0-9]{0,8}$'}})
COORDINATION_SOURCE_TRANSFER_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_source_transfer_v0'
COORDINATION_SOURCE_TRANSFER_RESULT_SCHEMA: Final[str] = 'loopx_coordination_source_transfer_result_v0'

LOCAL_COORDINATION_TODO_READ_REQUEST_SCHEMA: Final[str] = 'loopx_local_coordination_todo_read_request_v0'
LOCAL_COORDINATION_TODO_READ_RESULT_SCHEMA: Final[str] = 'loopx_local_coordination_todo_read_result_v0'
LOCAL_COORDINATION_TODO_LIST_REQUEST_SCHEMA: Final[str] = 'loopx_local_coordination_todo_list_request_v0'
LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA: Final[str] = 'loopx_local_coordination_todo_list_result_v0'
LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_REQUEST_SCHEMA: Final[str] = 'loopx_canonical_snapshot_page_request_v0'
LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_RESULT_SCHEMA: Final[str] = 'loopx_canonical_snapshot_page_result_v0'
LOCAL_COORDINATION_PROMOTION_REQUEST_SCHEMA: Final[str] = 'loopx_local_coordination_promotion_request_v0'
LOCAL_COORDINATION_PROMOTION_RESULT_SCHEMA: Final[str] = 'loopx_local_coordination_promotion_result_v0'
LOCAL_COORDINATION_PROMOTION_RECEIPT_SCHEMA: Final[str] = 'loopx_local_coordination_promotion_receipt_v0'
LOCAL_COORDINATION_PROMOTION_REVIEW_REQUEST_SCHEMA: Final[str] = 'loopx_local_coordination_promotion_review_request_v0'
LOCAL_COORDINATION_PROMOTION_REVIEW_RESULT_SCHEMA: Final[str] = 'loopx_local_coordination_promotion_review_result_v0'

COORDINATION_RUNTIME_SHADOW_COMMIT_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_commit_v0'
COORDINATION_RUNTIME_SHADOW_COMMIT_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_result_v0'
COORDINATION_RUNTIME_SHADOW_RECEIPT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_receipt_v0'
COORDINATION_RUNTIME_SHADOW_INSPECT_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_inspect_v0'
COORDINATION_RUNTIME_SHADOW_INSPECT_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_inspection_v0'
COORDINATION_RUNTIME_SHADOW_BOOTSTRAP_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_bootstrap_v0'
COORDINATION_RUNTIME_SHADOW_EXACT_BOOTSTRAP_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_bootstrap_v1'
COORDINATION_RUNTIME_SHADOW_BOOTSTRAP_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_bootstrap_result_v0'
COORDINATION_RUNTIME_SHADOW_ROLLBACK_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_rollback_v0'
COORDINATION_RUNTIME_SHADOW_ROLLBACK_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_rollback_result_v0'
COORDINATION_RUNTIME_SHADOW_QUALIFY_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_qualify_v0'
COORDINATION_RUNTIME_SHADOW_QUALIFY_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_qualification_v0'
COORDINATION_RUNTIME_SHADOW_TODO_READ_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_todo_read_v0'
COORDINATION_RUNTIME_SHADOW_TODO_READ_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_todo_read_result_v0'

LOCAL_AUTHORITY_SHADOW_BINDING_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_binding_v0'
LOCAL_AUTHORITY_SHADOW_EXACT_BINDING_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_binding_v1'
LOCAL_AUTHORITY_SHADOW_CONFIG_SCHEMA: Final[str] = 'loopx_local_authority_shadow_config_v0'
LOCAL_AUTHORITY_SHADOW_REQUEST_SCHEMA: Final[str] = 'loopx_local_authority_shadow_request_v0'
LOCAL_AUTHORITY_SHADOW_PROJECTION_SCHEMA: Final[str] = 'loopx_local_authority_shadow_projection_v0'
LOCAL_AUTHORITY_SHADOW_EVIDENCE_SCHEMA: Final[str] = 'loopx_local_authority_shadow_evidence_v0'
LOCAL_AUTHORITY_SHADOW_OBSERVATION_RECEIPT_SCHEMA: Final[str] = 'loopx_local_authority_shadow_observation_receipt_v0'
LOCAL_AUTHORITY_SHADOW_OUTBOX_ENTRY_SCHEMA: Final[str] = 'loopx_local_authority_shadow_outbox_entry_v1'
LOCAL_AUTHORITY_SHADOW_OUTBOX_COMMIT_SCHEMA: Final[str] = 'loopx_local_authority_shadow_outbox_commit_v1'
LOCAL_AUTHORITY_SHADOW_DRAIN_CURSOR_SCHEMA: Final[str] = 'loopx_local_authority_shadow_drain_cursor_v0'
LOCAL_AUTHORITY_SHADOW_TRANSACTION_PROJECTION_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_projection_v0'
LOCAL_AUTHORITY_SHADOW_COMMIT_ENTRY_REQUEST_SCHEMA: Final[str] = 'loopx_shadow_entry_delivery_request_v0'
LOCAL_AUTHORITY_SHADOW_EXACT_COMMIT_ENTRY_REQUEST_SCHEMA: Final[str] = 'loopx_shadow_entry_delivery_request_v1'
LOCAL_AUTHORITY_SHADOW_COMMIT_ENTRY_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_commit_entry_result_v0'
LOCAL_AUTHORITY_SHADOW_READ_REQUEST_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_outbox_read_v0'
LOCAL_AUTHORITY_SHADOW_READ_RESULT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_outbox_read_result_v0'
LOCAL_AUTHORITY_SHADOW_EVENT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_outbox_event_v1'
LOCAL_AUTHORITY_SHADOW_TRANSACTION_RECEIPT_SCHEMA: Final[str] = 'loopx_coordination_runtime_shadow_outbox_receipt_v1'
LOCAL_AUTHORITY_SHADOW_TRANSACTION_EVIDENCE_SCHEMA: Final[str] = 'loopx_local_authority_shadow_evidence_v1'

SHADOW_MANAGEMENT_STATE_SCHEMA: Final[str] = 'loopx_shadow_management_state_v1'
SHADOW_MANAGEMENT_EXACT_STATE_SCHEMA: Final[str] = 'loopx_shadow_management_state_v2'
SHADOW_MANAGEMENT_MANIFEST_SCHEMA: Final[str] = 'loopx_shadow_management_manifest_v1'
SHADOW_MANAGEMENT_EXACT_MANIFEST_SCHEMA: Final[str] = 'loopx_shadow_management_manifest_v2'
SHADOW_OUTBOX_MANIFEST_SCHEMA: Final[str] = 'loopx_shadow_outbox_manifest_v1'
SHADOW_EXACT_OUTBOX_MANIFEST_SCHEMA: Final[str] = 'loopx_shadow_outbox_manifest_v2'

LEGACY_COORDINATION_WRITER_FENCE_SCHEMA: Final[str] = 'loopx_legacy_coordination_writer_fence_v0'
NEW_GOAL_WRITER_FENCE_SCHEMA: Final[str] = 'loopx_new_goal_writer_fence_v0'
LEGACY_COORDINATION_WRITER_FENCE_ENGAGE_REQUEST_SCHEMA: Final[str] = 'loopx_legacy_coordination_writer_fence_engage_request_v0'
LEGACY_COORDINATION_WRITER_FENCE_RESULT_SCHEMA: Final[str] = 'loopx_legacy_coordination_writer_fence_result_v0'
LEGACY_COORDINATION_WRITE_CHECK_REQUEST_SCHEMA: Final[str] = 'loopx_legacy_coordination_write_check_request_v0'
LEGACY_COORDINATION_WRITE_CHECK_RESULT_SCHEMA: Final[str] = 'loopx_legacy_coordination_write_check_result_v0'

DELIVERY_CONTINUITY_RESULT_SCHEMA: Final[str] = 'loopx_delivery_continuity_result_v0'
DELIVERY_BOUNDARY_RESULT_SCHEMA: Final[str] = 'loopx_delivery_boundary_result_v0'
DELIVERY_ROUTING_REQUEST_SCHEMA: Final[str] = 'loopx_delivery_routing_request_v0'
DELIVERY_ROUTING_RESULT_SCHEMA: Final[str] = 'loopx_delivery_routing_result_v0'

DELIVERY_WORKSPACE_CAUSALITY_SCHEMA: Final[str] = 'delivery_workspace_causality_v0'
DELIVERY_WORKSPACE_CAUSALITY_REQUEST_SCHEMA: Final[str] = 'loopx_delivery_workspace_causality_request_v0'
DELIVERY_WORKSPACE_CAUSALITY_RESULT_SCHEMA: Final[str] = 'loopx_delivery_workspace_causality_result_v0'
DELIVERY_WORKSPACE_RESOLUTION_SCHEMA: Final[str] = 'delivery_workspace_resolution_v0'
DELIVERY_WORKSPACE_SETTLEMENT_REQUIREMENT_SCHEMA: Final[str] = 'settlement_workspace_requirement_v0'
DELIVERY_WORKSPACE_LEGACY_RECEIPT_EVIDENCE_SCHEMA: Final[str] = 'legacy_settlement_receipt_evidence_v0'

DELIVERY_WORKSPACE_SNAPSHOT_SNAPSHOT_SCHEMA: Final[str] = 'delivery_workspace_v1'
DELIVERY_WORKSPACE_SNAPSHOT_LEGACY_SNAPSHOT_SCHEMA: Final[str] = 'delivery_workspace_v0'
DELIVERY_WORKSPACE_SNAPSHOT_REQUEST_SCHEMA: Final[str] = 'loopx_delivery_workspace_request_v0'
DELIVERY_WORKSPACE_SNAPSHOT_RESULT_SCHEMA: Final[str] = 'loopx_delivery_workspace_result_v0'

TASK_LEASE_ACQUIRE_REQUEST_SCHEMA: Final[str] = 'loopx_task_lease_acquire_native_v0'
TASK_LEASE_CANONICAL_ACQUIRE_REQUEST_SCHEMA: Final[str] = 'loopx_canonical_task_lease_acquire_request_v0'
TASK_LEASE_LIFECYCLE_REQUEST_SCHEMA: Final[str] = 'loopx_task_lease_lifecycle_native_v0'
TASK_LEASE_CANONICAL_RENEW_REQUEST_SCHEMA: Final[str] = 'loopx_canonical_task_lease_renew_request_v0'
TASK_LEASE_CANONICAL_LIFECYCLE_REQUEST_SCHEMA: Final[str] = 'loopx_canonical_task_lease_lifecycle_request_v0'
TASK_LEASE_CANONICAL_CLAIM_TRANSFER_REQUEST_SCHEMA: Final[str] = 'loopx_canonical_task_lease_claim_transfer_request_v0'

CAPABILITY_HOOK_REGISTRATION_SCHEMA: Final[str] = 'loopx_capability_hook_registration_v0'
CAPABILITY_HOOK_INTERACTION_RESULT_SCHEMA: Final[str] = 'loopx_interaction_projection_hook_result_v0'
CAPABILITY_HOOK_TURN_START_REGISTRATION_SCHEMA: Final[str] = 'loopx_turn_start_capability_hook_registration_v1'
CAPABILITY_HOOK_TURN_START_RESULT_SCHEMA: Final[str] = 'loopx_turn_start_capability_hook_result_v0'
CAPABILITY_HOOK_POST_WRITEBACK_REGISTRATION_SCHEMA: Final[str] = 'loopx_post_writeback_capability_hook_registration_v0'
CAPABILITY_HOOK_POST_WRITEBACK_INPUT_SCHEMA: Final[str] = 'loopx_post_writeback_capability_hook_input_v0'
CAPABILITY_HOOK_POST_WRITEBACK_RESULT_SCHEMA: Final[str] = 'loopx_post_writeback_capability_hook_result_v0'
CAPABILITY_HOOK_POST_WRITEBACK_RECEIPT_SCHEMA: Final[str] = 'loopx_post_writeback_capability_hook_receipt_v0'
CAPABILITY_HOOK_INTENT_SCHEMA: Final[str] = 'loopx_capability_intent_v0'

ACTION_PORTFOLIO_SELECTION_REQUEST_SCHEMA: Final[str] = 'action_selection_qualification_request_v0'
ACTION_PORTFOLIO_SELECTION_RESULT_SCHEMA: Final[str] = 'action_selection_qualification_v0'
ACTION_PORTFOLIO_PLANNING_PACKET_REQUEST_SCHEMA: Final[str] = 'quota_planning_packet_request_v0'
ACTION_PORTFOLIO_PLANNING_PACKET_RESULT_SCHEMA: Final[str] = 'quota_planning_packet_v0'

TODO_RESUME_NORMALIZE_REQUEST_SCHEMA: Final[str] = 'todo_resume_normalize_request_v0'
TODO_RESUME_EVALUATION_REQUEST_SCHEMA: Final[str] = 'todo_resume_evaluation_request_v0'
TODO_RESUME_EVALUATION_RESULT_SCHEMA: Final[str] = 'todo_resume_evaluation_v0'
TODO_RESUME_EXTERNAL_WAIT_REQUEST_SCHEMA: Final[str] = 'todo_external_wait_request_v0'
TODO_RESUME_EXTERNAL_WAIT_RESULT_SCHEMA: Final[str] = 'todo_external_wait_transition_v0'

REPLAN_SETTLEMENT_REQUEST_SCHEMA: Final[str] = 'loopx_replan_settlement_request_v0'
REPLAN_SETTLEMENT_RESULT_SCHEMA: Final[str] = 'replan_settlement_contract_v0'
REPLAN_SETTLEMENT_LIFECYCLE_REENTRY_REQUEST_SCHEMA: Final[str] = 'loopx_todo_lifecycle_reentry_request_v0'
REPLAN_SETTLEMENT_LIFECYCLE_REENTRY_RESULT_SCHEMA: Final[str] = 'todo_lifecycle_settlement_reentry_v0'
