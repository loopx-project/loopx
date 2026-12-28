import Std

namespace RecoveryParity

-- A retained hard lease on an agent task. The mask enumerates independent
-- fault classes in the executable adapter, including simultaneous faults.
def eligible (faults : Nat) : Bool :=
  !(faults.testBit 0 || faults.testBit 1 || faults.testBit 2 ||
    faults.testBit 3 || faults.testBit 4)

def admits (faults : Nat) : Bool :=
  eligible faults && !(faults.testBit 5 || faults.testBit 6 ||
    faults.testBit 7 || faults.testBit 8)

theorem authorized (n : Nat) (h : admits n = true) :
    eligible n = true ∧ n.testBit 5 = false ∧ n.testBit 6 = false ∧
    n.testBit 7 = false ∧ n.testBit 8 = false := by
  simp [admits] at h
  grind

-- Same-effect refresh after ordinary work. No monitor, checkpoint, external
-- delivery or new vision. Missing workspace evidence requires a supplement.
inductive Decision where
  | append | reject | supplement_workspace | replay | repair_receipt
  deriving DecidableEq

def recovery (prior receipt payloadChanged needsWorkspace : Bool) : Decision :=
  if !prior then .append
  else if payloadChanged then .reject
  else if needsWorkspace then .supplement_workspace
  else if receipt then .replay else .repair_receipt

theorem retainedNeverAppends (receipt changed workspace : Bool) :
    recovery true receipt changed workspace ≠ .append := by
  cases receipt <;> cases changed <;> cases workspace <;> decide

theorem lostReceipt (changed workspace : Bool) :
    recovery true false changed workspace = .repair_receipt ↔
      changed = false ∧ workspace = false := by
  cases changed <;> cases workspace <;> decide

-- Zero represents an untagged legacy history. Without a current tag,
-- any evidence of recreation prevents fallback to the original prefix.
def visibleRuns (current : Nat) (history : List Nat) : List Nat :=
  if current = 0 ∧ (history.any (· != 0)) then []
  else history.filter (· == current)

theorem inferredLifetime (current row : Nat) (history : List Nat)
    (h : row ∈ visibleRuns current history) : row = current := by
  unfold visibleRuns at h
  split at h <;> simp_all

end RecoveryParity
