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

-- Universal Integer Paired-ABBA Linear-Drift Cancellation, Naive-Mean Bias & Verdict Gate (PairedAbba)
def affine (a b d t : Int) (isB : Bool) : Int :=
  a + b * t + if isB then d else 0

def interpNum (yA1 yA2 tA1 tA2 t : Int) : Int :=
  yA1 * (tA2 - t) + yA2 * (t - tA1)

def alignedResidual (yA1 yA2 yB tA1 tA2 tB : Int) : Int :=
  yB * (tA2 - tA1) - interpNum yA1 yA2 tA1 tA2 tB

theorem alignedResidualPoint (a b d tA1 tA2 tB : Int) :
    alignedResidual (affine a b d tA1 false) (affine a b d tA2 false)
      (affine a b d tB true) tA1 tA2 tB = d * (tA2 - tA1) := by
  dsimp [alignedResidual, interpNum, affine]
  grind

theorem affineDriftCancelled (a b d tA1 tB1 tB2 tA2 : Int) :
    let d1 := alignedResidual (affine a b d tA1 false) (affine a b d tA2 false)
      (affine a b d tB1 true) tA1 tA2 tB1
    let d2 := alignedResidual (affine a b d tA1 false) (affine a b d tA2 false)
      (affine a b d tB2 true) tA1 tA2 tB2
    d1 = d * (tA2 - tA1) ∧
    d2 = d * (tA2 - tA1) ∧
    d2 - d1 = 0 ∧
    d1 + d2 = 2 * d * (tA2 - tA1) := by
  dsimp only
  rw [alignedResidualPoint, alignedResidualPoint]
  refine ⟨rfl, rfl, Int.sub_self _, ?_⟩
  grind

theorem naiveAbbaBias (a b d tA1 tB1 tB2 tA2 : Int) :
    ((affine a b d tB1 true + affine a b d tB2 true) -
      (affine a b d tA1 false + affine a b d tA2 false)) =
      2 * d + b * ((tB1 + tB2) - (tA1 + tA2)) := by
  dsimp [affine]
  grind

theorem naiveBiasedUnderAsymmetry :
    ((affine 0 1 0 1 true + affine 0 1 0 5 true) - (affine 0 1 0 0 false + affine 0 1 0 10 false)) = -4 ∧
    ((affine 0 1 0 1 true + affine 0 1 0 5 true) - (affine 0 1 0 0 false + affine 0 1 0 10 false)) ≠ 0 ∧
    alignedResidual (affine 0 1 0 0 false) (affine 0 1 0 10 false) (affine 0 1 0 1 true) 0 10 1 = 0 ∧
    alignedResidual (affine 0 1 0 0 false) (affine 0 1 0 10 false) (affine 0 1 0 5 true) 0 10 5 = 0 := by
  decide

inductive Verdict | improved | regressed | inconclusive deriving DecidableEq, Repr

def allPos (rs : List Int) : Bool := rs != [] && rs.all (· > 0)
def allNeg (rs : List Int) : Bool := rs != [] && rs.all (· < 0)

def abbaVerdict (comparable exceedsMargin : Bool) (rs : List Int) : Verdict :=
  if !comparable || !exceedsMargin then .inconclusive
  else if allPos rs then .improved
  else if allNeg rs then .regressed
  else .inconclusive

theorem improvedRequiresAll {comparable exceedsMargin : Bool} {rs : List Int}
    (h : abbaVerdict comparable exceedsMargin rs = .improved) :
    comparable = true ∧ exceedsMargin = true ∧ rs ≠ [] ∧ ∀ r ∈ rs, r > 0 := by
  cases comparable <;> cases exceedsMargin <;> cases hp : allPos rs <;> cases hn : allNeg rs <;>
    simp [abbaVerdict, hp, hn] at h <;>
    exact ⟨rfl, rfl, by simpa [allPos, List.all_eq_true] using hp⟩

theorem regressedRequiresAll {comparable exceedsMargin : Bool} {rs : List Int}
    (h : abbaVerdict comparable exceedsMargin rs = .regressed) :
    comparable = true ∧ exceedsMargin = true ∧ rs ≠ [] ∧ ∀ r ∈ rs, r < 0 := by
  cases comparable <;> cases exceedsMargin <;> cases hp : allPos rs <;> cases hn : allNeg rs <;>
    simp [abbaVerdict, hp, hn] at h <;>
    exact ⟨rfl, rfl, by simpa [allNeg, List.all_eq_true] using hn⟩

theorem nonMonotonicInconclusive (exceedsMargin : Bool) (rs : List Int) :
    abbaVerdict false exceedsMargin rs = .inconclusive := by
  simp [abbaVerdict]

theorem mixedSignInconclusive (comparable exceedsMargin : Bool) (rs : List Int)
    {r1 r2 : Int} (h1 : r1 ∈ rs ∧ r1 ≥ 0) (h2 : r2 ∈ rs ∧ r2 ≤ 0) :
    abbaVerdict comparable exceedsMargin rs = .inconclusive := by
  cases hv : abbaVerdict comparable exceedsMargin rs with
  | inconclusive => rfl
  | improved => have pos := (improvedRequiresAll hv).2.2.2 r2 h2.1; omega
  | regressed => have neg := (regressedRequiresAll hv).2.2.2 r1 h1.1; omega

end MeasurementParity
