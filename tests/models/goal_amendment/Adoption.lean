import Init

namespace Adoption

-- Natural numbers denote equality classes of observed identities. The store
-- and operation envelope have already been checked by the command owner.
structure Basis where
  goal : Nat
  lifetime : Nat
  receiver : Nat
  revision : Nat
  intent : Nat
  deriving DecidableEq

structure Receipt where
  basis : Basis
  changed : Bool
  grantsExecution : Bool
  deriving DecidableEq

def acknowledges (requested : Basis) (observed : Receipt) : Bool :=
  decide (observed = ⟨requested, true, false⟩)

theorem exact (b : Basis) : acknowledges b ⟨b, true, false⟩ = true :=
  decide_eq_true rfl

theorem sound (b : Basis) (r : Receipt) (h : acknowledges b r = true) :
    r.basis = b ∧ r.changed = true ∧ r.grantsExecution = false := by
  have eq : r = ⟨b, true, false⟩ := of_decide_eq_true h
  cases eq
  exact ⟨rfl, rfl, rfl⟩

theorem wrong_receiver (b : Basis) (r : Receipt) (h : r.basis.receiver ≠ b.receiver) :
    acknowledges b r ≠ true :=
  fun ok => h (congrArg Basis.receiver (sound b r ok).1)

theorem stale_revision (b : Basis) (r : Receipt) (h : r.basis.revision ≠ b.revision) :
    acknowledges b r ≠ true :=
  fun ok => h (congrArg Basis.revision (sound b r ok).1)

#print axioms exact
#print axioms sound
#print axioms wrong_receiver
#print axioms stale_revision

end Adoption
