import Std

namespace DebitClaims

-- One scoped spend effect. Each physical claim carries a bit recording
-- whether it has a transaction. Legacy-only lookup keeps the last match.
structure State where
  count : Nat := 0
  bound : Bool := false

def add (s : State) (transaction : Bool) : State :=
  ⟨s.count + 1, s.bound || transaction⟩

def ambiguous (s : State) : Bool := s.bound && s.count > 1

theorem scan (rows : List Bool) (s : State) :
    (rows.foldl add s).count = s.count + rows.length ∧
    ((rows.foldl add s).bound ↔ s.bound ∨ true ∈ rows) := by
  induction rows generalizing s with
  | nil => simp
  | cons a rest ih =>
    simp only [List.foldl_cons]
    have h := ih (add s a)
    simp [add] at *
    constructor
    · omega
    · grind

theorem unique (rows : List Bool) (typed : true ∈ rows)
    (accepted : ambiguous (rows.foldl add {}) = false) : rows.length = 1 := by
  have h := scan rows {}
  have nonempty : rows ≠ [] := by intro e; simp [e] at typed
  have positive : rows.length ≠ 0 := by simpa using nonempty
  simp [ambiguous, h.1, h.2.mpr (.inr typed)] at accepted
  omega

theorem sticky (rows suffix : List Bool)
    (rejected : ambiguous (rows.foldl add {}) = true) :
    ambiguous ((rows ++ suffix).foldl add {}) = true := by
  rw [List.foldl_append]
  have h := scan suffix (rows.foldl add {})
  simp only [ambiguous, Bool.and_eq_true, decide_eq_true_eq] at *
  exact ⟨h.2.mpr (.inl rejected.1), by omega⟩

end DebitClaims

namespace DebitClaims.Writer

-- One transaction and one scoped index. A cut before a complete line
-- (including a validated, repairable partial suffix) has zero whole rows.
-- Only the lock owner can inspect, append, or finalize. Losing the lock
-- discards all volatile observations. A complete line survives process exit.
structure Store where
  rows : Nat := 0
  owner : Option Nat := none
  absent : Bool := false
  committed : Bool := false

inductive Step where
  | acquire | inspect | append | finalize | release
  deriving DecidableEq

def step (s : Store) (event : Nat × Step) : Store :=
  let (pid, op) := event
  if op = .acquire then
    if s.owner = none then {s with owner := some pid, absent := false} else s
  else if s.owner ≠ some pid then s
  else match op with
    | .inspect => {s with absent := s.rows == 0}
    | .append => if s.absent then {s with rows := s.rows + 1, absent := false} else s
    | .finalize => if s.rows = 1 then {s with committed := true} else s
    | .release => {s with owner := none, absent := false}
    | .acquire => s

def Safe (s : Store) : Prop :=
  s.rows ≤ 1 ∧ (s.absent → s.rows = 0) ∧ (s.committed → s.rows = 1)

theorem preserve (s : Store) (event : Nat × Step) (h : Safe s) :
    Safe (step s event) := by
  obtain ⟨p, op⟩ := event
  cases op <;> simp [step, Safe] at * <;> grind

theorem schedules (events : List (Nat × Step)) (s : Store) (h : Safe s) :
    Safe (events.foldl step s) := by
  induction events generalizing s with
  | nil => exact h
  | cons e es ih => exact ih _ (preserve s e h)

-- Count actual append transitions, so a duplicate cannot be hidden by
-- reporting just the last visible row.
def writes (s : Store) : List (Nat × Step) → Nat
  | [] => 0
  | e :: rest =>
    (if e.2 = .append ∧ s.owner = some e.1 ∧ s.absent then 1 else 0) +
      writes (step s e) rest

theorem conservation (s : Store) (events : List (Nat × Step)) :
    s.rows + writes s events = (events.foldl step s).rows := by
  induction events generalizing s with
  | nil => simp [writes]
  | cons e es ih =>
    simp only [writes, List.foldl_cons]
    rw [← ih (step s e), ← Nat.add_assoc]
    obtain ⟨p, op⟩ := e
    cases op <;> simp [step] <;> grind

theorem atMostOnce (events : List (Nat × Step)) (s : Store) (h : Safe s) :
    s.rows + writes s events ≤ 1 := by
  rw [conservation]
  exact (schedules events s h).1

def retry (pid : Nat) : List (Nat × Step) :=
  [.acquire, .inspect, .append, .finalize, .release].map (pid, ·)

theorem recovery (s : Store) (h : Safe s) (free : s.owner = none) (pid : Nat) :
    let result := (retry pid).foldl step s
    result.rows = 1 ∧ result.committed ∧ result.owner = none := by
  have cases' : s.rows = 0 ∨ s.rows = 1 := by unfold Safe at h; omega
  rcases cases' with hz | ho <;> simp [retry, step, *]

end DebitClaims.Writer
