import Init

namespace PauseResumeAdmission

inductive TransitionKind where
  | blocked | deferred_resume
  deriving BEq, DecidableEq

inductive ActorState where
  | registered | unscoped_zero_agent | unregistered
  deriving BEq, DecidableEq

inductive LeaseState where
  | absent | released | expired | active
  deriving BEq, DecidableEq

inductive RejectionCode where
  | actor_not_registered | execution_proof_not_allowed | lease_repository_divergence | active_lease
  deriving DecidableEq

structure RepoObservation where
  leaseReleased : Bool
  actorPresent : Bool
  sameLeaseOwner : Bool
  ownerClaimsTodo : Bool
  repositoryMatches : Bool

def repoAligned (r : RepoObservation) : Bool :=
  r.repositoryMatches || (r.leaseReleased && r.actorPresent && r.sameLeaseOwner && r.ownerClaimsTodo)

structure Observation where
  kind : TransitionKind
  actorState : ActorState
  hasExplicitProof : Bool
  proofValidated : Bool
  leaseState : LeaseState
  sameLeaseOwner : Bool
  allowCurrentHolder : Bool
  repositoryAligned : Bool

def classify (o : Observation) : Option RejectionCode :=
  if o.actorState == .unregistered then some .actor_not_registered
  else if o.hasExplicitProof && !(o.kind == .blocked && o.proofValidated) then some .execution_proof_not_allowed
  else if o.leaseState == .absent then none
  else if !o.repositoryAligned then some .lease_repository_divergence
  else if o.leaseState == .active && !(o.kind == .blocked && o.allowCurrentHolder && o.sameLeaseOwner)
    then some .active_lease
  else if o.actorState == .unscoped_zero_agent then some .actor_not_registered
  else none

theorem repo_drift_requires_owner_released_claim (r : RepoObservation) :
    repoAligned r = true ↔ r.repositoryMatches = true ∨
      (r.leaseReleased = true ∧ r.actorPresent = true ∧ r.sameLeaseOwner = true ∧ r.ownerClaimsTodo = true) := by
  obtain ⟨l, a, s, c, m⟩ := r
  cases l <;> cases a <;> cases s <;> cases c <;> cases m <;> decide

set_option maxHeartbeats 2000000 in
theorem admissible_iff (o : Observation) :
    classify o = none ↔ o.actorState ≠ .unregistered ∧
      (o.hasExplicitProof = false ∨ (o.kind = .blocked ∧ o.proofValidated = true)) ∧
      (o.leaseState = .absent ∨ (o.actorState = .registered ∧ o.repositoryAligned = true ∧
        (o.leaseState ≠ .active ∨ (o.kind = .blocked ∧ o.allowCurrentHolder = true ∧ o.sameLeaseOwner = true)))) := by
  obtain ⟨k, a, p, v, l, s, h, r⟩ := o
  cases k <;> cases a <;> cases p <;> cases v <;> cases l <;> cases s <;> cases h <;> cases r <;> decide

theorem unreleased_or_foreign_drift_rejected (o : Observation) (present : o.leaseState ≠ .absent)
    (drift : o.repositoryAligned = false) (actor : o.actorState ≠ .unregistered)
    (proof : o.hasExplicitProof = false ∨ (o.kind = .blocked ∧ o.proofValidated = true)) :
    classify o = some .lease_repository_divergence := by
  unfold classify
  rw [drift]
  generalize o.actorState = a at actor ⊢
  generalize o.leaseState = l at present ⊢
  rcases proof with no | ⟨blocked, valid⟩
  · rw [no]
    cases a <;> cases l <;> first | contradiction | rfl
  · rw [blocked, valid]
    cases o.hasExplicitProof <;> cases a <;> cases l <;> first | contradiction | rfl

theorem deferred_resume_never_accepts_active_or_proof (o : Observation) (k : o.kind = .deferred_resume)
    (ok : classify o = none) : o.hasExplicitProof = false ∧ o.leaseState ≠ .active := by
  obtain ⟨_, p, l⟩ := (admissible_iff o).mp ok
  constructor
  · rcases p with no | ⟨blocked, _⟩
    · exact no
    · rw [k] at blocked
      contradiction
  · rcases l with absent | ⟨_, _, inactive | ⟨blocked, _⟩⟩
    · rw [absent]
      decide
    · exact inactive
    · rw [k] at blocked
      contradiction

theorem unscoped_zero_agent_requires_absent_lease (o : Observation) (a : o.actorState = .unscoped_zero_agent)
    (ok : classify o = none) : o.leaseState = .absent := by
  rcases ((admissible_iff o).mp ok).2.2 with absent | ⟨registered, _⟩
  · exact absent
  · rw [a] at registered
    contradiction

def priorClassifyWithoutRepo (o : Observation) := classify {o with repositoryAligned := true}

def expiredDrift (k : TransitionKind) : Observation :=
  ⟨k, .registered, false, false, .expired, true, false, repoAligned ⟨false, true, true, true, false⟩⟩

theorem prior_deferred_resume_accepts_unreleased_repository_drift :
    priorClassifyWithoutRepo (expiredDrift .deferred_resume) = none ∧
    classify (expiredDrift .deferred_resume) = some .lease_repository_divergence := by decide

theorem prior_recovery_probe_recommends_doomed_reopen_on_drift (k : TransitionKind) :
    let foreign : Observation :=
      ⟨k, .registered, false, false, .released, false, false, repoAligned ⟨true, true, false, true, false⟩⟩
    priorClassifyWithoutRepo (expiredDrift k) = none ∧ classify (expiredDrift k) = some .lease_repository_divergence ∧
    priorClassifyWithoutRepo foreign = none ∧ classify foreign = some .lease_repository_divergence := by
  cases k <;> decide

#print axioms admissible_iff
#print axioms repo_drift_requires_owner_released_claim
#print axioms unreleased_or_foreign_drift_rejected
#print axioms deferred_resume_never_accepts_active_or_proof
#print axioms unscoped_zero_agent_requires_absent_lease
#print axioms prior_deferred_resume_accepts_unreleased_repository_drift
#print axioms prior_recovery_probe_recommends_doomed_reopen_on_drift

end PauseResumeAdmission
