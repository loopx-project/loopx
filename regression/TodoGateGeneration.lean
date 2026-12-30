import Init

-- One Todo, ordered auto-acquisitions only. A renewal or a gap in evidence
-- starts a new segment. The caller binds the Todo and reads storage separately.
namespace TodoGateGeneration

structure Generation where
  epoch : Nat
  version : Nat
  deriving DecidableEq

def advance (g : Generation) : Generation :=
  ⟨g.epoch + 1, g.version + 1⟩

def agrees (prior receipt stored : Generation) : Bool :=
  decide (receipt = advance prior ∧ stored = receipt)

def replay (prior : Generation) : List (Generation × Generation) → Option Generation
  | [] => some prior
  | (receipt, stored) :: rest =>
    if agrees prior receipt stored then replay stored rest else none

theorem generationCount (rows : List (Generation × Generation)) (prior final : Generation)
    (ok : replay prior rows = some final) :
    final.epoch = prior.epoch + rows.length ∧ final.version = prior.version + rows.length := by
  induction rows generalizing prior with
  | nil => simp [replay] at ok; subst final; simp
  | cons row rows ih =>
    obtain ⟨receipt, stored⟩ := row
    simp only [replay] at ok
    split at ok
    · rename_i h
      simp [agrees] at h
      have step := ih stored ok
      rw [h.2, h.1] at step
      simp only [advance, List.length_cons] at *
      omega
    · contradiction

-- An old row marked released can still disagree with a correct receipt.
example : replay ⟨1, 3⟩ [(⟨2, 4⟩, ⟨1, 3⟩)] = none := by decide
example : replay ⟨1, 3⟩ [(⟨2, 4⟩, ⟨2, 4⟩)] = some ⟨2, 4⟩ := by decide

end TodoGateGeneration
