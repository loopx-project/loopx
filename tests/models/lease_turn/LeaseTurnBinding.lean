import Init

namespace LeaseTurnBinding

-- Project the acquisition receipt and the current active lease after the
-- owner, execution key and other admission checks. None means unbound.
structure Grant where
  epoch : Nat
  version : Nat
  turn : Option String

def renew (g : Grant) : Grant := { g with version := g.version + 1 }

def afterRenewals (g : Grant) : Nat → Grant
  | 0 => g
  | n + 1 => renew (afterRenewals g n)

def accepts (receipt current : Grant) : Prop :=
  current.epoch = receipt.epoch ∧ receipt.version ≤ current.version ∧
  current.turn = receipt.turn

theorem renewed (g : Grant) (n : Nat) :
    afterRenewals g n = { g with version := g.version + n } := by
  induction n with
  | zero => rfl
  | succ n ih => simp [afterRenewals, ih, renew, Nat.add_assoc]

-- Reuse must be explainable by zero or more renewals of this very grant.
theorem replay_iff_reachable (receipt current : Grant) :
    accepts receipt current ↔ ∃ n, afterRenewals receipt n = current := by
  constructor
  · intro ⟨epoch, version, turn⟩
    refine ⟨current.version - receipt.version, ?_⟩
    rw [renewed, Nat.add_sub_of_le version, ← epoch, ← turn]
  · rintro ⟨n, rfl⟩
    simp [accepts, renewed]

-- The old epoch/version guard admits all three impossible transitions
-- exercised by the acquisition conformance tests after one renewal.
example (a b : Option String) (different : a ≠ b) :
    let receipt : Grant := ⟨1, 1, a⟩
    let current : Grant := ⟨1, 2, b⟩
    current.epoch = receipt.epoch ∧ receipt.version ≤ current.version ∧
      ¬ ∃ n, afterRenewals receipt n = current := by
  simp [← replay_iff_reachable, accepts, Ne.symm different]

#print axioms replay_iff_reachable
end LeaseTurnBinding
