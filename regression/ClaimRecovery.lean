import Std

namespace ClaimRecovery

-- One shared OS-backed coordination slot serializes dead-claim retirement
-- across cooperating TypeScript and Python writers.
inductive Marker where
  | free | dead | live
  deriving DecidableEq

structure State where
  marker : Marker := .dead
  guard : Option Nat := none
  checked : Nat → Bool := fun _ => false
  lost : Bool := false

inductive Event where
  | check (pid : Nat)
  | unlink (pid : Nat)
  | stop (pid : Nat)
  | publish
  | ownerExit

def dropGuard (s : State) (p : Nat) : State :=
  {s with guard := if s.guard = some p then none else s.guard,
          checked := fun q => if q = p then false else s.checked q}

def step (serialized : Bool) (s : State) : Event → State
  | .check p =>
    if s.marker = .dead ∧ (serialized = false ∨ s.guard = none) then
      {s with guard := some p, checked := fun q => q == p || s.checked q}
    else s
  | .unlink p =>
    if s.checked p then
      {dropGuard s p with marker := .free, lost := s.lost || s.marker == .live}
    else s
  | .stop p => dropGuard s p
  | .publish => if s.marker = .free then {s with marker := .live} else s
  | .ownerExit => if s.marker = .live then {s with marker := .dead} else s

def race : List Event := [.check 1, .check 2, .unlink 2, .publish, .unlink 1]
example : (race.foldl (step false) {}).lost = true := by decide
example : (race.foldl (step true) {}).lost = false := by decide

def Safe (s : State) : Prop :=
  s.lost = false ∧ ∀ p, s.checked p → s.guard = some p ∧ s.marker = .dead

theorem preserves (s : State) (e : Event) (h : Safe s) : Safe (step true s e) := by
  cases e <;> simp only [step] <;> try split
  all_goals simp [Safe, dropGuard] at * <;> grind

theorem schedules (s : State) (es : List Event) (h : Safe s) :
    Safe (es.foldl (step true) s) := by
  induction es generalizing s with
  | nil => exact h
  | cons e es ih => exact ih _ (preserves s e h)

theorem noLiveRemoval (es : List Event) : (es.foldl (step true) {}).lost = false :=
  (schedules {} es (by simp [Safe])).1

-- Undrained legacy cleaners make vacant paths observationally indistinguishable
-- from delayed unlinks; safe cutover therefore drains legacy writers first.
def visible (s : State) := (s.marker, s.guard)
def quiet := ([Event.check 2, .unlink 2].foldl (step false) {})
def delayed := ([Event.check 1, .check 2, .unlink 2].foldl (step false) {})

theorem indistinguishable (grant : Marker × Option Nat → Bool)
    (available : grant (visible quiet) = true) :
    let admitted := if grant (visible delayed) then step true delayed .publish else delayed
    (step false admitted (.unlink 1)).lost = true := by
  have same : visible delayed = visible quiet := rfl
  rw [same, available]
  rfl

-- Persistent monotonic generations reject displaced claims even on token/inode reuse.
structure Claim where
  target : Nat
  token : Nat
  generation : Nat
  deriving DecidableEq

def permits (held : Claim) (marker : Option (Nat × Nat)) (claim : Option Claim) : Bool :=
  decide (marker = some (held.target, held.token) ∧ claim = some held)

theorem displaced (held : Claim) (marker : Option (Nat × Nat)) (current : Option Claim)
    (replaced : current ≠ some held) : permits held marker current = false := by
  simp [permits, replaced]

theorem retained (held : Claim) :
    permits held (some (held.target, held.token)) (some held) = true := by
  simp [permits]

example : permits ⟨1, 5, 2⟩ (some (1, 5)) (some ⟨1, 5, 3⟩) = false := by decide
example : permits ⟨1, 5, 2⟩ (some (1, 5)) none = false := by decide
example : permits ⟨1, 5, 2⟩ (some (2, 5)) (some ⟨1, 5, 2⟩) = false := by decide

end ClaimRecovery
