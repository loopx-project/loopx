import Init

namespace MonitorPoll

-- Project one admitted poll after envelope and lease checks. The request's
-- generated_at and the receipt's last_checked_at occupy the same time slot.
structure Observation where
  hash : String
  material : Bool
  time : String
  deriving DecidableEq

-- The Todo serializes the flag as text. Token normalization belongs to the
-- planner, so a persisted row alone need not recover the exact wire inputs.
def row (normalize : String → String) (o : Observation) : String × String × String :=
  (normalize o.hash, if o.material then "true" else "false", normalize o.time)

inductive Commit (normalize : String → String) (input : Observation) :
    Observation → (String × String × String) → Prop where
  | apply : Commit normalize input input (row normalize input)

def accepts (input receipt : Observation) : Prop :=
  receipt.hash = input.hash ∧ receipt.material = input.material ∧ receipt.time = input.time

-- Assume the decision and durable row were observed at the original commit.
-- A later poll may overwrite the live Todo without changing this statement.
theorem replay_exact {normalize input decision stored}
    (commit : Commit normalize input decision stored) (receipt : Observation) :
    accepts input receipt ↔ receipt = decision ∧ row normalize receipt = stored := by
  cases commit
  constructor
  · rintro ⟨h, m, t⟩
    have same : receipt = input := by
      cases receipt
      cases input
      simp_all
    rw [same]
    exact ⟨rfl, rfl⟩
  · rintro ⟨rfl, _⟩
    exact ⟨rfl, rfl, rfl⟩

-- With either token ignored, or the flag ignored, a different observation
-- passes the remaining two checks. These are the transport faults in the suite.
def poll : Observation := ⟨"changed-evidence", true, "t1"⟩

example : ∃ r, r.material = poll.material ∧ r.time = poll.time ∧ ¬ accepts poll r :=
  ⟨{poll with hash := "previous-evidence"}, rfl, rfl, by simp [accepts, poll]⟩
example : ∃ r, r.hash = poll.hash ∧ r.time = poll.time ∧ ¬ accepts poll r :=
  ⟨{poll with material := false}, rfl, rfl, by simp [accepts, poll]⟩
example : ∃ r, r.hash = poll.hash ∧ r.material = poll.material ∧ ¬ accepts poll r :=
  ⟨{poll with time := "t2"}, rfl, rfl, by simp [accepts, poll]⟩

#print axioms replay_exact
end MonitorPoll
