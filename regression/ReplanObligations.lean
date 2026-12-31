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

namespace ReplanObligations.Combined
open ReplanObligations

-- One Goal under all three pressures. A higher bar is a stricter acceptance
-- check. A candidate may raise it freely. Lowering it needs an owner approval,
-- the gate analogue of a discharge. Recovery replays journalled requests at
-- their old versions, then arms new obligations at the recovered head.
structure World where
  plan : Plan
  bar : Nat

inductive Event where
  | revise (request : Nat × Edit)
  | arm (edge : Edge)
  | candidate (bar : Nat) (approved : Bool)
  | recover (replayed : List (Nat × Edit)) (fresh : List Edge)

-- A new obligation is armed at the head the caller just read.
def armAt (s : Plan) (e : Edge) : Plan := step s (s.version, .requireWait e)

def next (w : World) : Event → World
  | .revise r => { w with plan := step w.plan r }
  | .arm e => { w with plan := armAt w.plan e }
  | .candidate b ok => { w with bar := if w.bar ≤ b || ok then b else w.bar }
  | .recover rs fs => { w with plan := fs.foldl armAt (rs.foldl step w.plan) }

def requests : Event → List (Nat × Edit)
  | .revise r => [r]
  | .arm _ => []
  | .candidate .. => []
  | .recover rs _ => rs

def fresh : Event → List Edge
  | .arm e => [e]
  | .recover _ fs => fs
  | _ => []

def waits (rs : List (Nat × Edit)) : List Edge := rs.filterMap fun
  | (_, .requireWait e) => some e
  | _ => none

def proposed (ev : Event) : List Edge := waits (requests ev) ++ fresh ev

def approves : Event → Bool
  | .candidate _ ok => ok
  | _ => false

-- The independent law for an observed final world. Nothing is lost without a
-- named discharge, nothing appears without a proposal, revisions never run
-- backwards and the bar stays unless the owner approved a candidate change.
def qualifies (w : World) (evs : List Event) (t : World) : Bool :=
  w.plan.version ≤ t.plan.version &&
  (evs.any approves || w.bar ≤ t.bar) &&
  (w.plan.pending ++ evs.flatMap fresh).all (fun e =>
    (evs.flatMap requests).any (discharged ·.2 e) || t.plan.pending.contains e) &&
  t.plan.pending.all (fun e => (w.plan.pending ++ evs.flatMap proposed).contains e)

-- The law names discharges but cannot tell an accepted one from a stale retry.
-- Parity with the model fold supplies that, up to ordering.
def same (a b : World) : Bool :=
  a.plan.version == b.plan.version && a.bar == b.bar &&
  a.plan.pending.all b.plan.pending.contains && b.plan.pending.all a.plan.pending.contains

theorem armAdds (s : Plan) (f : Edge) : f ∈ (armAt s f).pending := by
  simp [armAt, step, revise, guard]

theorem armKept (s : Plan) (e f : Edge) (live : e ∈ s.pending) : e ∈ (armAt s f).pending := by
  simp [armAt, step, revise, guard, live]

theorem armsKeep (fs : List Edge) (s : Plan) :
    (∀ e ∈ s.pending, e ∈ (fs.foldl armAt s).pending) ∧
    (∀ f ∈ fs, f ∈ (fs.foldl armAt s).pending) := by
  induction fs generalizing s with
  | nil => simp
  | cons f fs ih =>
    obtain ⟨old, new⟩ := ih (armAt s f)
    refine ⟨fun e h => old e (armKept s e f h), fun g h => ?_⟩
    rcases List.mem_cons.mp h with rfl | tail
    · exact old _ (armAdds s _)
    · exact new g tail

theorem armsVersion (fs : List Edge) (s : Plan) :
    s.version ≤ (fs.foldl armAt s).version := by
  induction fs generalizing s with
  | nil => exact Nat.le_refl _
  | cons f fs ih =>
    apply Nat.le_trans _ (ih (armAt s f))
    unfold armAt step
    cases h : revise s s.version (.requireWait f) with
    | none => exact Nat.le_refl _
    | some t => simp [(advances h).2]

theorem armsOrigin (fs : List Edge) (s : Plan) (e : Edge)
    (h : e ∈ (fs.foldl armAt s).pending) : e ∈ s.pending ∨ e ∈ fs := by
  induction fs generalizing s with
  | nil => exact Or.inl h
  | cons f fs ih =>
    rcases ih (armAt s f) h with m | m
    · simp [armAt, step, revise, guard] at m
      rcases m with rfl | m
      · simp
      · exact Or.inl m
    · exact Or.inr (List.mem_cons_of_mem f m)

