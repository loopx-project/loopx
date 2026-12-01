/- A receiver record is keyed by source and matter, and survives a hub rollback.
   Only an exact, completed native turn is positive evidence. -/
namespace WorkbenchWorkerDelivery

abbrev Key := Nat × Nat
inductive Receipt where
  | fresh | queued (target : Nat) | started (turn : Nat) | withdrawn
  deriving DecidableEq
inductive Next where
  | dispatch | reuse | hold
  deriving DecidableEq

def next (r : Receipt) (target : Nat) (completed : Option Nat) : Next :=
  match r with
  | .fresh => .dispatch
  | .queued original => if target = original then .dispatch else .hold
  | .started turn => if completed = some turn then .reuse else .hold
  | .withdrawn => .hold

theorem started_never_dispatches (turn target : Nat) (proof : Option Nat) :
    next (.started turn) target proof ≠ .dispatch := by
  by_cases h : proof = some turn <;> simp [next, h]

theorem lost_result_holds (turn target : Nat) : next (.started turn) target none = .hold := rfl
theorem original_result_reused (turn target : Nat) : next (.started turn) target (some turn) = .reuse := by simp [next]
theorem queued_target_pinned (original other : Nat) (h : other ≠ original) :
    next (.queued original) other none = .hold := by simp [next, h]

def record (ledger : Key → Receipt) (key : Key) (turn : Nat) : Key → Receipt :=
  fun incoming => if incoming = key then .started turn else ledger incoming

theorem independent_key (ledger : Key → Receipt) (a b : Key) (h : b ≠ a) (turn : Nat) :
    record ledger a turn b = ledger b := by simp [record, h]

end WorkbenchWorkerDelivery
