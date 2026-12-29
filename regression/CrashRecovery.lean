import Std

namespace CrashRecovery

-- Select a Goal lifetime before resolving targets or netting corrections.
-- A row can represent either a debit or a void. Its payload and its place in
-- the audit history must survive selection unchanged.
namespace Window

def select {α : Type} (owner : Nat) (rows : List (Nat × α)) :=
  rows.filter (fun row => row.1 == owner)

-- For one resolved debit, the index owner selects the candidate before
-- opening its artifact. Zero denotes the original untagged lifetime.
def verified (owner : Nat) (evidence : List (Nat × Nat)) :=
  (select owner evidence).filter (fun row => row.1 == row.2)

theorem verifiedIff (owner index artifact : Nat) (rows : List (Nat × Nat)) :
    (index, artifact) ∈ verified owner rows ↔
      (index, artifact) ∈ rows ∧ index = owner ∧ artifact = owner := by
  simp [verified, select]
  grind

theorem foreignRows {α β : Type} (owner : Nat) (before middle after : List (Nat × α))
    (foreign : ∀ r ∈ middle, r.1 ≠ owner) (observe : List (Nat × α) → β) :
    observe (select owner (before ++ middle ++ after)) =
    observe (select owner (before ++ after)) := by
  have empty : select owner middle = [] := by
    apply List.eq_nil_iff_forall_not_mem.mpr
    intro row present
    simp [select] at present
    exact foreign row present.1 present.2
  unfold select at empty ⊢
  simp only [List.filter_append, empty, List.append_nil]

-- Observations for one binding on a rebuilt Goal. The input is the set
-- of matching writebacks before the attempt, independent of retry strategy.
-- Counters measure new physical debits for this binding, including any that
-- lost their Turn identity. A matching writeback is necessary, not sufficient.
def inferred (owner : Nat) (writes : List (Nat × Bool)) (before after : Nat)
    (ack : Bool) : Bool :=
  (select owner writes).any Prod.snd || (!ack && before == after)

theorem noFallback (owner : Nat) (writes : List (Nat × Bool)) (before after : Nat)
    (ack : Bool) (absent : ∀ r ∈ writes, r.1 ≠ owner)
    (valid : inferred owner writes before after ack = true) :
    ack = false ∧ before = after := by
  simp [inferred, select] at valid
  exact valid.resolve_left (fun h => absent (owner, true) h rfl)

#guard !inferred 1 [(0, true)] 1 2 false
#guard !inferred 1 [(0, true)] 1 1 true
#guard inferred 1 [(0, true), (1, true)] 1 2 true

-- Ownership evidence for one Turn. A binding comes from the original
-- admission or a paired historical writeback. An unmarked guard alone is
-- unknown. Zero is an *identified* original lifetime, not a missing field.
inductive Scope where
  | unknown | conflict | current | retired
  deriving DecidableEq

def scope (current : Nat) (bound : Bool) : List Nat → Scope
  | [] => .unknown
  | tag :: rest =>
    if rest.all (· == tag) then
      if bound then (if tag = current then .current else .retired) else .unknown
    else .conflict

-- Only retirement removes an open obligation from the new Goal's view.
def retired (current : Nat) (bound : Bool) (tags : List Nat) :=
  decide (scope current bound tags = .retired)

theorem retirementEvidence (current : Nat) (bound : Bool) (tags : List Nat)
    (h : retired current bound tags = true) :
    bound = true ∧ tags ≠ [] ∧ ∃ old, old ≠ current ∧ ∀ t ∈ tags, t = old := by
  cases tags with
  | nil => simp [retired, scope] at h
  | cons tag rest =>
    simp [retired, scope] at h
    refine ⟨?_, by simp, tag, ?_, ?_⟩ <;> grind

-- The observable lifetime at publication must still be the one admitted.
-- The implementation can serialize deletion or compare atomically at commit.
def mayPublish (observed commit : Nat) (bound : Bool) (tags : List Nat) :=
  scope observed bound tags == .current && observed == commit

