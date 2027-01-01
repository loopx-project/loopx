import Init

namespace ArchiveReceipt

-- One pending targeted archive with a matching envelope. Only the historical
-- payload is modeled. Storage and the projection are checked on reopen.
structure Result where
  changed : Bool
  target : String
  count : Nat
  moved : List String

def confirms (requested : String) (r : Result) : Bool :=
  match r.moved with
  | [only] => r.changed && r.target == requested && r.count == 1 && only == requested
  | _ => false

def pendingAfterAck (requested : String) (r : Result) : Bool :=
  !confirms requested r

theorem cleared_iff (id : String) (r : Result) :
    pendingAfterAck id r = false ↔
      r.changed = true ∧ r.target = id ∧ r.count = 1 ∧ r.moved = [id] := by
  cases r with
  | mk changed target count moved =>
    match moved with
    | [] | _ :: _ :: _ => simp [pendingAfterAck, confirms]
    | [_] => simp [pendingAfterAck, confirms, and_assoc]

-- Counting one change alone would release the pending attempt for a sibling.
example : pendingAfterAck "a" ⟨true, "a", 1, ["b"]⟩ = true := by decide

end ArchiveReceipt
