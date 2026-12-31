-- One immutable source. The adapter has checked body bytes against it.
-- Positions and lengths count UTF-8 bytes. Missing includes ill-typed fields.
namespace CaptureCursor

inductive Cursor where
  | missing
  | terminal
  | next (offset : Nat)
  deriving DecidableEq

structure Page where
  start : Nat
  bytes : Nat
  eof : Option Bool
  cursor : Cursor

def valid (total : Nat) (p : Page) : Bool :=
  let stop := p.start + p.bytes
  decide (0 < p.bytes ∧
    ((stop = total ∧ p.eof = some true ∧ p.cursor = .terminal) ∨
     (stop < total ∧ p.eof = some false ∧ p.cursor = .next stop)))

def covers (total index : Nat) (p : Page) : Prop :=
  valid total p = true ∧ p.start ≤ index ∧ index < p.start + p.bytes

theorem progress (total : Nat) (p : Page) (h : valid total p = true) :
    p.start < p.start + p.bytes ∧ p.start + p.bytes ≤ total := by
  simp [valid] at h
  omega

-- Arbitrary order, repetitions and partial reads. No union of nonterminal
-- ranges can justify complete delivery. Selection uses its own byte space.
theorem completion_needs_terminal (total : Nat) (pages : List Page) (nonempty : total > 0)
    (complete : ∀ i < total, ∃ p ∈ pages, covers total i p) :
    ∃ p ∈ pages, p.start + p.bytes = total ∧ p.eof = some true ∧ p.cursor = .terminal := by
  obtain ⟨p, mem, ok, _, last⟩ := complete (total - 1) (by omega)
  refine ⟨p, mem, ?_⟩
  simp [valid] at ok
  rcases ok.2 with terminal | more
  · exact terminal
  · omega

end CaptureCursor