theorem reviseOrigin {s t : Plan} {v : Nat} {op : Edit} {e : Edge}
    (h : revise s v op = some t) (m : e ∈ t.pending) : e ∈ s.pending ∨ op = .requireWait e := by
  obtain ⟨rfl, _⟩ := advances h
  cases op <;> simp [revise, guard] at h
  all_goals try split at h <;> simp [failure] at h
  all_goals subst t; simp_all
  exact m.symm.imp id Eq.symm

theorem stepOrigin (s : Plan) (r : Nat × Edit) (e : Edge) (h : e ∈ (step s r).pending) :
    e ∈ s.pending ∨ r.2 = .requireWait e := by
  unfold step at h
  cases hr : revise s r.1 r.2 with
  | none => simp [hr] at h; exact Or.inl h
  | some t => exact reviseOrigin hr (by simpa [hr] using h)

theorem stepsOrigin (rs : List (Nat × Edit)) (s : Plan) (e : Edge)
    (h : e ∈ (rs.foldl step s).pending) : e ∈ s.pending ∨ e ∈ waits rs := by
  induction rs generalizing s with
  | nil => exact Or.inl h
  | cons r rs ih =>
    rcases ih (step s r) h with m | m
    · rcases stepOrigin s r e m with m | m
      · exact Or.inl m
      · obtain ⟨v, op⟩ := r
        subst m
        simp [waits]
    · simp only [waits, List.filterMap_cons] at m ⊢
      split <;> simp_all

theorem nextOrigin (w : World) (ev : Event) (e : Edge) (h : e ∈ (next w ev).plan.pending) :
    e ∈ w.plan.pending ∨ e ∈ proposed ev := by
  cases ev with
  | revise r =>
    rcases stepOrigin w.plan r e h with m | m
    · exact Or.inl m
    · obtain ⟨v, op⟩ := r
      subst m
      simp [proposed, requests, waits, fresh]
  | arm f =>
    rcases armsOrigin [f] w.plan e h with m | m
    · exact Or.inl m
    · simp [proposed, requests, waits, fresh, List.mem_singleton.mp m]
  | candidate b ok => exact Or.inl h
  | recover rs fs =>
    rcases armsOrigin fs _ e h with m | m
    · rcases stepsOrigin rs _ e m with m | m
      · exact Or.inl m
      · simp [proposed, requests, fresh, m]
    · simp [proposed, requests, fresh, m]

theorem nextKeeps (w : World) (ev : Event) (e : Edge) (m : e ∈ w.plan.pending ++ fresh ev) :
    (∃ r ∈ requests ev, discharged r.2 e = true) ∨ e ∈ (next w ev).plan.pending := by
  cases ev with
  | revise r =>
    simp only [fresh, List.append_nil] at m
    by_cases d : discharged r.2 e = true
    · exact Or.inl ⟨r, by simp [requests], d⟩
    · exact Or.inr (by
        have := (history w.plan [r] e m (by simpa using d)).2
        simpa [next] using this)
  | arm f =>
    right
    rcases List.mem_append.mp m with live | new
    · exact armKept w.plan e f live
    · simp only [fresh, List.mem_singleton] at new
      subst new
      exact armAdds w.plan e
  | candidate b ok => exact Or.inr (by simpa [fresh, next] using m)
  | recover rs fs =>
    by_cases d : ∃ r ∈ rs, discharged r.2 e = true
    · exact Or.inl d
    · right
      simp only [not_exists, not_and, Bool.not_eq_true] at d
      simp only [next]
      rcases List.mem_append.mp m with live | new
      · exact (armsKeep fs _).1 e (history w.plan rs e live d).2
      · exact (armsKeep fs _).2 e (by simpa [fresh] using new)

theorem versionGrows (w : World) (evs : List Event) :
    w.plan.version ≤ (evs.foldl next w).plan.version := by
  induction evs generalizing w with
  | nil => exact Nat.le_refl _
  | cons ev rest ih =>
    apply Nat.le_trans _ (ih (next w ev))
    cases ev with
    | revise r => exact (versionBound w.plan [r])
    | arm f => exact armsVersion [f] w.plan
    | candidate b ok => exact Nat.le_refl _
    | recover rs fs => exact Nat.le_trans (versionBound w.plan rs) (armsVersion fs _)

