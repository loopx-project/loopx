import Init

namespace OperationText

-- JS string iteration combines valid UTF-16 pairs. Remaining surrogate
-- code points become U+FFFD in a UTF-8 text column, but survive JSON escapes.
abbrev Key := List Nat

def textColumn (id : Key) : Key :=
  id.map fun n => if 0xD800 ≤ n ∧ n < 0xE000 then 0xFFFD else n

def admissible (id : Key) : Bool :=
  id.all fun n => decide (n < 0xD800 ∨ 0xDFFF < n)

theorem exact_iff (id : Key) : admissible id = true ↔ textColumn id = id := by
  induction id with
  | nil => simp [admissible, textColumn]
  | cons n tail ih =>
    simp [admissible, textColumn] at ih ⊢
    rw [ih]
    apply and_congr_left'
    omega

-- One fresh key, matching parent and successful storage. Compare the
-- decision, appended operation and independently read JSON acknowledgement.
def observe (id : Key) : Bool × Option Key × Option Key :=
  if admissible id then (true, some (textColumn id), some id)
  else (false, none, none)

theorem same_key_or_no_write (id : Key) :
    observe id = (true, some id, some id) ∨ observe id = (false, none, none) := by
  unfold observe
  split
  · next h => exact Or.inl (by rw [(exact_iff id).mp h])
  · exact Or.inr rfl

-- Accepting every nonempty key would acknowledge a different stored identity.
example : textColumn [0xD800] = textColumn [0xFFFD] ∧
    observe [0xD800] = (false, none, none) ∧
    observe [0xFFFD] = (true, some [0xFFFD], some [0xFFFD]) := by decide

end OperationText
