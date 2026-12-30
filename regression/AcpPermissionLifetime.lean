import Std

/- A local ACP client replies only for the pending request in the active turn.
   The agent receives this reply and owns subsequent tool execution. -/
namespace AcpPermissionLifetime

structure Request where
  turn : Nat
  tool : Nat
  rpc : Nat
  deriving DecidableEq

def reply (pending : Option Request) (original : Request) (offered : List Nat)
    (choice : Nat) : Option Nat :=
  if pending = some original ∧ choice ∈ offered then some choice else none

theorem revoked (r : Request) (options : List Nat) (choice : Nat) :
    reply none r options choice = none := by simp [reply]

theorem superseded (old fresh : Request) (h : fresh ≠ old) (options : List Nat) (choice : Nat) :
    reply (some fresh) old options choice = none := by simp [reply, h]

theorem current_offered (r : Request) (options : List Nat) (choice : Nat) (h : choice ∈ options) :
    reply (some r) r options choice = some choice := by simp [reply, h]

def permissionField (requested known : Option Nat) : Option Nat :=
  requested.orElse fun _ => known

theorem missing_field_uses_known_input (known : Nat) :
    permissionField none (some known) = some known := rfl

theorem explicit_field_overrides_known_input (requested known : Nat) :
    permissionField (some requested) (some known) = some requested := rfl

theorem changed_input_differs_from_partial_snapshot (known revised : Nat) (h : revised ≠ known) :
    some revised ≠ permissionField none (some known) := by
  change some revised ≠ some known
  simpa using h


#print axioms revoked
#print axioms superseded
#print axioms current_offered
#print axioms missing_field_uses_known_input
#print axioms explicit_field_overrides_known_input
#print axioms changed_input_differs_from_partial_snapshot
end AcpPermissionLifetime
