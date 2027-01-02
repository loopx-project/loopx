import Std

namespace FoldParity

-- Entries carry an independent evidence label. A previous marker is
-- retained, even if it names the Todo currently being folded.
structure Entry where
  todo : Nat
  marker : Bool
  evidence : Nat
  deriving DecidableEq

def bound (todo : Nat) (e : Entry) : Bool := e.todo == todo && !e.marker

def retainedPrefix (todo : Nat) (xs : List Entry) := xs.takeWhile fun e => !(bound todo e)

theorem beforeSpan (todo : Nat) (pre tail : List Entry) (first : Entry)
    (retained : ∀ e ∈ pre, bound todo e = false) (covered : bound todo first = true) :
    retainedPrefix todo (pre ++ first :: tail) = pre := by
  induction pre with
  | nil => simp [retainedPrefix, covered]
  | cons h rest ih =>
    have next := ih (fun e he => retained e (List.mem_cons_of_mem _ he))
    simp [retainedPrefix] at next
    simp [retainedPrefix, retained h (by simp), next]

theorem markerRetained (todo proof : Nat) (tail : List Entry) :
    retainedPrefix todo (⟨todo, true, proof⟩ :: tail) =
      ⟨todo, true, proof⟩ :: retainedPrefix todo tail := by
  simp [retainedPrefix, bound]

-- Compare actual prefix sequences before encoding. Digest binding and
-- byte-level serialization are external assumptions.
def eligible (todo : Nat) (saved live : List Entry) (sameSource : Bool) : Bool :=
  decide (retainedPrefix todo saved = retainedPrefix todo live) && sameSource

theorem changedAncestor (todo : Nat) (left right tail : List Entry) (first : Entry)
    (l : ∀ e ∈ left, bound todo e = false) (r : ∀ e ∈ right, bound todo e = false)
    (covered : bound todo first = true) (changed : left ≠ right) :
    eligible todo (left ++ first :: tail) (right ++ first :: tail) true = false := by
  simp [eligible, beforeSpan todo left tail first l covered,
    beforeSpan todo right tail first r covered, changed]

-- A delivered receipt carries unresolved facts forward without discharge.
def insertFact (prior : List Nat) (id : Nat) :=
  if prior.contains id then prior else prior ++ [id]

def carry (prior added : List Nat) := added.foldl insertFact prior

theorem carryPrior (prior added : List Nat) (id : Nat) (h : id ∈ prior) :
    id ∈ carry prior added := by
  unfold carry
  induction added generalizing prior with
  | nil => exact h
  | cons a rest ih =>
    apply ih
    unfold insertFact
    split <;> simp [h]

theorem obligationsSurvive (prior : List Nat) (turns : List (List Nat)) (id : Nat)
    (pending : id ∈ prior) : id ∈ turns.foldl carry prior := by
  induction turns generalizing prior with
  | nil => exact pending
  | cons added rest ih =>
    simp only [List.foldl_cons]
    exact ih _ (carryPrior prior added id pending)

-- The journal belongs to the current Goal and agent. Cross-epoch and
-- uncommitted inputs do not supply an inherited set.
def forward (sameEpoch committed replayed receipt : Bool) (prior added : List Nat) :=
  if sameEpoch && committed && replayed && receipt then carry prior added else added

theorem inheritedOnlyFromDelivery (e c r f : Bool) (prior added : List Nat) (id : Nat)
    (pending : id ∈ prior) (absent : id ∉ added) :
    id ∈ forward e c r f prior added ↔ e ∧ c ∧ r ∧ f := by
  simp [forward, and_assoc]
  split <;> simp_all [carryPrior prior added id pending]

-- Valid hook inputs, with optional event and anchor pins. The host epoch
-- after its lifecycle transition is the only current one.
def hook (live : Nat) (event anchor : Option Nat) (cached observed : Bool) : Bool × Bool × Bool :=
  let deliver := event.getD live == live && anchor.getD live == live
  (deliver, deliver && cached, deliver && !cached && !observed)

theorem delayed (live old : Nat) (other : Option Nat) (cached observed : Bool)
    (changed : old ≠ live) :
    hook live (some old) other cached observed = (false, false, false) ∧
    hook live other (some old) cached observed = (false, false, false) := by
  simp [hook, changed]

theorem noRepeat (live : Nat) (event anchor : Option Nat) (observed : Bool) :
    (hook live event anchor true observed).2.2 = false := by
  simp [hook]

