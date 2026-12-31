import Std

namespace CrashRecovery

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

-- One Turn. Preparation is not a committed write. Stop freezes the written
-- result, but a debit already authorized against that result can still finish.
-- A pending effect belongs to this invocation and cannot survive a crash.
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
  | .stop =>
    let retained := l.pending.filter (·.writes == l.durable.writes)
    ⟨step l.durable .retire, retained.map (step · .retire)⟩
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
    simp [Valid, run, reserve, step, Safe, Option.filter] at * <;> grind

theorem validSchedule (as : List Action) (l : Lane) (h : Valid l) :
    Valid (as.foldl run l) := by
  induction as generalizing l with
  | nil => exact h
  | cons a rest ih => exact ih _ (validStep l a h)

-- Once idle, a stopped Turn cannot start another effect.
theorem stoppedIdle (s : State) (h : s.live = false) (as : List Action) :
    as.foldl run ⟨s, none⟩ = ⟨s, none⟩ := by
  induction as with
  | nil => rfl
  | cons a rest ih =>
    have idle : run ⟨s, none⟩ a = ⟨s, none⟩ := by
      cases s <;> cases a <;> simp [run, reserve, step] at h ⊢ <;> simp [h]
    simpa only [List.foldl_cons, idle] using ih

theorem stopFreezesWrites (l : Lane) (rest : List Action) :
    ((Action.stop :: rest).foldl run l).durable.writes = l.durable.writes := by
  suffices keep : ∀ (as : List Action) (s : Lane), s.durable.live = false →
      (∀ p, s.pending = some p → p.live = false ∧ p.writes = s.durable.writes) →
      (as.foldl run s).durable.writes = s.durable.writes by
    apply keep rest (run l .stop) rfl
    cases l.pending <;> simp [run, step, Option.filter] <;> grind
  intro as
  induction as with
  | nil => intros; rfl
  | cons a rest ih =>
    intro s stopped pending
    rw [List.foldl_cons, ih]
    all_goals
      rcases s with ⟨d, _ | p⟩ <;> cases a <;>
        simp [run, reserve, step, Option.filter] at * <;> grind

theorem admittedDebit (s : State) (live : s.live = true) (written : s.writes = 1)
    (unpaid : s.debits = 0) (rest : List Action) :
    (Action.prepareSpend true true :: .stop :: .publish :: rest).foldl run ⟨s, none⟩ =
      ⟨{s with live := false, debits := 1}, none⟩ := by
  simpa [run, reserve, step, Option.filter, live, written, unpaid] using
    stoppedIdle {s with live := false, debits := 1} rfl rest

theorem crashLosesGrant (s p : State) (rest : List Action) :
    (Action.stop :: .crashBeforeCommit :: rest).foldl run ⟨s, some p⟩ =
      ⟨step s .retire, none⟩ :=
  stoppedIdle (step s .retire) rfl rest

-- Both orderings at the two provider boundaries. The provider may still
-- refuse an admitted operation, modeled as no durable commit.
example : ([Action.stop, .prepareWrite 0 true, .publish].foldl run {}).durable.writes = 0 := by decide
example : ([Action.prepareWrite 0 true, .stop, .publish, .prepareSpend true true,
    .publish].foldl run {}).durable = {live := false} := by decide
example : ([Action.prepareWrite 0 true, .publish, .prepareSpend true true, .stop,
    .publish, .publish].foldl run {}).durable.debits = 1 := by decide
example : ([Action.prepareWrite 0 true, .crashBeforeCommit, .stop,
    .prepareWrite 0 true, .publish].foldl run {}).durable.writes = 0 := by decide

-- One resolved debit in one rolling window. The input total must reflect
-- that same window. Matching prior corrections may be partial or repeated.
namespace VoidBalance

def remaining (slots : Nat) (prior : List Nat) : Nat :=
  prior.foldl Nat.sub slots

theorem ledgerAgreement (slots : Nat) (prior : List Nat) :
    remaining slots prior = slots - prior.sum := by
  induction prior generalizing slots with
  | nil => simp [remaining]
  | cons a rest ih =>
    change remaining (slots - a) rest = slots - (a :: rest).sum
    rw [ih, List.sum_cons]
    omega

def afterVoid (total slots : Nat) (prior : List Nat) (inWindow : Bool) : Nat :=
  total - if inWindow then remaining slots prior else 0

theorem unrelatedUnchanged (other slots : Nat) (prior : List Nat) (inside : Bool) :
    afterVoid (other + if inside then slots - prior.sum else 0) slots prior inside = other := by
  simp [afterVoid, ledgerAgreement]

theorem repeatIsNeutral (total slots : Nat) (prior : List Nat) :
    afterVoid total slots (prior ++ [slots]) true = total := by
  have exhausted : ∀ n : Nat, remaining n (prior ++ [slots]) = remaining n prior - slots := by
    simp [remaining, List.foldl_append]
  simp [afterVoid, exhausted, ledgerAgreement slots prior]
  <;> omega

-- A correction for a known empty spend must also be neutral if an
-- equivalent timestamp resolves to a different, positive ledger bucket.
def correction (reported : Int) := reported.toNat

theorem zeroTarget (balance : Nat) (prior : List Nat) (inside : Bool)
    (reported : Int) (empty : reported ≤ 0) :
    afterVoid balance (correction reported) prior inside = balance ∧
    balance - correction reported = balance := by
  have neutral : correction reported = 0 := by unfold correction; omega
  simp [afterVoid, ledgerAgreement, neutral]

example : 4 - max 1 (0 : Nat) ≠ 4 := by decide

-- One positive target and readable, normalized spends at the same instant.
-- Exact corrections name the target. Other spellings need a unique contributor.
def applicable (peers exact aliases : List Nat) : List Nat :=
  if peers.all (· == 0) then exact ++ aliases else exact

