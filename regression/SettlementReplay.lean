import Init

namespace SettlementReplay

-- One Goal lifetime and effect, with a durable debit. An absent source
-- denotes a lookup that does not restate the original source.
structure Terms where
  slots : Nat
  source : Nat
  deriving DecidableEq

structure Retry where
  slots : Nat
  source : Option Nat
  deriving DecidableEq

inductive Event where
  | loseReceipt
  | publish (request : Retry)
  deriving DecidableEq

def matchesDebit (debit : Terms) (request : Retry) : Bool :=
  request.slots == debit.slots && request.source.getD debit.source == debit.source

-- Reject a conflicting publication even after any number of lost receipts.
def replay (debit : Terms) (visible : Bool) : List Event → Option Bool
  | [] => some visible
  | .loseReceipt :: rest => replay debit false rest
  | .publish r :: rest => if matchesDebit debit r then replay debit true rest else none

theorem sameTerms (debit : Terms) (events : List Event) (visible final : Bool)
    (ok : replay debit visible events = some final) (r : Retry)
    (used : Event.publish r ∈ events) :
    r.slots = debit.slots ∧ (∀ s, r.source = some s → s = debit.source) := by
  induction events generalizing visible with
  | nil => simp at used
  | cons x xs ih =>
    cases x with
    | loseReceipt =>
      exact ih false ok (by simpa using used)
    | publish q =>
      simp only [replay] at ok
      split at ok
      · rename_i h
        rcases List.mem_cons.mp used with eq | later
        · cases eq
          simp [matchesDebit] at h
          exact ⟨h.1, fun s hs => by simpa [hs] using h.2⟩
        · exact ih true ok later
      · contradiction

example : replay ⟨1, 0⟩ true [.loseReceipt, .publish ⟨1, none⟩] = some true := by decide
example : replay ⟨1, 0⟩ true [.loseReceipt, .publish ⟨2, none⟩] = none := by decide
example : replay ⟨1, 0⟩ true [.publish ⟨1, some 1⟩] = none := by decide


-- A fixed Goal alias. A missing lifetime is the original one, never a wildcard.
-- Rows are newest first. The caller supplies an authenticated lifetime.
structure DebitRow where
  lifetime : Nat
  effect : Nat
  position : Nat
  deriving DecidableEq

def lookup (lifetime effect : Nat) : List DebitRow → Option Nat
  | [] => none
  | row :: rows =>
    if row.lifetime = lifetime ∧ row.effect = effect then some row.position
    else lookup lifetime effect rows

theorem replayOwner (lifetime effect position : Nat) (rows : List DebitRow)
    (hit : lookup lifetime effect rows = some position) :
    DebitRow.mk lifetime effect position ∈ rows := by
  induction rows with
  | nil => simp [lookup] at hit
  | cons row rows ih =>
    simp only [lookup] at hit
    split at hit
    · rcases row with ⟨l,e,p⟩
      simp_all
    · exact List.mem_cons_of_mem _ (ih hit)

theorem foreignPrefix (lifetime effect : Nat) (newer prior : List DebitRow)
    (other : ∀ row ∈ newer, row.lifetime ≠ lifetime) :
    lookup lifetime effect (newer ++ prior) = lookup lifetime effect prior := by
  induction newer with
  | nil => rfl
  | cons row rest ih =>
    simp only [List.forall_mem_cons] at other
    simp [lookup, other.1, ih other.2]

end SettlementReplay
