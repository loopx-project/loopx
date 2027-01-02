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

-- Digests are opaque identities. Retaining the original byte prefix is
-- independent of whether the retry observed the latest full index.
structure IndexObservation where
  reserved : Nat
  original : Option Nat
  bytes : Nat
  present : Bool
  observed : Option Nat

def Retained (i : IndexObservation) : Prop :=
  match i.original with
  | none => i.reserved = 0
  | some digest => i.present = true ∧ i.observed = some digest ∧ i.reserved ≤ i.bytes

-- With the reserved prefix already validated, opening a missing file
-- adds no bytes. Supplying a missing line terminator adds exactly one LF.
def OpeningOnly (i : IndexObservation) (prefixLF endsLF : Bool) : Prop :=
  (i.original = none ∧ i.bytes = 0) ∨
  (i.reserved ≠ 0 ∧ prefixLF = false ∧ i.bytes = i.reserved + 1 ∧ endsLF = true)

-- Ordinary unexpired preparation with no row for this effect. The scan,
-- identities and LF observations are inputs from one serialized snapshot.
def canAppend (i : IndexObservation) (preview actual : Option Nat)
    (prefixLF endsLF : Bool) : Bool :=
  let intact := match i.original with
    | none => i.reserved == 0
    | some d => i.present && i.observed == some d && decide (i.reserved ≤ i.bytes)
  let opened := (i.original.isNone && i.bytes == 0) ||
    (i.reserved != 0 && !prefixLF && i.bytes == i.reserved + 1 && endsLF)
  intact && (preview == actual || (preview == i.original && opened))

theorem preparedAppend (i : IndexObservation) (preview actual : Option Nat)
    (prefixLF endsLF : Bool) :
    canAppend i preview actual prefixLF endsLF = true ↔
      Retained i ∧ (preview = actual ∨ (preview = i.original ∧ OpeningOnly i prefixLF endsLF)) := by
  rcases i with ⟨reserved, _ | digest, bytes, present, observed⟩ <;>
    simp [canAppend, Retained, OpeningOnly] <;> grind

theorem extraRowBlocksStale (i : IndexObservation) (preview actual : Option Nat)
    (prefixLF endsLF : Bool) (stale : preview ≠ actual) (extra : i.reserved + 1 < i.bytes) :
    canAppend i preview actual prefixLF endsLF = false := by
  rw [Bool.eq_false_iff, Ne, preparedAppend]
  simp [OpeningOnly, stale]
  omega

theorem refreshRequiresPrefix (i : IndexObservation) (actual : Option Nat)
    (prefixLF endsLF : Bool) :
    canAppend i actual actual prefixLF endsLF = true ↔ Retained i := by
  simp [preparedAppend]

-- Reject a conflicting publication even after any number of lost receipts.
def replay (debit : Terms) (visible : Bool) : List Event → Option Bool
  | [] => some visible
  | .loseReceipt :: rest => replay debit false rest
  | .publish r :: rest => if matchesDebit debit r then replay debit true rest else none

-- The contract applies to arbitrary amounts and opaque source identities.
-- Omitting a source on lookup does not change the amount being retried.
theorem replayTerms (d : Terms) (q : Retry) :
    matchesDebit d q = true ↔
      q.slots = d.slots ∧ (∀ src, q.source = some src → src = d.source) := by
  rcases q with ⟨slots, _ | src⟩ <;> simp [matchesDebit]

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
          exact (replayTerms debit r).mp h
        · exact ih true ok later
      · contradiction

example : replay ⟨1, 0⟩ true [.loseReceipt, .publish ⟨1, none⟩] = some true := by decide
example : replay ⟨1, 0⟩ true [.loseReceipt, .publish ⟨2, none⟩] = none := by decide
example : replay ⟨1, 0⟩ true [.publish ⟨1, some 1⟩] = none := by decide

end SettlementReplay

namespace MonitorReplay

-- One admitted Monitor effect and its independently read transaction receipt.
-- Project the physical index in order, keeping only claims for that effect.
-- Each bit says whether that row agrees with the receipt. Absence may require
-- repair and is never evidence for an already indexed replay.
def reusable (claims : List Bool) : Bool := claims == [true]

theorem uniqueExact (claims : List Bool) :
    reusable claims = true ↔ claims.length = 1 ∧ true ∈ claims := by
  match claims with
  | [] => simp [reusable]
  | bit :: rest => simp [reusable]; grind

theorem duplicateBlocks (before between after : List Bool) (first second : Bool) :
    reusable (before ++ first :: (between ++ second :: after)) = false := by
  rw [Bool.eq_false_iff, Ne, uniqueExact]
  simp only [List.length_append, List.length_cons]
  omega

example : reusable [true] = true := by decide
example : reusable [false, true] = false := by decide
example : reusable [true, true] = false := by decide

end MonitorReplay
