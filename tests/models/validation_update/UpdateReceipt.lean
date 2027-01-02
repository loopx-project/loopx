import Init

namespace ValidatorUpdate

-- One authenticated outer operation. Digests are opaque identities. The
-- historical receipt cannot establish today's validator or the current lease.
structure Edit where
  operation : String
  actor : String
  prior : Option String
  next : String
  deriving DecidableEq

def acknowledges (request : Edit) (observed : Option Edit) (changed : Bool)
    (revision : Nat) (binding : Bool) : Bool :=
  decide (observed = some request ∧ changed = true ∧ request.prior ≠ some request.next ∧
    ((request.prior = none ∧ binding = true ∧ revision = 1) ∨
     (request.prior ≠ none ∧ binding = false ∧ revision > 0)))

theorem exact_edit {request : Edit} {row : Option Edit} {changed binding : Bool} {n : Nat}
    (h : acknowledges request row changed n binding = true) :
    row = some request ∧ changed = true ∧ request.prior ≠ some request.next := by
  unfold acknowledges at h
  have facts := of_decide_eq_true h
  exact ⟨facts.1, facts.2.1, facts.2.2.1⟩

theorem unique_request {a b : Edit} {row : Option Edit} {changed binding : Bool} {n : Nat}
    (ha : acknowledges a row changed n binding = true)
    (hb : acknowledges b row changed n binding = true) : a = b :=
  Option.some.inj ((exact_edit ha).1.symm.trans (exact_edit hb).1)

-- A matching envelope and change bit alone allow a substituted declaration.
example : let bind : Edit := ⟨"bind", "agent-a", none, "A"⟩
          let other := {bind with next := "B"}
          bind.operation = other.operation ∧
          acknowledges bind (some bind) true 1 true = true ∧
          acknowledges bind (some other) true 1 true = false := by decide

end ValidatorUpdate