-- Contiguous covered-span partition & post-settlement suffix conservation.
def coveredSpan (todo : Nat) (xs : List Entry) (n : Nat) :
    Option (List Entry × List Entry × List Entry) :=
  let rest := xs.dropWhile fun e => !(bound todo e)
  if 0 < n && (rest.take n).length == n && (rest.take n).all (bound todo) then
    some (retainedPrefix todo xs, rest.take n, rest.drop n)
  else none

def projectSpan (todo : Nat) (saved live : List Entry) (covered : List Nat) (receiptEv : Nat) :
    Option (List Entry) :=
  if retainedPrefix todo saved == retainedPrefix todo live then
    match coveredSpan todo live covered.length with
    | some (pre, mid, post) =>
      if mid.map Entry.evidence == covered then some (pre ++ post ++ [⟨todo, true, receiptEv⟩]) else none
    | none => none
  else none

theorem spanPreservesPrefixAndSuffix (todo : Nat) (saved live : List Entry)
    (covered : List Nat) (r : Nat) (next : List Entry)
    (h : projectSpan todo saved live covered r = some next) :
    ∃ pre mid post, pre = retainedPrefix todo saved ∧ pre = retainedPrefix todo live ∧
      (∀ e ∈ mid, bound todo e = true) ∧ mid.map Entry.evidence = covered ∧
      live = pre ++ mid ++ post ∧ next = pre ++ post ++ [⟨todo, true, r⟩] := by
  unfold projectSpan at h; split at h <;> try simp at h
  rename_i hpre
  cases hcs : coveredSpan todo live covered.length with
  | none => simp [hcs] at h
  | some t =>
    rcases t with ⟨pre, mid, post⟩; simp [hcs] at h
    unfold coveredSpan at hcs; dsimp only at hcs; split at hcs
    · rename_i hv
      simp only [Option.some.injEq, Prod.mk.injEq] at hcs; rcases hcs with ⟨rfl, rfl, rfl⟩
      simp only [Bool.and_eq_true, decide_eq_true_eq, beq_iff_eq, List.all_eq_true] at hv
      refine ⟨_, _, List.drop covered.length (live.dropWhile fun e => !(bound todo e)),
        (beq_iff_eq.mp hpre).symm, rfl, hv.2, h.1, ?_, by simp [← h.2, List.append_assoc]⟩
      rw [List.append_assoc, List.take_append_drop]; simp [retainedPrefix, List.takeWhile_append_dropWhile]
    · simp at hcs

theorem spanRejectsAncestorDrift (todo : Nat) (saved live : List Entry) (covered : List Nat) (r : Nat)
    (drift : retainedPrefix todo saved ≠ retainedPrefix todo live) :
    projectSpan todo saved live covered r = none := by simp [projectSpan, drift]

theorem spanRejectsTamperOrInterleave (todo : Nat) (saved live : List Entry) (covered : List Nat) (r : Nat)
    (bad : coveredSpan todo live covered.length = none ∨
      ∃ pre mid post, coveredSpan todo live covered.length = some (pre, mid, post) ∧ mid.map Entry.evidence ≠ covered) :
    projectSpan todo saved live covered r = none := by
  unfold projectSpan; rcases bad with hnone | ⟨pre, mid, post, hsome, hne⟩ <;> (split <;> simp_all)

theorem markerSurvivesFutureFolds (foldTodo todo r : Nat) (pre tail : List Entry)
    (hpre : ∀ e ∈ pre, bound foldTodo e = false) :
    retainedPrefix foldTodo (pre ++ ⟨todo, true, r⟩ :: tail) =
      pre ++ ⟨todo, true, r⟩ :: retainedPrefix foldTodo tail := by
  induction pre with
  | nil => simp [retainedPrefix, bound]
  | cons hd rest ih =>
    have hrest := ih (fun e he => hpre e (List.mem_cons_of_mem _ he))
    simp [retainedPrefix] at hrest ⊢; simp [hpre hd (by simp), hrest]

-- 7-field VerifiedScopeIdentity close gate and basis-mutation replay contract.
structure ScopeId where
  (goal todo epoch childScope candidateSha acceptanceDigest verifierVersion : Nat)
  deriving DecidableEq

structure EvCheck where
  (roleOk : Bool) (scope : ScopeId) (readable : Bool)
  deriving DecidableEq

def admitClose (expected receiptScope : ScopeId)
    (passed openObligations overlapLow : Bool) (oracle source summary : EvCheck) : Bool :=
  receiptScope == expected && passed && !openObligations && overlapLow &&
    (oracle.roleOk && oracle.scope == expected && oracle.readable) &&
    (source.roleOk && source.scope == expected && source.readable) &&
    (summary.roleOk && summary.scope == expected && summary.readable)

