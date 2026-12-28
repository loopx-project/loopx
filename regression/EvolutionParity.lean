namespace EvolutionParity

-- Evidence is the ordered list retained for one prerequisite at its current basis.
-- A pending or rejected edit leaves that basis in force.
structure Edit where
  basisChanged : Bool
  proposedRefs : List Nat

def evolve (prior : List Nat) (edit : Edit) : List Nat :=
  if edit.basisChanged then [] else prior

theorem independent (prior left right : List Nat) (changed : Bool) :
    evolve prior ⟨changed, left⟩ = evolve prior ⟨changed, right⟩ := rfl

theorem noNewPass (edits : List Edit) (candidate : Nat) (prior : List Nat)
    (h : candidate ∈ edits.foldl evolve prior) : candidate ∈ prior := by
  induction edits generalizing prior with
  | nil => exact h
  | cons e rest ih =>
    have held := ih (evolve prior e) h
    unfold evolve at held
    split at held
    · simp at held
    · exact held

theorem resetPersists (prior refs : List Nat) (suffix : List Edit) (candidate : Nat) :
    candidate ∉ suffix.foldl evolve (evolve prior ⟨true, refs⟩) := by
  intro h
  have := noNewPass suffix candidate _ h
  simp [evolve] at this

end EvolutionParity