-- Compare record-wise matching with the net ledger. Any number of zero
-- rows is neutral, while a positive peer keeps ambiguous corrections out.
theorem instantAgreement (other slots : Nat) (peers exact aliases : List Nat) :
    let balance := other + peers.sum +
      (slots - exact.sum - (if peers.sum = 0 then aliases.sum else 0))
    afterVoid balance slots (applicable peers exact aliases) true = other + peers.sum := by
  have neutral : peers.all (· == 0) = true ↔ peers.sum = 0 := by
    induction peers with
    | nil => simp
    | cons a rest ih => simp [ih, Nat.add_eq_zero]
  have add : (exact ++ aliases).sum = exact.sum + aliases.sum := by
    induction exact with
    | nil => simp
    | cons a rest ih => simp [ih, Nat.add_assoc]
  simp only [afterVoid, ledgerAgreement, applicable, neutral, if_true]
  split
  · rw [add]
    omega
  · omega

example : afterVoid 3 2 (applicable [0] [] [2]) true = 3 ∧
    afterVoid 6 2 (applicable [1] [] [2]) true = 4 ∧
    afterVoid 4 2 (applicable [1] [2] []) true = 4 := by decide

-- Subtracting face value twice would consume the other debit.
example : afterVoid 1 2 [2] true = 1 ∧ (1 : Nat) - 2 = 0 := by decide

end VoidBalance

-- Legacy Goal authority is independent of the lease epoch above. The registry
-- survives removal of the row. Both initial dispatch and a journal retry use
-- the ticket from the original Turn. Finishing an admitted debit is not
-- a new admission.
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

end PreparedAppend

-- One Goal, distinct spend effects. Times are decoded microseconds.
-- Candidates are the request time and its allowed successors. A restore,
-- interruption before publication, or exact replay adds no completed row.
namespace SpendTime

def choose (rows candidates : List Nat) :=
  candidates.find? fun t => !rows.contains t

def publish (rows candidates : List Nat) :=
  match choose rows candidates with
  | none => rows
  | some t => t :: rows

theorem fresh (rows candidates : List Nat) (t : Nat)
    (h : choose rows candidates = some t) : t ∉ rows := by
  have absent := List.find?_some (show candidates.find? (fun x => !rows.contains x) = some t from h)
  simpa using absent

theorem schedules (ops : List (List Nat)) (rows : List Nat) (h : rows.Nodup) :
    (ops.foldl publish rows).Nodup := by
  induction ops generalizing rows with
  | nil => exact h
  | cons candidates rest ih =>
    apply ih
    unfold publish
    split
    · exact h
    · rename_i t found
      exact List.nodup_cons.mpr ⟨fresh rows candidates t found, h⟩

-- A malformed tail can hide a completed row from an earlier read.
example : choose [] [0, 1] = some 0 ∧ choose [0] [0, 1] = some 1 := by decide

end SpendTime

-- One settlement identity across rolling windows. Expiration reduces live
-- usage without erasing the durable identity or changing the index revision.
-- Each fresh debit consumes one slot. A torn tail is not a complete row.
namespace RefreshedDebit

structure State where
  goal : GoalLifetime.Registry := {}
  member : Bool := true
  spent : Nat := 0
  revision : Nat := 0
  own : Nat := 0
  limitOverride : Option Nat := none
  preview : Option (Nat × Nat × Nat) := none

def State.budget (s : State) (initial : Nat) := s.limitOverride.getD initial

inductive Action where
  | membership (present : Bool)
  | configure (limit : Nat) | refresh | compete | commit | expire (slots : Nat) | crash | change (op : GoalLifetime.Change)

def run (limit : Nat) (s : State) : Action → State
  -- A durable removal advances this caller's epoch. Erase the one cached
  -- preview as the projection of an epoch mismatch, even after rejoin.
  | .membership present => { s with member := present, preview := if present then s.preview else none }
  | .configure next => { s with limitOverride := some next }
  | .change op => { s with goal := GoalLifetime.applyChange s.goal op }
  | .refresh =>
    if s.member && s.goal.status == .active && s.spent < s.budget limit then
      { s with preview := some (s.goal.generation, s.revision, s.budget limit) }
    else { s with preview := none }
  | .expire slots => { s with spent := s.spent - slots }
  | .compete => if s.spent < s.budget limit then { s with revision := s.revision + 1, spent := s.spent + 1 } else s
  | .crash => s
  | .commit =>
    match s.preview with
    | none => s
    | some (generation, observed, allowed) =>
      if s.member && s.own == 0 && observed == s.revision && allowed == s.budget limit &&
         (GoalLifetime.admits s.goal generation ||
           (s.goal.status == .stopped && s.goal.generation == generation + 1)) then
        { s with revision := s.revision + 1, spent := s.spent + 1, own := s.own + 1 }
      else s

theorem commitAuthority (limit : Nat) (s : State) (g n allowed : Nat)
    (ticket : s.preview = some (g, n, allowed)) (wrote : (run limit s .commit).own ≠ s.own) :
    allowed = s.budget limit ∧ n = s.revision ∧ ((s.goal.status = .active ∧ s.goal.generation = g) ∨
      (s.goal.status = .stopped ∧ s.goal.generation = g + 1)) := by
  simp [run, ticket, GoalLifetime.admits] at wrote
  grind

-- A lone stop may still complete admitted work. A resumed or recreated Goal
-- has moved past that exception, even if it is later stopped again.
def Outdated (s : State) : Prop :=
  ∀ g n b, s.preview = some (g, n, b) →
    g < s.goal.generation ∧ (s.goal.status = .stopped → g + 1 < s.goal.generation)

theorem outdatedStep (limit : Nat) (s : State) (a : Action)
    (old : Outdated s) (same : a ≠ .refresh) :
    (run limit s a).own = s.own ∧ Outdated (run limit s a) := by
  cases a with
  | refresh => exact absurd rfl same
  | change c =>
    refine ⟨rfl, fun g n b ticket => ?_⟩
    obtain ⟨lt, stopped⟩ := old g n b ticket
    cases c <;> cases status : s.goal.status <;>
      simp [run, GoalLifetime.applyChange, status] at stopped ⊢ <;> omega
  | membership present => cases present <;> simp [run, Outdated] <;> exact old
  | compete => simp only [run]; split <;> exact ⟨rfl, old⟩
  | commit =>
    constructor
    · apply Classical.byContradiction
      intro wrote
      cases ticket : s.preview with
      | none => simp [run, ticket] at wrote
      | some p =>
        obtain ⟨g, n, b⟩ := p
        have guard := (commitAuthority limit s g n b ticket wrote).2.2
        obtain ⟨lt, stopped⟩ := old g n b ticket
        rcases guard with h | h
        · omega
        · specialize stopped h.1
          omega
    · simp only [run]; split <;> (try split) <;> exact old
  | _ => exact ⟨rfl, old⟩

