namespace ReplanParity

abbrev Graph := List (List Nat)
def outgoing (g : Graph) (v : Nat) := (g[v]?).getD []

inductive Path (g : Graph) (target : Nat) : Nat → Prop
  | here : Path g target target
  | step {v w} : w ∈ outgoing g v → Path g target w → Path g target v

-- Independent depth-bounded oracle, including a direct link back to the source.
def reaches (g : Graph) (target : Nat) : Nat → Nat → Bool
  | 0, v => v == target
  | n+1, v => v == target || (outgoing g v).any (reaches g target n)

theorem sound {g : Graph} {t n v : Nat} (h : reaches g t n v = true) : Path g t v := by
  induction n generalizing v with
  | zero =>
    simp [reaches] at h
    exact h ▸ Path.here
  | succ n ih =>
    simp only [reaches, Bool.or_eq_true, beq_iff_eq, List.any_eq_true] at h
    rcases h with rfl | ⟨w, edge, rest⟩
    · exact .here
    · exact .step edge (ih rest)

theorem detectable {g : Graph} {t v : Nat} (p : Path g t v) :
    ∃ n, reaches g t n v = true := by
  induction p with
  | here => exact ⟨0, by simp [reaches]⟩
  | @step v w edge _ ih =>
    obtain ⟨n, h⟩ := ih
    refine ⟨n+1, ?_⟩
    simp only [reaches, Bool.or_eq_true, List.any_eq_true]
    exact .inr ⟨w, edge, h⟩

-- Certificate for a completed worklist traversal, independent of order and size.
theorem noReturn {g : Graph} {t : Nat} {seen : Nat → Prop}
    (closed : ∀ v w, seen v → w ∈ outgoing g v → seen w)
    (outside : ¬ seen t) {v : Nat} (p : Path g t v) : ¬ seen v := by
  induction p with
  | here => exact outside
  | step edge _ ih => exact fun h => ih (closed _ _ h edge)

end ReplanParity
