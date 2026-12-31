import Std

namespace IndexSync

-- A single visible row under the index lock. Track successful syncs only.
-- Each retry starts with no evidence, even when a receipt is visible.
structure Evidence where
  data : Bool := false
  entry : Bool := false
  receipt : Bool := false

inductive Event where
  | file | directory | commit | receipt | ack | retry

def step (s : Evidence) : Event → Evidence
  | .file => { s with data := true }
  | .directory => { s with entry := true }
  | .receipt => { s with receipt := true }
  | .retry => {}
  | _ => s

def check (s : Evidence) : List Event → Bool
  | [] => true
  | e :: es =>
    (match e with
     | .directory => s.data
     | .commit | .receipt => s.data && s.entry
     | .ack => s.data && s.entry && s.receipt
     | _ => true) && check (step s e) es

-- Idealized fault model: a successful sync persists the corresponding
-- component. Anything not synced may independently disappear at a crash.
def afterCrash (s retained : Evidence) : Bool :=
  (s.data || retained.data) && (s.entry || retained.entry) &&
    (s.receipt || retained.receipt)

theorem everyAck (before after : List Event) (s retained : Evidence)
    (ok : check s (before ++ .ack :: after) = true) :
    afterCrash (before.foldl step s) retained = true := by
  induction before generalizing s with
  | nil => simp [check, afterCrash] at *; grind
  | cons e es ih =>
    simp only [List.cons_append, check, Bool.and_eq_true] at ok
    exact ih _ ok.2

theorem everyCommit (before after : List Event) (s : Evidence)
    (ok : check s (before ++ .commit :: after) = true) :
    let atCommit := before.foldl step s
    atCommit.data = true ∧ atCommit.entry = true := by
  induction before generalizing s with
  | nil => simp [check] at *; grind
  | cons e es ih =>
    simp only [List.cons_append, check, Bool.and_eq_true] at ok
    exact ih _ ok.2

example : check {} [.directory, .file, .receipt, .ack] = false := by decide
example : check {} [.file, .receipt, .directory, .ack] = false := by decide
example : check {} [.file, .commit, .receipt, .ack] = false := by decide
example : check {} [.file, .directory, .retry, .commit] = false := by decide
example : check {} [.file, .directory, .commit, .retry, .file, .directory, .ack] = false := by decide

end IndexSync

namespace IndexedPublication

-- One exact indexed debit. Rename may be lost until the directory sync.
-- A crash can also interrupt the gap between sync and the separate log lock.
structure State where
  visible : Bool := false
  durable : Bool := false
  evidence : Bool := false
  rows : Nat := 0
  deriving DecidableEq

inductive Op where
  | rename (verified : Bool)
  | sync
  | publish
  | crash (keepRename : Bool)

def step (s : State) : Op → State
  | .rename ok => {s with visible := s.visible || ok}
  | .sync => {s with durable := s.visible, evidence := s.visible}
  | .publish => if s.evidence && s.rows == 0 then {s with rows := s.rows + 1} else s
  | .crash keep => {s with visible := s.durable || (s.visible && keep), evidence := false}

def safe (s : State) : Prop :=
  (s.durable → s.visible) ∧ (s.evidence → s.durable) ∧
  s.rows ≤ 1 ∧ (s.rows = 1 → s.durable)

theorem schedules (ops : List Op) (s : State) (h : safe s) : safe (ops.foldl step s) := by
  induction ops generalizing s with
  | nil => exact h
  | cons op rest ih =>
    apply ih
    cases op <;> simp [step, safe] at * <;> grind

theorem recover (ops : List Op) :
    let s := (ops ++ [Op.rename true, Op.sync, Op.publish]).foldl step {}
    s.rows = 1 ∧ s.durable = true := by
  have h := schedules ops {} (by simp [safe])
  rw [List.foldl_append]
  simp [safe, step] at *
  grind

-- Publishing from the index alone admits the pre-fix observation.
example : ¬safe {rows := 1} := by simp [safe]

end IndexedPublication

namespace SpendProbe

-- One coherent observation for the requested Turn after successful writeback.
-- A failed read is not evidence that either artifact is missing.
def absent (ordinary sameTurn complete indexed receipt : Bool) : Bool :=
  ordinary && sameTurn && complete && !(indexed || receipt)

theorem confirmedOnly (o same complete row receipt : Bool) :
    absent o same complete row receipt = true ↔
      o ∧ same ∧ complete ∧ ¬row ∧ ¬receipt := by
  simp [absent, and_assoc]

-- A receipt alone must not be interpreted as permission to spend again.
example : absent true true true false true = false := by decide
example : absent true true false false false = false := by decide
example : absent true false true false false = false := by decide

end SpendProbe
