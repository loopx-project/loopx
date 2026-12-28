namespace HoldoutParity

-- Abstract references denote frozen samples. A missing or failed verification
-- contributes none. Only seals required for this observation are listed.
structure Evidence where
  required : Nat
  start : Option Nat
  finish : Option Nat

def matchesSeal (e : Evidence) : Bool :=
  e.start == some e.required && e.finish == some e.required

def ready (checks : List Evidence) := checks.all matchesSeal

theorem eachVerified {checks : List Evidence} (h : ready checks = true)
    {e : Evidence} (member : e ∈ checks) :
    e.start = some e.required ∧ e.finish = some e.required := by
  have ok := List.all_eq_true.mp h e member
  simpa [matchesSeal] using ok

theorem cannotReuse {checks : List Evidence} {e : Evidence} (member : e ∈ checks)
    (bad : e.start ≠ some e.required ∨ e.finish ≠ some e.required) :
    ready checks = false := by
  cases h : ready checks with
  | false => rfl
  | true =>
    have good := eachVerified h member
    exact False.elim (bad.elim (fun f => f good.1) (fun f => f good.2))

end HoldoutParity
