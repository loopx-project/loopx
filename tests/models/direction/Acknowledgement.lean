/- Lean 4.22.0. Re-acknowledgement under a new command id after Goal lifetime,
   offer and current material validation. Natural numbers stand for identities
   and digests. None is an unavailable observation. Timestamps are irrelevant
   to matching. Fresh offers and historical command replay are separate paths. -/
namespace DirectionAcknowledgement

structure Claim where
  operation : Nat
  receipt : Nat
  delivery : Nat
  agent : Nat
  material : Nat
  revision : Option Nat
  deriving DecidableEq

def related (expected row : Claim) : Bool :=
  row.operation == expected.operation || row.receipt == expected.receipt

-- A confirmation preserves the retained business rows and journals the
-- original claim. An absent or ambiguous candidate cannot establish reuse.
def reuse (expected : Claim) (rows : List Claim) : Option (List Claim × Claim) :=
  match rows.filter (related expected) with
  | [r] => if r = expected then some (rows, r) else none
  | _ => none

theorem exact (expected : Claim) (rows after : List Claim) (ack : Claim) :
    reuse expected rows = some (after, ack) ↔
      after = rows ∧ ack = expected ∧ rows.filter (related expected) = [expected] := by
  unfold reuse
  cases h : rows.filter (related expected) with
  | nil => simp
  | cons row tail =>
    cases tail with
    | cons => simp
    | nil =>
      by_cases eq : row = expected
      · subst row
        simp [eq_comm]
      · simp [eq]

theorem no_conflicting_claim (expected row : Claim) (rows : List Claim)
    (present : row ∈ rows)
    (same : row.operation = expected.operation ∨ row.receipt = expected.receipt)
    (conflict : row ≠ expected) : reuse expected rows = none := by
  have mem : row ∈ rows.filter (related expected) := by
    simp [present, related, same]
  cases h : reuse expected rows with
  | none => rfl
  | some pair =>
    rw [((exact expected rows pair.1 pair.2).mp h).2.2] at mem
    exact (conflict (List.mem_singleton.mp mem)).elim

def offered : Claim := ⟨1, 2, 3, 4, 5, some 6⟩
def stale : Claim := {offered with revision := some 7}
-- The former receipt-id lookup confirms a different revision.
example : [stale].find? (fun row => row.receipt == offered.receipt) = some stale ∧
    stale.revision ≠ offered.revision ∧ reuse offered [stale] = none := by decide
example : reuse offered [offered] = some ([offered], offered) := by decide
example : reuse offered [offered, {offered with receipt := 8}] = none := by decide

end DirectionAcknowledgement