theorem publicationIff (observed commit : Nat) (bound : Bool) (tags : List Nat) :
    mayPublish observed commit bound tags = true ↔
    observed = commit ∧ bound = true ∧ tags ≠ [] ∧ ∀ t ∈ tags, t = commit := by
  cases tags with
  | nil => simp [mayPublish, scope]
  | cons tag rest =>
    simp [mayPublish, scope]
    grind

theorem stalePrefix (observed commit old : Nat) (bound : Bool) (later : List Nat)
    (foreign : old ≠ commit) :
    mayPublish observed commit bound (old :: later) = false := by
  simp only [← Bool.not_eq_true, publicationIff]
  exact fun h => foreign (h.2.2.2 old (by simp))

#guard !mayPublish 1 2 true [1]
#guard !mayPublish 1 1 false [1]
#guard mayPublish 1 1 true [1, 1]
#guard scope 1 false [0, 1] == .conflict
#guard scope 1 false [] == .unknown
#guard retired 1 true [0]

#guard !retired 1 false []
#guard !retired 1 true []
#guard !retired 1 false [0]
#guard !retired 1 true [0, 2]
#guard !retired 1 true [1, 0]
#guard retired 1 true [0, 0]

-- One-slot CLI fixture, with at most one debit and one matching void in
-- each lifetime. The general isolation theorem is independent of this bound.
def oneSlot (owner : Nat) (rows : List (Nat × Bool)) : Nat :=
  let current := select owner rows
  (current.filter (·.2)).length - (current.filter (!·.2)).length

end Window

-- One immutable Goal lifetime, Turn and effect key. Calls from either worker
-- can be delayed indefinitely. Their snapshots need not be fresh or truthful.
structure State where
  epoch : Nat := 0
  live : Bool := true
  writes : Nat := 0
  debits : Nat := 0
  receipt : Bool := false
  deriving DecidableEq

inductive Event where
  | rotate
  | retire
  | crash
  | loseReceipt
  | repair (sameEffect : Bool)
  | write (ticket : Nat) (sameActor : Bool) (observedWrites : Nat)
  | spend (sameEffect sameTerms : Bool) (observedDebits : Nat)

-- The owner serializes commits for this key. Previously authorized writeback
-- survives lease rotation; only its matching debit can finish. A retired Goal
-- cannot authorize new work. sameEffect denotes the original Turn, actor
-- and effect reference. sameTerms binds the charged count and source.
-- These are inputs from identity checks outside this model.
-- A process crash loses no durable business rows.
def step (s : State) : Event → State
  | .rotate => {s with epoch := s.epoch + 1}
  | .retire => {s with live := false}
  | .crash => s
  | .loseReceipt => {s with receipt := false}
  | .repair same => if s.live && same && s.debits == 1 then {s with receipt := true} else s
  | .write ticket same _ =>
    if s.live && same && ticket == s.epoch && s.writes == 0 then
      {s with writes := s.writes + 1}
    else s
  | .spend same terms _ =>
    if s.live && same && terms && s.writes == 1 && s.debits == 0 then
      {s with debits := s.debits + 1}
    else s

def Safe (s : State) : Prop :=
  s.writes ≤ 1 ∧ s.debits ≤ s.writes ∧ (s.receipt = true → s.debits = 1)

-- Audit at the point of each effect, not against the final owner after rotation.
def Authorized (s : State) (e : Event) (t : State) : Prop :=
  (t.writes > s.writes → s.live = true ∧ ∃ seen, e = .write s.epoch true seen) ∧
  (t.debits > s.debits → s.live = true ∧ s.writes = 1 ∧ ∃ seen, e = .spend true true seen) ∧
  (s.receipt = false → t.receipt = true → s.live = true ∧ s.debits = 1 ∧ e = .repair true)

theorem advance (s : State) (e : Event) (h : Safe s) :
    Safe (step s e) ∧ Authorized s e (step s e) := by
  cases e <;> simp [step, Safe, Authorized] at * <;> grind

