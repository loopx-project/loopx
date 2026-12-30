import Std

namespace CheckpointParity

-- Nonempty references are injectively numbered. Gates are the expanded
-- prerequisites, each with a current-basis flag and retained pass references.
abbrev Gate := Bool × List Nat

def verified (c : Nat) (g : Gate) : Bool := g.1 && g.2.contains c

-- Only the metric may omit its basis for legacy compatibility.
def usable (hasValue : Bool) (candidate : Option Nat) (basis : Option Bool)
    (gates : List Gate) : Bool :=
  hasValue && basis.getD true && candidate.any (fun c => gates.all (verified c))

theorem eligible (v : Bool) (ref : Option Nat) (b : Option Bool) (gs : List Gate) :
    usable v ref b gs = true ↔ v = true ∧ b ≠ some false ∧
      ∃ c, ref = some c ∧ ∀ g ∈ gs, g.1 = true ∧ c ∈ g.2 := by
  cases ref <;> cases b <;> simp [usable, verified, and_assoc]

-- On a new basis, a pass starts a fresh evidence set for this gate.
def recordPass (g : Gate) (c : Nat) : Gate := (true, c :: if g.1 then g.2 else [])

theorem others (g : Gate) (c : Nat) (xs : List Nat) (h : c ∉ xs) :
    verified c (xs.foldl recordPass g) = verified c g := by
  induction xs generalizing g with
  | nil => rfl
  | cons x xs ih =>
    simp only [List.mem_cons, not_or] at h
    rw [List.foldl_cons, ih _ h.2]
    cases hg : g.1 <;> simp [recordPass, verified, hg, h.1]

-- Each prerequisite may receive an independent, arbitrarily long sequence.
theorem no_revival (v : Bool) (c : Nat) (b : Option Bool) (runs : List (Gate × List Nat))
    (h : ∀ r ∈ runs, c ∉ r.2) :
    usable v (some c) b (runs.map fun r => r.2.foldl recordPass r.1) =
      usable v (some c) b (runs.map Prod.fst) := by
  simp only [usable, Option.any_some]
  congr 1
  induction runs with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.forall_mem_cons] at h
    simp only [List.map_cons, List.all_cons, others r.1 c r.2 h.1, ih h.2]

theorem restored (c : Nat) (b : Option Bool) (gs : List Gate) (hb : b ≠ some false) :
    usable true (some c) b (gs.map fun g => recordPass g c) = true := by
  rw [eligible]
  refine ⟨rfl, hb, c, rfl, ?_⟩
  intro g hg
  obtain ⟨a, _, rfl⟩ := List.mem_map.mp hg
  simp [recordPass]

example : usable true (some 1) none [(true, [1, 2])] = true := by decide
example : usable true (some 1) (some true) [(true, [1]), (true, [2])] = false := by decide
example : usable true (some 1) none [(false, [1])] = false := by decide
example : usable true (some 1) (some false) [(true, [1])] = false := by decide
example : usable false (some 1) none [] = false := by decide
example : usable true none none [] = false := by decide

end CheckpointParity
