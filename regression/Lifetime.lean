import Std

namespace Lifetime

-- One stable Goal alias. Serial order is storage commit order. Stop/resume
-- changes admission, not the lifetime of historical rows. A ticket models
-- a previously admitted operation, never fresh authority.
structure Store where
  lifetime : Nat := 0
  present : Bool := true
  rows : List (Nat × Nat) := []
  deriving DecidableEq

inductive Command where
  | delete | create | crash
  | commit (ticket key : Nat)
  deriving Repr

def run (s : Store) : Command → Store
  | .delete => if s.present then {s with lifetime := s.lifetime + 1, present := false} else s
  | .create => {s with present := true}
  | .crash => s
  | .commit ticket key =>
    if s.present && ticket == s.lifetime && !s.rows.contains (ticket, key)
    then {s with rows := (ticket, key) :: s.rows} else s

def visible (s : Store) : List (Nat × Nat) :=
  s.rows.filter fun row => s.present && row.1 == s.lifetime

theorem monotone (s : Store) (ops : List Command) :
    s.lifetime ≤ (ops.foldl run s).lifetime := by
  induction ops generalizing s with
  | nil => exact Nat.le_refl _
  | cons op _ ih =>
    have step : s.lifetime ≤ (run s op).lifetime := by
      cases op <;> simp [run] <;> split <;> simp
    exact Nat.le_trans step (ih _)

-- A child may live arbitrarily long after its parent. An old ticket is
-- rejected even if no process remains to release or remember a process lock.
theorem isolation (s : Store) (active : s.present = true) (ops : List Command)
    (ticket key : Nat) (old : ticket ≤ s.lifetime) :
    let next := ops.foldl run (run s .delete)
    run next (.commit ticket key) = next ∧ (ticket, key) ∉ visible next := by
  intro next
  have lower : s.lifetime + 1 ≤ next.lifetime := by
    simpa [next, run, active] using monotone (run s .delete) ops
  have stale : ticket ≠ next.lifetime := by omega
  simp [run, visible, stale]

theorem unique (s : Store) (ops : List Command) (h : s.rows.Nodup) :
    (ops.foldl run s).rows.Nodup := by
  induction ops generalizing s with
  | nil => exact h
  | cons op _ ih =>
    apply ih
    cases op <;> simp [run] <;> try split
    all_goals simp_all <;> grind

-- Historical audit rows survive. A new lifetime can reuse the same key.
example : let s := [Command.commit 0 1, .delete, .create, .crash,
                    .commit 0 2, .commit 1 1, .commit 1 1].foldl run {}
          s.rows = [(1,1),(0,1)] ∧ visible s = [(1,1)] := by decide

-- One resolved (registry path, Goal id). The stamp can itself be sparse.
structure Observation where
  inst : Option Nat := none
  life : Option Nat := none
  provenance : Option (Option Nat × Option Nat) := none
  watermark : Option Nat := none
  duplicate : Bool := false
  rows : List (Nat × Nat) := []
  deriving DecidableEq

def readHistorical (o : Observation) := o

theorem readHistoricalPreserves (o : Observation) : readHistorical o = o := rfl

def Observation.instanceId (o : Observation) := o.inst.or (o.provenance.bind Prod.fst)
def Observation.lifetime (o : Observation) := o.life.or (o.provenance.bind Prod.snd)

def agrees (a b : Option Nat) := a.isNone || b.isNone || a == b

def valid (o : Observation) :=
  !o.duplicate && agrees o.inst (o.provenance.bind Prod.fst) &&
  agrees o.life (o.provenance.bind Prod.snd) && agrees o.lifetime o.watermark

-- seed abstracts the durable derivation from source, alias and generation.
-- none rejects the transaction without publishing a replacement.
def upgradeLegacy (o : Observation) (seed : Nat) : Option Observation :=
  if valid o then some {o with
    inst := some (o.instanceId.getD seed), life := some (o.lifetime.getD (o.watermark.getD 0))}
  else none

private theorem filled (a b : Option Nat) (d : Nat) (h : agrees a b) :
    agrees (some ((a.or b).getD d)) b := by
  cases a <;> cases b <;> simp_all [agrees]

private theorem retained (a w : Option Nat) (h : agrees a w) :
    agrees (some (a.getD (w.getD 0))) w := by
  cases a <;> cases w <;> simp_all [agrees]

