import Init

inductive TodoStatus where
  | open_ | blocked | deferred | done | other
  deriving BEq, DecidableEq

structure BlockerObservation where
  archived : Bool
  status : TodoStatus
  doneFlag : Bool
  superseded : Bool

def blockerAvailable (b : BlockerObservation) : Bool :=
  !b.archived && !b.superseded && (b.status == .open_ || b.status == .blocked || b.status == .deferred)
    && (!b.doneFlag || b.status == .deferred)

def targetInactive (t : BlockerObservation) : Bool :=
  t.archived || t.doneFlag || t.superseded || !(t.status == .open_ || t.status == .blocked)

theorem blocker_vs_target_differs_only_on_deferred (b : BlockerObservation)
    (ha : b.archived = false) (hs : b.superseded = false) :
    (blockerAvailable b ≠ (!targetInactive b) ↔ b.status = .deferred) ∧
    (b.status = .deferred → blockerAvailable b = true ∧ targetInactive b = true) := by
  obtain ⟨a, s, d, r⟩ := b
  cases a <;> cases r <;> cases ha <;> cases hs <;> cases s <;> cases d <;> decide
#print axioms blocker_vs_target_differs_only_on_deferred

theorem superseded_never_available_blocker (b : BlockerObservation) (h : b.superseded = true) :
    blockerAvailable b = false := by
  unfold blockerAvailable
  rw [h]
  cases b.archived <;> rfl
#print axioms superseded_never_available_blocker

inductive SourceKind where | user_gate | user_action | other deriving DecidableEq
inductive Outcome where | none | approve | reject | cancel deriving DecidableEq
inductive SourceState where
  | ineligible | gate_approve | gate_reject | gate_cancel | action_complete | action_cancel
  deriving DecidableEq
inductive TargetState where
  | missing | inactive | open_ | blocked_ordinary | blocked_blocker
  deriving DecidableEq

def classifySource (kind : SourceKind) (available linked : Bool) (outcome : Outcome) : SourceState :=
  match kind, available, linked, outcome with
  | .user_gate, true, true, .approve => .gate_approve
  | .user_gate, true, true, .reject => .gate_reject
  | .user_gate, true, true, .cancel => .gate_cancel
  | .user_action, true, true, .none => .action_complete
  | .user_action, true, true, .cancel => .action_cancel
  | _, _, _, _ => .ineligible

structure FollowthroughObservation where
  sourceState : SourceState
  targetState : TargetState
  hasGateScope : Bool
  hasOtherActiveUserBlocker : Bool
  hasRemainingRequirementsOrRejection : Bool

inductive FollowthroughAction where
  | noop | decision_cancelled_noop | target_not_found | target_or_decision_scope_not_found
  | target_not_active | record_gate_rejection | record_gate_cancellation | target_not_blocked
  | explicit_blocker_repair_required | other_user_blockers_active | decision_requirements_remaining | resumed
  deriving DecidableEq

def classifyFollowthrough (o : FollowthroughObservation) : FollowthroughAction :=
  match o.sourceState, o.targetState with
  | .ineligible, _ => .noop
  | .action_cancel, _ => .decision_cancelled_noop
  | .gate_reject, .missing | .gate_cancel, .missing => .target_or_decision_scope_not_found
  | _, .missing => .target_not_found
  | _, .inactive => .target_not_active
  | .gate_reject, _ => if o.hasGateScope then .record_gate_rejection else .target_or_decision_scope_not_found
  | .gate_cancel, _ => if o.hasGateScope then .record_gate_cancellation else .target_or_decision_scope_not_found
  | _, .open_ => .target_not_blocked
  | _, .blocked_blocker => .explicit_blocker_repair_required
  | _, .blocked_ordinary =>
    if o.hasOtherActiveUserBlocker then .other_user_blockers_active
    else if o.hasRemainingRequirementsOrRejection then .decision_requirements_remaining else .resumed

theorem source_ready_iff (k : SourceKind) (a l : Bool) (d : Outcome) :
    (classifySource k a l d = .gate_approve ∨ classifySource k a l d = .action_complete) ↔
    a = true ∧ l = true ∧ ((k = .user_gate ∧ d = .approve) ∨ (k = .user_action ∧ d = .none)) := by
  cases k <;> cases d <;> cases a <;> cases l <;> decide
#print axioms source_ready_iff

theorem followthrough_resumed_iff (o : FollowthroughObservation) :
    classifyFollowthrough o = .resumed ↔
    (o.sourceState = .gate_approve ∨ o.sourceState = .action_complete) ∧
    o.targetState = .blocked_ordinary ∧ o.hasOtherActiveUserBlocker = false ∧
    o.hasRemainingRequirementsOrRejection = false := by
  obtain ⟨s, t, g, b, r⟩ := o
  revert g b r
  cases s <;> cases t <;> decide
#print axioms followthrough_resumed_iff

theorem resumed_iff (k : SourceKind) (a l : Bool) (d : Outcome) (o : FollowthroughObservation) :
    classifyFollowthrough {o with sourceState := classifySource k a l d} = .resumed ↔
    (a = true ∧ l = true ∧ ((k = .user_gate ∧ d = .approve) ∨ (k = .user_action ∧ d = .none))) ∧
    o.targetState = .blocked_ordinary ∧ o.hasOtherActiveUserBlocker = false ∧
    o.hasRemainingRequirementsOrRejection = false :=
  (followthrough_resumed_iff _).trans (and_congr (source_ready_iff k a l d) Iff.rfl)
#print axioms resumed_iff

theorem superseded_or_unavailable_source_is_noop (k : SourceKind) (a l : Bool) (d : Outcome)
    (o : FollowthroughObservation) (h : a = false) :
    classifyFollowthrough {o with sourceState := classifySource k a l d} = .noop := by
  obtain ⟨_, t, _, _, _⟩ := o
  cases h; cases t <;> cases k <;> rfl
#print axioms superseded_or_unavailable_source_is_noop

theorem other_active_user_blocker_prevents_resume (o : FollowthroughObservation)
    (h : o.hasOtherActiveUserBlocker = true) :
    classifyFollowthrough o ≠ .resumed ∧
    (classifyFollowthrough {o with hasOtherActiveUserBlocker := false} = .resumed →
      classifyFollowthrough o = .other_user_blockers_active) := by
  obtain ⟨s, t, g, b, r⟩ := o
  revert h
  revert g b r
  cases s <;> cases t <;> decide
#print axioms other_active_user_blocker_prevents_resume

theorem user_action_cancel_never_mutates (o : FollowthroughObservation) :
    classifyFollowthrough {o with sourceState := classifySource .user_action true true .cancel} =
      .decision_cancelled_noop := by
  obtain ⟨_, t, _, _, _⟩ := o
  cases t <;> rfl
#print axioms user_action_cancel_never_mutates

def approval (available sibling : Bool) : FollowthroughAction :=
  classifyFollowthrough ⟨classifySource .user_gate available true .approve, .blocked_ordinary, true, sibling, false⟩

theorem prior_sibling_check_ignores_deferred_user_blocker :
    let b : BlockerObservation := ⟨false, .deferred, true, false⟩
    approval true (!targetInactive b) = .resumed ∧
    approval true (blockerAvailable b) = .other_user_blockers_active := by decide
#print axioms prior_sibling_check_ignores_deferred_user_blocker

theorem prior_source_check_allows_superseded_user_gate :
    let b : BlockerObservation := ⟨false, .open_, false, true⟩
    approval (blockerAvailable {b with superseded := false}) false = .resumed ∧
    approval (blockerAvailable b) false = .noop := by decide
#print axioms prior_source_check_allows_superseded_user_gate