-- Membership refers to the caller at publication. A peer may still spend
-- while this caller is absent.
theorem noChargeAfterRemoval (limit : Nat) (s : State) (removed : s.member = false) :
    run limit s .commit = s := by
  simp only [run]
  split <;> simp [removed]

theorem liveCharge (limit : Nat) (s : State) (wrote : (run limit s .commit).own ≠ s.own) :
    (run limit s .commit).spent = s.spent + 1 := by
  simp only [run] at *
  split <;> (try split) <;> grind

-- A limit reduction can leave historical usage above budget. It must
-- prevent additional charges, not retroactively remove admitted debits.
def Safe (s : State) : Prop :=
  s.own ≤ 1 ∧ s.own ≤ s.revision ∧ s.spent ≤ s.revision ∧
    ∀ g n allowed, s.preview = some (g, n, allowed) → n ≤ s.revision ∧ (n = s.revision → s.spent < allowed)

theorem chargeWithinBudget (limit : Nat) (s : State) (h : Safe s)
    (wrote : (run limit s .commit).own ≠ s.own) :
    (run limit s .commit).spent ≤ s.budget limit := by
  rw [liveCharge limit s wrote]
  simp only [Safe, run] at *
  split at wrote <;> (try split at wrote) <;> grind

-- Between two actual reads, an interruption may discard a ticket but cannot
-- attach the current authority or limit to previously observed usage.
theorem ticketOrigin (limit : Nat) (s : State) (ops : List Action)
    (same : Action.refresh ∉ ops) (ticket : Nat × Nat × Nat)
    (found : (ops.foldl (run limit) s).preview = some ticket) :
    s.preview = some ticket := by
  induction ops generalizing s with
  | nil => exact found
  | cons a rest ih =>
    simp only [List.mem_cons, not_or] at same
    have prior := ih (run limit s a) same.2 found
    cases a with
    | refresh => exact absurd rfl same.1
    | membership present => cases present <;> simp [run] at prior <;> exact prior
    | compete => simp only [run] at prior; split at prior <;> exact prior
    | commit => simp only [run] at prior; split at prior <;> (try split at prior) <;> exact prior
    | _ => exact prior

theorem retryUsesObservedTerms (limit : Nat) (s : State) (ops : List Action)
    (same : Action.refresh ∉ ops) :
    let current := ops.foldl (run limit) (run limit s .refresh)
    (run limit current .commit).own ≠ current.own →
      current.revision = s.revision ∧ current.budget limit = s.budget limit ∧
      s.spent < s.budget limit := by
  intro current wrote
  cases ticket : current.preview with
  | none => simp [run, ticket] at wrote
  | some t =>
    obtain ⟨g, n, allowed⟩ := t
    have auth := commitAuthority limit current g n allowed ticket wrote
    have observed := ticketOrigin limit (run limit s .refresh) ops same _ ticket
    simp only [run] at observed
    split at observed <;> simp_all

-- Once recorded, this effect survives even a fresh preview and an arbitrary
-- suffix of crashes, other charges, policy edits and retries.
theorem replayPreservesDebit (limit : Nat) (ops : List Action) (s : State)
    (recorded : s.own = 1) : (ops.foldl (run limit) s).own = 1 := by
  induction ops generalizing s with
  | nil => exact recorded
  | cons a rest ih =>
    apply ih
    cases a <;> simp only [run] <;> (try split) <;> (try split) <;> grind

example : ([Action.refresh, .commit, .crash, .refresh, .commit].foldl (run 3) {}).own = 1 := by decide

-- A stale retry must be denied even if the revised policy still has room.
example : ([Action.compete, .refresh, .configure 3, .crash, .commit].foldl (run 10) {}).own = 0 := by decide
example : ([Action.compete, .refresh, .configure 1, .commit].foldl (run 10) {}).spent = 1 := by decide
example : ([Action.compete, .refresh, .configure 3, .refresh, .commit].foldl (run 10) {}).own = 1 := by decide

theorem preserve (limit : Nat) (s : State) (a : Action) (h : Safe s) :
    Safe (run limit s a) := by
  cases a <;> simp only [run, Safe, State.budget] at * <;> (try split) <;> (try split) <;> grind

theorem schedules (limit : Nat) (ops : List Action) (s : State) (h : Safe s) :
    Safe (ops.foldl (run limit) s) := by
  induction ops generalizing s with
  | nil => exact h
  | cons a rest ih => exact ih _ (preserve limit s a h)

theorem reachableSafe (limit : Nat) (ops : List Action) :
    Safe (ops.foldl (run limit) {}) :=
  schedules limit ops {} (by simp [Safe])

theorem uniqueWithinQuota (limit : Nat) (ops : List Action) :
    let s := ops.foldl (run limit) {}
    s.own ≤ 1 ∧ ((run limit s .commit).own ≠ s.own →
      (run limit s .commit).spent ≤ s.budget limit) := by
  exact ⟨(reachableSafe limit ops).1, chargeWithinBudget limit _ (reachableSafe limit ops)⟩

-- Changing policy can create an overage, but no step adds to usage
-- already at or above the pre-step budget.
theorem stepBound (limit : Nat) (s : State) (a : Action) (h : Safe s) :
    (run limit s a).spent ≤ max s.spent (s.budget limit) := by
  cases a <;> simp only [Safe, run] at * <;> (try split) <;> (try split) <;> grind

theorem boundedSchedule (limit cap : Nat) (ops : List Action) (s : State)
    (h : Safe s) (usage : s.spent ≤ cap) (budget : s.budget limit ≤ cap)
    (changes : ∀ n, Action.configure n ∈ ops → n ≤ cap) :
    (ops.foldl (run limit) s).spent ≤ cap := by
  induction ops generalizing s with
  | nil => exact usage
  | cons a rest ih =>
    apply ih _ (preserve limit s a h) (Nat.le_trans (stepBound limit s a h) (by omega))
    · cases a <;> simp only [run, State.budget] at * <;> (try split) <;> (try split) <;> grind
    · exact fun n hn => changes n (List.mem_cons_of_mem _ hn)

