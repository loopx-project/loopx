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

end StewardReturnRecovery
