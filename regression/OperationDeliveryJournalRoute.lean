/- Paths represent validated physical directory identities. Writability and the
   presence of prior evidence are observations at the operation boundary. -/
namespace OperationDeliveryJournalRoute

structure JournalRoute where
  legacy : Nat
  configured : Option Nat

def excluded (route : JournalRoute) : List Nat :=
  route.legacy :: route.configured.toList

def storageAvailable (route : JournalRoute) (writable retainedLegacy : Bool) : Bool :=
  match route.configured with
  | none => writable
  | some _ => writable && !retainedLegacy

def canPrepare (route : JournalRoute) (writable retainedLegacy : Bool)
    (bound observed : Option Nat := none) (originalElsewhere : Bool := false) : Bool :=
  storageAvailable route writable retainedLegacy &&
    match bound with
    | none => true
    | some identity => observed == some identity && !originalElsewhere

def proposalCount (route : JournalRoute) (writable retainedLegacy execute : Bool)
    (bound observed : Option Nat := none) (originalElsewhere : Bool := false) : Nat :=
  if execute && canPrepare route writable retainedLegacy bound observed originalElsewhere then 1 else 0

theorem historical_journal_is_excluded (route : JournalRoute) :
    route.legacy ∈ excluded route := by simp [excluded]

theorem configured_journal_is_excluded (legacy selected : Nat) :
    selected ∈ excluded ⟨legacy, some selected⟩ := by simp [excluded]

theorem read_only_default_blocks_preparation (legacy : Nat) (retainedLegacy : Bool) :
    canPrepare ⟨legacy, none⟩ false retainedLegacy = false := rfl

theorem writable_configured_journal_permits_new_preparation (legacy selected : Nat) :
    canPrepare ⟨legacy, some selected⟩ true false = true := rfl

theorem retained_evidence_blocks_route_switch (legacy selected : Nat) (writable : Bool) :
    canPrepare ⟨legacy, some selected⟩ writable true = false := by simp [canPrepare, storageAvailable]

theorem preview_writes_no_proposal (route : JournalRoute) (writable retainedLegacy : Bool) :
    proposalCount route writable retainedLegacy false = 0 := rfl

theorem empty_replacement_blocks_reenrollment (route : JournalRoute) (identity : Nat)
    (writable retainedLegacy execute originalElsewhere : Bool) :
    proposalCount route writable retainedLegacy execute (some identity) none originalElsewhere = 0 := by
  simp [proposalCount, canPrepare]

theorem moved_journal_retains_admission (route : JournalRoute) (identity : Nat)
    (writable retainedLegacy : Bool) :
    canPrepare route writable retainedLegacy (some identity) (some identity) false =
      storageAvailable route writable retainedLegacy := by simp [canPrepare]


#print axioms historical_journal_is_excluded
#print axioms configured_journal_is_excluded
#print axioms read_only_default_blocks_preparation
#print axioms writable_configured_journal_permits_new_preparation
#print axioms retained_evidence_blocks_route_switch
#print axioms preview_writes_no_proposal
#print axioms empty_replacement_blocks_reenrollment
#print axioms moved_journal_retains_admission
end OperationDeliveryJournalRoute