theorem fixedLimit (limit : Nat) (ops : List Action)
    (fixed : ∀ n, Action.configure n ∉ ops) :
    (ops.foldl (run limit) {}).spent ≤ limit :=
  boundedSchedule limit limit ops {} (by simp [Safe]) (Nat.zero_le _) (by simp [State.budget])
    (fun n hn => False.elim (fixed n hn))

example : ([Action.refresh, .compete, .refresh, .commit].foldl (run 1) {}).own = 0 := by decide
example : ([Action.refresh, .change .stop, .commit].foldl (run 1) {}).own = 1 := by decide
example : ([Action.refresh, .change .stop, .change .resume, .commit].foldl (run 1) {}).own = 0 := by decide
example : ([Action.refresh, .compete, .refresh, .commit, .crash, .refresh, .commit].foldl (run 3) {}).own = 1 := by decide

example : ([Action.refresh, .commit, .crash, .expire 1, .refresh, .commit].foldl (run 1) {}).spent = 0 := by decide
example : ([Action.refresh, .crash, .expire 1, .refresh, .commit].foldl (run 1) {}).spent = 1 := by decide
example : ([Action.refresh, .compete, .expire 1, .commit].foldl (run 1) {}).own = 0 := by decide

example : ([Action.compete, .refresh, .configure 1, .change .stop, .commit].foldl (run 10) {}).own = 0 := by decide
example : ([Action.compete, .refresh, .change .stop, .configure 1, .commit].foldl (run 10) {}).own = 0 := by decide
example : ([Action.refresh, .configure 20, .commit].foldl (run 10) {}).own = 0 := by decide
example : ([Action.refresh, .configure 20, .refresh, .commit].foldl (run 10) {}).own = 1 := by decide
example : ([Action.refresh, .commit, .configure 0, .refresh, .commit].foldl (run 10) {}).spent = 1 := by decide

end RefreshedDebit

-- One admitted writeback. The index and the rollout receipt are separate
-- durable writes. The decoded transaction key includes lifetime, effect and
-- terms. Storage must serialize each publication with effective deletion.
namespace IndexedSettlement

structure Store where
  ledger : RefreshedDebit.State := {}
  live : Bool := true
  pending : Bool := false
  receipt : Bool := false

inductive Op where
  | ledger (a : RefreshedDebit.Action)
  | lookup (transaction : Option Nat)
  | publish
  | loseReceipt

-- Retirement freezes this key. Recreating the Goal starts a separate key.
-- Crashes discard a read in flight. A prepared transaction alone cannot
-- establish a debit before the index row is visible.
def run (limit key : Nat) (s : Store) (op : Op) : Store :=
  if !s.live then s else
  match op with
  | .ledger .crash => { s with pending := false }
  | .ledger (.change .delete) =>
    if s.ledger.goal.status == .stopped then { s with live := false } else s
  | .ledger a => { s with ledger := RefreshedDebit.run limit s.ledger a }
  | .lookup tx => { s with pending := tx == some key && s.ledger.own == 1 }
  | .publish => { s with receipt := s.receipt || s.pending, pending := false }
  | .loseReceipt => { s with receipt := false }

def project (s : Store) : State :=
  { live := s.live, writes := 1, debits := s.ledger.own, receipt := s.receipt }

-- Silent steps preserve the abstract business rows, like a crash.
def event (limit : Nat) (s : Store) (op : Op) : Event :=
  if !s.live then .crash else
  match op with
  | .ledger (.change .delete) =>
    if s.ledger.goal.status == .stopped then .retire else .crash
  | .ledger .commit =>
    if (RefreshedDebit.run limit s.ledger .commit).own != s.ledger.own then
      .spend true true s.ledger.spent
    else .crash
  | .publish => .repair s.pending
  | .loseReceipt => .loseReceipt
  | _ => .crash

def Valid (s : Store) : Prop :=
  RefreshedDebit.Safe s.ledger ∧ Safe (project s) ∧ (s.pending = true → s.ledger.own = 1)

theorem simulate (limit key : Nat) (s : Store) (op : Op) (h : Valid s) :
    project (run limit key s op) = step (project s) (event limit s op) := by
  by_cases live : s.live = true
  · cases op with
    | ledger a =>
      cases a with
      | change c => cases c <;> simp [run, event, live, project, step, RefreshedDebit.run] <;> split <;> simp [live]
      | commit =>
        simp only [run, event, live, project, step, RefreshedDebit.run]
        split <;> (try split) <;> simp <;> grind
      | _ => simp [run, event, live, project, step, RefreshedDebit.run] <;> split <;> rfl
    | publish =>
      have ready := h.2.2
      simp [run, event, live, project, step]
      grind
    | _ => simp [run, event, live, project, step]
  · simp [run, event, live, step]

theorem preserve (limit key : Nat) (s : Store) (op : Op) (h : Valid s) :
    Valid (run limit key s op) := by
  refine ⟨?_, ?_, ?_⟩
  · have safe := h.1
    cases op with
    | ledger a =>
      have next := RefreshedDebit.preserve limit s.ledger a safe
      cases a with
      | change c => cases c <;> simp [run] <;> (try split) <;> grind
      | _ => simp [run] <;> split <;> assumption
    | _ => simp [run] <;> split <;> exact safe
  · rw [simulate limit key s op h]
    exact (advance _ _ h.2.1).1
  · have ready := h.2.2
    by_cases live : s.live = true
    · cases op with
      | ledger a =>
        cases a with
        | change c => cases c <;> simp [run, live, RefreshedDebit.run] <;> (try split) <;> exact ready
        | commit =>
          simp only [run, live, RefreshedDebit.run]
          split <;> (try split) <;> grind
        | _ => simp [run, live, RefreshedDebit.run] <;> (try split) <;> exact ready
      | _ => simp [run, live] <;> grind
    · simpa [run, live] using ready

def trace (limit key : Nat) : Store → List Op → List Event
  | _, [] => []
  | s, a :: rest => event limit s a :: trace limit key (run limit key s a) rest

