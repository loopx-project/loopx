namespace MeasurementParity

-- Abstract IDs stand for the measured entrypoint bytes at observation time.
structure Sample where
  before : Nat
  after : Nat

def ready (reference candidate : Nat) (samples : List Sample) : Bool :=
  reference == candidate && samples.all (fun s => s.before == reference && s.after == reference)

theorem sameProgram {a b : Nat} {samples : List Sample} (h : ready a b samples = true) :
    a = b ∧ ∀ s ∈ samples, s.before = a ∧ s.after = a := by
  simpa [ready, List.all_eq_true] using h

theorem driftCannotRecover (a b : Nat) (prefixSamples suffixSamples : List Sample)
    (s : Sample) (drift : s.before ≠ a ∨ s.after ≠ a) :
    ready a b (prefixSamples ++ s :: suffixSamples) = false := by
  cases h : ready a b (prefixSamples ++ s :: suffixSamples) with
  | false => rfl
  | true =>
    have good := (sameProgram h).2 s (by simp)
    exact False.elim (drift.elim (fun f => f good.1) (fun f => f good.2))

-- One unchanged acceptance basis. Every accepted point becomes the newest
-- retained point, including a diagnostic that does not advance the best.
def comparable (prior : Option Nat) (best : Bool) (next : Option Nat) : Bool :=
  prior == next || (prior.isNone && !best)

def accepts : Option Nat → List (Bool × Option Nat) → Bool
  | _, [] => true
  | previous, (best, next) :: rest => comparable previous best next && accepts next rest

theorem pinnedHistory (pin : Nat) (events : List (Bool × Option Nat))
    (ok : accepts (some pin) events = true) :
    ∀ event ∈ events, event.2 = some pin := by
  induction events with
  | nil => simp
  | cons pair tail ih =>
    obtain ⟨best, next⟩ := pair
    simp [accepts, comparable] at ok
    obtain ⟨rfl, rest⟩ := ok
    intro event member
    rcases List.mem_cons.mp member with rfl | later
    · rfl
    · exact ih rest event later

end MeasurementParity
