-- A single frozen handoff with no superseding folds. Eligibility for
-- SessionStart(compact) is distinct from a verified read baseline.
namespace HandoffReset

structure State where
  epoch : Nat
  target : Option Nat
  baseline : Bool
  prior : Bool

def waiting (s : State) : Bool := !s.prior && s.target == some s.epoch

-- A reset either preserves the transport binding or ends the session.
def reset (s : State) (sameBinding : Bool) : State :=
  ⟨s.epoch + 1, if sameBinding && waiting s then some (s.epoch + 1) else none, false, false⟩

theorem reset_rule (s : State) (sameBinding : Bool) :
    (reset s sameBinding).baseline = false ∧
    waiting (reset s sameBinding) = (sameBinding && waiting s) := by
  unfold reset
  cases sameBinding <;> cases h : waiting s <;> simp [waiting]

inductive Event where
  | retry
  | verifiedRead
  | acknowledge
  | clear

-- Acknowledgement consumes a pending handoff. The trace accounts for
-- delivery decisions, not the durability of host writes across crashes.
def step (s : State) : Event → State
  | .retry => reset s true
  | .verifiedRead => {s with baseline := true}
  | .acknowledge => {s with target := none}
  | .clear => reset s false

def issued (s : State) : Event → Nat
  | .acknowledge => (waiting s).toNat
  | _ => 0

def outstanding (s : State) : List Event → Nat
  | [] => (waiting s).toNat
  | e :: es => issued s e + outstanding (step s e) es

theorem conservation (es : List Event) (s : State) :
    outstanding s es ≤ (waiting s).toNat ∧
    (Event.clear ∉ es → outstanding s es = (waiting s).toNat) := by
  induction es generalizing s with
  | nil => simp [outstanding]
  | cons e es ih =>
    obtain ⟨bound, exactIfLive⟩ := ih (step s e)
    have one : issued s e + (waiting (step s e)).toNat ≤ (waiting s).toNat ∧
        (e ≠ .clear → issued s e + (waiting (step s e)).toNat = (waiting s).toNat) := by
      cases e with
      | retry => simp [issued, step, (reset_rule s true).2]
      | clear => simp [issued, step, (reset_rule s false).2]
      | verifiedRead | acknowledge => simp [issued, step, waiting]
    rw [outstanding]
    constructor
    · omega
    · intro live
      simp at live
      rw [exactIfLive live.2, one.2 (Ne.symm live.1)]

-- Abstract IDs stand for (replay key, completion receipt, turn). The two
-- inputs are ordered and unique within each journal. Covered includes older
-- cap evictions and must never resurrect them as fresh live work.
def reconcile (staged live prior covered : List Nat) : List Nat :=
  staged.filter (fun t => !prior.contains t) ++
    live.filter (fun t => !(prior.contains t || staged.contains t || covered.contains t))

def present (rows : List Nat) := rows.drop (rows.length - 4)

theorem eligible (staged live prior covered : List Nat) (t : Nat) :
    t ∈ reconcile staged live prior covered ↔
      t ∉ prior ∧ (t ∈ staged ∨ (t ∈ live ∧ t ∉ covered)) := by
  simp [reconcile]
  grind

theorem unique (staged live prior covered : List Nat)
    (s : staged.Nodup) (l : live.Nodup) :
    (reconcile staged live prior covered).Nodup := by
  refine List.nodup_append.mpr ⟨s.sublist List.filter_sublist, l.sublist List.filter_sublist, ?_⟩
  intro a ha b hb eq
  subst b
  simp at ha hb
  grind

theorem bounded_delivery (staged live prior covered : List Nat)
    (s : staged.Nodup) (l : live.Nodup) :
    let rows := reconcile staged live prior covered
    (present rows).Nodup ∧ (present rows).length ≤ 4 ∧
      (∀ t ∈ present rows, t ∉ prior) ∧ (rows.length ≤ 4 → present rows = rows) := by
  dsimp
  refine ⟨(unique staged live prior covered s l).sublist (List.drop_sublist _ _), ?_, ?_, ?_⟩
  · simp [present]; omega
  · intro t h
    exact ((eligible _ _ _ _ t).mp (List.mem_of_mem_drop h)).1
  · intro h
    simp [present, Nat.sub_eq_zero_of_le h]

-- An id denotes an entire fact, including its last character. This is about
-- the presentation of one retained receipt, never a discharge of its Todos.
inductive Disclosure where
  | whole (facts : List Nat)
  | omitted (count : Nat)
  deriving DecidableEq

def faithful (original : List Nat) (shown : Disclosure) : Prop :=
  shown = .whole original ∨ shown = .omitted original.length

def rebudget : Disclosure → Bool → Disclosure
  | .whole facts, fits => if fits then .whole facts else .omitted facts.length
  | .omitted n, _ => .omitted n

theorem repeatedReset (facts : List Nat) (budgets : List Bool) (d : Disclosure)
    (h : faithful facts d) : faithful facts (budgets.foldl rebudget d) := by
  induction budgets generalizing d with
  | nil => exact h
  | cons fits _ ih =>
    apply ih
    rcases h with rfl | rfl <;> cases fits <;> simp [faithful, rebudget]

end HandoffReset