theorem refinement (limit key : Nat) (ops : List Op) (s : Store) (h : Valid s) :
    Valid (ops.foldl (run limit key) s) ∧
    project (ops.foldl (run limit key) s) = (trace limit key s ops).foldl step (project s) := by
  induction ops generalizing s with
  | nil => exact ⟨h, rfl⟩
  | cons a rest ih =>
    obtain ⟨valid, eq⟩ := ih _ (preserve limit key s a h)
    rw [simulate limit key s a h] at eq
    exact ⟨valid, eq⟩

theorem fromWriteback (limit key : Nat) (ops : List Op) :
    let s := ops.foldl (run limit key) {}
    s.ledger.own ≤ 1 ∧ (s.receipt = true → s.ledger.own = 1) ∧
    Audit (project {}) (trace limit key {} ops) := by
  have init : Valid {} := by simp [Valid, RefreshedDebit.Safe, Safe, project]
  have h := (refinement limit key ops {} init).1
  exact ⟨h.1.1, h.2.1.2.2, everySchedule _ _ init.2.1⟩

-- Apply the quota bound at the point of publication, even after arbitrarily
-- many failed lookups, competing commits or receipt losses.
theorem retryBudget (limit key : Nat) (ops : List Op) :
    let s := ops.foldl (run limit key) {}
    let t := run limit key s (.ledger .commit)
    t.ledger.own ≠ s.ledger.own →
      s.live = true ∧ s.ledger.member = true ∧ t.ledger.spent ≤ s.ledger.budget limit := by
  let s := ops.foldl (run limit key) {}
  have safe : Valid s :=
    (refinement limit key ops {} (by simp [Valid, RefreshedDebit.Safe, Safe, project])).1
  change (run limit key s (.ledger .commit)).ledger.own ≠ s.ledger.own →
    s.live = true ∧ s.ledger.member = true ∧
      (run limit key s (.ledger .commit)).ledger.spent ≤ s.ledger.budget limit
  cases live : s.live <;> simp [run, live]
  intro wrote
  refine ⟨?_, RefreshedDebit.chargeWithinBudget limit s.ledger safe.1 wrote⟩
  cases member : s.ledger.member with
  | true => rfl
  | false => exact False.elim (wrote (congrArg RefreshedDebit.State.own
      (RefreshedDebit.noChargeAfterRemoval limit s.ledger member)))

-- Arbitrarily many crashes, later lifecycle changes and receipt repairs
-- preserve this caller's debit count until a new preview is taken.
theorem outdatedUntilRefresh (limit key : Nat) (s : Store) (ops : List Op)
    (old : s.live = true → RefreshedDebit.Outdated s.ledger)
    (same : Op.ledger .refresh ∉ ops) :
    (ops.foldl (run limit key) s).ledger.own = s.ledger.own := by
  induction ops generalizing s with
  | nil => rfl
  | cons op rest ih =>
    simp only [List.mem_cons, not_or] at same
    have step : (run limit key s op).ledger.own = s.ledger.own ∧
        ((run limit key s op).live = true → RefreshedDebit.Outdated (run limit key s op).ledger) := by
      cases live : s.live with
      | false => simp [run, live]
      | true =>
        have stale := old live
        cases op with
        | ledger a =>
          have h := RefreshedDebit.outdatedStep limit s.ledger a stale
            (by intro e; exact same.1 (by rw [e]))
          cases a with
          | change c =>
            cases c <;> simp [run, live, h] <;> split <;> simp [stale]
          | _ => simp [run, live, h, stale]
        | _ => simp [run, live, stale]
    exact (ih _ step.2 same.2).trans step.1

theorem resumedNeedsRefresh (limit key : Nat) (s : Store) (ops : List Op)
    (active : s.ledger.goal.status = .active)
    (current : ∀ g n b, s.ledger.preview = some (g, n, b) → g = s.ledger.goal.generation)
    (same : Op.ledger .refresh ∉ ops) :
    ((Op.ledger (.change .stop) :: .ledger (.change .resume) :: ops).foldl
      (run limit key) s).ledger.own = s.ledger.own := by
  simp only [List.foldl_cons]
  rw [outdatedUntilRefresh _ _ _ _ _ same]
  all_goals cases live : s.live <;>
    simp [run, live, RefreshedDebit.run, GoalLifetime.applyChange, active, RefreshedDebit.Outdated]
  intro g n b ticket
  rw [current g n b ticket]
  omega

theorem removalNeedsRefresh (limit key : Nat) (s : Store) (ops : List Op)
    (noRefresh : Op.ledger .refresh ∉ ops) :
    ((Op.ledger (.membership false) :: ops).foldl (run limit key) s).ledger.own =
      s.ledger.own := by
  simp only [List.foldl_cons]
  rw [outdatedUntilRefresh _ _ _ _ _ noRefresh]
  all_goals cases live : s.live <;> simp [run, live, RefreshedDebit.run, RefreshedDebit.Outdated]

example : ([Op.ledger .refresh, .ledger (.membership false), .ledger (.membership true),
    .ledger .commit].foldl (run 1 0) {}).ledger.own = 0 := by decide

example : ([Op.ledger .refresh, .ledger (.membership false), .ledger (.membership true),
    .ledger .refresh, .ledger .commit, .loseReceipt, .ledger (.membership false),
    .lookup (some 0), .publish].foldl (run 1 0) {}).receipt = true := by decide

theorem recoverIndexed (limit key : Nat) (s : Store) (live : s.live = true)
    (indexed : s.ledger.own = 1) :
    let t := [Op.ledger .crash, .lookup (some key), .publish].foldl (run limit key) s
    t.ledger = s.ledger ∧ t.receipt = true := by
  simp [run, live, indexed]

theorem frozen (limit key : Nat) (s : Store) (dead : s.live = false) (ops : List Op) :
    ops.foldl (run limit key) s = s := by
  induction ops with
  | nil => rfl
  | cons a rest ih => simpa [run, dead] using ih

theorem rejectMismatch (limit key : Nat) (s : Store) (tx : Option Nat) (wrong : tx ≠ some key) :
    let t := [Op.lookup tx, .publish].foldl (run limit key) s
    t.receipt = s.receipt ∧ t.ledger = s.ledger := by
  cases live : s.live <;> simp [run, live, wrong]

