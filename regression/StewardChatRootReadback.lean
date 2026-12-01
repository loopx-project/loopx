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

def threadAliasReadback (fresh parentMatches aliasMatches isMainChat : Bool) : Verdict :=
  if fresh && parentMatches && aliasMatches && !isMainChat then .verified else .conflict

theorem cli_parent_conflicts_with_main_chat (chat fresh root hasThread : Bool) (position : Position) :
    mainChatReadback chat fresh false root hasThread position = .conflict := by simp [mainChatReadback]

theorem source_is_never_a_new_result (chat parent root hasThread : Bool) (position : Position) :
    mainChatReadback chat false parent root hasThread position = .conflict := by simp [mainChatReadback]

theorem conflicting_parents_block_readback (fresh aliasMatches isMainChat : Bool) :
    threadAliasReadback fresh false aliasMatches isMainChat = .conflict := by simp [threadAliasReadback]

theorem main_chat_position_blocks_thread (fresh parentMatches aliasMatches : Bool) :
    threadAliasReadback fresh parentMatches aliasMatches true = .conflict := by simp [threadAliasReadback]

example : mainChatReadback true true true true true .absent = .unknown := rfl
example : mainChatReadback true true true true false .child = .conflict := rfl
example : mainChatReadback true true true true true .mainChat = .verified := rfl
example : threadAliasReadback true true true false = .verified := rfl

end StewardChatRootReadback
