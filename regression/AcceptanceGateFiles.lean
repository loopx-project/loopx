import Std

namespace AcceptanceGateFiles

-- Abstract each explicit file by its relative path and observed digest.
-- Equality here assumes faithful reads. It says nothing about unlisted imports
-- or a change restored between observations.
abbrev Pins := List (Nat × Nat)

structure State where
  revision : Nat
  pins : Pins
  passed : Bool

inductive Request where
  | propose (pins : Pins)
  | run (prior later final : Pins) (passed : Bool)

-- A proposal may create an Owner Gate but cannot approve it in this trace.
def step (s : State) : Request → State
  | .propose p =>
    if p = s.pins then {s with revision := s.revision + 1, pins := p}
    else {s with revision := s.revision + 1}
  | .run a b c result =>
    if a = s.pins ∧ b = s.pins ∧ c = s.pins then
      {s with revision := s.revision + 1, passed := result}
    else s

theorem retained (s : State) (r : Request) :
    (step s r).pins = s.pins ∧ s.revision ≤ (step s r).revision := by
  cases r <;> simp only [step] <;> split <;> simp_all

theorem history (s : State) (rs : List Request) :
    (rs.foldl step s).pins = s.pins ∧ s.revision ≤ (rs.foldl step s).revision := by
  induction rs generalizing s with
  | nil => exact ⟨rfl, Nat.le_refl _⟩
  | cons r rs ih =>
    obtain ⟨fixed, inc⟩ := retained s r
    obtain ⟨rest, bound⟩ := ih (step s r)
    exact ⟨rest.trans fixed, Nat.le_trans inc bound⟩

theorem drift (s : State) (a b c : Pins) (result : Bool)
    (h : a ≠ s.pins ∨ b ≠ s.pins ∨ c ≠ s.pins) : step s (.run a b c result) = s := by
  simp only [step]
  split
  · grind
  · rfl

def fixed : State := ⟨2, [(0, 10), (1, 20)], false⟩
example : (step fixed (.propose [])).pins = fixed.pins := by decide
example : (step fixed (.run [(0, 11), (1, 20)] fixed.pins fixed.pins true)).passed = false := by decide
example : (step fixed (.run fixed.pins [(0, 10), (1, 21)] fixed.pins true)).passed = false := by decide
example : (step fixed (.run fixed.pins fixed.pins fixed.pins true)).passed = true := by decide
example : (step fixed (.run fixed.pins fixed.pins [] true)).passed = false := by decide

-- Group observations by workspace. Interleaving is immaterial because both
-- arms use the same immutable declaration throughout the measurement.
structure Arm where
  samples : List (Pins × Pins)
  final : Pins

def matchesPins (p : Pins) (a : Arm) : Bool :=
  a.samples.all (fun s => s.1 == p && s.2 == p) && a.final == p

def canPublish (p : Pins) (candidate : Arm) (baseline : Option Arm) : Bool :=
  matchesPins p candidate && baseline.all (matchesPins p)

def Stable (p : Pins) (a : Arm) : Prop :=
  (∀ s ∈ a.samples, s.1 = p ∧ s.2 = p) ∧ a.final = p

theorem publish_iff (p : Pins) (c : Arm) (b : Option Arm) :
    canPublish p c b = true ↔ Stable p c ∧ ∀ a, b = some a → Stable p a := by
  cases b <;> simp [canPublish, matchesPins, Stable, List.all_eq_true]

example (p : Pins) : canPublish p ⟨[(p, p)], p⟩ none = true := by simp [publish_iff, Stable]
example : canPublish fixed.pins ⟨[(fixed.pins, fixed.pins)], fixed.pins⟩
    (some ⟨[(fixed.pins, []), (fixed.pins, fixed.pins)], fixed.pins⟩) = false := by decide

-- One operation and its already validated observation. Each list position
-- denotes one required leaf/workspace. A failed read supplies none.
-- CAS outcomes are inputs. This models neither physical storage nor an
-- atomic snapshot spanning workspace reads and the subsequent write.
structure Observation (α : Type) where
  declared : List Pins
  result : α

structure Attempt where
  fresh : Option (List Pins)
  cas : Bool

-- The log counts writes for this operation. Replay needs no fresh read.
def commit {α : Type} (o : Observation α) (log : List α) (a : Attempt) : List α :=
  if !log.isEmpty then log
  else if a.fresh == some o.declared && a.cas then o.result :: log else log

theorem replay {α : Type} (o : Observation α) (xs : List Attempt) :
    xs.foldl (commit o) [o.result] = [o.result] := by
  induction xs with
  | nil => rfl
  | cons a xs ih => exact ih