theorem upgradeLegacyIdempotent (o next : Observation) (seed : Nat)
    (h : upgradeLegacy o seed = some next) : upgradeLegacy next seed = some next := by
  unfold upgradeLegacy at h
  split at h
  · rename_i ok
    cases h
    simp only [valid, Bool.and_eq_true] at ok
    obtain ⟨⟨⟨uniqueId, hi⟩, hl⟩, hw⟩ := ok
    unfold Observation.lifetime at hw
    simp only [upgradeLegacy, valid, Observation.instanceId, Observation.lifetime,
      Option.some_or, Option.getD_some, uniqueId, filled _ _ _ hi, filled _ _ _ hl,
      retained _ _ hw, Bool.and_self, ↓reduceIte]
  · contradiction

-- Binding readback observes only the instance, never activation authority.
def bindingKind (s p : Option Nat) : String :=
  match s, p with
  | none, none => "legacy_read_only"
  | some _, none => "missing_goal_instance_id"
  | some a, some b => if a == b then "current" else "goal_instance_mismatch"
  | none, some _ => "goal_instance_mismatch"

inductive Join where
  | join | detach | reject
  deriving DecidableEq

def partialStamp (s p : Observation) :=
  s.instanceId.isSome != p.instanceId.isSome || s.lifetime.isSome != p.lifetime.isSome

def joinProjection (s p : Observation) (projectionLegacy : Bool) : Join :=
  if !valid s || !valid p then .reject
  else if partialStamp s p then
    if !projectionLegacy && s.instanceId.isNone && s.lifetime.isNone &&
       p.instanceId.isSome && p.lifetime.isSome then .detach else .reject
  else if s.instanceId == p.instanceId && s.lifetime == p.lifetime then .join
  else .detach

theorem partialJoinRejected (s p : Observation) (projectionLegacy : Bool) (h : partialStamp s p) :
    joinProjection s p projectionLegacy = .reject ↔
    ¬ (valid s ∧ valid p ∧ projectionLegacy = false ∧ s.instanceId = none ∧
       s.lifetime = none ∧ p.instanceId ≠ none ∧ p.lifetime ≠ none) := by
  simp [joinProjection, h, Bool.and_eq_true, Option.isSome_iff_ne_none]

def conflict (a b : Option Nat) : Prop := a ≠ none ∧ b ≠ none ∧ a ≠ b

theorem staleOrAmbiguousRejected (s p : Observation) (projectionLegacy : Bool) (seed : Nat)
    (h : s.duplicate ∨ conflict s.inst (s.provenance.bind Prod.fst) ∨
      conflict s.life (s.provenance.bind Prod.snd) ∨ conflict s.lifetime s.watermark) :
    upgradeLegacy s seed = none ∧ joinProjection s p projectionLegacy = .reject ∧
    joinProjection p s projectionLegacy = .reject := by
  have mismatch (a b : Option Nat) (c : conflict a b) : agrees a b = false := by
    cases a <;> cases b <;> simp_all [conflict, agrees]
  have bad : valid s = false := by
    rcases h with hd | hi | hl | hw
    · simp [valid, hd]
    · simp [valid, mismatch _ _ hi]
    · simp [valid, mismatch _ _ hl]
    · simp [valid, mismatch _ _ hw]
  simp [upgradeLegacy, joinProjection, bad]

theorem recreatedProjectionIsolated (s p : Observation) (projectionLegacy : Bool)
    (hs : valid s) (hp : valid p) (complete : partialStamp s p = false)
    (distinct : s.instanceId ≠ p.instanceId ∨ s.lifetime ≠ p.lifetime) :
    joinProjection s p projectionLegacy = .detach := by
  simp [joinProjection, hs, hp, complete]
  grind

example : joinProjection {} {} true = .join := by decide
example : joinProjection {duplicate := true} {} false = .reject := by decide
example : joinProjection {} {inst := some 1} false = .reject := by decide
example : joinProjection {inst := some 1} {inst := some 2, life := some 0} false = .reject := by decide
example : joinProjection {} {provenance := some (some 1, some 0)} false = .detach := by decide
example : joinProjection {} {provenance := some (some 1, some 0)} true = .reject := by decide
example : upgradeLegacy {life := some 0, watermark := some 1} 7 = none := by decide
example : upgradeLegacy {inst := some 2, provenance := some (some 1, none)} 7 = none := by decide

end Lifetime