def Audit : State → List Event → Prop
  | s, [] => Safe s
  | s, e :: rest => Safe s ∧ Authorized s e (step s e) ∧ Audit (step s e) rest

theorem everySchedule (events : List Event) (s : State) (h : Safe s) : Audit s events := by
  induction events generalizing s with
  | nil => exact h
  | cons e rest ih =>
    have proof := advance s e h
    exact ⟨h, proof.2, ih _ proof.1⟩

theorem fromEmpty (events : List Event) : Audit {} events :=
  everySchedule events {} (by simp [Safe])

-- Conditional progress only: a matching retry and repair must actually run.
theorem finish (s : State) (h : Safe s) (live : s.live = true) (written : s.writes = 1) :
    let t := step (step s (.spend true true 0)) (.repair true)
    t.debits = 1 ∧ t.receipt = true := by
  have bound := h.2.1
  have casesDebit : s.debits = 0 ∨ s.debits = 1 := by omega
  rcases casesDebit with zero | one <;> simp [step, *]

-- A request sent before retirement can arrive afterwards. Even replay
-- and receipt repair must not create new durable effects for that Goal.
theorem retired (s : State) (h : s.live = false) (e : Event) :
    (step s e).writes = s.writes ∧ (step s e).debits = s.debits ∧
    (step s e).live = false ∧ ((step s e).receipt = true → s.receipt = true) := by
  cases e <;> simp [step, h]

-- Negative control: accepting a cached zero in place of a serialized
-- read permits both competing recoveries to charge the very same key.
private def staleSpend (s : State) (seen : Nat) : State :=
  if s.live && s.writes == 1 && seen == 0 then {s with debits := s.debits + 1}
  else s

example : (staleSpend (staleSpend {writes := 1} 0) 0).debits = 2 := by decide

-- A delayed writer may not reuse an earlier generation after rotation.
example : ([Event.rotate, .crash, .write 0 true 0].foldl step {}).writes = 0 := by decide
example : ([Event.write 0 true 0, .spend true true 0, .loseReceipt,
    .crash, .spend true true 0, .repair true].foldl step {}).debits = 1 := by decide

-- One journal lane. The registry transaction orders stop against admission.
-- The provider publishes later, outside the lock. A pending value represents
-- the current invocation's permission, never a durable retry credential.
structure Lane where
  durable : State := {}
  pending : Option State := none
  deriving DecidableEq

inductive Action where
  | prepareWrite (ticket : Nat) (sameActor : Bool)
  | prepareSpend (sameEffect sameTerms : Bool)
  | stop
  | publish
  | crashBeforeCommit

def reserve (l : Lane) (e : Event) : Lane :=
  if l.durable.live && l.pending.isNone then
    {l with pending := some (step l.durable e)}
  else l

def run (l : Lane) : Action → Lane
  | .prepareWrite ticket same => reserve l (.write ticket same 0)
  | .prepareSpend same terms => reserve l (.spend same terms 0)
  | .stop => ⟨step l.durable .retire, l.pending.map (step · .retire)⟩
  | .publish => ⟨l.pending.getD l.durable, none⟩
  | .crashBeforeCommit => {l with pending := none}

def Valid (l : Lane) : Prop :=
  Safe l.durable ∧ ∀ p, l.pending = some p → Safe p ∧ p.live = l.durable.live

-- The only fresh permission comes from the original checked transition.
-- Revoke and crash cannot manufacture a different authorized payload.
theorem admittedPayload (l : Lane) (h : Valid l) (e : Event) (p : State)
    (idle : l.pending = none) (granted : (reserve l e).pending = some p) :
    l.durable.live = true ∧ p = step l.durable e ∧ Authorized l.durable e p := by
  have auth := (advance l.durable e h.1).2
  simp [reserve, idle] at granted
  grind

theorem validStep (l : Lane) (a : Action) (h : Valid l) : Valid (run l a) := by
  rcases l with ⟨s, _ | p⟩ <;> cases a <;>
    simp [Valid, run, reserve, step, Safe] at * <;> grind

