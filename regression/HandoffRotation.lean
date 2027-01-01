-- One verified token continuously present in a source epoch. Selection here
-- precedes the bounded latest-four policy. Accounted includes deliberate
-- evictions: eligibility is not proof of display or of model retention.
namespace HandoffRotation

def eligible (sameEpoch prior covered delivered : Bool) : Bool :=
  !(sameEpoch && (prior || (covered && delivered)))

theorem pending (prior : Bool) : eligible true prior true false = !prior := by
  cases prior <;> rfl

theorem independent (prior covered delivered : Bool) :
    eligible false prior covered delivered = true := by rfl

-- Each round stages this live token only if it is still eligible. The host
-- may interrupt before acknowledging. The last selection is the rotation.
def trace (prior : Bool) : List Bool → List Bool
  | [] => [eligible true prior false false]
  | ack :: rest =>
    let staged := eligible true prior false false
    let sent := staged && ack
    sent :: trace (!(eligible true prior staged ack)) rest

theorem once (prior : Bool) (rounds : List Bool) :
    (trace prior rounds).count true = if prior then 0 else 1 := by
  induction rounds generalizing prior with
  | nil => cases prior <;> decide +revert
  | cons ack rest ih =>
    rw [trace, List.count_cons, ih]
    cases prior <;> cases ack <;> decide +revert

-- Multi-token, multi-epoch compaction lifecycle matching updateNativeContextLifecycle.
structure Page where
  (epoch : Nat) (folds covered prior : List Nat) (delivered : Bool)
  deriving DecidableEq

structure State where
  (epoch : Nat) (live : List Nat) (handoff : Option Page)
  deriving DecidableEq

inductive Step | addFold (tok : Nat) | preCompact | ack | rotate (nextEpoch : Nat) | clearSession
  deriving DecidableEq

def latest4 (xs : List Nat) : List Nat := xs.drop (xs.length - 4)
def unseen (live accounted : List Nat) : List Nat := live.filter (fun t => !accounted.contains t)
def mkPage (epoch : Nat) (rows prior : List Nat) : Option Page :=
  if rows.isEmpty then none else some { epoch, folds := latest4 rows, covered := rows, prior, delivered := false }

def stagePage (epoch : Nat) (live : List Nat) : Option Page → Option Page
  | none => mkPage epoch live []
  | some p =>
    if p.epoch == epoch then
      if !p.delivered then some p
      else
        let acc := p.prior ++ p.covered ++ p.folds
        (mkPage epoch (unseen live acc) (live.filter acc.contains)).or (some p)
    else (mkPage epoch live []).or (some p)

def rotatePage (epoch nextEpoch : Nat) (live : List Nat) : Option Page → Option Page
  | none => mkPage nextEpoch live []
  | some p =>
    if p.epoch == epoch then
      if !p.delivered && !p.folds.isEmpty then
        let retained := p.folds.filter (fun t => !p.prior.contains t)
        let fresh := unseen live (p.prior ++ p.covered ++ p.folds)
        if fresh.isEmpty && retained.length == p.folds.length then some { p with epoch := nextEpoch }
        else mkPage nextEpoch (retained ++ fresh) []
      else mkPage nextEpoch (unseen live (if p.delivered then p.prior ++ p.covered ++ p.folds else p.prior)) []
    else mkPage nextEpoch live []

def step (s : State) : Step → State × List Nat
  | .addFold tok => (if s.live.contains tok then s else { s with live := s.live ++ [tok] }, [])
  | .preCompact => ({ s with handoff := stagePage s.epoch s.live s.handoff }, [])
  | .ack => match s.handoff with
    | some p => if !p.delivered then ({ s with handoff := some { p with delivered := true } }, p.folds) else (s, [])
    | none => (s, [])
  | .rotate nextEpoch =>
    if nextEpoch == s.epoch then (s, [])
    else ({ epoch := nextEpoch, live := [], handoff := rotatePage s.epoch nextEpoch s.live s.handoff }, [])
  | .clearSession => ({ epoch := s.epoch + 1, live := [], handoff := none }, [])

def run : List Step → State → State × List Nat
  | [], s => (s, [])
  | st :: rest, s => let (s', out) := step s st; let (s'', outs) := run rest s'; (s'', out ++ outs)

def foldsBounded : Option Page → Prop | none => True | some p => p.folds.length ≤ 4

theorem latest4_length_le (xs : List Nat) : (latest4 xs).length ≤ 4 := by simp [latest4]; omega

private theorem mkPage_bounded (e : Nat) (rows pr : List Nat) : foldsBounded (mkPage e rows pr) := by
  unfold mkPage; split <;> simp [foldsBounded, latest4_length_le]

private theorem or_bounded (a b : Option Page) (ha : foldsBounded a) (hb : foldsBounded b) :
    foldsBounded (a.or b) := by cases a <;> simp_all [Option.or, foldsBounded]

private theorem step_folds_bounded (s : State) (st : Step) (h : foldsBounded s.handoff) :
    foldsBounded (step s st).1.handoff := by
  rcases s with ⟨ep, lv, ho⟩; cases st <;> simp only [step]
  · split <;> exact h
  · cases ho <;> dsimp [stagePage] <;> repeat (first | split | exact h | apply or_bounded | apply mkPage_bounded)
  · cases ho with | none => trivial | some p => dsimp; split <;> exact h
  · split
    · exact h
    · cases ho <;> dsimp [rotatePage] <;> repeat (first | split | exact h | apply mkPage_bounded)
  · trivial

theorem page_folds_bounded (steps : List Step) (s : State) (h : foldsBounded s.handoff := by trivial) :
    match (run steps s).1.handoff with | none => True | some p => p.folds.length ≤ 4 := by
  induction steps generalizing s with
  | nil => exact h
  | cons st rest ih => exact ih (step s st).1 (step_folds_bounded s st h)

theorem clear_drops_handoff (s : State) :
    (step s .clearSession).1.handoff = none ∧ (step s .clearSession).2 = [] := by simp [step]

theorem evicted_covered_not_unseen (live accounted : List Nat) (tok : Nat)
    (h : tok ∈ accounted) : tok ∉ unseen live accounted := by simp [unseen, h]

theorem ack_delivered_noop (s : State) (p : Page) (hp : s.handoff = some p) (hd : p.delivered = true) :
    (step s .ack).2 = [] ∧ (step s .ack).1 = s := by simp [step, hp, hd]

end HandoffRotation
