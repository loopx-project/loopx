import Init

namespace CompletionFence

inductive Status where | open | done | blocked | deferred deriving DecidableEq
inductive Continuation where | none | active_goal | successor | no_followup deriving DecidableEq
inductive Key where | req_null | same_non_null | diff_local_match | diff_other deriving DecidableEq
inductive Source where | other | lifecycle_reentry deriving DecidableEq

-- diff_local_match means the stored key is absent and the request has the
-- derived local identity. Hashing and persisted metadata decoding precede this model.
structure Observation where
  status : Status
  stored : Bool
  continuation : Continuation
  successor : Bool
  requested : Bool
  key : Key
  source : Source

inductive Reason where
  | not_terminal | same_turn_terminal_upgrade | lifecycle_reentry_terminal_upgrade
  | unscoped_completion_identity_repair | untyped_completion_repair
  deriving DecidableEq
inductive Replay where | already_terminal deriving DecidableEq
inductive Code where
  | needs_closeout | needs_done | different_key | has_successor
  | missing_continuation | needs_active_goal | contradictory | needs_key
  deriving DecidableEq
inductive Decision where
  | «continue» (reason : Reason) | replay (reason : Replay) | reject (code : Code)
  deriving DecidableEq

def upgrade (o : Observation) : Decision :=
  if o.successor then .reject .has_successor
  else if o.continuation = .none then .reject .missing_continuation
  else if o.continuation ≠ .active_goal then .reject .needs_active_goal
  else if o.stored then .reject .contradictory
  else if o.key = .req_null then .reject .needs_key
  else if o.key = .diff_local_match then .continue .unscoped_completion_identity_repair
  else if o.source = .lifecycle_reentry then .continue .lifecycle_reentry_terminal_upgrade
  else .continue .same_turn_terminal_upgrade

def priorClassifyFence (o : Observation) : Decision :=
  if o.status ≠ .done then
    if o.source = .lifecycle_reentry then .reject .needs_done else .continue .not_terminal
  else if o.key = .diff_other ∨ (o.key = .diff_local_match ∧ o.source = .other) then
    .reject .different_key
  else if o.requested && !o.stored then upgrade o
  else if o.continuation = .none then .continue .untyped_completion_repair
  else .replay .already_terminal

def classifyFence (o : Observation) : Decision :=
  if o.source = .lifecycle_reentry ∧ o.requested = false then .reject .needs_closeout
  else if o.status ≠ .done then
    if o.source = .lifecycle_reentry then .reject .needs_done else .continue .not_terminal
  else if o.key = .diff_other ∨ (o.key = .diff_local_match ∧ o.source = .other) then
    .reject .different_key
  else if !o.requested then
    if o.continuation = .none then .continue .untyped_completion_repair else .replay .already_terminal
  else if o.stored && !o.successor && decide (o.continuation = .no_followup) then
    if o.source = .lifecycle_reentry ∧ o.key = .req_null then .reject .needs_key
    else .replay .already_terminal
  else upgrade o

theorem prior_fence_allows_untyped_repair_on_requested_no_followup :
    let o : Observation := ⟨.done, true, .none, true, true, .req_null, .other⟩
    priorClassifyFence o = .continue .untyped_completion_repair ∧
    classifyFence o = .reject .has_successor := by decide

theorem prior_fence_allows_non_closeout_lifecycle_reentry :
    let o : Observation := ⟨.done, false, .none, false, false, .diff_local_match, .lifecycle_reentry⟩
    priorClassifyFence o = .continue .untyped_completion_repair ∧
    classifyFence o = .reject .needs_closeout := by decide

#print axioms prior_fence_allows_untyped_repair_on_requested_no_followup
#print axioms prior_fence_allows_non_closeout_lifecycle_reentry

theorem lifecycle_reentry_requires_done_and_no_followup (o : Observation)
    (src : o.source = .lifecycle_reentry) (invalid : o.status ≠ .done ∨ o.requested = false) :
    ∃ c, classifyFence o = .reject c := by
  obtain ⟨d, b, c, s, r, k, i⟩ := o
  change i = _ at src
  subst i
  cases r
  · exact ⟨.needs_closeout, rfl⟩
  · cases d <;> first | exact ⟨.needs_done, rfl⟩ | exact False.elim (invalid.elim (· rfl) (by intro h; cases h))