theorem noRepairBeforeIndex (limit key : Nat) (s : Store) (empty : s.ledger.own = 0) :
    ([Op.lookup (some key), .publish].foldl (run limit key) s).receipt = s.receipt := by
  cases live : s.live <;> simp [run, live, empty]

-- A lookup raced with deletion. A delayed publisher cannot recreate the
-- receipt, even if a new Goal and a fresh budget are available.
example : ([Op.ledger .refresh, .ledger .commit, .lookup (some 7),
    .ledger (.change .stop), .ledger (.change .delete), .ledger (.change .create),
    .publish].foldl (run 1 7) {}).receipt = false := by decide

example : ([Op.ledger .refresh, .ledger .commit, .ledger .crash, .ledger (.configure 0),
    .lookup (some 7), .publish, .loseReceipt, .lookup (some 7), .publish].foldl
    (run 1 7) {}).receipt = true := by decide

end IndexedSettlement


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

-- Two retries can have the same ticket. Releasing either must leave the
-- other's deletion barrier in place, even if other tickets are interleaved.
theorem remainingReader (s : Store) (t : Nat) (two : 2 ≤ s.pins.count t) :
    run (run s (.leave t)) .delete = run s (.leave t) := by
  apply deletionBlocked _ t
  rw [← List.count_pos_iff]
  simp [run, List.count_erase_self]
  omega

example : ([Op.stop, .delete, .create, .enter 0].foldl run {}).pins = [] := by decide
example : ([Op.enter 0, .stop, .delete, .create].foldl run {}).first = 0 := by decide
example : ([Op.enter 0, .stop, .enter 0, .leave 0, .delete].foldl run {}).pins = [0] := by decide
example : ([Op.stop, .enter 0, .leave 0, .delete, .create, .enter 1].foldl run {}).pins = [1] := by decide

end Publication

namespace AgentGeneration

-- A registry commit records the set of removed agents. Rejoins, quota
-- changes, and crashes without publication contribute no removals.
abbrev Epochs := Nat → Nat

def publish (old : Epochs) (removed : List Nat) : Epochs :=
  fun a => if a ∈ removed then old a + 1 else old a

def history (old : Epochs) (changes : List (List Nat)) : Epochs :=
  changes.foldl publish old

theorem monotone (e : Epochs) (a : Nat) (xs : List (List Nat)) :
    e a ≤ history e xs a := by
  induction xs generalizing e with
  | nil => exact Nat.le_refl _
  | cons x xs ih =>
    apply Nat.le_trans _ (ih (publish e x))
    unfold publish
    split <;> omega

theorem peer (e : Epochs) (a : Nat) (xs : List (List Nat))
    (h : ∀ x ∈ xs, a ∉ x) : history e xs a = e a := by
  induction xs generalizing e with
  | nil => rfl
  | cons x xs ih =>
    change history (publish e x) xs a = _
    rw [ih _ (fun y hy => h y (by simp [hy]))]
    simp [publish, h x (by simp)]

-- Index check, epoch check and append share one critical section.
-- Already indexed work can repair its receipt without a second append.
def debit (ticket current indexed : Nat) : Nat :=
  if indexed = 0 ∧ ticket = current then indexed + 1 else indexed

theorem stale_after_removal (e : Epochs) (a : Nat) (removed : List Nat)
    (h : a ∈ removed) (later : List (List Nat)) :
    debit (e a) (history (publish e removed) later a) 0 = 0 := by
  have bound := monotone (publish e removed) a later
  have changed : publish e removed a = e a + 1 := by simp [publish, h]
  rw [changed] at bound
  have stale : e a ≠ history (publish e removed) later a := by omega
  simp [debit, stale]

theorem retry_once (t c : Nat) : debit t c 1 = 1 := by simp [debit]
theorem fresh (c : Nat) : debit c c 0 = 1 := by simp [debit]

-- A status read, preview construction and locked publication may be
-- separated by any number of registry commits. A preview that reads a
-- newer epoch must reject the old observation, never relabel its debit.
def checkedPreview (observed prepared current indexed : Nat) : Nat :=
  if observed = prepared then debit prepared current indexed else indexed

-- A smaller kernel can skip the intermediate read by carrying the original
-- epoch to the existing locked comparison. This requires no epoch rewind.
theorem oneRead (observed prepared current indexed : Nat)
    (first : observed ≤ prepared) (last : prepared ≤ current) :
    checkedPreview observed prepared current indexed = debit observed current indexed := by
  unfold checkedPreview debit
  grind

theorem delayedPreview (e : Epochs) (a indexed : Nat) (before after : List (List Nat)) :
    let prepared := history e before
    let current := history prepared after
    checkedPreview (e a) (prepared a) (current a) indexed =
      debit (e a) (history e (before ++ after) a) indexed := by
  intro prepared current
  have eq := oneRead (e a) (prepared a) (current a) indexed
    (monotone e a before) (monotone prepared a after)
  simpa [history, List.foldl_append, prepared, current] using eq

example : checkedPreview 0 1 1 0 = 0 := by decide
example : checkedPreview 1 2 2 0 = 0 := by decide
example : checkedPreview 1 1 2 0 = 0 := by decide
example : checkedPreview 1 2 2 1 = 1 := by decide
example : checkedPreview 2 2 2 0 = 1 := by decide
example : checkedPreview 2 2 2 1 = 1 := by decide
example : history (fun _ => 0) [[1], []] 1 = 1 := by decide

end AgentGeneration

namespace RecoveryChain

-- After an authorized writeback for one immutable Turn. A fresh command
-- serializes at the current owner. Its journal may lag both business rows.
-- Refinements append obligations to the same Todo. No discharge, retirement,
-- physical data loss or unrelated ledger repair occurs in this interval.
structure Head where
  ledger : State
  todo : Nat
  obligations : List Nat
  revision : Nat
  writeReceipt : Bool := false
  journalWrite : Bool := false
  committed : Bool := false

inductive Command where
  | refine (requirement : Nat)
  | replayWrite
  | repairWrite
  | acknowledgeWrite
  | spend (observed : Nat)
  | repairDebit
  | publish
  | crash

