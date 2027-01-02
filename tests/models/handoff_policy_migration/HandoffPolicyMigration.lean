import Init

namespace HandoffPolicyMigration

inductive Mode where
  | legacy | soft_claim | hard_lease
  deriving DecidableEq

inductive Status where
  | active | released
  deriving DecidableEq

inductive Disposition where
  | preserved_released | preserved_active | preserved_expired | conflict
  deriving DecidableEq

inductive ConflictKind where
  | active_lease_incompatible_with_soft_claim | active_lease_not_safe_to_preserve
  deriving DecidableEq

structure Observation where
  validate : Bool
  target : Mode
  status : Status
  live : Bool
  eligible : Bool
  scopes : Bool
  repository : Bool

structure Verdict where
  disposition : Disposition
  conflictKind : Option ConflictKind
  deriving DecidableEq

def classify (o : Observation) : Verdict :=
  if o.status = .released then ⟨.preserved_released, none⟩
  else if o.validate ∧ o.target = .soft_claim then
    ⟨.conflict, some .active_lease_incompatible_with_soft_claim⟩
  else if o.validate ∧ o.live ∧ ¬(o.eligible ∧ o.scopes ∧ o.repository) then
    ⟨.conflict, some .active_lease_not_safe_to_preserve⟩
  else if o.live then ⟨.preserved_active, none⟩
  else ⟨.preserved_expired, none⟩

theorem released_always_preserved (o : Observation) (h : o.status = .released) :
    classify o = ⟨.preserved_released, none⟩ := by
  unfold classify
  exact if_pos h

theorem soft_claim_always_conflicts_active_lease (live eligible scopes repo : Bool) :
    classify ⟨true, .soft_claim, .active, live, eligible, scopes, repo⟩ =
      ⟨.conflict, some .active_lease_incompatible_with_soft_claim⟩ := by rfl

theorem validated_active_preserved_iff (mode : Mode) (eligible scopes repo : Bool) :
    classify ⟨true, mode, .active, true, eligible, scopes, repo⟩ = ⟨.preserved_active, none⟩ ↔
      mode ≠ .soft_claim ∧ eligible ∧ scopes ∧ repo := by
  cases mode <;> cases eligible <;> cases scopes <;> cases repo <;> decide

theorem expired_non_soft_claim_preserved (mode : Mode) (h : mode ≠ .soft_claim)
    (validate eligible scopes repo : Bool) :
    classify ⟨validate, mode, .active, false, eligible, scopes, repo⟩ =
      ⟨.preserved_expired, none⟩ := by
  cases mode <;> first | contradiction | cases validate <;> rfl

theorem conflict_kind_matches_disposition (o : Observation) :
    (classify o).conflictKind.isSome = true ↔ (classify o).disposition = .conflict := by
  unfold classify
  repeat' first | split | decide

-- The former validated live hard-lease path had no verdict for a missing Todo.
-- For a present Todo it considered only owner eligibility and scope coverage.
private def priorHardLease (todo : Option (Bool × Bool)) : Option Verdict :=
  todo.map fun (eligible, scopes) =>
    if eligible && scopes then ⟨.preserved_active, none⟩
    else ⟨.conflict, some .active_lease_not_safe_to_preserve⟩

theorem unchecked_repository_bypass_preserves_diverged_lease :
    priorHardLease (some (true, true)) = some ⟨.preserved_active, none⟩ ∧
    classify ⟨true, .hard_lease, .active, true, true, true, false⟩ =
      ⟨.conflict, some .active_lease_not_safe_to_preserve⟩ := by decide

theorem orphaned_active_lease_must_conflict (repo : Bool) :
    priorHardLease none = none ∧
    classify ⟨true, .hard_lease, .active, true, false, false, repo⟩ =
      ⟨.conflict, some .active_lease_not_safe_to_preserve⟩ := by cases repo <;> decide

end HandoffPolicyMigration