theorem requested_no_followup_never_untyped_repair (o : Observation) (r : o.requested = true) :
    classifyFence o ≠ .continue .untyped_completion_repair := by
  obtain ⟨d, b, c, s, q, k, i⟩ := o
  change q = true at r
  subst q
  cases d <;> cases i <;> first
    | intro h; cases h
    | cases b <;> cases c <;> cases s <;> cases k <;> decide

theorem untyped_repair_requires_done_no_followup_false_and_no_continuation (o : Observation)
    (h : classifyFence o = .continue .untyped_completion_repair) :
    o.status = .done ∧ o.requested = false ∧ o.continuation = .none := by
  have r := requested_no_followup_never_untyped_repair o
  obtain ⟨d, b, c, s, q, k, i⟩ := o
  cases q
  · cases i <;> cases d <;> first
      | cases h
      | cases k <;> cases c <;> first | exact ⟨rfl, rfl, rfl⟩ | cases h
  · exact False.elim (r rfl h)

theorem requested_no_followup_with_successor_on_done_rejects (o : Observation)
    (d : o.status = .done) (r : o.requested = true) (s : o.successor = true) :
    ∃ c, classifyFence o = .reject c := by
  obtain ⟨st, b, c, succ, q, k, i⟩ := o
  change st = _ at d
  change q = _ at r
  change succ = _ at s
  subst st q succ
  cases i <;> cases k <;> cases b <;>
    first | exact ⟨.has_successor, rfl⟩ | exact ⟨.different_key, rfl⟩

theorem not_done_never_replays (o : Observation) (nd : o.status ≠ .done) :
    classifyFence o ≠ .replay .already_terminal := by
  obtain ⟨d, b, c, s, r, k, i⟩ := o
  cases d <;> first | exact False.elim (nd rfl) | cases i <;> cases r <;> intro h <;> cases h

def validKey (k : Key) (i : Source) : Prop :=
  k = .same_non_null ∨ (k = .diff_local_match ∧ i = .lifecycle_reentry)
instance (k : Key) (i : Source) : Decidable (validKey k i) := by unfold validKey; infer_instance

theorem already_closed_replay_iff (b : Bool) (c : Continuation) (s : Bool) (k : Key) (i : Source) :
    classifyFence ⟨.done, b, c, s, true, k, i⟩ = .replay .already_terminal ↔
      b = true ∧ c = .no_followup ∧ s = false ∧
        (validKey k i ∨ (k = .req_null ∧ i = .other)) := by
  cases b <;> cases c <;> cases s <;> cases k <;> cases i <;> decide

def isUpgrade (decision : Decision) : Bool :=
  match decision with
  | .continue .same_turn_terminal_upgrade | .continue .lifecycle_reentry_terminal_upgrade
  | .continue .unscoped_completion_identity_repair => true
  | _ => false

theorem terminal_upgrade_iff (o : Observation) :
    isUpgrade (classifyFence o) = true ↔
      o.status = .done ∧ o.requested = true ∧ o.stored = false ∧ o.continuation = .active_goal ∧
      o.successor = false ∧ validKey o.key o.source := by
  obtain ⟨d, b, c, s, r, k, i⟩ := o
  cases d <;> cases r <;> cases i <;> first
    | exact ⟨by intro h; cases h, by intro h; cases h.1⟩
    | cases k <;> cases c <;> exact ⟨by intro h; cases h, by intro h; cases h.2.1⟩
    | cases b <;> cases c <;> cases s <;> cases k <;> decide

theorem upgrade_reason_matches_identity (k : Key) (i : Source) (h : validKey k i) :
    classifyFence ⟨.done, false, .active_goal, false, true, k, i⟩ =
      .continue (match i, k with
        | .other, _ => .same_turn_terminal_upgrade
        | .lifecycle_reentry, .same_non_null => .lifecycle_reentry_terminal_upgrade
        | .lifecycle_reentry, _ => .unscoped_completion_identity_repair) := by
  rcases h with rfl | ⟨rfl, rfl⟩
  · cases i <;> rfl
  · rfl

#print axioms upgrade_reason_matches_identity
#print axioms lifecycle_reentry_requires_done_and_no_followup
#print axioms untyped_repair_requires_done_no_followup_false_and_no_continuation
#print axioms requested_no_followup_never_untyped_repair
#print axioms requested_no_followup_with_successor_on_done_rejects
#print axioms not_done_never_replays
#print axioms already_closed_replay_iff
#print axioms terminal_upgrade_iff
end CompletionFence