open Classical in
theorem exactly_once {α : Type} (o : Observation α) (xs : List Attempt) :
    xs.foldl (commit o) [] =
      if ∃ a ∈ xs, a.fresh = some o.declared ∧ a.cas = true then [o.result] else [] := by
  induction xs with
  | nil => simp
  | cons a xs ih =>
    by_cases h : a.fresh = some o.declared ∧ a.cas = true
    · have hit : commit o [] a = [o.result] := by simp [commit, h.1, h.2]
      rw [List.foldl_cons, hit, replay]
      simp [h]
    · have miss : commit o [] a = [] := by simp [commit, h]
      rw [List.foldl_cons, miss, ih]
      simp [h]

example : [⟨some [fixed.pins], false⟩, ⟨some [[]], true⟩].foldl
    (commit ⟨[fixed.pins], 1⟩) [] = [] := by decide
example : [⟨some [fixed.pins], true⟩, ⟨none, false⟩, ⟨some [fixed.pins], true⟩].foldl
    (commit ⟨[fixed.pins], 1⟩) [] = [1] := by decide

-- Abstract content identities only. Trust complete reads and CAS outcomes,
-- without assuming that workspace reads and storage writes are atomic.
structure Snapshot where
  -- Injectively number the tree contract and leaf together.
  subject : Nat
  revision : Nat
  candidate : Pins
  baseline : Option Pins
  deriving DecidableEq

def versions (s : Snapshot) : List Pins :=
  [(s.subject, s.revision)] :: s.candidate :: s.baseline.toList

def capture (s : Snapshot) (value : Nat) : Observation (Snapshot × Nat) :=
  ⟨versions s, (s, value)⟩

theorem other_version (s t : Snapshot) (value : Nat) (cas : Bool) (h : s ≠ t) :
    commit (capture s value) [] ⟨some (versions t), cas⟩ = [] := by
  have distinct : versions t ≠ versions s := by
    rcases s with ⟨i, r, c, _ | b⟩ <;> rcases t with ⟨j, q, d, _ | e⟩ <;>
      simp_all [versions] <;> grind
  simp [commit, capture, distinct]

-- Any prefix, then a matching successful CAS, then arbitrary rereads or
-- missing files. The log keeps the captured labels and value exactly once.
theorem original_receipt (s : Snapshot) (value : Nat) (before after : List Attempt) :
    (before ++ ⟨some (versions s), true⟩ :: after).foldl (commit (capture s value)) [] =
      [(s, value)] := by
  rw [exactly_once, if_pos]
  · rfl
  · exact ⟨⟨some (versions s), true⟩, by simp, rfl, rfl⟩

-- Even a retry presenting a different capture cannot relabel a stored result.
theorem no_relabel (s : Snapshot) (value : Nat)
    (retries : List (Observation (Snapshot × Nat) × Attempt)) :
    retries.foldl (fun log r => commit r.1 log r.2) [(s, value)] = [(s, value)] := by
  induction retries with
  | nil => rfl
  | cons r rs ih => exact ih

example : commit (capture ⟨1, 2, fixed.pins, some fixed.pins⟩ 3) []
    ⟨some (versions ⟨1, 2, fixed.pins, some []⟩), true⟩ = [] := by decide
example : commit (capture ⟨1, 2, fixed.pins, none⟩ 3) []
    ⟨some (versions ⟨1, 2, [], none⟩), true⟩ = [] := by decide
example : commit (capture ⟨1, 2, fixed.pins, none⟩ 3) []
    ⟨some (versions ⟨1, 3, fixed.pins, none⟩), true⟩ = [] := by decide

inductive Side where
  | candidate
  | baseline

def observed (side : Side) (s : Snapshot) : Pins :=
  match side with
  | .candidate => s.candidate
  | .baseline => s.baseline.getD []

-- First observation fixes each (side, path) binding for the whole batch.
def table (batch : List Snapshot) (side : Side) (path : Nat) : Option Nat :=
  (batch.flatMap (observed side)).lookup path

def coherent (batch : List Snapshot) : Bool :=
  [Side.candidate, Side.baseline].all fun side =>
    batch.all fun s => (observed side s).all fun pin =>
      table batch side pin.1 == some pin.2

theorem batch_unique (batch : List Snapshot) (ok : coherent batch = true)
    (side : Side) (s t : Snapshot) (hs : s ∈ batch) (ht : t ∈ batch)
    (path x y : Nat) (hx : (path, x) ∈ observed side s)
    (hy : (path, y) ∈ observed side t) : x = y := by
  simp only [coherent, List.all_eq_true, beq_iff_eq] at ok
  have entries := ok side (by cases side <;> simp)
  exact Option.some.inj ((entries s hs (path, x) hx).symm.trans (entries t ht (path, y) hy))