theorem validSchedule (as : List Action) (l : Lane) (h : Valid l) :
    Valid (as.foldl run l) := by
  induction as generalizing l with
  | nil => exact h
  | cons a rest ih => exact ih _ (validStep l a h)

-- Whichever step won admission may finish once. Stop then absorbs every
-- subsequent attempt, including a retry after losing the original process.
theorem stoppedIdle (s : State) (h : s.live = false) (as : List Action) :
    as.foldl run ⟨s, none⟩ = ⟨s, none⟩ := by
  induction as with
  | nil => rfl
  | cons a rest ih =>
    have idle : run ⟨s, none⟩ a = ⟨s, none⟩ := by
      cases s <;> cases a <;> simp [run, reserve, step] at h ⊢ <;> simp [h]
    simpa only [List.foldl_cons, idle] using ih

theorem admittedFirst (s p : State) (rest : List Action) :
    (Action.stop :: .publish :: rest).foldl run ⟨s, some p⟩ =
      ⟨step p .retire, none⟩ :=
  stoppedIdle (step p .retire) rfl rest

theorem crashLosesGrant (s p : State) (rest : List Action) :
    (Action.stop :: .crashBeforeCommit :: rest).foldl run ⟨s, some p⟩ =
      ⟨step s .retire, none⟩ :=
  stoppedIdle (step s .retire) rfl rest

-- Both orderings at the two provider boundaries. The provider may still
-- refuse an admitted operation, modeled as no durable commit.
example : ([Action.stop, .prepareWrite 0 true, .publish].foldl run {}).durable.writes = 0 := by decide
example : ([Action.prepareWrite 0 true, .stop, .publish, .prepareSpend true true,
    .publish].foldl run {}).durable = {live := false, writes := 1} := by decide
example : ([Action.prepareWrite 0 true, .publish, .prepareSpend true true, .stop,
    .publish, .publish].foldl run {}).durable.debits = 1 := by decide
example : ([Action.prepareWrite 0 true, .crashBeforeCommit, .stop,
    .prepareWrite 0 true, .publish].foldl run {}).durable.writes = 0 := by decide

-- Legacy Goal authority is independent of the lease epoch above. The registry
-- survives removal of the row. Both initial dispatch and a journal retry use
-- the ticket from the original Turn. Publication of an already admitted step
-- follows admittedFirst above and is not a new admission.
namespace GoalLifetime

inductive Status where
  | active | stopped | absent
  deriving DecidableEq

structure Registry where
  status : Status := .active
  generation : Nat := 0
  deriving DecidableEq

inductive Change where
  | stop | resume | delete | create

def applyChange (r : Registry) : Change → Registry
  | .stop => if r.status == .active then ⟨.stopped, r.generation + 1⟩ else r
  | .resume => if r.status == .stopped then {r with status := .active} else r
  | .delete => if r.status == .stopped then {r with status := .absent} else r
  | .create => if r.status == .absent then {r with status := .active} else r

def admits (r : Registry) (original : Nat) : Bool :=
  r.status == .active && original == r.generation

theorem monotone (r : Registry) (changes : List Change) :
    r.generation ≤ (changes.foldl applyChange r).generation := by
  induction changes generalizing r with
  | nil => exact Nat.le_refl _
  | cons c cs ih =>
    have h : r.generation ≤ (applyChange r c).generation := by
      cases c <;> simp [applyChange] <;> split <;> simp
    exact Nat.le_trans h (ih _)

-- The suffix is arbitrary, including any number of subsequent lifetimes.
theorem noResurrection (r : Registry) (ticket : Nat) (h : admits r ticket = true)
    (suffix : List Change) :
    admits ((Change.stop :: suffix).foldl applyChange r) ticket = false := by
  simp [admits] at h
  have bound := monotone (applyChange r .stop) suffix
  have strict : ticket < (applyChange r .stop).generation := by
    simp [applyChange, h.1, h.2]
  have neq := Nat.ne_of_lt (Nat.lt_of_lt_of_le strict bound)
  simp [admits, neq]

