import Std

/- Single recipient, one deduplication window. Natural numbers stand for verified
   identities before hashing. The destination predicate models the explicit-parent
   readback path; native thread-only evidence requires separate provider tests. -/
namespace StewardReturnIdentity

def post (key : Nat) (inbox : List Nat) : List Nat :=
  if key ∈ inbox then inbox else key :: inbox

theorem retry_preserves_inbox (key : Nat) (inbox : List Nat) :
    post key (post key inbox) = post key inbox := by
  by_cases h : key ∈ inbox <;> simp [post, h]

theorem distinct_results_with_equal_text_remain_distinct (a b : Nat) (different : b ≠ a) :
    post b (post a []) = [b, a] := by
  simp [post, different]

theorem content_only_key_collapses_two_results (content : Nat) :
    post content (post content []) = [content] := by simp [post]

def verifiedDirectReply (expectedChat expectedParent : Nat)
    (chat parent : Option Nat) (contentMatches : Bool) : Prop :=
  chat = some expectedChat ∧ parent = some expectedParent ∧ contentMatches = true

theorem matching_text_cannot_confirm_wrong_route
    (chat parent : Nat) (observedChat observedParent : Option Nat)
    (mismatch : observedChat ≠ some chat ∨ observedParent ≠ some parent) :
    ¬ verifiedDirectReply chat parent observedChat observedParent true := by
  rintro ⟨hc, hp, _⟩
  rcases mismatch with h | h
  · exact h hc
  · exact h hp

/- One exact single-text admission. Instants represent parsed UTC microseconds.
   A provider write already in flight remains outside this dispatch predicate. -/
def mayDispatch (start deadline now : Int) (sameRevision sameToken firstDispatchRecorded replay : Bool) : Prop :=
  sameRevision = true ∧ sameToken = true ∧ start ≤ now ∧ now < deadline ∧ firstDispatchRecorded = replay

theorem expires_before_first_post_or_replay (start deadline now : Int)
    (revision token started replay : Bool) (expired : deadline ≤ now) :
    ¬ mayDispatch start deadline now revision token started replay := by
  rintro ⟨_, _, _, valid, _⟩
  omega

theorem exact_deadline_rejects_same_key_replay (start deadline : Int) :
    ¬ mayDispatch start deadline deadline true true true true := by
  exact expires_before_first_post_or_replay _ _ _ _ _ _ _ (Int.le_refl _)

theorem stale_revision_cannot_start_an_effect (start deadline now : Int) (started replay : Bool) :
    ¬ mayDispatch start deadline now false true started replay := by
  simp [mayDispatch]

/- First possible effect and observation are UTC microseconds. A missing historical
   start or a wall-clock rollback cannot prove that an escalation is due. -/
def escalationDue (start : Option Int) (now : Int) (deadlineSeconds : Nat) : Option Bool := do
  let t ← start
  if now < t then none else some (decide (t + (deadlineSeconds : Int) * 1000000 ≤ now))

theorem missing_start_cannot_date_a_case (now : Int) (deadline : Nat) :
    escalationDue none now deadline = none := rfl

theorem backward_clock_keeps_age_unknown (start now : Int) (deadline : Nat) (back : now < start) :
    escalationDue (some start) now deadline = none := by simp [escalationDue, back]

theorem exact_deadline_escalates (start : Int) (deadline : Nat) :
    escalationDue (some start) (start + (deadline : Int) * 1000000) deadline = some true := by
  simp [escalationDue]
  omega


#print axioms retry_preserves_inbox
#print axioms distinct_results_with_equal_text_remain_distinct
#print axioms content_only_key_collapses_two_results
#print axioms matching_text_cannot_confirm_wrong_route
#print axioms expires_before_first_post_or_replay
#print axioms exact_deadline_rejects_same_key_replay
#print axioms stale_revision_cannot_start_an_effect
#print axioms missing_start_cannot_date_a_case
#print axioms backward_clock_keeps_age_unknown
#print axioms exact_deadline_escalates
end StewardReturnIdentity
