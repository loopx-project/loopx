/- An admitted poll has an immutable effect identity and an atomic receipt.
   Target digests are modeled as distinct identities, without modeling SHA-256. -/
namespace MonitorPollSuccessorIdentity

inductive Target where
  | unscoped (monitor result : Nat)
  | scoped (monitor effect : Nat)
  deriving DecidableEq

def defaultTarget (monitor result effect : Nat) (hasScope : Bool) : Target :=
  if hasScope then .scoped monitor effect else .unscoped monitor result

def accepts (actual expected historical : Target) (replayed : Bool) : Prop :=
  actual = expected ∨ (replayed = true ∧ actual = historical)

-- The historical default makes different poll identities share a target.
example (monitor result first second : Nat) :
    defaultTarget monitor result first false = defaultTarget monitor result second false := rfl

theorem distinct_scoped_polls (monitor resultA resultB effectA effectB : Nat)
    (different : effectA ≠ effectB) :
    defaultTarget monitor resultA effectA true ≠ defaultTarget monitor resultB effectB true := by
  simp [defaultTarget, different]

theorem fresh_scoped_receipt_rejects_old_target (monitor result effect : Nat) :
    ¬ accepts (.unscoped monitor result) (.scoped monitor effect) (.unscoped monitor result) false := by
  simp [accepts]

theorem replay_accepts_original_target (monitor result effect : Nat) :
    accepts (.unscoped monitor result) (.scoped monitor effect) (.unscoped monitor result) true := by
  simp [accepts]

abbrev Ledger := Nat → Option Target

def commit (ledger : Ledger) (effect : Nat) (target : Target) : Ledger :=
  fun incoming => if incoming = effect then (ledger effect).orElse (fun _ => some target) else ledger incoming

theorem replay_keeps_receipt (ledger : Ledger) (effect : Nat) (original later : Target)
    (committed : ledger effect = some original) : commit ledger effect later = ledger := by
  funext incoming
  by_cases same : incoming = effect
  · subst incoming; simp [commit, committed, Option.orElse]
  · simp [commit, same]


#print axioms distinct_scoped_polls
#print axioms fresh_scoped_receipt_rejects_old_target
#print axioms replay_accepts_original_target
#print axioms replay_keeps_receipt
end MonitorPollSuccessorIdentity
