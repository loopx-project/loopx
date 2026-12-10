/- Provider identities here denote facts already observed for the saved message.
   Sender shape validation, message identity, and route authorization are separate. -/
namespace StewardReturnPublisher

structure Publisher where
  app : Nat
  botAlias : Option Nat

inductive Sender where
  | app (id : Nat)
  | botAlias (id : Nat)
  | user (id : Nat)

def canConfirm (original current : Option Publisher) (sender : Option Sender) (deleted : Bool) : Prop :=
  ∃ issued now, original = some issued ∧ current = some now ∧ issued.app = now.app ∧
    (∀ id, issued.botAlias = some id → now.botAlias = some id) ∧ deleted = false ∧
    match sender with
    | some (.app id) => id = issued.app
    | some (.botAlias id) => issued.botAlias = some id
    | _ => False

theorem missing_original_cannot_confirm (current : Option Publisher) (sender : Option Sender) :
    ¬ canConfirm none current sender false := by simp [canConfirm]

theorem changed_app_cannot_confirm (issued now : Publisher) (sender : Option Sender)
    (changed : issued.app ≠ now.app) : ¬ canConfirm (some issued) (some now) sender false := by
  simp only [canConfirm, Option.some.injEq]
  rintro ⟨_, _, rfl, rfl, same, _⟩
  exact changed same

theorem changed_known_bot_cannot_confirm (issued now : Publisher) (id : Nat) (sender : Option Sender)
    (known : issued.botAlias = some id) (changed : now.botAlias ≠ some id) :
    ¬ canConfirm (some issued) (some now) sender false := by
  simp only [canConfirm, Option.some.injEq]
  rintro ⟨_, _, rfl, rfl, _, sameBot, _⟩
  exact changed (sameBot id known)

theorem unrelated_app_cannot_confirm (issued now : Publisher) (id : Nat) (different : id ≠ issued.app) :
    ¬ canConfirm (some issued) (some now) (some (.app id)) false := by
  simp only [canConfirm, Option.some.injEq]
  rintro ⟨_, _, rfl, rfl, _, _, _, same⟩
  exact different same

theorem unrecorded_alias_cannot_confirm (app id : Nat) (current : Option Publisher) :
    ¬ canConfirm (some ⟨app, none⟩) current (some (.botAlias id)) false := by
  simp [canConfirm]

theorem deleted_cannot_confirm (original current : Option Publisher) (sender : Option Sender) :
    ¬ canConfirm original current sender true := by simp [canConfirm]

theorem original_app_can_confirm (publisher : Publisher) :
    canConfirm (some publisher) (some publisher) (some (.app publisher.app)) false := by
  exact ⟨publisher, publisher, rfl, rfl, rfl, fun _ h => h, rfl, rfl⟩


#print axioms missing_original_cannot_confirm
#print axioms changed_app_cannot_confirm
#print axioms changed_known_bot_cannot_confirm
#print axioms unrelated_app_cannot_confirm
#print axioms unrecorded_alias_cannot_confirm
#print axioms deleted_cannot_confirm
#print axioms original_app_can_confirm
end StewardReturnPublisher
