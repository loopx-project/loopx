import Init

namespace ReceiptBatch

-- Stable synthetic journal with unique operation IDs. A cursor identifies
-- the committed row. Only a successful negative lookup maps to none.
def observe (journal : List (String × Nat)) (ids : List String) : List (Option Nat) :=
  ids.map (fun id => journal.lookup id)

theorem bounded (journal : List (String × Nat)) (ids : List String)
    (limit : ids.length ≤ 64) : (observe journal ids).length ≤ 64 := by
  simpa [observe] using limit

-- At any yield, continuing with the admitted suffix preserves every slot,
-- including a repeated ID or a missing entry.
theorem resume (journal : List (String × Nat)) (completed pending : List String) :
    observe journal completed ++ observe journal pending = observe journal (completed ++ pending) := by
  simp [observe]

theorem slot (journal : List (String × Nat)) (ids : List String) (i : Nat) :
    (observe journal ids)[i]? = ids[i]?.map (fun id => journal.lookup id) := by
  simp [observe]

-- A live iterator can return the expected length with the wrong second receipt.
example : let journal := [("a", 1), ("b", 2)]
          observe journal ["a"] ++ observe journal ["a"] ≠ observe journal ["a", "b"] := by
  decide

end ReceiptBatch
