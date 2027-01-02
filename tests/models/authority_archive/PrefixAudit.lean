import Init

namespace PrefixAudit

-- One verified archive end, one target lineage. The journal has already
-- matched the logical operation, projection and receipt body. Revisions are
-- opaque destination tokens, independent of the source provider's token.
structure Head where
  cursor : Nat
  revision : Nat
  value : Nat
  deriving DecidableEq

def covers (allowNewer : Bool) (row h : Head) : Prop :=
  h = row ∨ (allowNewer = true ∧ row.cursor < h.cursor)

instance (allowNewer : Bool) (row h : Head) : Decidable (covers allowNewer row h) := by
  unfold covers
  infer_instance

-- Receipt lookup is by the original operation at the verified cursor.
def accepts (allowNewer : Bool) (row first last : Head) (receiptRevision : Nat) : Bool :=
  decide (receiptRevision = row.revision ∧ first.cursor ≤ last.cursor ∧
    covers allowNewer row first ∧ covers allowNewer row last)

theorem at_archive_end (allowNewer : Bool) (row first last h : Head) (receipt : Nat)
    (ok : accepts allowNewer row first last receipt = true)
    (observed : h = first ∨ h = last) (atEnd : h.cursor = row.cursor) :
    h = row ∧ h.revision = receipt := by
  simp only [accepts, decide_eq_true_eq] at ok
  have covered : covers allowNewer row h := by
    rcases observed with rfl | rfl
    · exact ok.2.2.1
    · exact ok.2.2.2
  rcases covered with same | newer
  · exact ⟨same, by rw [same, ok.1]⟩
  · exact absurd (atEnd ▸ newer.2 : row.cursor < row.cursor) (Nat.lt_irrefl _)

-- Two consistent head reads can both be wrong. Advancing later cannot
-- repair an earlier contradiction. A genuine append remains admissible.
example : accepts true ⟨1, 0, 1⟩ ⟨1, 1, 1⟩ ⟨1, 1, 1⟩ 0 = false := by decide
example : accepts true ⟨1, 0, 1⟩ ⟨1, 0, 9⟩ ⟨2, 1, 2⟩ 0 = false := by decide
example : accepts true ⟨1, 0, 1⟩ ⟨1, 0, 1⟩ ⟨2, 1, 2⟩ 0 = true := by decide

end PrefixAudit
