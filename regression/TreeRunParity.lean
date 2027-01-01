namespace TreeRunParity

-- One Goal lifetime. The cold plan previews revision one without writing it.
structure Basis where
  lifetime : Nat
  cold : Bool
  digest : Nat
  revision : Nat
  deriving DecidableEq

def admit (plan current : Basis) := decide (plan = current)

inductive Event where
  | unrelated
  | published (digest : Nat)

def advance (tree : Basis) : Event → Basis
  | .unrelated => tree
  | .published digest => ⟨tree.lifetime, false, digest, tree.revision + 1⟩

-- A cold bootstrap with no observations materializes revision one unchanged.
-- The mode transition alone excludes that preview from later warm commits.
theorem coldConsumed (life digest revision : Nat) (events : List Event) :
    admit ⟨life, true, digest, 1⟩ (events.foldl advance ⟨life, false, digest, revision⟩) = false := by
  have warm (b : Basis) (h : b.cold = false) : (events.foldl advance b).cold = false := by
    induction events generalizing b with
    | nil => exact h
    | cons e _ ih =>
      apply ih (advance b e)
      cases e with
      | unrelated => exact h
      | published => rfl
  exact decide_eq_false (fun eq => by
    have bad := congrArg Basis.cold eq
    rw [warm _ rfl] at bad
    contradiction)

theorem recreated (plan current : Basis) (h : plan.lifetime ≠ current.lifetime) :
    admit plan current = false :=
  decide_eq_false (fun eq => h (congrArg Basis.lifetime eq))

theorem monotone (tree : Basis) (events : List Event) :
    tree.revision ≤ (events.foldl advance tree).revision := by
  induction events generalizing tree with
  | nil => exact Nat.le_refl _
  | cons event rest ih =>
    apply Nat.le_trans _ (ih (advance tree event))
    cases event with
    | unrelated => exact Nat.le_refl _
    | published => exact Nat.le_succ _

-- A peer observation or the run's own published observation consumes the plan.
-- Restoring the old digest cannot restore admission, even after arbitrary retries.
theorem consumed (plan : Basis) (before after : List Event) (digest : Nat) :
    admit plan ((before ++ .published digest :: after).foldl advance plan) = false := by
  rw [List.foldl_append, List.foldl_cons]
  have h := monotone (advance (before.foldl advance plan) (.published digest)) after
  have first := monotone plan before
  have lt : plan.revision <
      (after.foldl advance (advance (before.foldl advance plan) (.published digest))).revision :=
    Nat.lt_of_lt_of_le (Nat.lt_succ_of_le first) h
  exact decide_eq_false (fun eq => (Nat.ne_of_lt lt) (congrArg Basis.revision eq))

theorem unrelated (plan : Basis) (n : Nat) :
    admit plan ((List.replicate n Event.unrelated).foldl advance plan) = true := by
  induction n with
  | zero => simp [admit]
  | succ n ih => simpa [List.replicate_succ, advance] using ih

end TreeRunParity
