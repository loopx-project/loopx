import Std

namespace ReplanObligations

-- One Goal. Each live todo_done edge is (waiting Todo, prerequisite).
-- Version counts successful publications, not the provider's opaque CAS token.
abbrev Edge := Nat × Nat
structure Plan where
  version : Nat
  pending : List Edge

inductive Edit where
  | requireWait (edge : Edge)
  | release (edge : Edge)
  | complete (target : Nat)
  | supersede (target : Nat)

def discharged (op : Edit) (e : Edge) : Bool :=
  match op with
  | .release edge => edge == e
  | .complete target => target == e.2
  | _ => false

-- Both terminal operations publish status=done. Every incoming edge would
-- therefore be read as satisfied. Only completion discharges that obligation.
def revise (s : Plan) (expected : Nat) (op : Edit) : Option Plan := do
  guard (expected == s.version)
  let pending ← match op with
    | .requireWait edge => pure (edge :: s.pending)
    | .release edge => pure (s.pending.filter (· != edge))
    | .complete target => pure (s.pending.filter (·.2 != target))
    | .supersede target => do
      guard (!s.pending.any (·.2 == target))
      pure (s.pending.filter (·.2 != target))
  return ⟨s.version + 1, pending⟩

theorem advances {s t : Plan} {v : Nat} {op : Edit}
    (h : revise s v op = some t) : v = s.version ∧ t.version = s.version + 1 := by
  cases op <;> simp [revise, guard] at h <;> split at h <;> simp_all [failure]
  all_goals first | subst t; rfl | split at h <;> simp at h <;> subst t <;> rfl

theorem conserved {s t : Plan} {v : Nat} {op : Edit} {e : Edge}
    (h : revise s v op = some t) (live : e ∈ s.pending)
    (owed : discharged op e = false) : e ∈ t.pending := by
  obtain ⟨rfl, _⟩ := advances h
  cases op with
  | supersede target =>
    by_cases same : e.2 = target
    · have found : s.pending.any (·.2 == target) = true :=
        List.any_eq_true.mpr ⟨e, live, by simp [same]⟩
      simp [revise, guard, found, failure] at h
    · simp [revise, guard] at h
      split at h
      · simp at h
        subst t
        simp [live, same]
      · simp [failure] at h
  | _ =>
    simp [revise, guard] at h
    subst t
    simp_all [discharged, ne_comm]

-- Stale retries, denied changes and interruptions before commit stutter.
def step (s : Plan) (request : Nat × Edit) : Plan :=
  (revise s request.1 request.2).getD s

theorem history (s : Plan) (requests : List (Nat × Edit)) (e : Edge)
    (live : e ∈ s.pending) (owed : ∀ r ∈ requests, discharged r.2 e = false) :
    s.version ≤ (requests.foldl step s).version ∧ e ∈ (requests.foldl step s).pending := by
  induction requests generalizing s with
  | nil => exact ⟨Nat.le_refl _, live⟩
  | cons r rs ih =>
    have tail := fun q h => owed q (List.mem_cons_of_mem r h)
    simp only [List.foldl_cons, step] at *
    cases h : revise s r.1 r.2 with
    | none => exact ih s live tail
    | some t =>
      have kept := conserved h live (owed r (by simp))
      have inc := (advances h).2
      obtain ⟨bound, retained⟩ := ih t kept tail
      exact ⟨Nat.le_trans (by omega : s.version ≤ t.version) bound, retained⟩

example : (revise ⟨3, [(1, 2)]⟩ 3 (.supersede 2)).isNone := by decide
example : (revise ⟨3, [(1, 2)]⟩ 3 (.supersede 4)).isSome := by decide

-- String IDs are injectively numbered. The resume parser supplies dependency.
structure Row where
  id : Nat
  done : Bool
  active : Bool
  dependency : Option Nat

def blocks (target : Nat) (row : Row) : Bool :=
  row.id != target && !row.done && row.active && row.dependency == some target

-- Live obligations are between distinct Todos, independent of the proposed edit.
def outgoing (r : Row) : List Edge :=
  match r.dependency with
  | none => []
  | some dst => if r.active && !r.done && r.id != dst then [(r.id, dst)] else []

theorem one (target : Nat) (r : Row) :
    blocks target r = (outgoing r).any (·.2 == target) := by
  rcases r with ⟨id, done, active, _ | dst⟩
  · simp [blocks, outgoing]
  · by_cases h : dst = target
    · subst dst
      by_cases hi : id = target <;> cases done <;> cases active <;> simp_all [blocks, outgoing]
    · simp [blocks, outgoing]
      split <;> simp [h]

def firstBlocker (target : Nat) (rows : List Row) :=
  (rows.find? (blocks target)).map Row.id

theorem witness (target : Nat) (rows : List Row) :
    firstBlocker target rows =
      ((rows.flatMap outgoing).find? (·.2 == target)).map Prod.fst := by
  unfold firstBlocker
  induction rows with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.find?_cons, List.flatMap_cons, one]
    have shape : outgoing r = [] ∨ ∃ d, outgoing r = [(r.id, d)] := by
      unfold outgoing
      cases r.dependency
      · exact Or.inl rfl
      simp only
      split
      · exact Or.inr ⟨_, rfl⟩
      · exact Or.inl rfl
    rcases shape with h | ⟨d, h⟩
    · simpa [h] using ih
    · cases hd : (d == target) <;> simp [h, hd, ih]

theorem scan (target : Nat) (rows : List Row) :
    (rows.find? (blocks target)).isSome =
      (rows.flatMap outgoing).any (·.2 == target) := by
  induction rows with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.find?_cons, List.flatMap_cons, List.any_append, ← one, ← ih]
    cases blocks target r <;> simp

theorem fresh (target v : Nat) (rows : List Row) :
    (revise ⟨v, rows.flatMap outgoing⟩ v (.supersede target)).isSome =
      !(rows.find? (blocks target)).isSome := by
  rw [scan]
  cases h : (rows.flatMap outgoing).any (·.2 == target) <;>
    simp [revise, guard, h, failure]
end ReplanObligations
