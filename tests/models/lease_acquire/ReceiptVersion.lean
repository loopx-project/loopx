import Init

namespace LeaseAcquire

-- A successful acquire with an explicit version either retains the same
-- execution or creates one successor. Later renewals only affect live state.
inductive Step (prior : Nat) : Bool → Nat → Prop where
  | retain : Step prior false prior
  | grant : Step prior true (prior + 1)

def accepts (prior : Nat) (changed : Bool) (recorded : Nat) : Prop :=
  recorded = prior + (if changed then 1 else 0)

theorem exact_step (prior recorded : Nat) (changed : Bool) :
    accepts prior changed recorded ↔ Step prior changed recorded := by
  constructor
  · intro h
    unfold accepts at h
    subst recorded
    cases changed
    · exact .retain
    · exact .grant
  · intro h
    cases h <;> rfl

-- Project the current-proof check after the other identity gates pass.
theorem replay_iff_reachable (prior recorded live : Nat) (changed : Bool) :
    accepts prior changed recorded ∧ recorded ≤ live ↔
      Step prior changed recorded ∧ ∃ renewals, recorded + renewals = live := by
  rw [exact_step]
  constructor
  · rintro ⟨step, h⟩
    exact ⟨step, live - recorded, Nat.add_sub_of_le h⟩
  · rintro ⟨step, n, rfl⟩
    exact ⟨step, Nat.le_add_right _ _⟩

theorem flipped_rejected {prior recorded : Nat} {changed : Bool}
    (step : Step prior changed recorded) : ¬ accepts prior (!changed) recorded := by
  cases step <;> simp [accepts]

-- The old guard constrained only receipts that declared a write.
def weak (prior : Nat) (changed : Bool) (recorded : Nat) : Prop :=
  changed = true → recorded = prior + 1

example : Step 4 true 5 ∧ weak 4 false 5 ∧ 5 ≤ 6 ∧ ¬ accepts 4 false 5 := by
  exact ⟨.grant, by simp [weak], by decide, by simp [accepts]⟩

#print axioms exact_step
#print axioms replay_iff_reachable
#print axioms flipped_rejected
end LeaseAcquire
