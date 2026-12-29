import Std

namespace AcceptanceParity

-- Each required gate has a basis and a deduplicated sequence of passing
-- candidates, oldest first. Only the retained suffix is available on reload.
abbrev Gate := Nat × List Nat

def ready (basis candidate : Nat) (required : List Gate) : Bool :=
  required.all fun (b, refs) => b == basis && (refs.reverse.take 64).contains candidate

theorem readyIff (b c : Nat) (gs : List Gate) :
    ready b c gs = true ↔
      ∀ g ∈ gs, g.1 = b ∧ c ∈ g.2.reverse.take 64 := by
  simp [ready, List.all_eq_true]

theorem stale (b c : Nat) (gs : List Gate) (g : Gate) (needed : g ∈ gs)
    (changed : g.1 ≠ b) : ready b c gs = false := by
  cases h : ready b c gs with
  | false => rfl
  | true =>
    exact (changed (((readyIff b c gs).mp h) g needed).1).elim

def reload (g : Gate) : Gate := (g.1, (g.2.reverse.take 64).reverse)

theorem reloadParity (b c : Nat) (gs : List Gate) :
    ready b c (gs.map reload) = ready b c gs := by
  simp [ready, List.all_map, Function.comp_def, reload, List.take_take]

end AcceptanceParity
