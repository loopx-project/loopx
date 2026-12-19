import Std

/- A prepared settlement step in one admitted Goal lifetime. References are
   modeled after decoding, and a positively linked record may carry extra
   identity fields. Other owners' records are outside this observation. -/
namespace TurnSettlementEvidence

inductive Step where
  | writeback | spend
  deriving DecidableEq

structure Ref where
  lifetime : Nat
  turn : Nat
  step : Step
  deriving DecidableEq

structure BusinessRow where
  primaryRef : Ref
  explicitTurn : Option Nat
  furtherRef : Option Ref

def agrees (expected : Ref) (row : BusinessRow) : Bool :=
  row.primaryRef == expected &&
    row.explicitTurn.all (· == expected.turn) &&
    row.furtherRef.all (· == expected)

inductive Action where
  | hold | retry | repairReceipt | reuse
  deriving DecidableEq

def recover (expected : Ref) (readable retryAuthorized : Bool)
    (business : Option BusinessRow) (receipt : Bool) : Action :=
  if !readable then .hold else
    match business with
    | none => if receipt || !retryAuthorized then .hold else .retry
    | some row => if !agrees expected row then .hold else
        if receipt then .reuse else .repairReceipt

theorem receipt_alone_holds (ref : Ref) (readable authorized : Bool) :
    recover ref readable authorized none true = .hold := by
  cases readable <;> simp [recover]

theorem other_turn_holds (ref : Ref) (other : Nat) (extra : Option Ref)
    (different : other ≠ ref.turn) (authorized receipt : Bool) :
    recover ref true authorized (some ⟨ref, some other, extra⟩) receipt = .hold := by
  simp [recover, agrees, Option.all, different]

theorem other_reference_holds (ref other : Ref) (different : other ≠ ref)
    (authorized receipt : Bool) :
    recover ref true authorized (some ⟨ref, none, some other⟩) receipt = .hold := by
  simp [recover, agrees, Option.all, different]

theorem legacy_ref_repairs_without_another_effect (ref : Ref) (authorized : Bool) :
    recover ref true authorized (some ⟨ref, none, none⟩) false = .repairReceipt := by
  simp [recover, agrees, Option.all]

theorem retry_requires_verified_absence (ref : Ref) (readable authorized : Bool)
    (business : Option BusinessRow) (receipt : Bool)
    (allowed : recover ref readable authorized business receipt = .retry) :
    readable = true ∧ authorized = true ∧ business = none ∧ receipt = false := by
  cases readable <;> cases authorized <;> cases business <;> cases receipt <;>
    simp [recover] at * <;> split at allowed <;> contradiction


#print axioms receipt_alone_holds
#print axioms other_turn_holds
#print axioms other_reference_holds
#print axioms legacy_ref_repairs_without_another_effect
#print axioms retry_requires_verified_absence
end TurnSettlementEvidence
