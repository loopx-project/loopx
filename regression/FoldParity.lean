import Std

namespace FoldParity

-- Entries carry an independent evidence label. A previous marker is
-- retained, even if it names the Todo currently being folded.
structure Entry where
  todo : Nat
  marker : Bool
  evidence : Nat
  deriving DecidableEq

def bound (todo : Nat) (e : Entry) : Bool := e.todo == todo && !e.marker

def retainedPrefix (todo : Nat) (xs : List Entry) := xs.takeWhile fun e => !(bound todo e)

theorem beforeSpan (todo : Nat) (pre tail : List Entry) (first : Entry)
    (retained : ∀ e ∈ pre, bound todo e = false) (covered : bound todo first = true) :
    retainedPrefix todo (pre ++ first :: tail) = pre := by
  induction pre with
  | nil => simp [retainedPrefix, covered]
  | cons h rest ih =>
    have next := ih (fun e he => retained e (List.mem_cons_of_mem _ he))
    simp [retainedPrefix] at next
    simp [retainedPrefix, retained h (by simp), next]

theorem markerRetained (todo proof : Nat) (tail : List Entry) :
    retainedPrefix todo (⟨todo, true, proof⟩ :: tail) =
      ⟨todo, true, proof⟩ :: retainedPrefix todo tail := by
  simp [retainedPrefix, bound]

-- Compare actual prefix sequences before encoding. Digest binding and
-- byte-level serialization are external assumptions.
def eligible (todo : Nat) (saved live : List Entry) (sameSource : Bool) : Bool :=
  decide (retainedPrefix todo saved = retainedPrefix todo live) && sameSource

theorem changedAncestor (todo : Nat) (left right tail : List Entry) (first : Entry)
    (l : ∀ e ∈ left, bound todo e = false) (r : ∀ e ∈ right, bound todo e = false)
    (covered : bound todo first = true) (changed : left ≠ right) :
    eligible todo (left ++ first :: tail) (right ++ first :: tail) true = false := by
  simp [eligible, beforeSpan todo left tail first l covered,
    beforeSpan todo right tail first r covered, changed]

-- A delivered receipt carries unresolved facts forward without discharge.
def insertFact (prior : List Nat) (id : Nat) :=
  if prior.contains id then prior else prior ++ [id]

def carry (prior added : List Nat) := added.foldl insertFact prior

theorem carryPrior (prior added : List Nat) (id : Nat) (h : id ∈ prior) :
    id ∈ carry prior added := by
  unfold carry
  induction added generalizing prior with
  | nil => exact h
  | cons a rest ih =>
    apply ih
    unfold insertFact
    split <;> simp [h]

theorem obligationsSurvive (prior : List Nat) (turns : List (List Nat)) (id : Nat)
    (pending : id ∈ prior) : id ∈ turns.foldl carry prior := by
  induction turns generalizing prior with
  | nil => exact pending
  | cons added rest ih =>
    simp only [List.foldl_cons]
    exact ih _ (carryPrior prior added id pending)

-- The journal belongs to the current Goal and agent. Cross-epoch and
-- uncommitted inputs do not supply an inherited set.
def forward (sameEpoch committed replayed receipt : Bool) (prior added : List Nat) :=
  if sameEpoch && committed && replayed && receipt then carry prior added else added

theorem inheritedOnlyFromDelivery (e c r f : Bool) (prior added : List Nat) (id : Nat)
    (pending : id ∈ prior) (absent : id ∉ added) :
    id ∈ forward e c r f prior added ↔ e ∧ c ∧ r ∧ f := by
  simp [forward, and_assoc]
  split <;> simp_all [carryPrior prior added id pending]

-- Valid hook inputs, with optional event and anchor pins. The host epoch
-- after its lifecycle transition is the only current one.
def hook (live : Nat) (event anchor : Option Nat) (cached observed : Bool) : Bool × Bool × Bool :=
  let deliver := event.getD live == live && anchor.getD live == live
  (deliver, deliver && cached, deliver && !cached && !observed)

theorem delayed (live old : Nat) (other : Option Nat) (cached observed : Bool)
    (changed : old ≠ live) :
    hook live (some old) other cached observed = (false, false, false) ∧
    hook live other (some old) cached observed = (false, false, false) := by
  simp [hook, changed]

theorem noRepeat (live : Nat) (event anchor : Option Nat) (observed : Bool) :
    (hook live event anchor true observed).2.2 = false := by
  simp [hook]

end FoldParity
