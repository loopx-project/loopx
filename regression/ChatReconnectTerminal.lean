/- One observation of one Session/Turn. The endpoint supplies the durable terminal event;
   compaction may remove earlier deltas. The optional reset echoes this read's cursor.
   HTTP storage, parsing and browser rendering are exercised separately. -/
namespace ChatReconnectTerminal

inductive Outcome where
  | completed | failed
  deriving DecidableEq

structure Final where
  answer : Nat
  step : Option Outcome
  deriving DecidableEq

structure Reader where
  cursor : Nat
  final : Option Final
  deriving DecidableEq

def progress (s : Reader) (seq : Nat) : Reader :=
  if s.final.isSome || seq ≤ s.cursor then s else {s with cursor := seq}

def finish (s : Reader) (requested seq : Nat) (result : Final) (reset : Option Nat) : Reader :=
  if s.final.isSome then s
  else if s.cursor < seq ∨ (0 < requested ∧ requested = s.cursor ∧ reset = some requested) then ⟨seq, some result⟩ else s

theorem duplicate_or_late_progress (s : Reader) (seq : Nat) (h : seq ≤ s.cursor) :
    progress s seq = s := by simp [progress, h]

theorem terminal_absorbs_frames (seq next : Nat) (original later : Final) (reset : Option Nat) :
    progress ⟨seq, some original⟩ next = ⟨seq, some original⟩ ∧
    finish ⟨seq, some original⟩ seq next later reset = ⟨seq, some original⟩ := by
  simp [progress, finish]

theorem expired_cursor_recovers (cursor seq : Nat) (result : Final) (valid : 0 < cursor) :
    finish ⟨cursor, none⟩ cursor seq result (some cursor) = ⟨seq, some result⟩ := by simp [finish, valid]

theorem unrelated_reset_cannot_rewind (cursor seq other : Nat) (result : Final)
    (older : seq ≤ cursor) (wrong : other ≠ cursor) :
    finish ⟨cursor, none⟩ cursor seq result (some other) = ⟨cursor, none⟩ := by
  simp [finish, Nat.not_lt.mpr older, wrong]

theorem missing_step_evidence (cursor seq answer : Nat) (valid : 0 < cursor) :
    ((finish ⟨cursor, none⟩ cursor seq ⟨answer, none⟩ (some cursor)).final.bind Final.step) = none := by
  simp [finish, valid]

end ChatReconnectTerminal
