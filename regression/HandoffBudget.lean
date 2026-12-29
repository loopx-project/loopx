-- Lengths are UTF-16 code units supplied by the renderer. A row is one
-- bounded receipt, including any explicit omission notice. This transport
-- theorem grants no authority to discharge canonical Todo obligations.
namespace HandoffBudget

abbrev Row := Nat × Nat

def render (available : Nat) (rows : List Row) : List Row :=
  if (rows.map Prod.snd).sum ≤ available then rows
  else rows.map fun r => (r.1, min r.2 (available / rows.length))

theorem identities (available : Nat) (rows : List Row) :
    (render available rows).map Prod.fst = rows.map Prod.fst := by
  unfold render
  split <;> simp [Function.comp_def]

-- Every retained nonempty receipt gets a positive allocation even on overflow.
theorem visible (title : Nat) (rows : List Row) (h : title ≤ 600)
    (n : rows.length ≤ 4) (valid : ∀ r ∈ rows, 0 < r.2) :
    ∀ r ∈ render (4096 - (title + 2 * rows.length)) rows, 0 < r.2 := by
  unfold render
  split
  · exact valid
  · intro r hr
    obtain ⟨x, hx, rfl⟩ := List.mem_map.mp hr
    have nonempty := List.length_pos_of_mem hx
    have room : 0 < (4096 - (title + 2 * rows.length)) / rows.length :=
      Nat.div_pos (by omega) nonempty
    have := valid x hx
    dsimp
    omega

private theorem capped (limit : Nat) (rows : List Row) :
    ((rows.map fun r => (r.1, min r.2 limit)).map Prod.snd).sum ≤ rows.length * limit := by
  induction rows with
  | nil => simp
  | cons r rs ih =>
    simp only [List.map_cons, List.sum_cons, List.length_cons, Nat.succ_mul]
    have := Nat.min_le_right r.2 limit
    omega

theorem budget (available : Nat) (rows : List Row) :
    ((render available rows).map Prod.snd).sum ≤ available := by
  unfold render
  split
  · assumption
  · exact Nat.le_trans (capped (available / rows.length) rows) (Nat.mul_div_le _ _)

theorem complete (title : Nat) (rows : List Row) (h : title ≤ 600)
    (n : rows.length ≤ 4) :
    let overhead := title + 2 * rows.length
    let out := render (4096 - overhead) rows
    out.map Prod.fst = rows.map Prod.fst ∧
      title + 2 * out.length + (out.map Prod.snd).sum ≤ 4096 := by
  have ids := identities (4096 - (title + 2 * rows.length)) rows
  have size := congrArg List.length ids
  simp only [List.length_map] at size
  refine ⟨ids, ?_⟩
  dsimp
  have := budget (4096 - (title + 2 * rows.length)) rows
  omega

-- A global prefix cut can leave the last receipt entirely invisible.
example : 4096 < 3 * 1800 ∧ (render 3980 [(2,1800),(3,1800),(4,1800),(5,1800)]).map Prod.snd =
    [995,995,995,995] := by decide
end HandoffBudget
