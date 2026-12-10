import Std

/- A single external return and one writer protocol. The receiver's effect and the
   recovery volume survive restoration of the runtime tree. A refusal proves that
   the previous invocation terminated before a remote effect. -/
namespace StewardReturnRecovery

inductive Receipt where
  | ready | inFlight | locator | delivered | refused | unknown
  deriving DecidableEq

inductive Action where
  | send | verify | restoreDelivered | hold
  deriving DecidableEq

def afterRestore (witness : Option Receipt) (samePublication originalAuthority : Bool) : Action :=
  if samePublication && originalAuthority then
    match witness with
    | some .ready | some .refused => .send
    | some .locator => .verify
    | some .delivered => .restoreDelivered
    | _ => .hold
  else .hold

theorem send_requires_surviving_zero_effect (w : Option Receipt) (identity authority : Bool)
    (sent : afterRestore w identity authority = .send) :
    identity = true ∧ authority = true ∧ (w = some .ready ∨ w = some .refused) := by
  cases identity <;> cases authority <;> cases w with
  | none => simp_all [afterRestore]
  | some receipt => cases receipt <;> simp_all [afterRestore]

theorem an_inflight_request_cannot_be_redispatched (identity authority : Bool) :
    afterRestore (some .inFlight) identity authority ≠ .send := by
  cases identity <;> cases authority <;> decide

theorem a_missing_record_never_becomes_a_fresh_request (identity authority : Bool) :
    afterRestore none identity authority = .hold := by
  cases identity <;> cases authority <;> decide

example : afterRestore (some .delivered) true true = .restoreDelivered := rfl
example : afterRestore (some .refused) true true = .send := rfl
example : afterRestore (some .locator) true true = .verify := rfl
example : afterRestore (some .unknown) true true = .hold := rfl

/- Cooperative senders must win the checkpoint before any first external write.
   An unknown protocol or a started dispatch without a locator cannot be reused. -/
structure Admission where
  generation : Nat
  deadline : Nat
  promised : Bool
  started : Bool

def takeover (s : Admission) (now : Nat) (witness authorized successor : Bool) : Option Nat :=
  if witness && authorized && successor && s.promised && !s.started && decide (s.deadline ≤ now)
  then some (s.generation + 1) else none

theorem takeover_requires_untouched (s : Admission) (t g : Nat) (w a c : Bool)
    (ok : takeover s t w a c = some g) :
    s.started = false ∧ s.promised = true ∧ s.deadline ≤ t ∧ g ≠ s.generation := by
  unfold takeover at ok
  split at ok
  · rename_i h
    simp at h ok
    obtain ⟨⟨⟨⟨⟨_, _⟩, _⟩, promised⟩, untouched⟩, expired⟩ := h
    exact ⟨untouched, promised, expired, by omega⟩
  · contradiction

theorem can_take_over_at_deadline (n t : Nat) :
    takeover ⟨n,t,true,false⟩ t true true true = some (n + 1) := by simp [takeover]


#print axioms send_requires_surviving_zero_effect
#print axioms an_inflight_request_cannot_be_redispatched
#print axioms a_missing_record_never_becomes_a_fresh_request
#print axioms takeover_requires_untouched
#print axioms can_take_over_at_deadline
end StewardReturnRecovery
