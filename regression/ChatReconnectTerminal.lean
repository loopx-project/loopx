/- One observation of one Session/Turn. The endpoint supplies the durable terminal event;
   compaction may remove earlier deltas. A reset echoes the reader's last delivered cursor.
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
  else if (reset = none ∧ s.cursor < seq) ∨ (0 < requested ∧ reset = some s.cursor) then ⟨seq, some result⟩ else s

def replayCursor (awaitingTerminal : Bool) (terminal cursor journalTail : Nat) : Option Nat :=
  if 0 < cursor ∧ terminal ≤ cursor ∧ (awaitingTerminal ∨ journalTail < cursor) then some cursor else none

theorem pending_with_diagnostic_tail (terminal cursor journalTail : Nat) (valid : 0 < cursor)
    (hidden : terminal ≤ cursor) (result : Final) :
    finish ⟨cursor, none⟩ cursor terminal result (replayCursor true terminal cursor journalTail) =
      ⟨terminal, some result⟩ := by simp [finish, replayCursor, valid, hidden]

theorem suffix_reader_keeps_cursor (terminal cursor journalTail : Nat) (inLog : cursor ≤ journalTail) :
    replayCursor false terminal cursor journalTail = none := by simp [replayCursor, Nat.not_lt.mpr inLog]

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

theorem stale_echo_after_progress {requested cursor seq : Nat} (advanced : requested < cursor) (result : Final) :
    finish ⟨cursor, none⟩ requested seq result (some requested) = ⟨cursor, none⟩ := by
  simp [finish, Nat.ne_of_lt advanced]

theorem missing_step_evidence (cursor seq answer : Nat) (valid : 0 < cursor) :
    ((finish ⟨cursor, none⟩ cursor seq ⟨answer, none⟩ (some cursor)).final.bind Final.step) = none := by
  simp [finish, valid]


#print axioms pending_with_diagnostic_tail
#print axioms suffix_reader_keeps_cursor
#print axioms duplicate_or_late_progress
#print axioms terminal_absorbs_frames
#print axioms expired_cursor_recovers
#print axioms unrelated_reset_cannot_rewind
#print axioms stale_echo_after_progress
#print axioms missing_step_evidence
end ChatReconnectTerminal
