/- A native journal lookup is assumed to match the original request and Turn.
   The native owner controls execution and settlement. This model checks the
   delegation worker's decision after a read of that journal times out. -/
namespace DelegationContendedResume

inductive Operation where
  | prepared
  | running (observed : Option Nat)
  | accepted (turn : Nat)
  | rejected
  deriving DecidableEq

inductive Next where
  | fresh | resume (turn : Nat) | hold | finished
  deriving DecidableEq

def next (op : Operation) (journal : Option Nat) : Next :=
  match op, journal with
  | .accepted _, _ | .rejected, _ => .finished
  | .running (some pinned), some key => if pinned = key then .resume key else .hold
  | .running (some _), none => .hold
  | _, some key => .resume key
  | _, none => .fresh

-- A read timeout on the verified original locator records no Host result.
def contended (op : Operation) (key : Nat) : Operation :=
  match op with
  | .running none => .running (some key)
  | other => other

theorem duplicate_contention (key : Nat) :
    contended (contended (.running none) key) key = .running (some key) := rfl

theorem cannot_start_again (key : Nat) (journal : Option Nat) :
    next (contended (.running none) key) journal ≠ .fresh := by
  cases journal with
  | none => simp [next, contended]
  | some observed => by_cases h : key = observed <;> simp [contended, next, h]

theorem restored_original (key : Nat) :
    next (contended (.running none) key) (some key) = .resume key := by simp [next, contended]

theorem changed_journal_holds (key other : Nat) (h : key ≠ other) :
    next (contended (.running none) key) (some other) = .hold := by simp [next, contended, h]

end DelegationContendedResume
