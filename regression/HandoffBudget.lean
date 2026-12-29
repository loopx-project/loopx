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
-- Trimming and surrogate boundaries can shorten rows. Compare observed
-- lengths to allocations, preserving position, identity and nonemptiness.
def within : List Row → List Row → Bool
  | [], [] => true
  | a :: as, b :: bs => a.1 == b.1 && 0 < b.2 && b.2 ≤ a.2 && within as bs
  | _, _ => false

def accepts (available : Nat) (input observed : List Row) : Bool :=
  let allocation := render available input
  within allocation observed && ((input.zip allocation).zip observed).all fun ((src, cap), actual) =>
    src.2 != cap.2 || actual.2 == src.2

private theorem refinement (alloc observed : List Row) (h : within alloc observed = true) :
    observed.map Prod.fst = alloc.map Prod.fst ∧
    (observed.map Prod.snd).sum ≤ (alloc.map Prod.snd).sum := by
  induction alloc generalizing observed with
  | nil => cases observed <;> simp_all [within]
  | cons a rest ih =>
    cases observed with
    | nil => simp [within] at h
    | cons b bs =>
      simp [within] at h
      obtain ⟨⟨⟨id, _⟩, le⟩, tail⟩ := h
      obtain ⟨ids, bound⟩ := ih bs tail
      simp [id, ids, Nat.add_le_add le bound]

theorem accepted (available : Nat) (input observed : List Row)
    (h : accepts available input observed = true) :
    observed.map Prod.fst = input.map Prod.fst ∧ (observed.map Prod.snd).sum ≤ available := by
  obtain ⟨ids, bound⟩ := refinement (render available input) observed (Bool.and_eq_true_iff.mp h).1
  exact ⟨ids.trans (identities available input), Nat.le_trans bound (budget available input)⟩

end HandoffBudget