theorem fresh (r : Registry) (h : r.status = .active) :
    admits r r.generation = true := by simp [admits, h]

-- Replacing a journal ticket with the current generation wrongly accepts ABA.
example : let r := [Change.stop, .delete, .create].foldl applyChange {}
          admits r 0 = false ∧ admits r r.generation = true := by decide
example : let r := [Change.stop, .resume].foldl applyChange {}
          admits r 0 = false ∧ admits r 1 = true := by decide

-- A decision becomes a grant only at durable publication. A later stop
-- fences new work, but settlement of this grant follows lifetime evidence.
def grant (commit : Registry) (ticket owner : Nat) : Option Nat :=
  if admits commit ticket then some owner else none

theorem noLateGrant (r : Registry) (ticket owner : Nat) (h : admits r ticket = true)
    (suffix : List Change) :
    grant ((Change.stop :: suffix).foldl applyChange r) ticket owner = none := by
  rw [grant, noResurrection r ticket h suffix]
  rfl

theorem publishedDebt (r : Registry) (ticket owner current : Nat) (h : admits r ticket = true) :
    Window.mayPublish current current true (grant r ticket owner).toList = true ↔
      owner = current := by
  simp [Window.publicationIff, grant, h]

#guard grant ([Change.stop, .resume].foldl applyChange {}) 0 0 == none
#guard grant {} 0 0 == some 0

-- One standalone spend with otherwise valid terms. The observation owns
-- the allowance even without an Agent lane. A recorded effect means an
-- exact match, including the actor required for replay. Return success
-- and new physical debits, never the preview's predicted usage.
def resolve (observed owner : Nat) (current : Registry) (ticket : Nat)
    (recorded : Bool) : Bool × Nat :=
  if !Window.mayPublish observed owner true [observed] then (false, 0)
  else if recorded then (true, 0)
  else if admits current ticket then (true, 1)
  else (false, 0)

theorem retiredObservation (observed owner ticket : Nat) (r : Registry)
    (changes : List Change) (recorded : Bool) (h : observed ≠ owner) :
    resolve observed owner (changes.foldl applyChange r) ticket recorded = (false, 0) := by
  simp [resolve, Window.stalePrefix observed owner observed true [] h]

theorem retiredGrant (owner ticket : Nat) (r : Registry) (h : admits r ticket = true)
    (changes : List Change) (recorded : Bool) :
    resolve owner owner ((Change.stop :: changes).foldl applyChange r) ticket recorded =
      (recorded, 0) := by
  cases recorded <;> simp [resolve, Window.publicationIff]
  exact noResurrection r ticket h changes

theorem activeObservation (owner : Nat) (r : Registry) (h : r.status = .active) :
    resolve owner owner r r.generation false = (true, 1) := by
  simp [resolve, Window.publicationIff, fresh r h]

#guard resolve 0 0 {} 0 false == (true, 1)
#guard resolve 0 1 {} 0 false == (false, 0)
#guard resolve 1 2 {} 0 true == (false, 0)
#guard resolve 1 1 ⟨.active, 2⟩ 1 false == (false, 0)
#guard resolve 1 1 ⟨.active, 2⟩ 1 true == (true, 0)

end GoalLifetime

-- Track retries with one fixed observation until the prepared receipt
-- commits. A refreshed observation starts a new attempt. Revisions count
-- complete rows, ignoring an empty file and the
-- separator written by appendJsonLine. Under the index lock, every competing
-- append advances the revision. An intact matching row already owns its slot.
namespace PreparedAppend

structure State where
  revision : Nat
  position : Option Nat := none
  committed : Bool := false

inductive Op where
  | crash | otherAppend | publish | finish

def step (basis : Nat) (s : State) : Op → State
  | .crash => s
  | .otherAppend => { s with revision := s.revision + 1 }
  | .publish =>
    if s.position.isNone && s.revision == basis then
      { s with revision := s.revision + 1, position := some s.revision }
    else s
  | .finish => if s.position.isSome then { s with committed := true } else s

