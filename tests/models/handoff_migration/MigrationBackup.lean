import Init

namespace MigrationBackup

-- The plan digest binds the reviewed source and requested mode. The archive
-- is produced afterwards, so its digest is independent of that identity.
structure Plan where
  digest : String
  mode : String

structure Decision where
  plan : Plan
  archive : String

-- Project one successful CAS. The persisted policy is observed separately
-- from the receipt. A lost response does not undo either durable record.
inductive Published (request : Plan) (archiveDigest : String) : Decision → String → Prop where
  | commit : Published request archiveDigest ⟨request, archiveDigest⟩ request.mode

-- Acknowledgment checks the historical archive, never today's policy.
def accepts (request : Plan) (verified : Option String) (receipt : Decision) : Prop :=
  receipt.plan = request ∧ verified = some receipt.archive

-- Conditional on independent verification of the original archive at readback.
theorem exact {request archiveDigest decision stored} (h : Published request archiveDigest decision stored)
    (receipt : Decision) :
    accepts request (some archiveDigest) receipt ↔ receipt = decision ∧ receipt.plan.mode = stored := by
  cases h
  constructor
  · rintro ⟨hp, ha⟩
    have eq : receipt = ⟨request, archiveDigest⟩ := by
      cases receipt
      simp_all
    rw [eq]
    exact ⟨rfl, rfl⟩
  · rintro ⟨rfl, _⟩
    exact ⟨rfl, rfl⟩

theorem missing (request : Plan) (receipt : Decision) : ¬ accepts request none receipt := by
  simp [accepts]

-- The old rule checked the archive digest only on a subsequent replay. An initial
-- acknowledgment (including recovery) could disagree with that same replay.
def replayOnly (retry : Bool) (request : Plan) (archiveDigest : String) (r : Decision) : Prop :=
  r.plan = request ∧ (retry = true → r.archive = archiveDigest)

theorem substituted (request : Plan) (archiveDigest other : String) (different : other ≠ archiveDigest) :
    let r : Decision := ⟨request, other⟩
    replayOnly false request archiveDigest r ∧ ¬ replayOnly true request archiveDigest r ∧
      ¬ accepts request (some archiveDigest) r := by
  simp [replayOnly, accepts, different, Ne.symm different]

#print axioms exact
#print axioms missing
#print axioms substituted
end MigrationBackup
