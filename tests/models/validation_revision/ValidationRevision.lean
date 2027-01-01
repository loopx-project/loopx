import Init

namespace ValidationRevision

-- A linked v0 history, projected to opaque declaration identities. The list
-- includes the proposed replacement last. Other admission gates are assumed.
def changes (current : Nat) : List Nat → Bool
  | [] => true
  | next :: rest => if current = next then false else changes next rest

theorem reject_first_repeat (d : Nat) (rest : List Nat) :
    changes d (d :: rest) = false := by
  rw [changes, if_pos rfl]

theorem reject_repeat (initial d : Nat) (before after : List Nat) :
    changes initial (before ++ d :: d :: after) = false := by
  induction before generalizing initial with
  | nil =>
    rw [List.nil_append, changes]
    split
    · rfl
    · exact reject_first_repeat d after
  | cons x xs ih =>
    rw [List.cons_append, changes]
    split
    · rfl
    · exact ih x

theorem accepted_prefix (initial : Nat) (xs ys : List Nat)
    (h : changes initial (xs ++ ys) = true) : changes initial xs = true := by
  induction xs generalizing initial with
  | nil => rfl
  | cons x xs ih =>
    rw [List.cons_append, changes] at h
    rw [changes]
    split at h
    · contradiction
    · rename_i ne
      rw [if_neg ne]
      exact ih x h

-- Checking only the proposed change accepts the impossible prior step 1 → 1.
theorem last_only_counterexample :
    changes 1 [0] = true ∧ changes 1 [1, 0] = false := by decide

theorem restoration (a b : Nat) (h : a ≠ b) : changes a [b, a] = true := by
  rw [changes, if_neg h, changes, if_neg (Ne.symm h), changes]

end ValidationRevision
