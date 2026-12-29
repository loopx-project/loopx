import Std

namespace ReplanObligations

-- One Goal. Each unresolved todo_done edge is (live waiter, prerequisite).
-- Model fresh terminal decisions after ownership and successor admission.
-- A superseded waiter leaves the live projection. Its prerequisite stays open.
-- Version counts successful publications, not the provider's opaque CAS token.
abbrev Edge := Nat × Nat
structure Plan where
  version : Nat
  pending : List Edge
  deriving DecidableEq

inductive Edit where
  | requireWait (edge : Edge)
  | release (edge : Edge)
  | complete (target : Nat)
  | supersede (target : Nat)

def discharged (op : Edit) (e : Edge) : Bool :=
  match op with
  | .release edge => edge == e
  | .complete target => target == e.2
  | .supersede waiter => waiter == e.1
  | _ => false

-- Both terminal operations publish status=done. Every incoming edge would
-- therefore be read as satisfied. Only completion discharges that obligation.
def revise (s : Plan) (expected : Nat) (op : Edit) : Option Plan := do
  guard (expected == s.version)
  let pending ← match op with
    | .requireWait edge => pure (edge :: s.pending)
    | .release edge => pure (s.pending.filter (· != edge))
    | .complete target => do
      guard (!s.pending.any (·.1 == target))
      pure (s.pending.filter (·.2 != target))
    | .supersede target => do
      guard (!s.pending.any (·.2 == target))
      pure (s.pending.filter (·.1 != target))
  return ⟨s.version + 1, pending⟩

theorem advances {s t : Plan} {v : Nat} {op : Edit}
    (h : revise s v op = some t) : v = s.version ∧ t.version = s.version + 1 := by
  cases op <;> simp [revise, guard] at h <;> split at h <;> simp_all [failure]
  all_goals first | subst t; rfl | split at h <;> simp at h <;> subst t <;> rfl

theorem conserved {s t : Plan} {v : Nat} {op : Edit} {e : Edge}
    (h : revise s v op = some t) (live : e ∈ s.pending)
    (owed : discharged op e = false) : e ∈ t.pending := by
  obtain ⟨rfl, _⟩ := advances h
  cases op <;> simp [revise, guard] at h
  all_goals try split at h <;> simp [failure] at h
  all_goals subst t; simp_all [discharged, ne_comm]

theorem waiterCannotComplete {s : Plan} {waiter target : Nat}
    (live : (waiter, target) ∈ s.pending) :
    revise s s.version (.complete waiter) = none := by
  have blocked : s.pending.any (·.1 == waiter) = true :=
    List.any_eq_true.mpr ⟨_, live, by simp⟩
  simp [revise, guard, blocked, failure]

theorem retirement {s : Plan} {waiter : Nat} :
    revise s s.version (.supersede waiter) =
      if s.pending.any (·.2 == waiter) then none
      else some ⟨s.version + 1, s.pending.filter (·.1 != waiter)⟩ := by
  cases h : s.pending.any (·.2 == waiter) <;> simp [revise, guard, h, failure]

-- Stale retries, denied changes and interruptions before commit stutter.
def step (s : Plan) (request : Nat × Edit) : Plan :=
  (revise s request.1 request.2).getD s

example : (step ⟨3, [(1, 2)]⟩ (2, .supersede 1)).pending = [(1, 2)] := by decide
example : (step ⟨3, [(1, 2)]⟩ (3, .supersede 1)).pending = [] := by decide
example : (revise ⟨3, [(1, 2)]⟩ 3 (.complete 1)).isNone := by decide

-- Failed releases and stale retirements are allowed in the history. A
-- missing edge must have an accepted discharge at its actual prefix state.
theorem removed (s : Plan) (requests : List (Nat × Edit)) (e : Edge)
    (live : e ∈ s.pending) (gone : e ∉ (requests.foldl step s).pending) :
    ∃ pre r post t, requests = pre ++ r :: post ∧
      revise (pre.foldl step s) r.1 r.2 = some t ∧ discharged r.2 e = true := by
  induction requests generalizing s with
  | nil => exact (gone live).elim
  | cons r rs ih =>
    by_cases kept : e ∈ (step s r).pending
    · obtain ⟨pre, q, post, t, eq, ok, release⟩ := ih (step s r) kept gone
      exact ⟨r :: pre, q, post, t, by simp [eq], ok, release⟩
    · unfold step at kept
      cases h : revise s r.1 r.2 with
      | none => simp [h, live] at kept
      | some t =>
        refine ⟨[], r, rs, t, rfl, h, ?_⟩
        cases d : discharged r.2 e with
        | true => rfl
        | false => exact (kept (by simpa [h] using conserved h live d)).elim

-- A native fold transports historical notes. Only authoritative dependency
-- edits advance this logical clock. Lease transfers are outside this clock.
inductive ContextEvent where
  | edit (request : Nat × Edit)
  | deliver (notes : List Edge)

abbrev View := Plan × List Edge

def receive (view : View) : ContextEvent → View
  | .edit request => (step view.1 request, view.2)
  | .deliver notes => (view.1, notes)

def edits (events : List ContextEvent) := events.filterMap fun
  | .edit request => some request
  | .deliver _ => none

theorem eraseDeliveries (view : View) (events : List ContextEvent) :
    (events.foldl receive view).1 = (edits events).foldl step view.1 := by
  induction events generalizing view with
  | nil => rfl
  | cons event rest ih =>
    cases event <;> simp [edits, ih, receive]

theorem missingAfterHandoff (view : View) (events : List ContextEvent) (e : Edge)
    (live : e ∈ view.1.pending) (gone : e ∉ (events.foldl receive view).1.pending) :
    ∃ pre r post t, edits events = pre ++ r :: post ∧
      revise (pre.foldl step view.1) r.1 r.2 = some t ∧ discharged r.2 e = true := by
  rw [eraseDeliveries] at gone
  exact removed view.1 (edits events) e live gone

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
end ReplanObligations