theorem barHeld (w : World) (evs : List Event) :
    evs.any approves = true ∨ w.bar ≤ (evs.foldl next w).bar := by
  induction evs generalizing w with
  | nil => exact Or.inr (Nat.le_refl _)
  | cons ev rest ih =>
    rcases ih (next w ev) with later | later
    · simp [later]
    · by_cases ok : approves ev = true
      · simp [ok]
      · right
        refine Nat.le_trans ?_ later
        cases ev <;> simp_all [approves, next]
        split <;> simp_all

theorem kept (w : World) (evs : List Event) (e : Edge)
    (m : e ∈ w.plan.pending ++ evs.flatMap fresh) :
    (∃ r ∈ evs.flatMap requests, discharged r.2 e = true) ∨ e ∈ (evs.foldl next w).plan.pending := by
  induction evs generalizing w with
  | nil => exact Or.inr (by simpa using m)
  | cons ev rest ih =>
    simp only [List.flatMap_cons, List.foldl_cons]
    by_cases first : e ∈ w.plan.pending ++ fresh ev
    · rcases nextKeeps w ev e first with ⟨r, mem, d⟩ | live
      · exact Or.inl ⟨r, List.mem_append_left _ mem, d⟩
      · rcases ih (next w ev) (List.mem_append_left _ live) with ⟨r, mem, d⟩ | done
        · exact Or.inl ⟨r, List.mem_append_right _ mem, d⟩
        · exact Or.inr done
    · have later : e ∈ rest.flatMap fresh := by
        simp only [List.flatMap_cons, List.mem_append] at m first
        rcases m with a | b | c
        · exact absurd (Or.inl a) first
        · exact absurd (Or.inr b) first
        · exact c
      rcases ih (next w ev) (List.mem_append_right _ later) with ⟨r, mem, d⟩ | done
      · exact Or.inl ⟨r, List.mem_append_right _ mem, d⟩
      · exact Or.inr done

theorem invented (w : World) (evs : List Event) (e : Edge)
    (m : e ∈ (evs.foldl next w).plan.pending) :
    e ∈ w.plan.pending ++ evs.flatMap proposed := by
  induction evs generalizing w with
  | nil => simpa using m
  | cons ev rest ih =>
    have later := ih (next w ev) (by simpa using m)
    simp only [List.flatMap_cons, List.mem_append] at later ⊢
    rcases later with live | new
    · rcases nextOrigin w ev e live with old | now
      · exact Or.inl old
      · exact Or.inr (Or.inl now)
    · exact Or.inr (Or.inr new)

theorem sound (w : World) (evs : List Event) : qualifies w evs (evs.foldl next w) = true := by
  simp only [qualifies, Bool.and_eq_true, decide_eq_true_eq, List.all_eq_true, List.any_eq_true,
    List.contains_iff_mem, Bool.or_eq_true]
  refine ⟨⟨⟨versionGrows w evs, ?_⟩, ?_⟩, ?_⟩
  · rcases barHeld w evs with h | h
    · exact Or.inl (by simpa using h)
    · exact Or.inr h
  · intro e m
    rcases kept w evs e m with ⟨r, mem, d⟩ | live
    · exact Or.inl ⟨r, mem, d⟩
    · exact Or.inr live
  · exact fun e m => by simpa using invented w evs e m

-- A recovery that forgets its new edge, a revision that drops a live edge and
-- an unapproved lower bar all fail. The honest fold passes.
def seed : World := ⟨⟨1, [(1, 0)]⟩, 5⟩
def trace : List Event :=
  [.candidate 7 false, .recover [(1, .requireWait (3, 0))] [(2, 0)], .candidate 3 false]
example : qualifies seed trace (trace.foldl next seed) = true := by decide
example : qualifies seed [.recover [] [(2, 0)]] ⟨⟨2, [(1, 0)]⟩, 5⟩ = false := by decide
example : qualifies seed [.recover [] [(2, 0)]] ⟨⟨2, [(2, 0)]⟩, 5⟩ = false := by decide
example : qualifies seed [.candidate 3 false] ⟨⟨1, [(1, 0)]⟩, 3⟩ = false := by decide
example : qualifies seed [.revise (1, .release (1, 0))] ⟨⟨2, []⟩, 5⟩ = true := by decide
example : qualifies seed [.arm (2, 0), .candidate 3 false] ⟨⟨2, [(2, 0)]⟩, 5⟩ = false := by decide
example : same ⟨⟨1, []⟩, 5⟩ ([.revise (0, .release (1, 0))].foldl next seed) = false := by decide

end ReplanObligations.Combined