theorem closeRequiresAll (expected receiptScope : ScopeId)
    (passed openObl overlapLow : Bool) (o s m : EvCheck) :
    admitClose expected receiptScope passed openObl overlapLow o s m = true ↔
      receiptScope = expected ∧ passed = true ∧ openObl = false ∧ overlapLow = true ∧
      (o.roleOk = true ∧ o.scope = expected ∧ o.readable = true) ∧
      (s.roleOk = true ∧ s.scope = expected ∧ s.readable = true) ∧
      (m.roleOk = true ∧ m.scope = expected ∧ m.readable = true) := by
  simp [admitClose, and_assoc]

def admitReplay (nextTurnProjection : Bool) (foldedTodo reqTodo : Nat)
    (sameEpoch sameDigest openObligations evidenceReadable : Bool) : Bool :=
  sameEpoch && !openObligations && evidenceReadable &&
    ((nextTurnProjection && reqTodo != foldedTodo) || (reqTodo == foldedTodo && sameDigest))

theorem replayRejectsBasisDrift (nextTurn : Bool) (foldedTodo reqTodo : Nat)
    (sameEpoch openObl readable : Bool) (sameTodo : reqTodo = foldedTodo) :
    admitReplay nextTurn foldedTodo reqTodo sameEpoch false openObl readable = false := by
  subst sameTodo; simp [admitReplay]

theorem replayRejectsEpochOblOrEvidence (nextTurn : Bool) (foldedTodo reqTodo : Nat)
    (sameEpoch sameDigest openObl readable : Bool)
    (bad : sameEpoch = false ∨ openObl = true ∨ readable = false) :
    admitReplay nextTurn foldedTodo reqTodo sameEpoch sameDigest openObl readable = false := by
  rcases bad with rfl | rfl | rfl <;> simp [admitReplay]

theorem successorDigestPreservesPredecessor (foldedTodo reqTodo : Nat) (sameDigest : Bool)
    (distinct : reqTodo ≠ foldedTodo) :
    admitReplay true foldedTodo reqTodo true sameDigest false true = true := by
  simp [admitReplay, distinct]

-- A valid observation includes digest verification. Only a heal effect writes a mirror.
inductive StoreObs where
  | absent | corrupt | valid (digest : Nat)
  deriving DecidableEq

inductive StoreEffect where
  | empty | conflict | agree | healFile | healSqlite
  deriving DecidableEq

def reconcile (file sql : StoreObs) : StoreEffect :=
  match file, sql with
  | .corrupt, _ | _, .corrupt => .conflict
  | .absent, .absent => .empty
  | .absent, .valid _ => .healFile
  | .valid _, .absent => .healSqlite
  | .valid a, .valid b => if a = b then .agree else .conflict

def admitFoldStore (file sql : StoreObs) (sameEpoch receiptIntact : Bool) : Bool :=
  match reconcile file sql with
  | .empty | .conflict => false
  | _ => sameEpoch && receiptIntact

theorem storeConflict (f s : StoreObs) (e r : Bool)
    (bad : f = .corrupt ∨ s = .corrupt ∨
      ∃ a b, f = .valid a ∧ s = .valid b ∧ a ≠ b) :
    reconcile f s = .conflict ∧ admitFoldStore f s e r = false := by
  rcases bad with rfl | rfl | ⟨a, b, rfl, rfl, h⟩
  · simp [admitFoldStore, reconcile]
  · cases f <;> simp [admitFoldStore, reconcile]
  · simp [admitFoldStore, reconcile, h]

theorem storeAdmission (f s : StoreObs) (e r : Bool) :
    admitFoldStore f s e r = true ↔ e ∧ r ∧
      ∃ d, (f = .valid d ∧ s = .valid d) ∨
           (f = .absent ∧ s = .valid d) ∨ (f = .valid d ∧ s = .absent) := by
  cases f <;> cases s <;> simp [admitFoldStore, reconcile]
  rename_i a b
  by_cases h : a = b <;> simp [h, Ne.symm]

theorem staleStore (f s : StoreObs) (e r : Bool) (bad : e = false ∨ r = false) :
    admitFoldStore f s e r = false := by
  rcases bad with rfl | rfl <;> simp [← Bool.not_eq_true, storeAdmission]

example : reconcile .corrupt (.valid 1) = .conflict := by decide
example : admitFoldStore (.valid 1) (.valid 2) true true = false := by decide
example : admitFoldStore (.valid 1) (.valid 1) false true = false := by decide
example : admitFoldStore .absent (.valid 1) true false = false := by decide

end FoldParity
