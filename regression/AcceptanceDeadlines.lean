import Std

namespace AcceptanceDeadlines

-- Project one gate and one executable metric. Their deadlines are part
-- of the measurement basis even when both commands stay byte-identical.
structure Basis where
  gate : Nat
  metric : Nat
  deriving DecidableEq

structure State where
  revision : Nat
  basis : Basis
  baseline : Option Nat
  pending : Option Basis

-- Only deadline edits are modeled. An explicit owner approval starts
-- another measurement period and is outside the candidate trace.
private def changed (a b : Basis) : Bool :=
  a.gate != b.gate || a.metric != b.metric

def edit (s : State) (p : Basis) : State :=
  if changed s.basis p then
    { s with revision := s.revision + 1, pending := some p }
  else
    { s with revision := s.revision + 1, basis := p, baseline := if s.basis = p then s.baseline else none }

private theorem unchanged (a b : Basis)
    (h : ¬ changed a b) : a = b := by
  cases a; cases b; simp_all [changed]

theorem held (s : State) (p : Basis) (h : s.basis ≠ p) :
    (edit s p).pending = some p := by
  unfold edit
  split
  · rfl
  · rename_i same
    exact (h (unchanged _ _ same)).elim

theorem preserved (s : State) (p : Basis) :
    (edit s p).basis = s.basis ∧ (edit s p).baseline = s.baseline ∧
    (edit s p).revision = s.revision + 1 := by
  unfold edit
  split
  · exact ⟨rfl, rfl, rfl⟩
  · rename_i same
    have eq := unchanged _ _ same
    simp [eq]

theorem candidate_trace (s : State) (edits : List Basis) :
    (edits.foldl edit s).basis = s.basis ∧
    (edits.foldl edit s).baseline = s.baseline ∧
    (edits.foldl edit s).revision = s.revision + edits.length := by
  induction edits generalizing s with
  | nil => simp
  | cons p ps ih =>
    obtain ⟨basis, baseline, rev⟩ := preserved s p
    obtain ⟨b, v, r⟩ := ih (edit s p)
    rw [List.foldl_cons, List.length_cons, b, v, r, basis, baseline, rev]
    exact ⟨rfl, rfl, by omega⟩

-- Expose each missing comparison with a closed counterexample. A previously
-- failing 11-second check would pass if its deadline moved from 10 to 60.
private def measured : State := ⟨2, ⟨10, 10⟩, some 5, none⟩

example : (edit measured ⟨60, 10⟩).basis.gate = 10 := by decide
example : (edit measured ⟨10, 60⟩).baseline = some 5 := by decide

end AcceptanceDeadlines
