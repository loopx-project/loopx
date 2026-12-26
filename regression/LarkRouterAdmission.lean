import Std

/- A single receiving SQLite transaction binds a source to its Turn before invoking the host.
   A surviving independent attempt marker prevents resubmission after receiver rollback.
   A volatile queue entry itself cannot execute a host or create a matter. -/
namespace LarkRouterAdmission

inductive Receipt where
  | absent | queued | started | withdrawn
  deriving DecidableEq

structure SourceState where
  receipt : Receipt
  witness : Bool
  hostStarts : Nat
  deriving DecidableEq

def start (s : SourceState) : SourceState :=
  if !s.witness && (s.receipt == .absent || s.receipt == .queued) then
    ⟨.started, true, s.hostStarts + 1⟩
  else s

theorem replay (s : SourceState) : start (start s) = start s := by
  rcases s with ⟨r, w, n⟩
  cases r <;> cases w <;> rfl

theorem rollback_with_witness (n : Nat) (restored : Receipt) :
    (start ⟨restored, true, n⟩).hostStarts = n := by cases restored <;> rfl

theorem recover_queue (n : Nat) : start ⟨.queued, false, n⟩ = ⟨.started, true, n+1⟩ := rfl

inductive TurnEnd where
  | completed | cancelled | failed
  deriving DecidableEq

def awaitingReview (ending : TurnEnd) (proposal : Option Nat) : Bool :=
  ending != .completed && proposal.isNone

theorem cancelled_without_proposal : awaitingReview .cancelled none = true := rfl

theorem cancelled_with_proposal (todoId : Nat) :
    awaitingReview .cancelled (some todoId) = false := rfl

structure Binding where
  router : Nat
  receiver : Nat
  deriving DecidableEq

def transfer (b : Binding) (source target : Nat) (authorized : Bool) : Binding :=
  if authorized && b.router == source && b.receiver == source then ⟨target, target⟩ else b

def admit (b : Binding) (s : SourceState) : SourceState :=
  if b.router == b.receiver then start s else s

theorem automatic_handover (source target n : Nat) :
    admit (transfer ⟨source, source⟩ source target true) ⟨.queued, false, n⟩ =
      ⟨.started, true, n + 1⟩ := by simp [transfer, admit, recover_queue]

theorem manual_rebind {source target : Nat} (changed : target ≠ source) (s : SourceState) :
    admit (transfer ⟨target, source⟩ source target false) s = s := by simp [transfer, admit, changed]

def dispatch (states : Nat → SourceState) (sourceId : Nat) : Nat → SourceState :=
  fun key => if key = sourceId then start (states key) else states key

theorem independent_id (states : Nat → SourceState) {a b : Nat} (independent : a ≠ b) :
    dispatch (dispatch states a) b a = start (states a) := by simp [dispatch, independent]

inductive ProposalDecision where
  | create | reuse | reconcile
  deriving DecidableEq

def proposal (recorded : Option Nat) (intent : Nat) (originalPresent : Bool) : ProposalDecision :=
  match recorded with
  | none => .create
  | some previous => if originalPresent && previous == intent then .reuse else .reconcile

theorem reused_intent (intent : Nat) : proposal (some intent) intent true = .reuse := by
  simp [proposal]

theorem changed_intent {recorded fresh : Nat} (changed : recorded ≠ fresh) :
    proposal (some recorded) fresh true = .reconcile := by simp [proposal, changed]

theorem missing_original (recorded intent : Nat) : proposal (some recorded) intent false = .reconcile := rfl


#print axioms replay
#print axioms rollback_with_witness
#print axioms recover_queue
#print axioms cancelled_without_proposal
#print axioms cancelled_with_proposal
#print axioms automatic_handover
#print axioms manual_rebind
#print axioms independent_id
#print axioms reused_intent
#print axioms changed_intent
#print axioms missing_original
end LarkRouterAdmission