def apply (s : Head) : Command → Head
  | .refine id => {s with obligations := id :: s.obligations, revision := s.revision + 1}
  | .replayWrite =>
    let next := step s.ledger (.write s.ledger.epoch true 0)
    if next.writes > s.ledger.writes then {s with ledger := next, revision := s.revision + 1}
    else s
  | .repairWrite => {s with writeReceipt := true}
  | .acknowledgeWrite => if s.writeReceipt then {s with journalWrite := true} else s
  | .spend seen => if s.journalWrite then
      {s with ledger := step s.ledger (.spend true true seen)} else s
  | .repairDebit => {s with ledger := step s.ledger (.repair true)}
  | .publish => if s.ledger.receipt then {s with committed := true} else s
  | .crash => s

def Sound (s : Head) : Prop :=
  Safe s.ledger ∧ s.ledger.writes = 1 ∧ s.ledger.live = true ∧
  (s.journalWrite → s.writeReceipt) ∧ (s.ledger.debits = 1 → s.journalWrite) ∧
  (s.committed → s.ledger.receipt)

def additions : List Command → List Nat
  | [] => []
  | .refine id :: rest => additions rest ++ [id]
  | _ :: rest => additions rest

theorem preserve (s : Head) (cmd : Command) (h : Sound s) :
    Sound (apply s cmd) ∧ s.ledger.debits ≤ (apply s cmd).ledger.debits := by
  cases cmd <;> simp [Sound, Safe, apply, step] at * <;> grind

theorem schedules (cmds : List Command) (s : Head) (h : Sound s) :
    let t := cmds.foldl apply s
    Sound t ∧ t.todo = s.todo ∧ t.revision = s.revision + (additions cmds).length ∧
    t.obligations = additions cmds ++ s.obligations ∧ s.ledger.debits ≤ t.ledger.debits := by
  induction cmds generalizing s with
  | nil => simp [h, additions]
  | cons c cs ih =>
    obtain ⟨hs, hd⟩ := preserve s c h
    obtain ⟨ht, todo, rev, pending, count⟩ := ih (apply s c) hs
    refine ⟨ht, ?_, ?_, ?_, Nat.le_trans hd count⟩
    all_goals
      simp only [List.foldl_cons, todo, rev, pending]
      cases c <;> simp [apply, additions, step, h.2.1, List.append_assoc] <;> grind

-- Within the live, loss-free interval each prefix must preserve durable facts.
theorem durable (s : Head) (h : Sound s) (cs : List Command) :
    let t := cs.foldl apply s
    (s.writeReceipt → t.writeReceipt) ∧ (s.ledger.receipt → t.ledger.receipt) ∧
    (s.committed → t.committed) := by
  induction cs generalizing s with
  | nil => simp
  | cons c rest ih =>
    obtain ⟨wr, dr, done⟩ := ih (apply s c) (preserve s c h).1
    simp only [List.foldl_cons]
    refine ⟨fun h => wr ?_, fun h => dr ?_, fun h => done ?_⟩
    all_goals cases c <;> simp [apply, step, h] <;> grind

-- For any successful prefix and arbitrary later retries or refinements,
-- preserve every occurrence of each requirement, irrespective of ordering.
theorem committed_prefix (s : Head) (h : Sound s) (pre post : List Command)
    (published : (pre.foldl apply s).committed) :
    let t := post.foldl apply (pre.foldl apply s)
    t.committed ∧ t.writeReceipt ∧ t.ledger.receipt ∧ t.ledger.debits = 1 ∧
    t.obligations.Perm (additions post ++ additions pre ++ s.obligations) := by
  obtain ⟨hs, _, _, first, _⟩ := schedules pre s h
  obtain ⟨⟨safe, _, _, logged, spent, paid⟩, _, _, last, _⟩ := schedules post _ hs
  have done := (durable _ hs post).2.2 published
  have debit := safe.2.2 (paid done)
  refine ⟨done, logged (spent debit), paid done, debit, ?_⟩
  rw [last, first, List.append_assoc]

-- Progress requires an uninterrupted matching retry. An infinite sequence
-- of crashes alone cannot force settlement.
theorem complete (s : Head) (h : Sound s) :
    let t := [Command.repairWrite, .acknowledgeWrite, .spend 0, .repairDebit, .publish].foldl apply s
    t.committed ∧ t.ledger.debits = 1 := by
  simp [Sound, Safe, apply, step] at *
  grind

-- The four process exits in the CLI regression. In particular, a durable
-- debit can have no receipt, and both receipts can precede publication.
def written : Head := {ledger := {writes := 1}, todo := 1, obligations := [], revision := 1}
example : Sound written := by simp [written, Sound, Safe]

-- Write rows, debit rows, write receipts, journaled write, debit receipts,
-- published status, authority revision and newest-first requirement identities.
structure Cut where
  writes : Nat
  debits : Nat
  writeReceipts : Nat
  journalWrite : Nat
  debitReceipts : Nat
  committed : Nat
  revision : Nat
  obligations : List Nat
  deriving DecidableEq

def observedCuts (s : Head) : List Command → List Cut
  | [] => []
  | .crash :: rest =>
    ⟨s.ledger.writes, s.ledger.debits, s.writeReceipt.toNat, s.journalWrite.toNat,
     s.ledger.receipt.toNat, s.committed.toNat, s.revision, s.obligations⟩ ::
      observedCuts (apply s .crash) rest
  | cmd :: rest => observedCuts (apply s cmd) rest

def exportTrace := observedCuts written [
    .crash, .refine 2, .replayWrite, .repairWrite, .acknowledgeWrite, .spend 0, .crash,
    .refine 3, .spend 0, .repairDebit, .crash, .spend 0, .publish, .crash]

example : exportTrace =
    [⟨1, 0, 0, 0, 0, 0, 1, []⟩, ⟨1, 1, 1, 1, 0, 0, 2, [2]⟩,
     ⟨1, 1, 1, 1, 1, 0, 3, [3, 2]⟩, ⟨1, 1, 1, 1, 1, 1, 3, [3, 2]⟩] := by decide

end RecoveryChain

