-- One verified token continuously present in a source epoch. Selection here
-- precedes the bounded latest-four policy. Accounted includes deliberate
-- evictions: eligibility is not proof of display or of model retention.
namespace HandoffRotation

def eligible (sameEpoch prior covered delivered : Bool) : Bool :=
  !(sameEpoch && (prior || (covered && delivered)))

theorem pending (prior : Bool) : eligible true prior true false = !prior := by
  cases prior <;> rfl

theorem independent (prior covered delivered : Bool) :
    eligible false prior covered delivered = true := by rfl

-- Each round stages this live token only if it is still eligible. The host
-- may interrupt before acknowledging. The last selection is the rotation.
def trace (prior : Bool) : List Bool → List Bool
  | [] => [eligible true prior false false]
  | ack :: rest =>
    let staged := eligible true prior false false
    let sent := staged && ack
    sent :: trace (!(eligible true prior staged ack)) rest

theorem once (prior : Bool) (rounds : List Bool) :
    (trace prior rounds).count true = if prior then 0 else 1 := by
  induction rounds generalizing prior with
  | nil => cases prior <;> decide +revert
  | cons ack rest ih =>
    rw [trace, List.count_cons, ih]
    cases prior <;> cases ack <;> decide +revert

end HandoffRotation