def valid (basis : Nat) (s : State) : Prop :=
  basis ≤ s.revision ∧
  (s.committed = true → s.position = some basis) ∧
  (∀ p, s.position = some p → p = basis ∧ p < s.revision)

theorem preserves (basis : Nat) (s : State) (op : Op) (h : valid basis s) :
    valid basis (step basis s op) := by
  rcases s with ⟨rev, pos, done⟩
  cases op <;> cases pos <;> simp [valid, step] at * <;> (try split) <;> simp_all <;> grind

theorem schedules (basis : Nat) (ops : List Op) (s : State) (h : valid basis s) :
    valid basis (ops.foldl (step basis) s) := by
  induction ops generalizing s with
  | nil => exact h
  | cons op rest ih => exact ih _ (preserves basis s op h)

theorem originalPosition (basis : Nat) (ops : List Op) :
    valid basis (ops.foldl (step basis) { revision := basis }) :=
  schedules basis ops _ (by simp [valid])

-- The index lock orders attempts for one prepared receipt. Other effects
-- change the CAS basis and must instead take the refresh path.
def complete (b : Nat) (s : State) := step b (step b s .publish) .finish

theorem retryPrefix (b : Nat) (ops : List Op) (s : State) (h : Op.otherAppend ∉ ops) :
    complete b (ops.foldl (step b) s) = complete b s := by
  induction ops generalizing s with
  | nil => rfl
  | cons op rest ih =>
    simp only [List.mem_cons, not_or] at h
    rw [List.foldl_cons, ih _ h.2]
    rcases s with ⟨rev, pos, done⟩
    cases op <;> cases pos <;> simp_all [complete, step] <;> split <;> simp_all

-- Any number of interrupted attempts, then one uninterrupted retry.
-- Revision counts physical rows, including a row left by a crashed writer.
theorem completeAfterContention (b : Nat) (ops : List Op) (h : Op.otherAppend ∉ ops) :
    complete b (ops.foldl (step b) ⟨b, none, false⟩) = ⟨b + 1, some b, true⟩ := by
  rw [retryPrefix b ops _ h]
  simp [complete, step]

example : ([Op.crash, .otherAppend, .publish, .finish].foldl (step 0) ⟨0, none, false⟩).position = none := by decide
example : ([Op.publish, .crash, .otherAppend, .publish, .finish].foldl (step 0) ⟨0, none, false⟩)
    = ⟨2, some 0, true⟩ := by rfl

-- Fix the effect key. Zero denotes the unsuffixed legacy address. Other
-- numbers denote distinct lifetime addresses, assuming no storage collision.
-- The admission input includes fresh authority, capacity and tail validation.
def recover (basis owner lookup : Nat) (admitted : Bool) (s : State) : State :=
  if owner = lookup ∧ admitted then step basis (step basis s .publish) .finish else s

-- A bound on writes alone also accepts implementations that never recover.
theorem completesIff (b owner lookup : Nat) (ok : Bool) :
    (recover b owner lookup ok ⟨b, none, false⟩).committed = true ↔
      owner = lookup ∧ ok = true := by
  unfold recover
  split <;> simp_all [step]

theorem exactLookup (reader : Nat → Nat) :
    (∀ b owner, (recover b owner (reader owner) true ⟨b, none, false⟩).committed = true) ↔
      reader = id := by
  constructor
  · intro h
    funext owner
    exact ((completesIff ..).mp (h 0 owner)).1.symm
  · rintro rfl b owner
    exact (completesIff ..).mpr ⟨rfl, rfl⟩

theorem stableAfterRecovery (b owner : Nat) (attempts : List (Nat × Bool)) :
    attempts.foldl (fun s a => recover b owner a.1 a.2 s)
      (recover b owner owner true ⟨b, none, false⟩) = ⟨b + 1, some b, true⟩ := by
  have first : recover b owner owner true ⟨b, none, false⟩ = ⟨b + 1, some b, true⟩ := by
    simp [recover, step]
  rw [first]
  induction attempts with
  | nil => rfl
  | cons a rest ih =>
    have fixed : recover b owner a.1 a.2 ⟨b + 1, some b, true⟩ = ⟨b + 1, some b, true⟩ := by
      unfold recover
      split <;> simp [step]
    rw [List.foldl_cons, fixed, ih]

