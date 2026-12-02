/- Paths represent validated physical directory identities. Writability and the
   presence of prior evidence are observations at the operation boundary. -/
namespace OperationDeliveryJournalRoute

structure JournalRoute where
  legacy : Nat
  configured : Option Nat

def excluded (route : JournalRoute) : List Nat :=
  route.legacy :: route.configured.toList

def canPrepare (route : JournalRoute) (writable retainedLegacy : Bool) : Bool :=
  match route.configured with
  | none => writable
  | some _ => writable && !retainedLegacy

def proposalCount (route : JournalRoute) (writable retainedLegacy execute : Bool) : Nat :=
  if execute && canPrepare route writable retainedLegacy then 1 else 0

theorem historical_journal_is_excluded (route : JournalRoute) :
    route.legacy ∈ excluded route := by simp [excluded]

theorem configured_journal_is_excluded (legacy selected : Nat) :
    selected ∈ excluded ⟨legacy, some selected⟩ := by simp [excluded]

theorem read_only_default_blocks_preparation (legacy : Nat) (retainedLegacy : Bool) :
    canPrepare ⟨legacy, none⟩ false retainedLegacy = false := rfl

theorem writable_configured_journal_permits_new_preparation (legacy selected : Nat) :
    canPrepare ⟨legacy, some selected⟩ true false = true := rfl

theorem retained_evidence_blocks_route_switch (legacy selected : Nat) (writable : Bool) :
    canPrepare ⟨legacy, some selected⟩ writable true = false := by simp [canPrepare]

theorem preview_writes_no_proposal (route : JournalRoute) (writable retainedLegacy : Bool) :
    proposalCount route writable retainedLegacy false = 0 := rfl

end OperationDeliveryJournalRoute
