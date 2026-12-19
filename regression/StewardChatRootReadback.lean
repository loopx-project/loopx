/- Model the placement verdict after the provider fields and original route
   have been decoded. Unknown locations retain the saved message locator. -/
namespace StewardChatRootReadback

inductive Position where
  | absent | mainChat | child | invalid

inductive Verdict where
  | verified | conflict | unknown
  deriving DecidableEq

def mainChatReadback (sameChat fresh parentFree rootCompatible hasThread : Bool) (position : Position) : Verdict :=
  if sameChat && fresh && parentFree && rootCompatible then
    match position with
    | .mainChat => .verified
    | .child => .conflict
    | .invalid => .unknown
    | .absent => if hasThread then .unknown else .verified
  else .conflict

def threadReadback (fresh locationMatches isMainChat : Bool) (parentMatches : Option Bool) : Verdict :=
  if fresh && locationMatches && !isMainChat then
    match parentMatches with
    | none => .unknown
    | some true => .verified
    | some false => .conflict
  else .conflict

theorem cli_parent_conflicts_with_main_chat (chat fresh root hasThread : Bool) (position : Position) :
    mainChatReadback chat fresh false root hasThread position = .conflict := by simp [mainChatReadback]

theorem source_is_never_a_new_result (chat parent root hasThread : Bool) (position : Position) :
    mainChatReadback chat false parent root hasThread position = .conflict := by simp [mainChatReadback]

theorem conflicting_parents_block_readback (fresh locationMatches isMainChat : Bool) :
    threadReadback fresh locationMatches isMainChat (some false) = .conflict := by simp [threadReadback]

theorem main_chat_position_blocks_thread (fresh locationMatches : Bool) (parentMatches : Option Bool) :
    threadReadback fresh locationMatches true parentMatches = .conflict := by simp [threadReadback]

theorem missing_parent_stays_unknown : threadReadback true true false none = .unknown := rfl

theorem exact_parent_verifies_thread : threadReadback true true false (some true) = .verified := rfl

example : mainChatReadback true true true true true .absent = .unknown := rfl
example : mainChatReadback true true true true false .child = .conflict := rfl
example : mainChatReadback true true true true true .mainChat = .verified := rfl


#print axioms cli_parent_conflicts_with_main_chat
#print axioms source_is_never_a_new_result
#print axioms conflicting_parents_block_readback
#print axioms main_chat_position_blocks_thread
#print axioms missing_parent_stays_unknown
#print axioms exact_parent_verifies_thread
end StewardChatRootReadback
