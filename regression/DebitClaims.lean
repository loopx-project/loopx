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

namespace DebitClaims.Amount

-- A physical row can be unique and still state the wrong quantity. The
-- ledger reads one slot count per row: any whole number, with a negative
-- count clamped to zero, or an opaque value that is not a count at all.
inductive Raw where
  | whole (n : Int)
  | opaque
  deriving DecidableEq

def read : Raw → Option Nat
  | .whole n => some n.toNat
  | .opaque => none

-- An unreadable row is reported, never folded into a zero spend.
structure Ledger where
  spent : Nat := 0
  unreadable : Nat := 0
  deriving DecidableEq

def observe (l : Ledger) (r : Raw) : Ledger :=
  match read r with
  | some a => {l with spent := l.spent + a}
  | none => {l with unreadable := l.unreadable + 1}

def known (rows : List Raw) : Nat := (rows.filterMap read).sum
def lost (rows : List Raw) : Nat := (rows.filter fun r => (read r).isNone).length

theorem scan (rows : List Raw) (l : Ledger) :
    (rows.foldl observe l).spent = l.spent + known rows ∧
    (rows.foldl observe l).unreadable = l.unreadable + lost rows := by
  induction rows generalizing l with
  | nil => simp [known, lost]
  | cons r rest ih =>
    obtain ⟨h1, h2⟩ := ih (observe l r)
    simp only [List.foldl_cons]
    rcases hr : read r with _ | a <;>
      simp_all [observe, known, lost] <;> omega

theorem unreadableReported (rows : List Raw) (r : Raw) (bad : read r = none) (h : r ∈ rows) :
    0 < (rows.foldl observe {}).unreadable := by
  have := (scan rows {}).2
  have : 0 < lost rows := by
    unfold lost
    apply List.length_pos_of_mem (a := r)
    simp [h, bad]
  omega

-- A clean ledger means every row stated a count, so the spend is the sum of
-- exactly those counts.
theorem cleanStatesEvery (rows : List Raw) (clean : (rows.foldl observe {}).unreadable = 0)
    (r : Raw) (h : r ∈ rows) : (read r).isSome = true := by
  cases hr : read r with
  | some _ => rfl
  | none => have := unreadableReported rows r hr h; omega

-- The recorded commit adds the stated amount to the prior spend.
def Commits (before after slots : Nat) (row : Raw) : Prop :=
  after = before + slots ∧ read row = some slots

theorem commitDelta (prior : List Raw) (row : Raw) (before after slots : Nat)
    (hb : (prior.foldl observe {}).spent = before) (c : Commits before after slots row) :
    ((prior ++ [row]).foldl observe {}).spent = after := by
  rw [List.foldl_append]
  simp [observe, c.2, hb, c.1]

-- A row written for a positive integer amount is read back as that amount.
theorem writerRow (n : Nat) : read (.whole n) = some n := by simp [read]

-- Cardinality does not fix the amount: both histories hold one row.
example : ([Raw.whole 1].foldl observe {}).spent ≠ ([Raw.whole 2].foldl observe {}).spent := by decide
-- A clamped negative and an unreadable value both fail to establish a count.
example : read (.whole (-3)) = some 0 := by decide
example : read .opaque = none := by decide
-- A second physical row with the same amount doubles the spend.
example : ([Raw.whole 1, .whole 1].foldl observe {}).spent = 2 := by decide
example : ([Raw.opaque].foldl observe {}) = ⟨0, 1⟩ := by decide

end DebitClaims.Amount
