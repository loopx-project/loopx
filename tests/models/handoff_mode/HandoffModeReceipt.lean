import Init

namespace HandoffModeReceipt

inductive Mode where
  | legacy | soft_claim | hard_lease
  deriving DecidableEq

inductive Delivery where
  | reject | pending | notRequired
  deriving DecidableEq

-- Identity and mode decoding have succeeded. A historical receipt may target
-- a retired mode. Recovery does not grant a fresh transition to that mode.
def recover (prior target : Mode) (changed : Bool) : Delivery :=
  if changed then
    if prior = target then .reject else .pending
  else
    if prior = target then .notRequired else .reject

-- For a quiescent, admitted request, the event count distinguishes a
-- transition from a sealed no-op even though both advance the store cursor.
def transition (prior target : Mode) : Bool × Mode × Nat :=
  if prior = target then (false, prior, 0) else (true, target, 1)

theorem delivery_tracks_event (p t : Mode) :
    let (changed, stored, events) := transition p t
    stored = t ∧ recover p t changed = (if events = 1 then .pending else .notRequired) := by
  cases p <;> cases t <;> decide

theorem pending_iff (p t : Mode) (c : Bool) :
    recover p t c = .pending ↔ p ≠ t ∧ c = true := by
  cases p <;> cases t <;> cases c <;> decide

theorem no_delivery_iff (p t : Mode) (c : Bool) :
    recover p t c = .notRequired ↔ p = t ∧ c = false := by
  cases p <;> cases t <;> cases c <;> decide

theorem flip_rejected (p t : Mode) (c : Bool) :
    recover p t c ≠ .reject → recover p t (!c) = .reject := by
  cases p <;> cases t <;> cases c <;> decide

-- The prior decoder trusted every Boolean, silently dropping a real change.
def uncheckedDelivery (changed : Bool) : Delivery :=
  if changed then .pending else .notRequired

theorem lost_change :
    uncheckedDelivery false = .notRequired ∧
    recover .legacy .soft_claim false = .reject := by decide

#print axioms delivery_tracks_event
#print axioms pending_iff
#print axioms no_delivery_iff
#print axioms flip_rejected
#print axioms lost_change

end HandoffModeReceipt