-- Dropping the suffix loses a valid debit even though no duplicate appears.
example : (recover 0 1 0 true ⟨0, none, false⟩).position = none := by decide

end PreparedAppend

namespace Publication

-- One source and Goal ID. 'first' is a ghost lower bound on all tickets
-- in this lifetime. A pin spans every synchronous effect through its receipt.
structure Store where
  generation : Nat := 0
  first : Nat := 0
  stopped : Bool := false
  present : Bool := true
  pins : List Nat := []
  deriving DecidableEq

inductive Op where
  | stop | resume | delete | create
  | enter (ticket : Nat) -- one previously admitted step
  | leave (ticket : Nat) -- completion or quiescent crash

def offset (s : Store) : Nat := if s.stopped then 1 else 0

def run (s : Store) : Op → Store
  | .stop => if s.present && !s.stopped then
      {s with generation := s.generation + 1, stopped := true} else s
  | .resume => {s with stopped := false}
  | .delete => if s.stopped && s.pins.isEmpty then
      {s with first := s.generation, stopped := false, present := false} else s
  | .create => {s with present := true}
  | .enter t => if s.present && s.generation == t + offset s
      then {s with pins := t :: s.pins} else s
  | .leave t => {s with pins := s.pins.erase t}

def Safe (s : Store) : Prop :=
  s.first + offset s ≤ s.generation ∧
  ∀ t ∈ s.pins, s.first ≤ t

theorem preserve (s : Store) (op : Op) (h : Safe s) : Safe (run s op) := by
  cases op with
  | leave t => exact ⟨h.1, fun x hx => h.2 x (List.erase_subset hx)⟩
  | create => exact h
  | resume => exact ⟨Nat.le_trans (Nat.le_add_right _ _) h.1, h.2⟩
  | delete =>
    simp only [run]
    split
    · rename_i guard
      simp at guard
      simp [Safe, offset, guard.2]
    · exact h
  | stop =>
    simp only [run]
    split
    · exact ⟨Nat.succ_le_succ (Nat.le_trans (Nat.le_add_right _ _) h.1), h.2⟩
    · exact h
  | enter t =>
    simp only [run]
    split
    · rename_i guard
      simp at guard
      have bound := h.1
      exact ⟨bound, List.forall_mem_cons.mpr ⟨by change s.first ≤ t; omega, h.2⟩⟩
    · exact h

theorem everySchedule (ops : List Op) (s : Store) (h : Safe s) :
    Safe (ops.foldl run s) := by
  induction ops generalizing s with
  | nil => exact h
  | cons op _ ih => exact ih _ (preserve s op h)

theorem noLatePublish (ops : List Op) (t : Nat) (pin : t ∈ (ops.foldl run {}).pins) :
    (ops.foldl run {}).first ≤ t :=
  (everySchedule ops {} (by simp [Safe, offset])).2 t pin

theorem deletionBlocked (s : Store) (t : Nat) (pin : t ∈ s.pins) :
    run s .delete = s := by
  have ne : s.pins ≠ [] := by intro e; simp [e] at pin
  simp [run, ne]

example : ([Op.stop, .delete, .create, .enter 0].foldl run {}).pins = [] := by decide
example : ([Op.enter 0, .stop, .delete, .create].foldl run {}).first = 0 := by decide
example : ([Op.enter 0, .stop, .enter 0, .leave 0, .delete].foldl run {}).pins = [0] := by decide
example : ([Op.stop, .enter 0, .leave 0, .delete, .create, .enter 1].foldl run {}).pins = [1] := by decide

end Publication
end CrashRecovery

namespace CrashRecovery.ReceiptRace

