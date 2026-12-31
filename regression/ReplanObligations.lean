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

theorem versionBound (s : Plan) (requests : List (Nat × Edit)) :
    s.version ≤ (requests.foldl step s).version := by
  induction requests generalizing s with
  | nil => exact Nat.le_refl _
  | cons r rs ih =>
    apply Nat.le_trans _ (ih (step s r))
    unfold step
    cases h : revise s r.1 r.2 with
    | none => exact Nat.le_refl _
    | some t => simp [(advances h).2]

-- Start at the successful addition, even if exactly this edge was released
-- earlier. Any later disappearance needs its own, strictly newer discharge.
theorem missingAfterRearm (s armed : Plan) (v : Nat) (e : Edge)
    (notes : List Edge) (events : List ContextEvent)
    (added : revise s v (.requireWait e) = some armed)
    (gone : e ∉ (events.foldl receive (armed, notes)).1.pending) :
    ∃ pre r post t, edits events = pre ++ r :: post ∧ v < r.1 ∧
      revise (pre.foldl step armed) r.1 r.2 = some t ∧ discharged r.2 e = true := by
  obtain ⟨rfl, inc⟩ := advances added
  have live : e ∈ armed.pending := by
    simp [revise, guard] at added
    subst armed
    simp
  obtain ⟨pre, r, post, t, eq, ok, release⟩ :=
    missingAfterHandoff (armed, notes) events e live gone
  refine ⟨pre, r, post, t, eq, ?_, ok, release⟩
  rw [(advances ok).1]
  exact Nat.lt_of_lt_of_le (by omega : s.version < armed.version) (versionBound armed pre)

theorem history (s : Plan) (requests : List (Nat × Edit)) (e : Edge)
    (live : e ∈ s.pending) (owed : ∀ r ∈ requests, discharged r.2 e = false) :
    s.version ≤ (requests.foldl step s).version ∧ e ∈ (requests.foldl step s).pending := by
  refine ⟨versionBound s requests, ?_⟩
  apply Classical.byContradiction
  intro gone
  obtain ⟨pre, r, post, _, eq, _, release⟩ := removed s requests e live gone
  exact Bool.false_ne_true ((owed r (by simp [eq])).symm.trans release)

#guard (([.edit (1, .requireWait (1, 2)), .deliver [], .edit (0, .release (1, 2))] :
    List ContextEvent).foldl receive (⟨1, []⟩, [])).1 == ⟨2, [(1, 2)]⟩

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

namespace ReplanObligations.Race

-- Project one live edge, including the supersession marker on its target.
-- A CAS version is a logical publication number. Replayed receipts, failed
-- requests and interruption before commit all leave the current head intact.
structure Head where
  version : Nat
  waiting : Bool
  replaced : Bool

inductive Action where
  | arm
  | replace
  | release
  | replay

def publish (s : Head) (expected : Nat) (op : Action) : Head :=
  if expected != s.version then s else
  match op with
  | .arm => if s.replaced then s else ⟨s.version + 1, true, s.replaced⟩
  | .replace => if s.waiting then s else ⟨s.version + 1, s.waiting, true⟩
  | .release => ⟨s.version + 1, false, s.replaced⟩
  | .replay => s

theorem stale (s : Head) (v : Nat) (op : Action) (old : v < s.version) :
    publish s v op = s := by simp [publish, Nat.ne_of_lt old]

theorem retained (s : Head) (v : Nat) (op : Action) :
    let t := publish s v op
    s.version ≤ t.version ∧ (s.replaced → t.replaced) ∧
    (s.waiting → op ≠ .release → t.waiting) := by
  cases s with
  | mk n w r =>
    cases op <;> cases w <;> cases r <;> by_cases eq : v = n <;> simp_all [publish]

def applyRequest (s : Head) (r : Nat × Action) := publish s r.1 r.2

def Consistent (s : Head) := s.waiting = false ∨ s.replaced = false

theorem exclusive (s : Head) (rs : List (Nat × Action)) (ok : Consistent s) :
    Consistent (rs.foldl applyRequest s) := by
  induction rs generalizing s with
  | nil => exact ok
  | cons r rs ih =>
    apply ih
    obtain ⟨n, w, b⟩ := s
    obtain ⟨v, op⟩ := r
    cases op <;> cases w <;> cases b <;> by_cases eq : v = n <;>
      simp_all [Consistent, applyRequest, publish]

theorem arbitrary_revisions (s : Head) (rs : List (Nat × Action)) :
    s.version ≤ (rs.foldl applyRequest s).version ∧
    (s.replaced → (rs.foldl applyRequest s).replaced) ∧
    (s.waiting → (∀ r ∈ rs, r.2 ≠ .release) → (rs.foldl applyRequest s).waiting) := by
  induction rs generalizing s with
  | nil => simp
  | cons r rs ih =>
    obtain ⟨inc, marker, wait⟩ := retained s r.1 r.2
    obtain ⟨bound, later, pending⟩ := ih (applyRequest s r)
    exact ⟨Nat.le_trans inc bound, fun h => later (marker h),
      fun h keep => pending (wait h (keep r (by simp))) (fun q mem => keep q (List.mem_cons_of_mem r mem))⟩

-- Check both same-head orders, then issue the loser again with a fresh basis.
example : ([ (0, Action.replace), (0, .arm), (1, .arm) ].foldl applyRequest
    ⟨0, false, false⟩).waiting = false := by decide
example : ([ (0, Action.arm), (0, .replace), (1, .replace) ].foldl applyRequest
    ⟨0, false, false⟩).replaced = false := by decide
example : ([ (1, Action.release), (2, .arm), (1, .release) ].foldl applyRequest
    ⟨1, true, false⟩).waiting = true := by decide

end ReplanObligations.Race