example : coherent [⟨1, 0, [(0, 10)], none⟩, ⟨2, 0, [(0, 11)], none⟩] = false := by decide
example : coherent [⟨1, 0, [], some [(0, 10)]⟩, ⟨2, 0, [], some [(0, 11)]⟩] = false := by decide

theorem separate_sides (path x y : Nat) :
    coherent [⟨1, 0, [(path, x)], none⟩, ⟨2, 0, [(path, x)], some [(path, y)]⟩] = true := by
  simp [coherent, table, observed]
-- An attempt compares its new observations with the captured versions and
-- checks those same observations for agreement. Batch order is canonical.
def recheck (captured fresh : List Snapshot) : Bool :=
  decide (captured = fresh) && coherent fresh

theorem conflicting_batch_never_admitted (captured : List Snapshot)
    (side : Side) (s t : Snapshot) (hs : s ∈ captured) (ht : t ∈ captured)
    (path x y : Nat) (hx : (path, x) ∈ observed side s)
    (hy : (path, y) ∈ observed side t) (different : x ≠ y)
    (attempts : List (List Snapshot)) :
    attempts.any (recheck captured) = false := by
  have blocked (fresh : List Snapshot) : recheck captured fresh = false := by
    by_cases h : captured = fresh
    · subst fresh
      have bad : coherent captured ≠ true := fun ok =>
        different (batch_unique captured ok side s t hs ht path x y hx hy)
      simp [recheck, bad]
    · simp [recheck, h]
  induction attempts with
  | nil => rfl
  | cons a _ ih => simp [blocked, ih]

-- One acceptance basis. Pairs are (gate, candidate). Valid passes include
-- retained evidence after verdict updates. Batch passes cover this run only.
abbrev Passes := List (Nat × Nat)
structure GateEdge where
  gate : Nat
  snapshot : Bool

def meetsM1 (metricSnapshot : Bool) (candidate : Nat) (deps : List GateEdge)
    (valid batch : Passes) : Bool :=
  deps.all fun e => valid.contains (e.gate, candidate) &&
    (!(metricSnapshot || e.snapshot) || batch.contains (e.gate, candidate))

theorem m1_iff (metricSnapshot : Bool) (candidate : Nat) (deps : List GateEdge)
    (valid batch : Passes) :
    meetsM1 metricSnapshot candidate deps valid batch = true ↔
      ∀ e ∈ deps, (e.gate, candidate) ∈ valid ∧
        (metricSnapshot = true ∨ e.snapshot = true → (e.gate, candidate) ∈ batch) := by
  simp [meetsM1]
  grind

theorem missing_batch (metricSnapshot : Bool) (candidate : Nat) (deps : List GateEdge)
    (valid batch : Passes) (e : GateEdge) (h : e ∈ deps)
    (required : metricSnapshot = true ∨ e.snapshot = true)
    (missing : (e.gate, candidate) ∉ batch) :
    meetsM1 metricSnapshot candidate deps valid batch = false := by
  apply Bool.eq_false_iff.mpr
  intro passed
  exact missing (((m1_iff _ _ _ _ _).mp passed e h).2 required)

example : meetsM1 true 2 [⟨1, false⟩] [(1, 2)] [] = false := by decide
example : meetsM1 false 2 [⟨1, true⟩] [(1, 2)] [(1, 3)] = false := by decide
example : meetsM1 false 2 [⟨1, false⟩] [(1, 2)] [] = true := by decide
example : meetsM1 true 2 [⟨1, false⟩] [] [(1, 2)] = false := by decide
example : meetsM1 true 2 [⟨1, true⟩] [(1, 2)] [(1, 2)] = true := by decide
-- One fixed acceptance basis. A version numbers the canonical map of
-- (workspace arm, input path) to content, independently of the tree revision.
-- Assume injective encoding of the alias and version pair.
abbrev Candidate := Nat × Nat

def versionKey (alias version : Nat) : Candidate := (alias, version)

def credited (alias version : Nat) (passes : List Candidate) :=
  passes.contains (versionKey alias version)

theorem peerVersionsCannotRestore (alias version : Nat) (passes : List Candidate)
    (others : List Nat) (different : ∀ v ∈ others, v ≠ version) :
    credited alias version (others.map (versionKey alias) ++ passes) =
      credited alias version passes := by
  induction others with
  | nil => rfl
  | cons v vs ih =>
    have ne := different v (by simp)
    have tail := ih (fun w hw => different w (by simp [hw]))
    simp [credited, versionKey, Ne.symm ne] at tail ⊢
    exact tail

example : credited 1 10 [versionKey 1 20] = false := by decide
example : credited 1 10 [versionKey 2 10] = false := by decide
example : credited 1 10 [versionKey 1 20, versionKey 1 10] = true := by decide
end AcceptanceGateFiles