-- Fix one indexed debit and one live effect key. Stop/resume and budget
-- changes cannot undo the debit. A crash before publication contributes no
-- attempt, one after publication leaves the row intact. Excludes log loss.
structure Attempt where
  sameEffect : Bool
  seenRows : Nat

-- Count physical rows. Both readers can arrive with seenRows = 0.
def publish (rows : Nat) (a : Attempt) : Nat :=
  if a.sameEffect && rows == 0 then rows + 1 else rows

-- Project the locked row count back to the existing abstract repair.
theorem refines (s : State) (live : s.live = true) (paid : s.debits = 1)
    (a : Attempt) :
    publish s.receipt.toNat a = (step s (.repair a.sameEffect)).receipt.toNat := by
  cases hr : s.receipt <;> cases ha : a.sameEffect <;>
    simp [publish, step, live, paid, hr, ha]

theorem unique (schedule : List Attempt) (rows : Nat) (h : rows ≤ 1) :
    schedule.foldl publish rows ≤ 1 := by
  induction schedule generalizing rows with
  | nil => exact h
  | cons a rest ih =>
    apply ih
    unfold publish
    split
    · simp_all
    · exact h

-- Once a matching repair reaches the lock, any number of later attempts
-- preserve exactly one physical receipt, including a retry after lost reply.
theorem repaired (schedule : List Attempt) (rows seen : Nat) (h : rows ≤ 1) :
    schedule.foldl publish (publish rows ⟨true, seen⟩) = 1 := by
  have first : publish rows ⟨true, seen⟩ = 1 := by
    have : rows = 0 ∨ rows = 1 := by omega
    rcases this with rfl | rfl <;> rfl
  rw [first]
  induction schedule with
  | nil => rfl
  | cons a rest ih => simp [publish, ih]

-- A Boolean receipt alone cannot distinguish these two histories.
def stale (rows : Nat) (a : Attempt) : Nat :=
  if a.sameEffect && a.seenRows == 0 then rows + 1 else rows

example : ([Attempt.mk true 0, ⟨true, 0⟩].foldl stale 0) = 2 := by decide
example : ([Attempt.mk true 0, ⟨true, 0⟩].foldl publish 0) = 1 := by decide

-- Both decisions precede either publication. Process completion order
-- need not be lock order. Observe each worker's intent, debit and append.
structure Reply where
  requested : Bool
  debited : Bool
  appended : Bool
  deriving DecidableEq

def ordered (initial final : Nat) (first second : Reply) : Bool :=
  let attempt : Attempt := ⟨true, initial⟩
  let middle := publish initial attempt
  let last := publish middle attempt
  let request := initial == 0
  first == ⟨request, false, middle != initial⟩ &&
    second == ⟨request, false, last != middle⟩ && final == last

def accepts (initial final : Nat) (a b : Reply) : Bool :=
  initial ≤ 1 && (ordered initial final a b || ordered initial final b a)

theorem acceptedAccounting (initial final : Nat) (a b : Reply)
    (h : accepts initial final a b = true) :
    final = 1 ∧ a.debited = false ∧ b.debited = false ∧
    initial + a.appended.toNat + b.appended.toNat = final := by
  simp only [accepts, Bool.and_eq_true, decide_eq_true_eq, Bool.or_eq_true] at h
  have cases : initial = 0 ∨ initial = 1 := by omega
  rcases cases with rfl | rfl <;>
    simp [ordered, publish] at h <;>
    rcases h with ((⟨⟨rfl, rfl⟩, rfl⟩) | (⟨⟨rfl, rfl⟩, rfl⟩)) <;> decide

-- A correct final row count alone cannot justify both workers claiming it.
example : accepts 0 1 ⟨true, false, true⟩ ⟨true, false, true⟩ = false := by decide
example : accepts 1 1 ⟨false, true, false⟩ ⟨false, false, false⟩ = false := by decide
example : accepts 0 1 ⟨false, false, false⟩ ⟨true, false, true⟩ = false := by decide
example : accepts 0 1 ⟨true, false, false⟩ ⟨true, false, true⟩ = true := by decide

end CrashRecovery.ReceiptRace
