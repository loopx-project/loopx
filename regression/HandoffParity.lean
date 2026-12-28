import Std

namespace HandoffParity

-- One leased Todo and operation ID. Revision numbers label distinct store
-- snapshots in commit order. Session zero prepared the note.
structure Intent where
  reviewed : Nat
  receiver : Nat
  session : Nat
  deriving DecidableEq

structure State where
  revision : Nat
  sealed : Option Intent
  deriving DecidableEq

-- All other execution and note checks are assumed valid.
def submit (s : State) (owner : Nat) (i : Intent) : State :=
  if s.sealed.isNone && i.reviewed == s.revision && i.receiver == owner && i.session != 0
  then ⟨s.revision + 1, some i⟩ else s

def current (s : State) (owner : Nat) (i : Intent) : Bool :=
  s.sealed == some i && i.receiver == owner && s.revision == i.reviewed + 1

theorem sealRequiresReview (s : State) (owner : Nat) (i : Intent)
    (wrote : submit s owner i ≠ s) :
    s.sealed = none ∧ i.reviewed = s.revision ∧ i.receiver = owner ∧ i.session ≠ 0 := by
  simp [submit] at wrote
  grind

theorem replayFrozen (rev owner : Nat) (prior retry : Intent) :
    submit ⟨rev, some prior⟩ owner retry = ⟨rev, some prior⟩ := by
  simp [submit]

theorem replayCurrent (rev owner : Nat) (prior retry : Intent) :
    current ⟨rev, some prior⟩ owner retry = true ↔
      prior = retry ∧ retry.receiver = owner ∧ rev = retry.reviewed + 1 := by
  simp [current, and_assoc]

-- Losing the acknowledgement does not change what a retry may observe.
theorem retryStable (s : State) (owner : Nat) (i : Intent) :
    submit (submit s owner i) owner i = submit s owner i := by
  unfold submit
  split <;> simp_all

def observe (rev : Nat) (sealed : Option Intent) (i : Intent) : Bool × Bool × Bool :=
  let next := submit ⟨rev, sealed⟩ 1 i
  (current next 1 i, next.sealed.isSome, next.revision != rev)

end HandoffParity
