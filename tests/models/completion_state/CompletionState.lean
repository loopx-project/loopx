import Init

namespace CompletionState

inductive Status where | open | done | blocked | deferred deriving DecidableEq
inductive Continuation where | active_goal | successor | no_followup deriving DecidableEq
inductive Recovery where
  | same_turn_terminal_closeout | lifecycle_reentry_terminal_closeout
  deriving DecidableEq
inductive Code where | contradictory | both | lifecycle deriving DecidableEq
inductive Decision where
  | reject (code : Code)
  | accept (continuation : Continuation) (recovery : Option Recovery)
  deriving DecidableEq

-- After status and metadata decoding, only lifecycle identities have special authority.
structure Observation where
  status : Status
  stored : Bool
  continuation : Option Continuation
  successor : Bool
  requested : Bool
  lifecycle : Bool

def priorState (o : Observation) (rawDone : Bool) : Decision :=
  if o.stored || o.requested then
    if o.successor then .reject .both
    else if rawDone ∧ o.requested ∧ o.continuation = some .active_goal then
      .accept .no_followup (some (if o.lifecycle then .lifecycle_reentry_terminal_closeout
                                 else .same_turn_terminal_closeout))
    else .accept .no_followup none
  else .accept (if o.successor then .successor else .active_goal) none

def classifyState (o : Observation) : Decision :=
  if o.status = .done ∧ o.continuation ≠ none ∧
      o.stored ≠ decide (o.continuation = some .no_followup) then .reject .contradictory
  else if (o.requested || o.stored) && o.successor then .reject .both
  else if o.status = .done ∧ o.requested ∧ o.continuation = some .active_goal then
    .accept .no_followup (some (if o.lifecycle then .lifecycle_reentry_terminal_closeout
                               else .same_turn_terminal_closeout))
  else if o.lifecycle then .reject .lifecycle
  else if o.stored || o.requested then .accept .no_followup none
  else .accept (if o.successor then .successor else .active_goal) none

theorem prior_state_allows_contradictory_done_closeout :
    let o : Observation := ⟨.done, true, some .active_goal, false, true, false⟩
    priorState o true = .accept .no_followup (some .same_turn_terminal_closeout) ∧
    classifyState o = .reject .contradictory := by decide

theorem prior_state_allows_non_closeout_lifecycle_reentry :
    let o : Observation := ⟨.done, true, none, false, false, true⟩
    priorState o true = .accept .no_followup none ∧ classifyState o = .reject .lifecycle := by decide

-- For "DONE", the old exact-string comparison was false before normalization.
theorem prior_state_drops_recovery_on_unnormalized_done :
    let o : Observation := ⟨.done, false, some .active_goal, false, true, true⟩
    priorState o false = .accept .no_followup none ∧
    classifyState o = .accept .no_followup (some .lifecycle_reentry_terminal_closeout) := by decide

private def consistent (o : Observation) : Bool :=
  match o.status, o.continuation with
  | .done, some .no_followup => o.stored
  | .done, some _ => !o.stored
  | _, _ => true

private def closeout (o : Observation) : Bool :=
  decide (o.status = .done ∧ o.continuation = some .active_goal) &&
    o.requested && !o.stored && !o.successor

macro "all_cells" : tactic => `(tactic|
  (intro o; obtain ⟨d, b, c, s, r, l⟩ := o
   cases c
   case' some k => cases k
   all_goals cases d <;> cases b <;> cases s <;> cases r <;> cases l <;> decide))

theorem contradiction_rejected : ∀ o, consistent o = false ↔
    classifyState o = .reject .contradictory := by all_cells

theorem invalid_lifecycle_rejected : ∀ o : Observation, o.lifecycle ∧ ¬closeout o →
    (match classifyState o with | .reject _ => true | .accept .. => false) = true := by all_cells

theorem active_goal_iff : ∀ o, classifyState o = .accept .active_goal none ↔
    consistent o ∧ ¬o.lifecycle ∧ ¬o.requested ∧ ¬o.stored ∧ ¬o.successor := by all_cells

theorem successor_iff : ∀ o, classifyState o = .accept .successor none ↔
    consistent o ∧ ¬o.lifecycle ∧ ¬o.requested ∧ ¬o.stored ∧ o.successor := by all_cells

theorem no_followup_without_recovery_iff : ∀ o, classifyState o = .accept .no_followup none ↔
    consistent o ∧ ¬o.lifecycle ∧ (o.requested ∨ o.stored) ∧ ¬o.successor ∧ ¬closeout o := by all_cells

theorem same_turn_iff : ∀ o, classifyState o = .accept .no_followup (some .same_turn_terminal_closeout) ↔
    closeout o ∧ ¬o.lifecycle := by all_cells

theorem lifecycle_iff : ∀ o, classifyState o = .accept .no_followup (some .lifecycle_reentry_terminal_closeout) ↔
    closeout o ∧ o.lifecycle := by all_cells

theorem recovery_requires_no_followup (o : Observation) (c : Continuation) (r : Recovery)
    (h : classifyState o = .accept c (some r)) : c = .no_followup := by
  unfold classifyState at h
  split at h <;> first | cases h | skip
  split at h <;> first | cases h | skip
  split at h
  · cases h; rfl
  · split at h
    · cases h
    · split at h <;> cases h

#print axioms prior_state_allows_contradictory_done_closeout
#print axioms prior_state_allows_non_closeout_lifecycle_reentry
#print axioms prior_state_drops_recovery_on_unnormalized_done
#print axioms contradiction_rejected
#print axioms invalid_lifecycle_rejected
#print axioms active_goal_iff
#print axioms successor_iff
#print axioms no_followup_without_recovery_iff
#print axioms same_turn_iff
#print axioms lifecycle_iff
#print axioms recovery_requires_no_followup

end CompletionState
