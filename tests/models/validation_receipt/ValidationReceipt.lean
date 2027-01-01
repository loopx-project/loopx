import Init

namespace ValidationReceipt

inductive Digest where
  | missing | matching | different
  deriving DecidableEq

inductive Decision where
  | wrong_label | wrong_digest | failed | accept
  deriving DecidableEq

structure Observation where
  revised : Bool
  labelMatches : Bool
  digest : Digest
  passed : Bool

-- Only receipts for a declared run enter this boundary. Acceptance allows
-- further policy checks, it does not grant independent write authority.
def classify (o : Observation) : Decision :=
  if !o.labelMatches then .wrong_label
  else match o.digest with
    | .different => .wrong_digest
    | .missing => if o.revised then .wrong_digest else if o.passed then .accept else .failed
    | .matching => if o.passed then .accept else .failed

def priorAccepts (o : Observation) : Bool :=
  o.labelMatches && o.passed && (!o.revised || o.digest == .matching)

theorem prior_substitution :
    priorAccepts ⟨false, true, .different, true⟩ = true ∧
    classify ⟨false, true, .different, true⟩ = .wrong_digest := by decide

macro "cells" : tactic => `(tactic|
  (intro o; cases o with
   | mk r l d p => cases r <;> cases l <;> cases d <;> cases p <;> decide))

theorem accept_iff : ∀ o, classify o = .accept ↔
    o.labelMatches ∧ o.passed ∧ (o.digest = .matching ∨ (¬o.revised ∧ o.digest = .missing)) := by cells

theorem failed_iff : ∀ o, classify o = .failed ↔
    o.labelMatches ∧ ¬o.passed ∧ (o.digest = .matching ∨ (¬o.revised ∧ o.digest = .missing)) := by cells

theorem different_never_accepted : ∀ o, o.digest = .different → classify o ≠ .accept := by cells

theorem revised_requires_match : ∀ o, o.revised → classify o = .accept → o.digest = .matching := by cells

theorem tightening_monotone : ∀ o,
    classify {o with revised := true} = .accept → classify o = .accept := by cells

theorem total (o : Observation) : ∃ d, classify o = d := ⟨classify o, rfl⟩

theorem deterministic (o : Observation) (a b : Decision)
    (ha : classify o = a) (hb : classify o = b) : a = b := ha.symm.trans hb

-- One fixed operation, with all independent gates satisfied. Presence of
-- a committed receipt is absorbing; the store tests also check its contents.
def settle (present : Bool) (o : Observation) : Bool :=
  present || classify o == .accept

theorem rejected_preserves (o : Observation) (h : classify o ≠ .accept) :
    settle false o = false := by
  unfold settle
  cases e : classify o <;> first | rfl | exact False.elim (h e)

theorem replay_idempotent (present : Bool) (o : Observation) :
    settle (settle present o) o = settle present o := by
  unfold settle
  cases present <;> cases classify o <;> rfl

#print axioms prior_substitution
#print axioms accept_iff
#print axioms failed_iff
#print axioms different_never_accepted
#print axioms revised_requires_match
#print axioms tightening_monotone
#print axioms total
#print axioms deterministic
#print axioms rejected_preserves
#print axioms replay_idempotent

end ValidationReceipt