-- One admitted legacy debit and its original source marker. "retired" stays
-- true through any number of same-name recreations. Parent death drops flock,
-- but a live native claim still excludes deletion. Claim and reclamation use
-- the same token-specific exclusive file and recheck ownership under it.
namespace NativeHandoff

structure State where
  parent : Bool := true
  pending : Bool := true
  claimed : Bool := false
  retired : Bool := false
  written : Bool := false
  polluted : Bool := false
  changed : Bool := false
  staleCharge : Bool := false

inductive Op where
  | parentExit | claim | childExit | commit | delete | reconfigure | stop | resume | removeMember | addMember

def run (s : State) : Op → State
  -- Stop alone allows this admitted debit to finish. Resuming and
  -- revoking membership invalidate the old observation like a limit edit.
  -- Re-adding a member does not recreate a consumed source marker.
  | .stop | .addMember => s
  | .resume | .removeMember | .reconfigure =>
    -- A live parent holds the marker until handoff. Reclaiming a dead
    -- parent's unclaimed marker invalidates the old request before writing.
    if s.claimed || (s.pending && s.parent) then s
    else { s with changed := true, pending := false }
  | .parentExit => { s with parent := false }
  | .claim =>
    if s.pending && !s.retired then { s with pending := false, claimed := true } else s
  | .childExit => { s with pending := false, claimed := false }
  | .commit =>
    if s.claimed then { s with written := true, polluted := s.retired, staleCharge := s.changed, claimed := false } else s
  | .delete =>
    if !s.parent && !s.claimed then { s with retired := true } else s

def safe (s : State) : Prop :=
  s.polluted = false ∧ (s.claimed = true → s.retired = false ∧ s.pending = false) ∧
    (s.written = true → s.pending = false ∧ s.claimed = false) ∧
    s.staleCharge = false ∧ (s.changed = true → s.pending = false ∧ s.claimed = false)

theorem step (s : State) (op : Op) (h : safe s) : safe (run s op) := by
  cases op <;> simp [safe, run] at * <;> (try split) <;> simp_all <;> grind

theorem schedules (ops : List Op) (s : State) (h : safe s) : safe (ops.foldl run s) := by
  induction ops generalizing s with
  | nil => exact h
  | cons op rest ih => exact ih _ (step s op h)

theorem noLateDebit (ops : List Op) : (ops.foldl run {}).polluted = false :=
  (schedules ops {} (by simp [safe])).1

example : ([Op.parentExit, .delete, .claim, .commit].foldl run {}).written = false := by decide
example : ([Op.claim, .parentExit, .delete, .commit].foldl run {}).written = true := by decide
example : ([Op.claim, .parentExit, .childExit, .delete].foldl run {}).retired = true := by decide

theorem noStaleCharge (ops : List Op) : (ops.foldl run {}).staleCharge = false :=
  (schedules ops {} (by simp [safe])).2.2.2.1

example : ([Op.parentExit, .reconfigure, .claim, .commit].foldl run {}).written = false := by decide
example : ([Op.claim, .parentExit, .reconfigure].foldl run {}).changed = false := by decide
example : ([Op.claim, .parentExit, .reconfigure, .commit, .reconfigure].foldl run {}).changed = true := by decide

example : ([Op.parentExit, .stop, .resume, .claim, .commit].foldl run {}).written = false := by decide
example : ([Op.parentExit, .removeMember, .claim, .commit].foldl run {}).written = false := by decide
example : ([Op.claim, .parentExit, .stop, .commit].foldl run {}).written = true := by decide

-- After losing the marker an old child cannot create a debit, even
-- after re-registration. A debit already written remains accounted for.
theorem released (s : State) (pending : s.pending = false) (claimed : s.claimed = false)
    (ops : List Op) : (ops.foldl run s).written = s.written := by
  induction ops generalizing s with
  | nil => rfl
  | cons op rest ih =>
    have h : (run s op).pending = false ∧ (run s op).claimed = false ∧
        (run s op).written = s.written := by
      cases op <;> simp [run, pending, claimed] <;> split <;> simp [pending, claimed]
    exact (ih _ h.1 h.2.1).trans h.2.2

theorem rejoinCannotRestoreClaim (later : List Op) :
    (([Op.parentExit, .removeMember, .addMember] ++ later).foldl run {}).written = false := by
  rw [List.foldl_append]
  exact released _ rfl rfl later

end NativeHandoff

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

namespace CrashRecovery.GoalLifetime

-- Hold all non-generation inputs constant. Only a publication already
-- admitted before a single stop may proceed while the Goal is stopped.
def turnDecisions (ticket member current peer : Nat) (stopped : Bool) : Bool × Bool × Bool :=
  let live := admits ⟨if stopped then .stopped else .active, current⟩ ticket && member == peer
  let publish := (live || (stopped && current == ticket + 1)) && member == peer
  (live, publish, live)

theorem memberMismatch (ticket member current peer : Nat) (stopped : Bool) (h : member ≠ peer) :
    turnDecisions ticket member current peer stopped = (false, false, false) := by
  simp [turnDecisions, h]

open AgentGeneration

-- One committed removal is enough. Later rejoining, rebuilding a Goal
-- from old fields and retrying a journal cannot rewind the writer's history.
theorem afterRemoval (e : Epochs) (a ticket current : Nat) (stopped : Bool)
    (removed : List Nat) (h : a ∈ removed) (later : List (List Nat)) :
    let now := history (publish e removed) later a
    turnDecisions ticket (e a) current now stopped = (false, false, false) ∧
    debit (e a) now 0 = 0 ∧ debit (e a) now 1 = 1 := by
  have stale := stale_after_removal e a removed h later
  have ne : e a ≠ history (publish e removed) later a := by
    intro eq
    simp [debit, eq] at stale
  exact ⟨memberMismatch _ _ _ _ _ ne, stale, retry_once ..⟩

#guard turnDecisions 0 0 0 (history (fun _ => 0) [[0], [], [0], []] 0) false ==
  (false, false, false)
#guard turnDecisions 0 0 1 1 true == (false, false, false)
#guard turnDecisions 0 0 1 0 true == (false, true, false)

end CrashRecovery.GoalLifetime
