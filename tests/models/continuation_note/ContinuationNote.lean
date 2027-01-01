import Init

inductive OptionalTextState
  | absent | valid | invalid
  deriving DecidableEq

inductive RejectionReason
  | invalid_marker | stale_todo_facts | invalid_source_session | unknown_keys
  | invalid_work_summary | invalid_rationale | missing_summary_and_rationale
  | invalid_optional_fields
  deriving DecidableEq

-- Parsing, bounds and the current Todo fingerprint are observed by TypeScript.
structure Observation where
  markerMatch : Bool
  factsMatch : Bool
  sourceSessionValid : Bool
  keysClosed : Bool
  workSummary : OptionalTextState
  rationale : OptionalTextState
  optionalFieldsValid : Bool

structure Verdict where
  valid : Bool
  reason : Option RejectionReason
  deriving DecidableEq

def classify (o : Observation) : Verdict :=
  if !o.markerMatch then ⟨false, some .invalid_marker⟩
  else if !o.factsMatch then ⟨false, some .stale_todo_facts⟩
  else if !o.sourceSessionValid then ⟨false, some .invalid_source_session⟩
  else if !o.keysClosed then ⟨false, some .unknown_keys⟩
  else if o.workSummary == .invalid then ⟨false, some .invalid_work_summary⟩
  else if o.rationale == .invalid then ⟨false, some .invalid_rationale⟩
  else if o.workSummary == .absent && o.rationale == .absent then
    ⟨false, some .missing_summary_and_rationale⟩
  else if !o.optionalFieldsValid then ⟨false, some .invalid_optional_fields⟩
  else ⟨true, none⟩

theorem admissible_iff (o : Observation) :
    (classify o).valid = true ↔
    o.markerMatch = true ∧ o.factsMatch = true ∧ o.sourceSessionValid = true ∧
    o.keysClosed = true ∧ o.optionalFieldsValid = true ∧
    o.workSummary ≠ .invalid ∧ o.rationale ≠ .invalid ∧
    (o.workSummary = .valid ∨ o.rationale = .valid) := by
  cases o with
  | mk m f s k w r a =>
    cases m <;> cases f <;> cases s <;> cases k <;> cases w <;> cases r <;> cases a <;> decide

theorem invalid_present_text_always_rejected (o : Observation)
    (h : o.workSummary = .invalid ∨ o.rationale = .invalid) :
    (classify o).valid = false := by
  apply Bool.eq_false_iff.mpr
  intro accepted
  obtain ⟨_, _, _, _, _, hw, hr, _⟩ := (admissible_iff o).mp accepted
  exact h.elim hw hr

theorem reason_none_iff_valid (o : Observation) :
    (classify o).reason.isNone = true ↔ (classify o).valid = true := by
  unfold classify
  repeat' first | rfl | split

def producerAccepts (summary rationale : OptionalTextState) : Bool :=
  summary != .invalid && rationale != .invalid && (summary == .valid || rationale == .valid)

theorem authority_refines_producer (o : Observation) :
    (classify o).valid = true → producerAccepts o.workSummary o.rationale = true := by
  intro accepted
  obtain ⟨_, _, _, _, _, hw, hr, present⟩ := (admissible_iff o).mp accepted
  have refine (w r : OptionalTextState) :
      w ≠ .invalid → r ≠ .invalid → (w = .valid ∨ r = .valid) → producerAccepts w r = true := by
    cases w <;> cases r <;> decide
  exact refine _ _ hw hr present

def priorOrGuard (summary rationale : OptionalTextState) : Bool :=
  summary == .valid || rationale == .valid

theorem prior_or_guard_accepts_invalid_paired_text :
    priorOrGuard .invalid .valid = true ∧
    classify ⟨true, true, true, true, .invalid, .valid, true⟩ = ⟨false, some .invalid_work_summary⟩ ∧
    priorOrGuard .valid .invalid = true ∧
    classify ⟨true, true, true, true, .valid, .invalid, true⟩ = ⟨false, some .invalid_rationale⟩ := by
  decide

inductive FileActionInput
  | validString | arrayCoercibleToValid | other
  deriving DecidableEq

def priorFileAction (a : FileActionInput) : Bool := a != .other
def strictFileAction (a : FileActionInput) : Bool := a == .validString

theorem prior_string_coercion_accepts_non_string_file_action :
    priorFileAction .arrayCoercibleToValid = true ∧ strictFileAction .arrayCoercibleToValid = false := by
  decide

#print axioms admissible_iff
#print axioms invalid_present_text_always_rejected
#print axioms reason_none_iff_valid
#print axioms authority_refines_producer
#print axioms prior_or_guard_accepts_invalid_paired_text
#print axioms prior_string_coercion_accepts_non_string_file_action
