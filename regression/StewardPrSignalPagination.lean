import Std

namespace StewardPrSignalPagination

/- The Python collector maps an explicit false hasNextPage to terminal, a true
   marker with a valid opaque cursor to next, and invalid metadata/errors to
   invalid. Natural numbers stand for cursor identities and PR numbers.
   Unusable nodes or identities without a natural number map to none;
   zero also fails validation. This model tracks page and identity coverage,
   omitting PR normalization, deduplication and hashing. It assumes the
   provider's terminal marker describes the scan. -/
inductive PageMetadata where
  | terminal
  | next (cursor : Nat)
  | invalid
  deriving DecidableEq

structure Page where
  metadata : PageMetadata
  nodes : List (Option Nat)

def validateNodes : List (Option Nat) → Option (List Nat)
  | [] => some []
  | some (number + 1) :: rest => (validateNodes rest).map ((number + 1) :: ·)
  | _ :: _ => none

def collect : Nat → List Nat → List Page → Option (List Nat)
  | 0, _, _ => none
  | _ + 1, _, [] => none
  | budget + 1, seen, page :: rest =>
    match validateNodes page.nodes, page.metadata with
    | some prs, .terminal => some prs
    | some prs, .next cursor =>
      if cursor ∈ seen then none
      else (collect budget (cursor :: seen) rest).map (prs ++ ·)
    | _, _ => none

/-- A published observation requires a terminal page inside the request budget. -/
theorem complete_has_bounded_terminal {budget : Nat} {seen : List Nat}
    {pages : List Page} {prs : List Nat} (h : collect budget seen pages = some prs) :
    ∃ i, i < budget ∧ (pages[i]?).map Page.metadata = some .terminal := by
  induction budget generalizing seen pages prs with
  | zero => simp [collect] at h
  | succ budget ih =>
    cases pages with
    | nil => simp [collect] at h
    | cons page rest =>
      cases validation : validateNodes page.nodes with
      | none => simp [collect, validation] at h
      | some pagePrs =>
        cases metadata : page.metadata with
        | terminal => exact ⟨0, Nat.zero_lt_succ _, by simpa using metadata⟩
        | invalid => simp [collect, validation, metadata] at h
        | next cursor =>
          by_cases repeated : cursor ∈ seen
          · simp [collect, validation, metadata, repeated] at h
          · cases restResult : collect budget (cursor :: seen) rest with
            | none => simp [collect, validation, metadata, repeated, restResult] at h
            | some restPrs =>
              obtain ⟨i, hi, terminal⟩ := ih restResult
              exact ⟨i + 1, Nat.succ_lt_succ hi, by simpa using terminal⟩

-- Core keeps the prior observation and emits no material change on unavailable.
def observe (previous : List Nat) : Option (List Nat) → List Nat × Bool
  | none => (previous, false)
  | some current => (current, previous != current)

theorem incomplete_keeps_previous (previous : List Nat) :
    observe previous none = (previous, false) := rfl

theorem repeated_cursor_is_unavailable (remaining cursor : Nat) (seen : List Nat)
    (nodes : List (Option Nat)) (rest : List Page) (h : cursor ∈ seen) :
    collect (remaining + 1) seen (⟨.next cursor, nodes⟩ :: rest) = none := by
  cases validation : validateNodes nodes <;> simp [collect, validation, h]

theorem validated_nodes_keep_every_positive_number {nodes : List (Option Nat)} {prs : List Nat}
    (h : validateNodes nodes = some prs) : nodes = prs.map some ∧ ∀ number ∈ prs, 0 < number := by
  induction nodes generalizing prs with
  | nil =>
    have empty : [] = prs := Option.some.inj h
    subst prs
    simp
  | cons node rest ih =>
    cases node with
    | none => simp [validateNodes] at h
    | some number =>
      cases number with
      | zero => simp [validateNodes] at h
      | succ number =>
        cases checked : validateNodes rest with
        | none => simp [validateNodes, checked] at h
        | some restPrs =>
          have all : (number + 1) :: restPrs = prs := by simpa [validateNodes, checked] using h
          subst prs
          obtain ⟨restKept, restPositive⟩ := ih checked
          constructor
          · simpa using restKept
          · intro pr member
            rcases List.mem_cons.mp member with here | later
            · subst pr
              exact Nat.zero_lt_succ _
            · exact restPositive pr later

theorem invalid_page_discards_the_prefix
    (budget cursor : Nat) (seen : List Nat) (earlier invalidNodes : List (Option Nat))
    (metadata : PageMetadata) (rest : List Page) (previous : List Nat)
    (h : validateNodes invalidNodes = none) :
    observe previous (collect (budget + 2) seen
      (⟨.next cursor, earlier⟩ :: ⟨metadata, invalidNodes⟩ :: rest)) = (previous, false) := by
  cases validation : validateNodes earlier <;> simp [collect, validation, h, observe]

def continuation (cursor : Nat) : Page := ⟨.next cursor, [some cursor]⟩

def firstFive : List Page := [1, 2, 3, 4, 5].map continuation

/-- The old collector published the capped prefix and signalled a change.
    With the same input, a bounded scan preserves the previous observation. -/
theorem capped_prefix_counterexample :
    let previous := [1, 2, 3, 4, 5, 6]
    let pages := firstFive ++ [⟨.terminal, [some 6]⟩]
    let cappedPrs := (pages.take 5).flatMap fun page => page.nodes.filterMap id
    (observe previous (some cappedPrs)).2 = true ∧
    observe previous (collect 5 [] pages) = (previous, false) := by decide

theorem terminal_on_last_allowed_page_is_complete :
    collect 5 [] ([1, 2, 3, 4].map continuation ++ [⟨.terminal, [some 5]⟩]) =
      some [1, 2, 3, 4, 5] := by decide

theorem null_node_on_terminal_page_counterexample :
    let previous := [1, 2, 3]
    let pages := [continuation 1, ⟨.terminal, [some 2, none]⟩]
    let dropped := pages.flatMap fun page => page.nodes.filterMap id
    (observe previous (some dropped)).2 = true ∧
    observe previous (collect 5 [] pages) = (previous, false) := by decide

theorem genuine_empty_terminal_page_is_complete :
    collect 5 [] [⟨.terminal, []⟩] = some [] := rfl

/- A missing or invalid GitHub totalCount maps to none. The guard below marks
   count drift as invalid before returning a result. Deduplicating the collected
   numbers models the cardinality of the Python collector's dictionary, rather
   than its selected PR payloads or result order. Count agreement does not imply
   that the provider presents an atomic snapshot. -/
structure CountedPage where
  page : Page
  reportedTotal : Option Nat

def checkPageTotal (expected : Nat) (response : CountedPage) : Page :=
  if response.reportedTotal = some expected then response.page
  else { response.page with metadata := .invalid }

def collectCovered (budget : Nat) (pages : List CountedPage) : Option (List Nat) := do
  let first ← pages.head?
  let expected ← first.reportedTotal
  let prs ← collect budget [] (pages.map (checkPageTotal expected))
  let distinct := prs.eraseDups
  if distinct.length = expected then some distinct else none

theorem accepted_distinct_count_matches_report {budget : Nat} {first : CountedPage}
    {rest : List CountedPage} {covered : List Nat}
    (h : collectCovered budget (first :: rest) = some covered) :
    first.reportedTotal = some covered.length := by
  cases reported : first.reportedTotal with
  | none => simp [collectCovered, reported] at h
  | some expected =>
    cases scan : collect budget [] (checkPageTotal expected first :: rest.map (checkPageTotal expected)) with
    | none => simp [collectCovered, reported, scan] at h
    | some prs =>
      by_cases count : prs.eraseDups.length = expected
      · have kept : prs.eraseDups = covered := by
          simpa [collectCovered, reported, scan, count] using h
        rw [kept] at count
        exact congrArg some count.symm
      · simp [collectCovered, reported, scan, count] at h

theorem count_drift_preserves_prior_signal (budget cursor firstTotal : Nat)
    (firstNodes : List (Option Nat)) (next : CountedPage) (rest : List CountedPage)
    (previous : List Nat) (h : next.reportedTotal ≠ some firstTotal) :
    observe previous (collectCovered (budget + 2)
      (⟨⟨.next cursor, firstNodes⟩, some firstTotal⟩ :: next :: rest)) = (previous, false) := by
  cases firstCheck : validateNodes firstNodes <;>
    cases nextCheck : validateNodes next.page.nodes <;>
    simp [collectCovered, checkPageTotal, collect, observe, h, firstCheck, nextCheck]

theorem overlap_hides_missing_pr_counterexample :
    let previous := [1, 2, 3]
    let pages : List CountedPage :=
      [⟨⟨.next 1, [some 1, some 2]⟩, some 3⟩, ⟨⟨.terminal, [some 2]⟩, some 3⟩]
    (observe previous (some [1, 2])).2 = true ∧
    observe previous (collectCovered 5 pages) = (previous, false) := by decide

theorem complete_overlap_and_valid_empty_are_accepted :
    collectCovered 5
      [⟨⟨.next 1, [some 1, some 2]⟩, some 3⟩, ⟨⟨.terminal, [some 2, some 3]⟩, some 3⟩] =
      some [1, 2, 3] ∧
    collectCovered 5 [⟨⟨.terminal, []⟩, some 0⟩] = some [] := by decide

/- The collector requests a prefix of this plan. Its first count chooses the
   later page size, but the existing validation still decides when to stop and
   whether a snapshot can publish. The sample provider below is stable and
   obeys the requested page size. -/
def scanPageSizes (total : Nat) : List Nat :=
  if 120 < total then [20]
  else 20 :: List.replicate 4 (if 100 < total then 25 else 20)

theorem adaptive_plan_respects_page_and_row_limits (total : Nat) :
    (scanPageSizes total).length ≤ 5 ∧ (scanPageSizes total).sum ≤ 120 := by
  by_cases aboveCapacity : 120 < total
  · simp [scanPageSizes, aboveCapacity]
  · by_cases overflow : 100 < total <;> simp [scanPageSizes, aboveCapacity, overflow]

theorem ordinary_repository_keeps_standard_pages (total : Nat) (h : total ≤ 100) :
    scanPageSizes total = List.replicate 5 20 := by
  have fits : total ≤ 120 := by omega
  simp [scanPageSizes, Nat.not_lt.mpr h, Nat.not_lt.mpr fits, List.replicate_succ]

def stableProviderPages (total : Nat) : Nat → List Nat → List CountedPage
  | _, [] => []
  | start, size :: sizes =>
    let count := min size (total - start)
    let next := start + count
    let nodes := (List.range' (start + 1) count).map some
    if next < total then
      ⟨⟨.next next, nodes⟩, some total⟩ :: stableProviderPages total next sizes
    else
      [⟨⟨.terminal, nodes⟩, some total⟩]

theorem adaptive_pages_recover_111_prs :
    collectCovered 5 (stableProviderPages 111 0 (List.replicate 5 20)) = none ∧
    collectCovered 5 (stableProviderPages 111 0 (scanPageSizes 111)) =
      some (List.range' 1 111) := by decide

theorem out_of_capacity_keeps_prior_signal (previous : List Nat) :
    scanPageSizes 121 = [20] ∧
    observe previous (collectCovered 5 (stableProviderPages 121 0 (scanPageSizes 121))) =
      (previous, false) := by
  constructor <;> rfl

-- Each comment request consumes one slot even on failure.
def backfillSpent (remaining : Nat) : List Nat → Nat
  | [] => 0
  | demand :: rest =>
    let issued := min remaining (min demand 3)
    issued + backfillSpent (remaining - issued) rest

theorem comment_backfill_preserves_scan_limit (demands : List Nat) (remaining : Nat) :
    backfillSpent remaining demands ≤ remaining := by
  induction demands generalizing remaining with
  | nil => simp [backfillSpent]
  | cons demand rest ih =>
    let issued := min remaining (min demand 3)
    have issuedBound : issued ≤ remaining := Nat.min_le_left _ _
    have restBound := ih (remaining - issued)
    change issued + backfillSpent (remaining - issued) rest ≤ remaining
    omega

/- Use a common monotonic deadline for list reads and optional comment reads.
   Natural-number ticks model the order and timeout arithmetic. The model
   does not assume that a subprocess has returned merely because its timeout
   has elapsed. Eligibility checks the actual time of receipt separately. -/
def requestTimeout (perRequest deadline now : Nat) : Option Nat :=
  if now < deadline then some (min perRequest (deadline - now)) else none

def receivedInTime (deadline now : Nat) (response : α) : Option α :=
  if now ≤ deadline then some response else none

theorem request_fits_both_budgets {perRequest deadline now timeout : Nat}
    (h : requestTimeout perRequest deadline now = some timeout) :
    now < deadline ∧ timeout ≤ perRequest ∧ now + timeout ≤ deadline := by
  unfold requestTimeout at h
  split at h
  · rename_i before
    have chosen := Option.some.inj h
    subst timeout
    have remaining := Nat.min_le_right perRequest (deadline - now)
    exact ⟨before, Nat.min_le_left _ _, by omega⟩
  · simp at h

theorem exhausted_deadline_admits_no_request (perRequest deadline now : Nat)
    (h : deadline ≤ now) : requestTimeout perRequest deadline now = none := by
  simp [requestTimeout, Nat.not_lt.mpr h]

theorem late_list_reply_keeps_prior_result (deadline now : Nat) (previous rows : List Nat)
    (h : deadline < now) :
    observe previous (receivedInTime deadline now rows) = (previous, false) := by
  simp [receivedInTime, observe, Nat.not_le.mpr h]

def withCommentCoverage (rows : List Nat) (covered : Option Bool) : List Nat × Bool :=
  (rows, covered.getD false)

theorem late_comment_does_not_replace_list_or_complete_coverage (deadline now : Nat)
    (rows : List Nat) (h : deadline < now) :
    withCommentCoverage rows (receivedInTime deadline now true) = (rows, false) := by
  simp [withCommentCoverage, receivedInTime, Nat.not_le.mpr h]

theorem comment_deadline_counterexample :
    requestTimeout 20 100 95 = some 5 ∧
    receivedInTime (95 + 20) 101 true = some true ∧
    receivedInTime 100 101 true = none ∧
    receivedInTime 100 100 true = some true := by decide

/- Core supplies the matched-before-coverage predicate for each row.
   This abstracts its draft, conflict, verdict, reviewer, author and
   stalled-anchor checks. The list order models the collector's PR order. -/
structure CommentCandidate where
  number : Nat
  matchedBeforeCoverage : Bool
  incompleteComments : Bool
  deriving DecidableEq

def commentBackfillCandidates (rows : List CommentCandidate) : List CommentCandidate :=
  rows.filter fun row => row.matchedBeforeCoverage && row.incompleteComments

theorem backfill_targets_exactly_matching_incomplete_comments
    (rows : List CommentCandidate) (row : CommentCandidate) :
    row ∈ commentBackfillCandidates rows ↔
      row ∈ rows ∧ row.matchedBeforeCoverage = true ∧ row.incompleteComments = true := by
  simp [commentBackfillCandidates]

theorem unmatched_pr_cannot_consume_first_comment_request (first : CommentCandidate)
    (remaining : List CommentCandidate) (outOfScope : first.matchedBeforeCoverage = false) :
    commentBackfillCandidates (first :: remaining) = commentBackfillCandidates remaining := by
  simp [commentBackfillCandidates, outOfScope]

theorem only_remaining_request_reaches_matching_pr_counterexample :
    let rows : List CommentCandidate := [⟨500, false, true⟩, ⟨501, true, true⟩]
    (((rows.filter (·.incompleteComments)).head?).map CommentCandidate.number = some 500) ∧
    (((commentBackfillCandidates rows).head?).map CommentCandidate.number = some 501) := by decide

/- The existing stalled anchor is fixed by the observed PR and its reviews,
   before reading older comments. Ticks abstract the normalized UTC instants
   and positive age threshold. Planning uses the latest instant allowed by the
   remaining read window, while publication still uses the actual observation. -/
def needsAgeCommentCoverage (canBypass : Bool) (anchor : Option Nat)
    (minAge observedAt : Nat) : Bool :=
  canBypass || match anchor with
  | none => true
  | some basis => decide (basis + minAge ≤ observedAt)

theorem required_coverage_at_completion_is_in_the_plan
    {canBypass : Bool} {anchor : Option Nat} {minAge actual cutoff : Nat}
    (withinWindow : actual ≤ cutoff)
    (required : needsAgeCommentCoverage canBypass anchor minAge actual = true) :
    needsAgeCommentCoverage canBypass anchor minAge cutoff = true := by
  cases canBypass <;> cases anchor <;> simp [needsAgeCommentCoverage] at *
  exact Nat.le_trans required withinWindow

theorem skip_only_below_the_threshold
    (basis minAge observedAt : Nat) (tooYoung : observedAt < basis + minAge) :
    needsAgeCommentCoverage false (some basis) minAge observedAt = false := by
  simp [needsAgeCommentCoverage, Nat.not_le.mpr tooYoung]

theorem exact_threshold_keeps_coverage (basis minAge : Nat) :
    needsAgeCommentCoverage false (some basis) minAge (basis + minAge) = true := by
  simp [needsAgeCommentCoverage]

theorem unknown_anchor_or_possible_bypass_keeps_coverage (anchor : Option Nat) (minAge clock : Nat) :
    needsAgeCommentCoverage true anchor minAge clock = true ∧
    needsAgeCommentCoverage false none minAge clock = true := by
  simp [needsAgeCommentCoverage]

theorem using_plan_time_alone_loses_a_threshold_crossing :
    needsAgeCommentCoverage false (some 0) 86400 86395 = false ∧
    needsAgeCommentCoverage false (some 0) 86400 (86395 + 5) = true := by decide

/- A valid false pagination flag proves that there are no older comments.
   Missing and malformed flags both map to none. Independent coverage means
   the observed suffix reaches the stalled anchor or contains a reply whose
   role and timestamp independently establish the current state. Cursor
   identities abstract valid nonblank strings. -/
def commentPageCovered (hasPrevious : Option Bool) (independentCoverage : Bool) : Bool :=
  (hasPrevious == some false) || independentCoverage

def nextOlderCommentCursor (hasPrevious : Option Bool) (cursor : Option Nat) : Option Nat :=
  if hasPrevious == some true then cursor else none

theorem unknown_comment_flag_cannot_establish_coverage :
    commentPageCovered none false = false := rfl

theorem unknown_comment_flag_keeps_independent_coverage :
    commentPageCovered none true = true := rfl

theorem complete_comment_terminal_page_needs_no_cursor (cursor : Option Nat) :
    commentPageCovered (some false) false = true ∧
    nextOlderCommentCursor (some false) cursor = none := by
  simp [commentPageCovered, nextOlderCommentCursor]

theorem older_comment_request_needs_explicit_continuation
    (marker : Option Bool) (cursor : Option Nat) (admitted : Nat)
    (h : nextOlderCommentCursor marker cursor = some admitted) :
    marker = some true ∧ cursor = some admitted := by
  cases marker with
  | none => simp [nextOlderCommentCursor] at h
  | some marker =>
    cases marker with
    | false => simp [nextOlderCommentCursor] at h
    | true => exact ⟨rfl, by simpa [nextOlderCommentCursor] using h⟩

theorem missing_terminal_marker_counterexample :
    ((none : Option Bool) != some true) = true ∧
    commentPageCovered none false = false ∧ nextOlderCommentCursor none (some 7) = none := by decide

/- A missing comment connection or node list maps to none, while a genuine
   empty page maps to some []. A null or unreadable comment slot maps to none
   inside the list. The model accepts page metadata and coverage witnesses
   only after validating the entire batch. Position does not bound the date
   or author of an unreadable row. -/
def readCommentNodes : List (Option Nat) → Option (List Nat)
  | [] => some []
  | none :: _ => none
  | some clock :: rest => (readCommentNodes rest).map (clock :: ·)

def applyCommentPage (prior : List Nat × Bool) (batch : Option (List (Option Nat)))
    (terminal : Option Bool) (independentCoverage : Bool) : List Nat × Bool :=
  match batch.bind readCommentNodes with
  | none => prior
  | some rows => (rows ++ prior.1, commentPageCovered terminal independentCoverage)

theorem unreadable_node_blocks_coverage_from_the_whole_page (rows : List (Option Nat))
    (gap : none ∈ rows) : readCommentNodes rows = none := by
  induction rows with
  | nil => simp at gap
  | cons row rest ih =>
    cases row with
    | none => rfl
    | some clock =>
      have inRest : none ∈ rest := by simpa using gap
      simp [readCommentNodes, ih inRest]

theorem unreadable_comment_page_preserves_prior_evidence (prior : List Nat × Bool)
    (rows : List (Option Nat)) (terminal : Option Bool) (independentCoverage : Bool)
    (gap : none ∈ rows) :
    applyCommentPage prior (some rows) terminal independentCoverage = prior := by
  simp [applyCommentPage, unreadable_node_blocks_coverage_from_the_whole_page rows gap]

theorem missing_comment_connection_cannot_change_coverage (prior : List Nat × Bool)
    (terminal : Option Bool) (independentCoverage : Bool) :
    applyCommentPage prior none terminal independentCoverage = prior := rfl

theorem genuine_empty_comment_page_differs_from_unreadable_row :
    applyCommentPage ([], false) (some []) (some false) false = ([], true) ∧
    applyCommentPage ([], false) (some [none]) (some false) false = ([], false) := by decide

theorem readable_comment_reply_still_supplies_independent_coverage :
    applyCommentPage ([], false) (some [some 9]) none true = ([9], true) := rfl

/- Only post-anchor replies are considered and known bots have no role here.
   The implementation orders replies by time and then gives known authors
   precedence over maintainers. An unreadable identity could be an author,
   so it outranks a maintainer at the same time, but cannot change a verified
   author outcome at that time. -/
inductive ReplyRole where
  | maintainer
  | uncertain
  | author
  deriving DecidableEq

def replyRank : ReplyRole → Nat
  | .maintainer => 0
  | .uncertain => 1
  | .author => 2

def latestReply (left right : Nat × ReplyRole) : ReplyRole :=
  if left.1 < right.1 ∨ (left.1 = right.1 ∧ replyRank left.2 < replyRank right.2)
  then right.2
  else left.2

def replyCoverage (pageCovered : Bool) (latest : ReplyRole) : Bool :=
  pageCovered && decide (latest ≠ .uncertain)

theorem newer_unidentified_reply_keeps_the_prior_signal
    (previous current : List Nat) (verified unknown : Nat) (later : verified < unknown) :
    observe previous (if replyCoverage true (latestReply (verified, .author) (unknown, .uncertain))
      then some current else none) = (previous, false) := by
  simp [latestReply, replyCoverage, observe, later]

theorem older_unidentified_reply_cannot_change_a_verified_reply
    (unknown verified : Nat) (role : ReplyRole) (later : unknown < verified) :
    latestReply (unknown, .uncertain) (verified, role) = role := by
  simp [latestReply, later]

theorem verified_author_at_same_time_is_decisive (clock : Nat) :
    latestReply (clock, .uncertain) (clock, .author) = .author ∧
    latestReply (clock, .author) (clock, .uncertain) = .author := by
  simp [latestReply, replyRank]

theorem maintainer_at_same_time_cannot_resolve_unknown_actor (clock : Nat) :
    replyCoverage true (latestReply (clock, .maintainer) (clock, .uncertain)) = false := by
  simp [latestReply, replyRank, replyCoverage]

theorem treating_unknown_member_as_maintainer_changes_coverage :
    replyCoverage true (latestReply (9, .author) (10, .maintainer)) = true ∧
    replyCoverage true (latestReply (9, .author) (10, .uncertain)) = false := by decide

/- Identities abstract verified nonempty logins, compared without respect to
   case. The reply actor is known in this model. Its maintainer evidence
   cannot resolve whether it is also the unidentified PR creator. -/
def classifyRelativeToCreator (creator : Option Nat) (actor : Nat)
    (isBot hasMaintainerEvidence : Bool) : Option ReplyRole :=
  if isBot then none
  else match creator with
  | none => some .uncertain
  | some owner =>
    if actor = owner then some .author
    else if hasMaintainerEvidence then some .maintainer
    else none

theorem absent_creator_does_not_establish_reply_role (actor : Nat) (associated : Bool) :
    classifyRelativeToCreator none actor false associated = some .uncertain := rfl

theorem restoring_creator_identity_can_change_the_reply_role :
    classifyRelativeToCreator (some 1) 1 false true = some .author ∧
    classifyRelativeToCreator (some 2) 1 false true = some .maintainer := by decide

theorem absent_creator_keeps_the_verified_signal (previous rows : List Nat) (actor : Nat) :
    observe previous (if (classifyRelativeToCreator none actor false true).any (replyCoverage true)
      then some rows else none) = (previous, false) := rfl

theorem known_bot_is_ignored_without_creator_even_with_association (actor : Nat) :
    classifyRelativeToCreator none actor true true = none := rfl

theorem known_different_creator_preserves_irrelevant_reply (creator actor : Nat)
    (different : actor ≠ creator) :
    classifyRelativeToCreator (some creator) actor false false = none := by
  simp [classifyRelativeToCreator, different]

/- A known author contributes its membership in the configured set. A row
   already excluded by an independent filter cannot make the scope uncertain.
   Once the other gates pass, only an author-scoped row with an unreadable
   author returns no membership answer. -/
inductive AuthorScope where
  | unfiltered
  | include
  | exclude

def authorScopeMembership (mode : AuthorScope) (eligible : Bool)
    (authorInSet : Option Bool) : Option Bool :=
  if !eligible then some false
  else match mode with
  | .unfiltered => some true
  | .include => authorInSet
  | .exclude => authorInSet.map Bool.not

def observeAuthorScope (previous rows : List Nat) (membership : Option Bool) : List Nat × Bool :=
  observe previous (membership.map fun included => if included then rows else [])

theorem unknown_author_keeps_verified_scope (previous rows : List Nat) :
    observeAuthorScope previous rows (authorScopeMembership .include true none) = (previous, false) ∧
    observeAuthorScope previous rows (authorScopeMembership .exclude true none) = (previous, false) := by
  constructor <;> rfl

theorem known_author_membership_remains_dual (listed : Bool) :
    authorScopeMembership .include true (some listed) = some listed ∧
    authorScopeMembership .exclude true (some listed) = some (!listed) := by
  constructor <;> rfl

theorem independent_exclusion_needs_no_author_evidence (mode : AuthorScope) :
    authorScopeMembership mode false none = some false := rfl

theorem unfiltered_scope_needs_no_author_evidence :
    authorScopeMembership .unfiltered true none = some true := rfl

-- When an author filter cannot be resolved, backfill is still useful if it
-- could establish an independent age exclusion in a reply-bypass scope.
def planScopeCommentBackfill (knownMembership canBypassAge thresholdMet incomplete : Bool) : Bool :=
  incomplete && (knownMembership || (canBypassAge && !thresholdMet))

theorem unknown_membership_backfill_only_when_age_could_exclude
    (canBypassAge thresholdMet incomplete : Bool) :
    planScopeCommentBackfill false canBypassAge thresholdMet incomplete = true ↔
      incomplete = true ∧ canBypassAge = true ∧ thresholdMet = false := by
  cases canBypassAge <;> cases thresholdMet <;> cases incomplete <;> decide

/- The outer option is permission to use the repository component of the
   observation. Within a complete observation, none means that the monitor
   has no associated repository. Some [] means a verified empty PR list.
   This models canonical data before hashing, without assuming hash injectivity. -/
inductive RepositoryRead where
  | noRepository
  | verified (rows : List Nat)
  | invalidItems
  | unavailable

def repositoryHashInput : RepositoryRead → Option (Option (List Nat))
  | .noRepository => some none
  | .verified rows => some (some rows)
  | .invalidItems | .unavailable => none

def observeRepositoryRead (prior : Option (List Nat)) (read : RepositoryRead) :
    Option (List Nat) × Bool :=
  match repositoryHashInput read with
  | none => (prior, false)
  | some current => (current, decide (current ≠ prior))

theorem invalid_repository_items_keep_the_verified_result (prior : Option (List Nat)) :
    observeRepositoryRead prior .invalidItems = (prior, false) := rfl

theorem unavailable_repository_keeps_the_verified_result (prior : Option (List Nat)) :
    observeRepositoryRead prior .unavailable = (prior, false) := rfl

theorem genuinely_empty_repository_can_publish_a_removal (number : Nat) :
    observeRepositoryRead (some [number]) (.verified []) = (some [], true) := by
  simp [observeRepositoryRead, repositoryHashInput]

theorem no_repository_has_a_distinct_complete_input :
    repositoryHashInput .noRepository = some none ∧
    repositoryHashInput (.verified []) = some (some []) := by
  constructor <;> rfl

theorem old_empty_fallback_changes_the_result_of_invalid_items (number : Nat) :
    observeRepositoryRead (some [number]) (.verified []) ≠
      observeRepositoryRead (some [number]) .invalidItems := by
  simp [observeRepositoryRead, repositoryHashInput]

/- Decode rows at the Core boundary as optional natural numbers. Non-object
   rows and non-integer or negative numbers have no natural number encoding.
   The upper bound is JavaScript's largest safe integer. -/
def RepositoryRowsValid (seen : List Nat) : List (Option Nat) → Prop
  | [] => True
  | none :: _ => False
  | some number :: rest =>
      0 < number ∧ number ≤ 9007199254740991 ∧ number ∉ seen ∧
        RepositoryRowsValid (number :: seen) rest

def repositoryRowsValid (seen : List Nat) : List (Option Nat) → Bool
  | [] => true
  | none :: _ => false
  | some number :: rest =>
      decide (0 < number ∧ number ≤ 9007199254740991 ∧ number ∉ seen) &&
        repositoryRowsValid (number :: seen) rest

theorem repository_row_check_is_sound_and_complete (seen : List Nat) (rows : List (Option Nat)) :
    repositoryRowsValid seen rows = true ↔ RepositoryRowsValid seen rows := by
  induction rows generalizing seen with
  | nil => simp [repositoryRowsValid, RepositoryRowsValid]
  | cons row rest ih =>
    cases row <;> simp [repositoryRowsValid, RepositoryRowsValid, ih, and_assoc]

theorem valid_repository_rows_keep_every_number_in_order (seen : List Nat) (rows : List (Option Nat))
    (valid : RepositoryRowsValid seen rows) : (rows.filterMap id).map some = rows := by
  induction rows generalizing seen with
  | nil => rfl
  | cons row rest ih =>
    cases row with
    | none => simp [RepositoryRowsValid] at valid
    | some number =>
      simp [RepositoryRowsValid] at valid
      simp [ih (number :: seen) valid.2.2.2]

def observeRepositoryRows (prior : Option (List Nat)) (rows : List (Option Nat)) :
    Option (List Nat) × Bool :=
  if repositoryRowsValid [] rows then
    observeRepositoryRead prior (.verified (rows.filterMap id))
  else
    observeRepositoryRead prior .invalidItems

theorem invalid_repository_rows_preserve_the_verified_result (prior : Option (List Nat))
    (rows : List (Option Nat)) (invalid : ¬ RepositoryRowsValid [] rows) :
    observeRepositoryRows prior rows = (prior, false) := by
  have rejected : repositoryRowsValid [] rows ≠ true :=
    fun accepted => invalid ((repository_row_check_is_sound_and_complete [] rows).1 accepted)
  simp [observeRepositoryRows, rejected, invalid_repository_items_keep_the_verified_result]

theorem valid_repository_rows_publish_the_verified_input (prior : Option (List Nat))
    (rows : List (Option Nat)) (valid : RepositoryRowsValid [] rows) :
    observeRepositoryRows prior rows = observeRepositoryRead prior (.verified (rows.filterMap id)) := by
  simp [observeRepositoryRows, (repository_row_check_is_sound_and_complete [] rows).2 valid]

theorem verified_empty_rows_can_publish_a_removal (number : Nat) :
    observeRepositoryRows (some [number]) [] = (some [], true) := by
  simpa [observeRepositoryRows, repositoryRowsValid] using
    genuinely_empty_repository_can_publish_a_removal number

theorem dropping_an_unreadable_row_can_publish_a_false_removal :
    observeRepositoryRows (some [42]) [none] ≠ observeRepositoryRows (some [42]) [] := by
  decide

theorem duplicate_repository_numbers_preserve_the_verified_result (prior : Option (List Nat)) :
    observeRepositoryRows prior [some 42, some 42] = (prior, false) := by
  exact invalid_repository_rows_preserve_the_verified_result prior _ (by simp [RepositoryRowsValid])

/- Producer: timing evidence only includes exact-head Request Changes reviews.
   The outer option distinguishes unreadable timing from a confirmed absence
   of a current anchor. The existing dated-review logic provides the anchor
   when every relevant timestamp is readable. -/
def observedStalledAnchor (reviewTimes : List (Option Nat)) (verifiedAnchor : Option Nat) :
    Option (Option Nat) :=
  if none ∈ reviewTimes then none else some verifiedAnchor

theorem unordered_request_changes_time_remains_unknown
    (reviewTimes : List (Option Nat)) (verifiedAnchor : Option Nat) (missing : none ∈ reviewTimes) :
    observedStalledAnchor reviewTimes verifiedAnchor = none := by
  simp [observedStalledAnchor, missing]

theorem known_absence_and_unknown_request_changes_time_are_distinct :
    observedStalledAnchor [] none = some none ∧ observedStalledAnchor [none] none = none := by
  decide

/- Core: an absent clock means the threshold cannot be evaluated. A present
   Boolean reports the comparison with the configured minimum. An absent
   reply reports incomplete comment evidence. Independent exclusions include
   drafts, verified scope mismatch and a confirmed absent required anchor. -/
def decideStalledScope (excluded : Bool) (clock : Option Bool) (canBypass : Bool)
    (authorReply : Option Bool) : Option Bool :=
  if excluded || (clock == some false && !canBypass) then some false
  else if authorReply.isNone && (clock.isSome || canBypass) then none
  else if clock == some true || (canBypass && authorReply == some true) then some true
  else clock.map (fun _ => false)

theorem independently_excluded_rows_remain_excluded (clock : Option Bool) (canBypass : Bool)
    (authorReply : Option Bool) : decideStalledScope true clock canBypass authorReply = some false := by
  rfl

theorem unknown_age_is_included_iff_verified_author_reply_can_bypass
    (canBypass : Bool) (authorReply : Option Bool) :
    decideStalledScope false none canBypass authorReply = some true ↔
      canBypass = true ∧ authorReply = some true := by
  cases authorReply with
  | none => cases canBypass <;> decide
  | some reply => cases reply <;> cases canBypass <;> decide

theorem unknown_age_cannot_establish_a_verified_exclusion (canBypass : Bool)
    (authorReply : Option Bool) : decideStalledScope false none canBypass authorReply ≠ some false := by
  cases authorReply with
  | none => cases canBypass <;> decide
  | some reply => cases reply <;> cases canBypass <;> decide

def observeStalledScope (prior : List Nat) (number : Nat) (decision : Option Bool) :
    List Nat × Bool :=
  observe prior (decision.map (fun included => if included then [number] else []))

theorem unknown_age_preserves_prior_without_reply_bypass (prior : List Nat) (number : Nat)
    (authorReply : Option Bool) :
    observeStalledScope prior number (decideStalledScope false none false authorReply) = (prior, false) := by
  cases authorReply <;> rfl

theorem treating_unknown_age_as_recent_can_publish_a_false_removal :
    observeStalledScope [42] 42 (decideStalledScope false none false (some false)) ≠
      observeStalledScope [42] 42 (decideStalledScope false (some false) false (some false)) := by
  decide

def planStalledCommentRead (excluded : Bool) (clock : Option Bool) (canBypass authorKnown : Bool) :
    Bool :=
  !excluded && (clock != some false || canBypass) && (clock.isSome || canBypass) &&
    (authorKnown || (canBypass && clock == some false))

theorem unknown_age_comment_backfill_requires_available_reply_bypass_and_known_author
    (canBypass authorKnown : Bool) :
    planStalledCommentRead false none canBypass authorKnown = true ↔
      canBypass = true ∧ authorKnown = true := by
  cases canBypass <;> cases authorKnown <;> decide

/- After ordering the dated replies, an undated row can be irrelevant by time
   or can be the latest reply. Some true represents the author, some false
   represents a maintainer, and none could be either role. Known irrelevant
   rows are excluded before this check. The model uses the existing coverage
   tests for unread pages and uncertainty among the dated replies. -/
def decideUndatedReply (dated : Bool) : List (Option Bool) → Option Bool
  | [] => some dated
  | role :: rest => if role = some dated then decideUndatedReply dated rest else none

theorem unresolved_reply_times_agree_iff_matching_roles (dated : Bool) (undated : List (Option Bool)) :
    decideUndatedReply dated undated = some dated ↔ ∀ role ∈ undated, role = some dated := by
  induction undated with
  | nil => simp [decideUndatedReply]
  | cons role rest ih =>
    by_cases compatible : role = some dated <;> simp [decideUndatedReply, compatible, ih]

def PossibleAuthorReply (dated : Bool) (undated : List (Option Bool)) (result : Bool) : Prop :=
  result = dated ∨ some result ∈ undated ∨ none ∈ undated

theorem undated_reply_decision_is_sound_and_complete (dated : Bool) (undated : List (Option Bool)) :
    decideUndatedReply dated undated = some dated ↔
      ∀ result, PossibleAuthorReply dated undated result → result = dated := by
  rw [unresolved_reply_times_agree_iff_matching_roles]
  constructor
  · intro agreement result possible
    rcases possible with equal | present | unknown
    · exact equal
    · exact Option.some.inj (agreement (some result) present)
    · exact False.elim (by simpa using agreement none unknown)
  · intro agreement role present
    cases role with
    | none =>
      have contradiction := agreement (!dated) (Or.inr (Or.inr present))
      cases dated <;> simp at contradiction
    | some role => exact congrArg some (agreement role (Or.inr (Or.inl present)))

theorem same_role_undated_reply_preserves_the_known_decision (dated : Bool) :
    decideUndatedReply dated [some dated] = some dated := by
  simp [decideUndatedReply]

theorem undated_unknown_actor_cannot_qualify_reply (dated : Bool) :
    decideUndatedReply dated [none] = none := rfl

theorem unreadable_maintainer_time_preserves_prior (prior : List Nat) (number : Nat) :
    observeStalledScope prior number (decideUndatedReply true [some false]) = (prior, false) := rfl

theorem skipping_an_undated_maintainer_can_publish_a_false_bypass :
    observeStalledScope [] 42 (decideUndatedReply true [some false]) ≠
      observeStalledScope [] 42 (decideUndatedReply true []) := by
  decide

/- Review identifiers stand in for readable rows tied to known commits.
   None represents a row whose identity or commit is unavailable. Use the
   provider's terminal flag and reported count to qualify the whole window. -/
def reviewWindowComplete (headKnown : Bool) (hasPrevious : Option Bool) (total : Option Nat)
    (reviews : List (Option Nat)) : Bool :=
  headKnown && hasPrevious == some false && total == some reviews.length &&
    reviews.all Option.isSome && decide reviews.Nodup

theorem review_window_check_is_sound_and_complete (headKnown : Bool) (hasPrevious : Option Bool)
    (total : Option Nat) (reviews : List (Option Nat)) :
    reviewWindowComplete headKnown hasPrevious total reviews = true ↔
      headKnown = true ∧ hasPrevious = some false ∧ total = some reviews.length ∧
        (∀ review ∈ reviews, review.isSome = true) ∧ reviews.Nodup := by
  simp [reviewWindowComplete, List.all_eq_true, and_assoc]

theorem truncated_and_verified_empty_review_windows_are_distinct :
    reviewWindowComplete true (some true) (some 1) [] = false ∧
      reviewWindowComplete true (some false) (some 0) [] = true := by
  decide

theorem a_null_review_cannot_be_covered_by_a_matching_count :
    reviewWindowComplete true (some false) (some 2) [some 7, none] = false := by
  decide

theorem duplicate_reviews_cannot_supply_distinct_coverage :
    reviewWindowComplete true (some false) (some 2) [some 7, some 7] = false := by
  decide

def scopeWithReviewCoverage (independentExclusion reviewsRequired coverageComplete included : Bool) :
    Option Bool :=
  if independentExclusion then some false
  else if reviewsRequired && !coverageComplete then none
  else some included

theorem review_scope_can_publish_iff_coverage_is_sufficient
    (independentExclusion reviewsRequired coverageComplete included : Bool) :
    (scopeWithReviewCoverage independentExclusion reviewsRequired coverageComplete included).isSome =
      (independentExclusion || !reviewsRequired || coverageComplete) := by
  cases independentExclusion <;> cases reviewsRequired <;> cases coverageComplete <;> rfl

theorem incomplete_required_reviews_keep_the_prior_result (prior : List Nat) (number : Nat)
    (included : Bool) :
    observeStalledScope prior number (scopeWithReviewCoverage false true false included) =
      (prior, false) := rfl

theorem independent_exclusion_survives_unreadable_reviews (included : Bool) :
    scopeWithReviewCoverage true true false included = some false := rfl

theorem interpreting_an_unreadable_window_as_absence_can_publish_a_false_removal :
    observeStalledScope [42] 42 (scopeWithReviewCoverage false true false false) ≠
      observeStalledScope [42] 42 (scopeWithReviewCoverage false true true false) := by
  decide

/- An older response is admissible only for the requested PR and head, with
   the same total count and a timely response. Wrong PR identity and malformed
   cursor/row shape map to invalid pages. IDs stand for readable review nodes
   tied to known commits, and the first page was already validated. -/
structure OlderReviewPage where
  connection : CountedPage
  head : Option Nat
  timely : Bool

def bindOlderReviewPage (head total : Nat) (response : OlderReviewPage) : Page :=
  if response.head = some head ∧ response.timely = true then
    checkPageTotal total response.connection
  else { response.connection.page with metadata := .invalid }

def recoverOlderReviews (budget head total firstCursor : Nat) (first : List Nat)
    (pages : List OlderReviewPage) : Option (List Nat) := do
  let older ← collect budget [firstCursor] (pages.map (bindOlderReviewPage head total))
  let combined := older ++ first
  if combined.Nodup ∧ combined.length = total then some combined else none

theorem recovered_older_reviews_have_exact_distinct_coverage
    (budget head total cursor : Nat) (first : List Nat) (pages : List OlderReviewPage)
    (recovered : List Nat) (h : recoverOlderReviews budget head total cursor first pages = some recovered) :
    recovered.Nodup ∧ recovered.length = total := by
  unfold recoverOlderReviews at h
  cases collected : collect budget [cursor] (pages.map (bindOlderReviewPage head total)) with
  | none => simp [collected] at h
  | some older =>
    have verified : ((older ++ first).Nodup ∧ (older ++ first).length = total) ∧
        older ++ first = recovered := by simpa [collected] using h
    simpa [verified.2] using verified.1

theorem older_review_recovery_requires_terminal_within_budget
    (budget head total cursor : Nat) (first : List Nat) (pages : List OlderReviewPage)
    (recovered : List Nat) (h : recoverOlderReviews budget head total cursor first pages = some recovered) :
    ∃ i, i < budget ∧
      ((pages.map (bindOlderReviewPage head total))[i]?).map Page.metadata = some .terminal := by
  unfold recoverOlderReviews at h
  cases collected : collect budget [cursor] (pages.map (bindOlderReviewPage head total)) with
  | none => simp [collected] at h
  | some older => exact complete_has_bounded_terminal collected

theorem head_or_count_drift_or_late_review_preserves_prior
    (budget head total cursor : Nat) (first prior : List Nat) (page : OlderReviewPage)
    (rest : List OlderReviewPage)
    (bad : page.head ≠ some head ∨ page.timely = false ∨ page.connection.reportedTotal ≠ some total) :
    observe prior (recoverOlderReviews (budget + 1) head total cursor first (page :: rest)) =
      (prior, false) := by
  rcases bad with wrongHead | late | wrongCount <;>
    cases valid : validateNodes page.connection.page.nodes <;>
    simp_all [recoverOlderReviews, collect, bindOlderReviewPage, checkPageTotal, observe]

theorem cross_page_duplicate_review_cannot_replace_prior (prior : List Nat) :
    observe prior (recoverOlderReviews 1 9 2 1 [1] [⟨⟨⟨.terminal, [some 1]⟩, some 2⟩, some 9, true⟩]) =
      (prior, false) := by
  rfl

theorem repeated_older_review_cursor_cannot_replace_prior (prior : List Nat) :
    observe prior (recoverOlderReviews 2 9 3 1 [1]
      [⟨⟨⟨.next 1, [some 2]⟩, some 3⟩, some 9, true⟩,
       ⟨⟨⟨.terminal, [some 3]⟩, some 3⟩, some 9, true⟩]) = (prior, false) := by
  rfl

theorem one_verified_older_page_can_recover_review_twenty_one :
    let first := (List.range 20).map Nat.succ
    recoverOlderReviews 1 9 21 1 first [⟨⟨⟨.terminal, [some 21]⟩, some 21⟩, some 9, true⟩] =
      some (21 :: first) := by
  decide

theorem review_and_comment_reads_share_both_budgets
    (scan usedReviews comments : Nat) (withinPerPr : usedReviews ≤ 3) (withinScan : usedReviews ≤ scan)
    (allowed : comments ≤ min (scan - usedReviews) (3 - usedReviews)) :
    usedReviews + comments ≤ scan ∧ usedReviews + comments ≤ 3 := by
  have remainingScan := Nat.le_trans allowed (Nat.min_le_left (scan - usedReviews) (3 - usedReviews))
  have remainingPr := Nat.le_trans allowed (Nat.min_le_right (scan - usedReviews) (3 - usedReviews))
  omega

/- Before interpreting an older comment page, the shared reader decodes the
   response's PR number and head. An absent or invalid field is none. The
   reply decision below assumes the existing comment coverage checks passed. -/
def bindOlderCommentEvidence (number head : Nat) (returnedNumber returnedHead : Option Nat)
    (authorReply : Option Bool) : Option Bool :=
  if returnedNumber = some number ∧ returnedHead = some head then authorReply else none

theorem accepted_older_comments_have_exact_pr_and_head
    (number head : Nat) (returnedNumber returnedHead : Option Nat) (reply : Bool)
    (accepted : bindOlderCommentEvidence number head returnedNumber returnedHead (some reply) = some reply) :
    returnedNumber = some number ∧ returnedHead = some head := by
  by_cases bound : returnedNumber = some number ∧ returnedHead = some head
  · exact bound
  · simp [bindOlderCommentEvidence, bound] at accepted

theorem unbound_older_comments_preserve_prior
    (prior : List Nat) (number head : Nat) (returnedNumber returnedHead : Option Nat)
    (reply : Option Bool) (unbound : ¬ (returnedNumber = some number ∧ returnedHead = some head)) :
    observeStalledScope prior number (bindOlderCommentEvidence number head returnedNumber returnedHead reply) =
      (prior, false) := by
  simp [bindOlderCommentEvidence, unbound, observeStalledScope, observe]

theorem verified_matching_older_comments_preserve_their_decision
    (number head : Nat) (reply : Option Bool) :
    bindOlderCommentEvidence number head (some number) (some head) reply = reply := by
  simp [bindOlderCommentEvidence]

theorem matching_maintainer_reply_keeps_a_verified_exclusion :
    observeStalledScope [] 42 (bindOlderCommentEvidence 42 10 (some 42) (some 10) (some false)) =
      ([], false) := by
  decide

theorem ignoring_comment_head_can_publish_a_false_author_bypass :
    observeStalledScope [] 42 (some true) = ([42], true) ∧
      observeStalledScope [] 42 (bindOlderCommentEvidence 42 10 (some 42) (some 11) (some true)) =
        ([], false) := by
  decide

/- Each structurally usable page describes continuation and the reply result
   supported by the observed prefix. A dated reply or reaching the stalled
   anchor can supply coverage independently of the continuation. -/
structure OlderCommentEvidence where
  metadata : PageMetadata
  independentlyComplete : Bool
  authorReply : Bool

def collectOlderComments : Nat → List Nat → Nat → List OlderCommentEvidence → Option Bool
  | 0, _, _, _ => none
  | _ + 1, _, _, [] => none
  | budget + 1, seen, cursor, page :: rest =>
    if cursor ∈ seen then none
    else if page.independentlyComplete || page.metadata == .terminal then some page.authorReply
    else
      match page.metadata with
      | .next next => collectOlderComments budget (cursor :: seen) next rest
      | _ => none

theorem a_visited_comment_cursor_cannot_contribute_payload
    (budget cursor : Nat) (seen : List Nat) (page : OlderCommentEvidence)
    (rest : List OlderCommentEvidence) (visited : cursor ∈ seen) :
    collectOlderComments (budget + 1) seen cursor (page :: rest) = none := by
  simp [collectOlderComments, visited]

theorem looping_comment_backfill_preserves_prior (prior : List Nat) :
    observeStalledScope prior 42 (collectOlderComments 3 [] 1
      [⟨.next 2, false, false⟩, ⟨.next 1, false, false⟩, ⟨.terminal, false, true⟩]) =
      (prior, false) := rfl

theorem independent_reply_on_fresh_page_survives_a_cyclic_continuation :
    collectOlderComments 3 [] 1
      [⟨.next 2, false, false⟩, ⟨.next 1, true, true⟩, ⟨.terminal, false, false⟩] =
      some true := rfl

theorem distinct_comments_can_reach_verified_end_at_budget :
    let pages : List OlderCommentEvidence :=
      [⟨.next 2, false, false⟩, ⟨.next 3, false, false⟩, ⟨.terminal, false, false⟩]
    collectOlderComments 3 [] 1 pages = some false ∧
      collectOlderComments 2 [] 1 pages = none := by
  decide

/- These tokens stand for a readable updatedAt and a present reviewDecision.
   The optional decision models the explicit null GraphQL value. A missing
   or unreadable field makes the entire observed revision none. The list
   describes the older pages consumed by the bounded collector. -/
structure ReviewRevision where
  updatedAt : Nat
  reviewDecision : Option Nat
  deriving DecidableEq

def useReviewsAtRevision (initial : ReviewRevision) (observed : List (Option ReviewRevision))
    (coveredRows : Option (List Nat)) : Option (List Nat) :=
  if observed.all (fun revision => revision == some initial) then coveredRows else none

theorem accepted_reviews_require_observable_revision_agreement
    (initial : ReviewRevision) (observed : List (Option ReviewRevision))
    (coveredRows : Option (List Nat)) (acceptedRows : List Nat)
    (accepted : useReviewsAtRevision initial observed coveredRows = some acceptedRows) :
    ∀ revision ∈ observed, revision = some initial := by
  by_cases stable : observed.all (fun revision => revision == some initial) = true
  · simpa [List.all_eq_true] using stable
  · simp [useReviewsAtRevision, stable] at accepted

theorem any_older_review_revision_mismatch_preserves_prior
    (initial : ReviewRevision) (observed : List (Option ReviewRevision)) (revision : Option ReviewRevision)
    (coveredRows : Option (List Nat)) (prior : List Nat)
    (seen : revision ∈ observed) (drift : revision ≠ some initial) :
    observe prior (useReviewsAtRevision initial observed coveredRows) = (prior, false) := by
  cases result : useReviewsAtRevision initial observed coveredRows with
  | none => rfl
  | some rows =>
    exact False.elim (drift
      (accepted_reviews_require_observable_revision_agreement initial observed coveredRows rows result revision seen))

theorem changed_review_decision_with_equal_timestamp_cannot_publish :
    observe [] (useReviewsAtRevision ⟨10, some 1⟩ [some ⟨10, some 2⟩] (some [42])) = ([], false) := by
  decide

theorem changed_review_timestamp_with_equal_decision_cannot_remove :
    observe [42] (useReviewsAtRevision ⟨10, some 1⟩ [some ⟨11, some 1⟩] (some [])) = ([42], false) := by
  decide

theorem consistent_nullable_decisions_preserve_recovered_coverage (rows : List Nat) :
    useReviewsAtRevision ⟨10, none⟩ [some ⟨10, none⟩, some ⟨10, none⟩] (some rows) = some rows := by
  rfl

theorem missing_last_review_revision_cannot_be_treated_as_a_null_decision (prior : List Nat) :
    observe prior (useReviewsAtRevision ⟨10, none⟩ [some ⟨10, none⟩, none] (some [42])) =
      (prior, false) := by
  rfl

/- Each pair represents a review ID and the value of its selected fields.
   Readbacks carry the ordered first window, total count and previous cursor.
   The list describes the older pages consumed by the bounded collector. -/
structure FirstReviewWindow where
  rows : List (Nat × Nat)
  totalCount : Nat
  previousCursor : Nat
  deriving DecidableEq

def useReviewsAtFirstWindow (initial : FirstReviewWindow) (readbacks : List (Option FirstReviewWindow))
    (coveredRows : Option (List Nat)) : Option (List Nat) :=
  if readbacks.all (fun window => window == some initial) then coveredRows else none

theorem accepted_older_reviews_require_an_unchanged_first_window
    (initial : FirstReviewWindow) (readbacks : List (Option FirstReviewWindow))
    (coveredRows : Option (List Nat)) (acceptedRows : List Nat)
    (accepted : useReviewsAtFirstWindow initial readbacks coveredRows = some acceptedRows) :
    ∀ window ∈ readbacks, window = some initial := by
  by_cases stable : readbacks.all (fun window => window == some initial) = true
  · simpa [List.all_eq_true] using stable
  · simp [useReviewsAtFirstWindow, stable] at accepted

theorem same_review_id_with_changed_fields_preserves_prior :
    observe [42] (useReviewsAtFirstWindow ⟨[(7, 1)], 21, 10⟩
      [some ⟨[(7, 2)], 21, 10⟩] (some [])) = ([42], false) := by
  decide

theorem missing_last_first_window_readback_preserves_prior (prior : List Nat) :
    observe prior (useReviewsAtFirstWindow ⟨[(7, 1)], 21, 10⟩
      [some ⟨[(7, 1)], 21, 10⟩, none] (some [42])) = (prior, false) := rfl

theorem verified_first_windows_allow_terminal_recovery (rows : List Nat) :
    useReviewsAtFirstWindow ⟨[(7, 1)], 21, 10⟩
      [some ⟨[(7, 1)], 21, 10⟩, some ⟨[(7, 1)], 21, 10⟩] (some rows) = some rows := rfl

theorem changed_first_window_order_or_boundary_cannot_complete :
    let initial : FirstReviewWindow := ⟨[(7, 1), (8, 1)], 21, 10⟩
    useReviewsAtFirstWindow initial [some ⟨[(8, 1), (7, 1)], 21, 10⟩] (some [42]) = none ∧
      useReviewsAtFirstWindow initial [some ⟨[(7, 1), (8, 1)], 21, 11⟩] (some [42]) = none := by
  decide

/- Older readbacks are keyed by the cursor supplied to each GraphQL alias.
   The window representation includes the ordered review values and boundary.
   None represents a missing or malformed aliased page. -/
def useRevalidatedOlderReviews (consumed : List (Nat × FirstReviewWindow))
    (readbacks : List (Nat × Option FirstReviewWindow)) (coveredRows : Option (List Nat)) :
    Option (List Nat) :=
  if readbacks = consumed.map (fun entry => (entry.1, some entry.2)) then coveredRows else none

theorem accepted_recovery_requires_every_consumed_review_page_to_agree
    (consumed : List (Nat × FirstReviewWindow)) (readbacks : List (Nat × Option FirstReviewWindow))
    (coveredRows : Option (List Nat)) (acceptedRows : List Nat)
    (accepted : useRevalidatedOlderReviews consumed readbacks coveredRows = some acceptedRows) :
    readbacks = consumed.map (fun entry => (entry.1, some entry.2)) := by
  by_cases agree : readbacks = consumed.map (fun entry => (entry.1, some entry.2))
  · exact agree
  · simp [useRevalidatedOlderReviews, agree] at accepted

theorem changed_consumed_review_pages_preserve_prior
    (consumed : List (Nat × FirstReviewWindow)) (readbacks : List (Nat × Option FirstReviewWindow))
    (coveredRows : Option (List Nat)) (prior : List Nat)
    (changed : readbacks ≠ consumed.map (fun entry => (entry.1, some entry.2))) :
    observe prior (useRevalidatedOlderReviews consumed readbacks coveredRows) = (prior, false) := by
  simp [useRevalidatedOlderReviews, changed, observe]

theorem matching_consumed_review_pages_preserve_verified_coverage
    (consumed : List (Nat × FirstReviewWindow)) (coveredRows : Option (List Nat)) :
    useRevalidatedOlderReviews consumed
      (consumed.map (fun entry => (entry.1, some entry.2))) coveredRows = coveredRows := by
  simp [useRevalidatedOlderReviews]

theorem changed_first_consumed_review_is_detected_after_a_matching_second_readback :
    let consumed : List (Nat × FirstReviewWindow) :=
      [(10, ⟨[(7, 1)], 61, 11⟩), (11, ⟨[(8, 1)], 61, 12⟩)]
    let readbacks : List (Nat × Option FirstReviewWindow) :=
      [(10, some ⟨[(7, 2)], 61, 11⟩), (11, some ⟨[(8, 1)], 61, 12⟩)]
    observe [42] (useRevalidatedOlderReviews consumed readbacks (some [])) = ([42], false) := by
  decide

theorem missing_consumed_review_readback_cannot_complete :
    useRevalidatedOlderReviews [(10, ⟨[(7, 1)], 41, 11⟩)] [(10, none)] (some [42]) = none := by
  decide

theorem older_review_request_bounds_rows_including_readbacks
    (consumed firstRows olderRows readbackRows : Nat)
    (earlier : consumed ≤ 2) (firstCap : firstRows ≤ 20) (olderCap : olderRows ≤ 20)
    (readbackCap : readbackRows ≤ 20 * consumed) :
    firstRows + olderRows + readbackRows ≤ 80 := by
  omega

/- Readable check contexts are represented by an optional list of evidence
   tokens. A matching commit's explicit null rollup or empty contexts decode
   to some []. Missing evidence decodes to none. Direct adapter checks are
   independent of the nested GraphQL commit. -/
def selectHeadChecks (head : Option Nat) (direct : Option (List Nat))
    (commit : Option Nat) (nested : Option (List Nat)) : Option (List Nat) :=
  match direct with
  | some checks => some checks
  | none => if head.isSome && head == commit then nested else none

def observeHeadChecks (prior : List Nat) (independentExclusion : Bool) (checks : Option (List Nat)) :
    List Nat × Bool :=
  observe prior (if independentExclusion then some [] else checks)

theorem accepted_nested_checks_require_matching_head
    (head : Nat) (commit : Option Nat) (nested : Option (List Nat)) (checks : List Nat)
    (accepted : selectHeadChecks (some head) none commit nested = some checks) :
    commit = some head := by
  by_cases matchesHead : commit = some head
  · exact matchesHead
  · have wrongHead : some head ≠ commit := fun same => matchesHead same.symm
    simp [selectHeadChecks, wrongHead] at accepted

theorem foreign_or_unbound_checks_preserve_prior
    (prior nested : List Nat) (head : Nat) (commit : Option Nat) (wrongHead : commit ≠ some head) :
    observeHeadChecks prior false (selectHeadChecks (some head) none commit (some nested)) =
      (prior, false) := by
  have mismatch : some head ≠ commit := fun same => wrongHead same.symm
  simp [observeHeadChecks, selectHeadChecks, mismatch, observe]

theorem verified_empty_head_checks_and_missing_checks_have_distinct_results :
    observeHeadChecks [1] false (selectHeadChecks (some 7) none (some 7) (some [])) = ([], true) ∧
      observeHeadChecks [1] false (selectHeadChecks (some 7) none (some 7) none) = ([1], false) := by
  decide

theorem direct_pr_checks_remain_authoritative (head commit : Option Nat) (direct : List Nat)
    (nested : Option (List Nat)) :
    selectHeadChecks head (some direct) commit nested = some direct := rfl

theorem independent_exclusion_survives_unavailable_checks (prior : List Nat) :
    observeHeadChecks prior true none = observe prior (some []) := rfl

theorem genuine_current_head_check_failure_can_publish :
    observeHeadChecks [1] false (selectHeadChecks (some 7) none (some 7) (some [2])) =
      ([2], true) := by
  decide

/- The commit identity has already been verified. HasNext is the provider's
   terminal evidence for this forward connection. Optional naturals stand
   for readable check IDs, with none representing a malformed row. -/
def checkContextWindowComplete (hasNext : Option Bool) (total : Option Nat)
    (rows : List (Option Nat)) : Bool :=
  decide (rows.length ≤ 30) && reviewWindowComplete true hasNext total rows

def useCheckContextWindow (hasNext : Option Bool) (total : Option Nat)
    (rows : List (Option Nat)) : Option (List Nat) :=
  if checkContextWindowComplete hasNext total rows then some (rows.filterMap id) else none

theorem check_context_window_check_is_sound_and_complete (hasNext : Option Bool)
    (total : Option Nat) (rows : List (Option Nat)) :
    checkContextWindowComplete hasNext total rows = true ↔
      rows.length ≤ 30 ∧ hasNext = some false ∧ total = some rows.length ∧
        (∀ row ∈ rows, row.isSome = true) ∧ rows.Nodup := by
  simp [checkContextWindowComplete, review_window_check_is_sound_and_complete]

theorem incomplete_check_context_window_preserves_prior
    (prior : List Nat) (hasNext : Option Bool) (total : Option Nat) (rows : List (Option Nat))
    (incomplete : checkContextWindowComplete hasNext total rows = false) :
    observe prior (useCheckContextWindow hasNext total rows) = (prior, false) := by
  simp [useCheckContextWindow, incomplete, observe]

theorem terminal_check_window_at_cap_differs_from_truncated_prefix :
    let rows := (List.range 30).map some
    useCheckContextWindow (some false) (some 30) rows = some (List.range 30) ∧
      observe [42] (useCheckContextWindow (some true) (some 31) rows) = ([42], false) := by
  decide

theorem duplicate_check_ids_do_not_establish_complete_coverage :
    useCheckContextWindow (some false) (some 2) [some 7, some 7] = none := by
  decide

theorem absent_terminal_marker_and_verified_empty_checks_are_distinct :
    useCheckContextWindow none (some 0) [] = none ∧
      useCheckContextWindow (some false) (some 0) [] = some [] := by
  decide

theorem matching_reported_count_cannot_override_a_check_continuation :
    useCheckContextWindow (some true) (some 1) [some 7] = none := by
  decide

theorem over_cap_checks_cannot_be_verified_as_a_requested_window :
    useCheckContextWindow (some false) (some 31) ((List.range 31).map some) = none := by
  decide

/- The provider decodes each readable check as passed, failed or pending.
   STALE, completed checks without a terminal verdict and unsupported
   statuses decode to none. A tally requires a classification for every row. -/
inductive CheckOutcome where
  | passed
  | failed
  | pending

structure CheckTally where
  passed : Nat
  failed : Nat
  pending : Nat
  deriving DecidableEq

def addCheckOutcome (tally : CheckTally) : CheckOutcome → CheckTally
  | .passed => { tally with passed := tally.passed + 1 }
  | .failed => { tally with failed := tally.failed + 1 }
  | .pending => { tally with pending := tally.pending + 1 }

def summarizeCheckOutcomes : List (Option CheckOutcome) → Option CheckTally
  | [] => some ⟨0, 0, 0⟩
  | none :: _ => none
  | some outcome :: rest => (summarizeCheckOutcomes rest).map (fun tally => addCheckOutcome tally outcome)

theorem published_check_tally_counts_every_observed_check
    (outcomes : List (Option CheckOutcome)) (tally : CheckTally)
    (accepted : summarizeCheckOutcomes outcomes = some tally) :
    tally.passed + tally.failed + tally.pending = outcomes.length := by
  induction outcomes generalizing tally with
  | nil =>
    have same : (⟨0, 0, 0⟩ : CheckTally) = tally := Option.some.inj accepted
    subst tally
    rfl
  | cons current rest ih =>
    cases current with
    | none => simp [summarizeCheckOutcomes] at accepted
    | some outcome =>
      cases summarized : summarizeCheckOutcomes rest with
      | none => simp [summarizeCheckOutcomes, summarized] at accepted
      | some previous =>
        have priorTotal := ih previous summarized
        have same : addCheckOutcome previous outcome = tally := by
          simpa [summarizeCheckOutcomes, summarized] using accepted
        subst tally
        cases outcome <;> simp [addCheckOutcome] <;> omega

theorem an_unclassified_check_blocks_a_complete_tally
    (outcomes : List (Option CheckOutcome)) (unknown : none ∈ outcomes) :
    summarizeCheckOutcomes outcomes = none := by
  induction outcomes with
  | nil => simp at unknown
  | cons current rest ih =>
    cases current with
    | none => rfl
    | some outcome =>
      have inRest : none ∈ rest := by simpa using unknown
      simp [summarizeCheckOutcomes, ih inRest]

def observeCheckTally (prior : List Nat) (outcomes : List (Option CheckOutcome)) : List Nat × Bool :=
  observe prior ((summarizeCheckOutcomes outcomes).map (fun tally => [tally.passed, tally.failed, tally.pending]))

theorem unresolved_check_conclusion_preserves_prior_failure :
    observeCheckTally [0, 1, 0] [none] = ([0, 1, 0], false) := rfl

theorem known_failure_with_an_unclassified_check_preserves_prior :
    observeCheckTally [0, 1, 0] [some .failed, none] = ([0, 1, 0], false) := rfl

theorem known_check_outcomes_keep_their_counts :
    summarizeCheckOutcomes [some .passed, some .failed, some .pending] = some ⟨1, 1, 1⟩ := rfl

/- The native producer applies this selection to pushed and committed clocks
   separately. The pair holds a trusted timestamp and an unbound candidate.
   Naturals encode readable UTC instants in order. For direct evidence, the
   outer option records presence even if its timestamp is unreadable. -/
def selectHeadClock (head commit : Option Nat) (direct : Option (Option Nat))
    (nested : Option Nat) : Option Nat × Option Nat :=
  match direct with
  | some clock => (clock, none)
  | none =>
    if head.isSome && head == commit then (nested, none)
    else if commit.isNone then (none, nested) else (none, none)

def qualifyHeadClock (review : Nat) (pushed committed : Option Nat × Option Nat) : Option Nat :=
  let trusted := max review (max (pushed.1.getD 0) (committed.1.getD 0))
  if trusted < max (pushed.2.getD 0) (committed.2.getD 0) then none else some trusted

theorem selected_nested_clock_requires_matching_head (head commit : Option Nat) (clock : Nat) :
    (selectHeadClock head commit none (some clock)).1 = some clock ↔
      head.isSome = true ∧ head = commit := by
  cases head <;> cases commit <;> simp [selectHeadClock]
  split <;> simp_all

theorem direct_head_clock_takes_precedence (head commit nested clock : Option Nat) :
    selectHeadClock head commit (some clock) nested = (clock, none) := rfl

theorem verified_head_clock_can_reset_stall (head review pushed : Nat) (newer : review ≤ pushed) :
    qualifyHeadClock review (selectHeadClock (some head) (some head) none (some pushed)) (none, none) =
      some pushed := by
  simp [selectHeadClock, qualifyHeadClock, Nat.max_eq_right newer]

theorem foreign_head_clock_cannot_reset_stall (head commit review pushed : Nat) (wrongHead : head ≠ commit) :
    qualifyHeadClock review (selectHeadClock (some head) (some commit) none (some pushed)) (none, none) =
      some review := by
  simp [selectHeadClock, qualifyHeadClock, wrongHead]

theorem unavailable_head_clock_is_material_iff_it_can_advance_the_anchor
    (review : Nat) (pushed committed : Option Nat × Option Nat) :
    let trusted := max review (max (pushed.1.getD 0) (committed.1.getD 0))
    qualifyHeadClock review pushed committed = none ↔
      trusted < pushed.2.getD 0 ∨ trusted < committed.2.getD 0 := by
  dsimp [qualifyHeadClock]
  split <;> simp_all <;> omega

theorem a_known_stall_anchor_is_the_maximum_of_trusted_clocks
    (review clock : Nat) (pushed committed : Option Nat × Option Nat)
    (known : qualifyHeadClock review pushed committed = some clock) :
    clock = max review (max (pushed.1.getD 0) (committed.1.getD 0)) := by
  dsimp [qualifyHeadClock] at known
  split at known
  · contradiction
  · exact (Option.some.inj known).symm

/- The producer does not infer an author reply relative to an uncertain anchor.
   Core retains prior scope evidence unless an independent filter excludes it. -/
def observeHeadClockScope (prior : List Nat) (number now minimum : Nat) (excluded canBypass : Bool)
    (anchor : Option Nat) (authorReply : Option Bool) : List Nat × Bool :=
  observeStalledScope prior number <|
    decideStalledScope excluded (anchor.map (fun atTime => decide (atTime + minimum ≤ now)))
      canBypass (if anchor.isSome then authorReply else some false)

theorem unresolved_head_clock_preserves_any_prior_scope
    (prior : List Nat) (number now minimum : Nat) (canBypass : Bool) (authorReply : Option Bool) :
    observeHeadClockScope prior number now minimum false canBypass none authorReply = (prior, false) := by
  cases canBypass <;> rfl

theorem independent_exclusion_can_publish_despite_unresolved_head_clock
    (prior : List Nat) (number now minimum : Nat) (canBypass : Bool) (authorReply : Option Bool) :
    observeHeadClockScope prior number now minimum true canBypass none authorReply = ([], prior != []) := rfl

theorem accepting_or_dropping_an_unbound_clock_can_publish_unsupported_scope :
    let anchor := qualifyHeadClock 1 (selectHeadClock (some 7) none none (some 9)) (none, none)
    observeHeadClockScope [42] 42 10 5 false false anchor (some false) = ([42], false) ∧
    observeHeadClockScope [42] 42 10 5 false false (some 9) (some false) = ([], true) ∧
    observeHeadClockScope [] 42 10 5 false false anchor (some false) = ([], false) ∧
    observeHeadClockScope [] 42 10 5 false false (some 1) (some false) = ([42], true) := by
  decide

/- The shared reader has verified PR number and HEAD. Each token represents the
   raw fields relevant to a comment's time and actor. The ordered pages include
   their continuation boundaries. An absent readback represents unreadable data. -/
structure CommentWindow where
  rows : List Nat
  boundary : PageMetadata
  deriving DecidableEq

structure CommentReadback where
  revision : Option ReviewRevision
  latest : Option CommentWindow
  previous : List (Nat × Option CommentWindow)
  deriving DecidableEq

def expectedCommentReadback (revision : ReviewRevision) (latest : CommentWindow)
    (consumed : List (Nat × CommentWindow)) : CommentReadback :=
  ⟨some revision, some latest, consumed.map (fun entry => (entry.1, some entry.2))⟩

def useRevalidatedCommentPage (expected observed : CommentReadback) (decision : Option Bool) :
    Option Bool :=
  if observed = expected then decision else none

theorem older_comment_decision_checks_revision_and_all_windows
    (revision : ReviewRevision) (latest : CommentWindow) (consumed : List (Nat × CommentWindow))
    (observed : CommentReadback) (decision : Bool) :
    useRevalidatedCommentPage (expectedCommentReadback revision latest consumed) observed (some decision) =
      some decision ↔ observed.revision = some revision ∧ observed.latest = some latest ∧
        observed.previous = consumed.map (fun entry => (entry.1, some entry.2)) := by
  cases observed
  simp [useRevalidatedCommentPage, expectedCommentReadback]

theorem changed_comment_readback_keeps_the_previous_scope
    (prior : List Nat) (number : Nat) (expected observed : CommentReadback) (decision : Option Bool)
    (changed : observed ≠ expected) :
    observeStalledScope prior number (useRevalidatedCommentPage expected observed decision) =
      (prior, false) := by
  simp [useRevalidatedCommentPage, changed, observeStalledScope, observe]

theorem matching_comment_readbacks_allow_independent_or_terminal_coverage
    (expected : CommentReadback) (budget cursor : Nat) (pages : List OlderCommentEvidence) :
    useRevalidatedCommentPage expected expected (collectOlderComments budget [] cursor pages) =
      collectOlderComments budget [] cursor pages := by
  simp [useRevalidatedCommentPage]

theorem equal_comment_revision_can_hide_a_changed_latest_window :
    let expected := expectedCommentReadback ⟨10, some 1⟩ ⟨[1], .next 5⟩ []
    let current := expectedCommentReadback ⟨10, some 1⟩ ⟨[2], .next 5⟩ []
    observeStalledScope [42] 42 (useRevalidatedCommentPage expected current (some false)) =
      ([42], false) ∧ observeStalledScope [42] 42 (some false) = ([], true) := by
  decide

theorem missing_first_consumed_comment_page_is_detected_with_a_matching_second :
    let first : CommentWindow := ⟨[2], .next 6⟩
    let second : CommentWindow := ⟨[3], .next 7⟩
    let expected := expectedCommentReadback ⟨10, some 1⟩ ⟨[1], .next 5⟩ [(5, first), (6, second)]
    let current := {expected with previous := [(5, none), (6, some second)]}
    useRevalidatedCommentPage expected current (some true) = none := by
  decide

theorem older_comment_request_bounds_rows_including_readbacks
    (consumed firstRows olderRows readbackRows : Nat)
    (earlier : consumed ≤ 2) (firstCap : firstRows ≤ 20) (olderCap : olderRows ≤ 50)
    (readbackCap : readbackRows ≤ 50 * consumed) :
    firstRows + olderRows + readbackRows ≤ 170 := by
  omega

/- One row token carries its PR number, HEAD, update time and review decision.
   A window also carries the total and its verified continuation. Cursor keys
   represent the original query positions. This models observable agreement
   with the final response, conditional on consistent aliases in that response. -/
structure OpenPrWindowEvidence where
  rows : List (Nat × Nat × ReviewRevision)
  total : Nat
  continuation : Nat
  deriving DecidableEq

def useOpenPrReadbacks (earlier : List (Option Nat × OpenPrWindowEvidence))
    (readbacks : List (Option Nat × Option OpenPrWindowEvidence)) (covered : Option (List Nat)) :
    Option (List Nat) :=
  if readbacks = earlier.map (fun entry => (entry.1, some entry.2)) then covered else none

theorem published_open_pr_list_requires_all_consumed_windows
    (earlier : List (Option Nat × OpenPrWindowEvidence))
    (readbacks : List (Option Nat × Option OpenPrWindowEvidence)) (rows : List Nat) :
    useOpenPrReadbacks earlier readbacks (some rows) = some rows ↔
      readbacks = earlier.map (fun entry => (entry.1, some entry.2)) := by
  by_cases agreement : readbacks = earlier.map (fun entry => (entry.1, some entry.2)) <;>
    simp [useOpenPrReadbacks, agreement]

theorem changed_open_pr_window_keeps_the_previous_observation
    (earlier : List (Option Nat × OpenPrWindowEvidence))
    (readbacks : List (Option Nat × Option OpenPrWindowEvidence)) (prior : List Nat)
    (covered : Option (List Nat))
    (changed : readbacks ≠ earlier.map (fun entry => (entry.1, some entry.2))) :
    observe prior (useOpenPrReadbacks earlier readbacks covered) = (prior, false) := by
  simp [useOpenPrReadbacks, changed, observe]

theorem one_page_open_pr_list_needs_no_readbacks (rows : List Nat) :
    useOpenPrReadbacks [] [] (some rows) = some rows := by
  simp [useOpenPrReadbacks]

theorem complete_distinct_count_can_hide_an_open_pr_generation_change :
    let earlier : OpenPrWindowEvidence := ⟨[(1, 7, ⟨11, none⟩)], 2, 5⟩
    let current : OpenPrWindowEvidence := ⟨[(3, 8, ⟨12, none⟩)], 2, 5⟩
    observe [1, 2] (some [1, 4]) = ([1, 4], true) ∧
    observe [1, 2] (useOpenPrReadbacks [(none, earlier)] [(none, some current)] (some [1, 4])) =
      ([1, 2], false) := by
  decide

theorem matching_latest_readback_cannot_hide_a_changed_first_open_pr_window :
    let first : OpenPrWindowEvidence := ⟨[(1, 7, ⟨11, none⟩)], 3, 5⟩
    let middle : OpenPrWindowEvidence := ⟨[(2, 9, ⟨10, none⟩)], 3, 6⟩
    let changed := {first with rows := [(1, 8, ⟨11, none⟩)]}
    useOpenPrReadbacks [(none, first), (some 5, middle)] [(none, some changed), (some 5, some middle)]
      (some [1, 2, 3]) = none := by
  decide

theorem open_pr_request_bounds_rows_including_readbacks
    (priorOverflowPages firstRows previousRows currentRows : Nat)
    (earlier : priorOverflowPages ≤ 3) (firstCap : firstRows ≤ 20)
    (previousCap : previousRows ≤ 25 * priorOverflowPages) (currentCap : currentRows ≤ 25) :
    firstRows + previousRows ≤ 95 ∧ firstRows + previousRows + currentRows ≤ 120 := by
  omega

/- A carried nested tally already passed HEAD, coverage and classification checks.
   The terminal readback must establish the same evidence. Fresh terminal rows
   and trusted direct adapter results take their usual path without comparison. -/
def verifyCarriedCheckTally (original current : Option CheckTally) : Option CheckTally :=
  if original = current then original else none

theorem carried_check_tally_is_published_iff_both_reads_agree (original current : Option CheckTally)
    (counts : CheckTally) : verifyCarriedCheckTally original current = some counts ↔
      original = some counts ∧ current = some counts := by
  by_cases agrees : original = current
  · subst current
    simp [verifyCarriedCheckTally]
  · simp [verifyCarriedCheckTally, agrees]
    intro prior now
    exact agrees (prior.trans now.symm)

def observeCarriedCheckTally (prior : List Nat) (excluded : Bool)
    (original current : Option CheckTally) : List Nat × Bool :=
  observeHeadChecks prior excluded
    ((verifyCarriedCheckTally original current).map (fun tally => [tally.passed, tally.failed, tally.pending]))

theorem changed_or_unreadable_carried_checks_keep_prior
    (prior : List Nat) (original current : Option CheckTally) (differs : original ≠ current) :
    observeCarriedCheckTally prior false original current = (prior, false) := by
  simp [observeCarriedCheckTally, observeHeadChecks, verifyCarriedCheckTally, differs, observe]

theorem independently_excluded_carried_checks_allow_an_observation
    (prior : List Nat) (original current : Option CheckTally) :
    observeCarriedCheckTally prior true original current = ([], prior != []) := rfl

theorem same_check_total_can_hide_a_changed_carried_result :
    let prior : CheckTally := ⟨0, 1, 0⟩
    let current : CheckTally := ⟨1, 0, 0⟩
    prior.passed + prior.failed + prior.pending = current.passed + current.failed + current.pending ∧
    observeCarriedCheckTally [1, 0, 0] false (some prior) (some current) = ([1, 0, 0], false) := by
  decide

theorem a_page_without_check_readbacks_cannot_complete_when_below_capacity
    (seen pageSize fetched expected : Nat) (short : seen + pageSize < expected)
    (bounded : fetched ≤ pageSize) : seen + fetched < expected := by
  omega

theorem terminal_request_bounds_check_context_rows
    (previousPrs currentPrs previousChecks currentChecks : Nat) (previousCap : previousPrs ≤ 95)
    (currentCap : currentPrs ≤ 25) (previousWindow : previousChecks ≤ 30 * previousPrs)
    (currentWindow : currentChecks ≤ 30 * currentPrs) :
    previousChecks ≤ 2850 ∧ previousChecks + currentChecks ≤ 3600 := by
  omega

/- A row token covers the raw review fields used to derive declaration, verdict
   and timing. An unreadable initial or terminal window has no evidence. -/
def useCarriedReviewWindow (original current : Option FirstReviewWindow) (decision : Option (List Nat)) :
    Option (List Nat) :=
  match original with
  | none => none
  | some first => if current = some first then decision else none

theorem published_carried_review_requires_both_windows
    (original current : Option FirstReviewWindow) (rows : List Nat) :
    useCarriedReviewWindow original current (some rows) = some rows ↔
      ∃ first, original = some first ∧ current = some first := by
  cases original with
  | none => simp [useCarriedReviewWindow]
  | some first =>
    by_cases same : current = some first <;> simp [useCarriedReviewWindow, same]

def observeCarriedReviewWindow (prior : List Nat) (independentlyExcluded : Bool)
    (original current : Option FirstReviewWindow) (decision : Option (List Nat)) : List Nat × Bool :=
  observe prior (if independentlyExcluded then some [] else useCarriedReviewWindow original current decision)

theorem changed_or_missing_carried_review_keeps_prior
    (prior : List Nat) (original current : Option FirstReviewWindow) (decision : Option (List Nat))
    (changed : original ≠ current) :
    observeCarriedReviewWindow prior false original current decision = (prior, false) := by
  cases original with
  | none => rfl
  | some first =>
    have mismatch : current ≠ some first := fun equal => changed equal.symm
    simp [observeCarriedReviewWindow, useCarriedReviewWindow, mismatch, observe]

theorem independent_exclusion_with_unreadable_carried_review_can_publish
    (prior : List Nat) (original current : Option FirstReviewWindow) (decision : Option (List Nat)) :
    observeCarriedReviewWindow prior true original current decision = ([], prior != []) := rfl

theorem corroborated_carried_review_keeps_older_recovery_decision
    (initial : FirstReviewWindow) (readbacks : List (Option FirstReviewWindow))
    (covered : Option (List Nat)) :
    useCarriedReviewWindow (some initial) (some initial) (useReviewsAtFirstWindow initial readbacks covered) =
      useReviewsAtFirstWindow initial readbacks covered := by
  simp [useCarriedReviewWindow]

theorem unchanged_review_id_and_count_can_hide_a_changed_declaration :
    let earlier : FirstReviewWindow := ⟨[(7, 1)], 1, 0⟩
    let later : FirstReviewWindow := ⟨[(7, 2)], 1, 0⟩
    observe [1] (some [1, 21]) = ([1, 21], true) ∧
    observeCarriedReviewWindow [1] false (some earlier) (some later) (some [1, 21]) = ([1], false) := by
  decide

theorem terminal_request_bounds_nested_review_rows
    (previousPrs currentPrs previousReviews currentReviews : Nat) (previousCap : previousPrs ≤ 95)
    (currentCap : currentPrs ≤ 25) (previousWindow : previousReviews ≤ 20 * previousPrs)
    (currentWindow : currentReviews ≤ 20 * currentPrs) :
    previousReviews ≤ 1900 ∧ previousReviews + currentReviews ≤ 2400 := by
  omega

/- The terminal list response must corroborate an earlier readable recent-comment
   window before its reply or older-comment cursor can affect a stall decision.
   The row tokens represent only the author, association and time information. -/
def useCarriedCommentWindow (original current : Option CommentWindow) (decision : Option (List Nat)) :
    Option (List Nat) :=
  match original with
  | none => none
  | some first => if current = some first then decision else none

theorem published_carried_reply_requires_both_readable_comment_windows
    (original current : Option CommentWindow) (rows : List Nat) :
    useCarriedCommentWindow original current (some rows) = some rows ↔
      ∃ first, original = some first ∧ current = some first := by
  cases original with
  | none => simp [useCarriedCommentWindow]
  | some first =>
    by_cases same : current = some first <;> simp [useCarriedCommentWindow, same]

def observeCarriedReplyScope (prior : List Nat) (independentlyExcluded replyDependent : Bool)
    (original current : Option CommentWindow) (rows : List Nat) : List Nat × Bool :=
  observe prior (if independentlyExcluded then some []
    else if replyDependent then useCarriedCommentWindow original current (some rows) else some rows)

theorem changed_carried_comments_keep_reply_dependent_scope
    (prior rows : List Nat) (original current : Option CommentWindow) (changed : original ≠ current) :
    observeCarriedReplyScope prior false true original current rows = (prior, false) := by
  cases original with
  | none => rfl
  | some first =>
    have mismatch : current ≠ some first := fun equality => changed equality.symm
    simp [observeCarriedReplyScope, useCarriedCommentWindow, mismatch, observe]

theorem scope_independent_of_replies_can_publish_despite_comment_drift
    (prior rows : List Nat) (original current : Option CommentWindow) :
    observeCarriedReplyScope prior false false original current rows = observe prior (some rows) ∧
    observeCarriedReplyScope prior true true original current rows = observe prior (some []) := by
  constructor <;> rfl

theorem corroborated_carried_comments_keep_older_recovery_decision
    (initial : CommentWindow) (olderCoverage : Option (List Nat)) :
    useCarriedCommentWindow (some initial) (some initial) olderCoverage = olderCoverage := by
  simp [useCarriedCommentWindow]

theorem unchanged_comment_cursor_can_hide_a_changed_reply_actor :
    let earlier : CommentWindow := ⟨[7], .terminal⟩
    let later : CommentWindow := ⟨[8], .terminal⟩
    observe [1] (some [1, 21]) = ([1, 21], true) ∧
    observeCarriedReplyScope [1] false true (some earlier) (some later) [1, 21] = ([1], false) := by
  decide

theorem terminal_request_bounds_nested_recent_comment_rows
    (previousPrs currentPrs previousComments currentComments : Nat) (previousCap : previousPrs ≤ 95)
    (currentCap : currentPrs ≤ 25) (previousWindow : previousComments ≤ 20 * previousPrs)
    (currentWindow : currentComments ≤ 20 * currentPrs) :
    previousComments ≤ 1900 ∧ previousComments + currentComments ≤ 2400 := by
  omega

theorem terminal_request_bounds_combined_nested_rows
    (previousPrs currentPrs previousChecks previousReviews previousComments currentRows : Nat)
    (previousCap : previousPrs ≤ 95) (currentCap : currentPrs ≤ 25)
    (checkWindow : previousChecks ≤ 30 * previousPrs) (reviewWindow : previousReviews ≤ 20 * previousPrs)
    (commentWindow : previousComments ≤ 20 * previousPrs) (currentWindow : currentRows ≤ 70 * currentPrs) :
    previousChecks + previousReviews + previousComments ≤ 6650 ∧
      previousChecks + previousReviews + previousComments + currentRows ≤ 8400 := by
  omega

/- A gate is absent when a requested predicate lacks decisive evidence. A known
   exclusion short-circuits other predicates. Fresh terminal fields determine
   the draft, conflict and author gates for carried rows. -/
def decideTerminalScope (gates : List (Option Bool)) : Option Bool :=
  if some false ∈ gates then some false else if none ∈ gates then none else some true

theorem terminal_scope_can_include_iff_no_gate_is_unknown_or_excludes (gates : List (Option Bool)) :
    decideTerminalScope gates = some true ↔ some false ∉ gates ∧ none ∉ gates := by
  by_cases excludes : some false ∈ gates <;> by_cases unknown : none ∈ gates <;>
    simp [decideTerminalScope, excludes, unknown]

def observeTerminalScope (prior rows : List Nat) (gates : List (Option Bool)) : List Nat × Bool :=
  observe prior ((decideTerminalScope gates).map (fun included => if included then rows else []))

theorem decisive_unknown_terminal_scope_retains_prior (prior rows : List Nat) (gates : List (Option Bool))
    (unknown : none ∈ gates) (noExclusion : some false ∉ gates) :
    observeTerminalScope prior rows gates = (prior, false) := by
  simp [observeTerminalScope, decideTerminalScope, noExclusion, unknown, observe]

theorem verified_terminal_exclusion_overrides_other_scope_unknowns
    (prior rows : List Nat) (gates : List (Option Bool)) (excludes : some false ∈ gates) :
    observeTerminalScope prior rows gates = observe prior (some []) := by
  simp [observeTerminalScope, decideTerminalScope, excludes]

theorem verified_terminal_fields_may_reverse_an_earlier_scope_decision :
    observeTerminalScope [1] [1] [some true, some true, some true] = ([1], false) ∧
    observeTerminalScope [1] [1] [some false, some true, some true] = ([], true) := by
  decide

theorem treating_unknown_mergeability_as_nonconflicting_can_publish_unsupported_scope :
    observeTerminalScope [21] [1, 21] [some true, none, some true] = ([21], false) ∧
    observeTerminalScope [21] [1, 21] [some true, some true, some true] = ([1, 21], true) := by
  decide

theorem terminal_request_bounds_scope_readback_fields (previousPrs : Nat) (previousCap : previousPrs ≤ 95) :
    3 * previousPrs ≤ 285 := by
  omega

def nonAuthorApproval (reviewerIsAuthor : Option Bool) : Option Bool :=
  reviewerIsAuthor.map not

theorem approval_scope_with_unknown_author_retains_prior (prior rows : List Nat) :
    observeTerminalScope prior rows [some true, nonAuthorApproval none] = (prior, false) ∧
    observeTerminalScope prior rows [some false, nonAuthorApproval none] = observe prior (some []) := by
  constructor <;> rfl

/- These tags represent the two merge-state markers emitted by Steward.
   A readable state without either marker is distinct from unknown evidence.
   Review and CI gates are established independently. -/
inductive MergeStateEvidence where
  | blocked
  | unstable
  | otherKnown
  deriving DecidableEq

def mergeStateMarkers : MergeStateEvidence → List Nat
  | .blocked => [1]
  | .unstable => [2]
  | .otherKnown => []

def observeTerminalMergeGates (prior otherGates : List Nat) (excluded : Bool)
    (terminal : Option MergeStateEvidence) : List Nat × Bool :=
  observe prior (if excluded then some [] else terminal.map (fun state => otherGates ++ mergeStateMarkers state))

theorem unreadable_terminal_merge_state_keeps_prior (prior otherGates : List Nat) :
    observeTerminalMergeGates prior otherGates false none = (prior, false) := rfl

theorem independent_exclusion_can_publish_without_terminal_merge_state (prior otherGates : List Nat) :
    observeTerminalMergeGates prior otherGates true none = observe prior (some []) := rfl

theorem terminal_merge_state_replaces_earlier_marker_preserving_other_gates (prior otherGates : List Nat) :
    observeTerminalMergeGates prior otherGates false (some .otherKnown) = observe prior (some otherGates) ∧
    observeTerminalMergeGates prior otherGates false (some .blocked) = observe prior (some (otherGates ++ [1])) ∧
    observeTerminalMergeGates prior otherGates false (some .unstable) = observe prior (some (otherGates ++ [2])) := by
  simp [observeTerminalMergeGates, mergeStateMarkers]

theorem treating_unknown_merge_state_as_clean_can_clear_a_published_block :
    observeTerminalMergeGates [1] [] false none = ([1], false) ∧
    observeTerminalMergeGates [1] [] false (some .otherKnown) = ([], true) := by
  decide

theorem terminal_merge_state_readback_adds_at_most_95_scalar_fields (previousPrs : Nat) (previousCap : previousPrs ≤ 95) :
    1 * previousPrs ≤ 95 := by
  omega

/- Tokens stand for the four readable display strings from a verified PR row.
   A missing or unreadable field makes the terminal record unavailable. -/
structure TerminalPrMetadata where
  title : Nat
  url : Nat
  headRefName : Nat
  baseRefName : Nat

def encodeTerminalPrMetadata (metadata : TerminalPrMetadata) : List Nat :=
  [metadata.title, metadata.url, metadata.headRefName, metadata.baseRefName]

def observeTerminalPrMetadata (prior : List Nat) (excluded : Bool)
    (terminal : Option TerminalPrMetadata) : List Nat × Bool :=
  observe prior (if excluded then some [] else terminal.map encodeTerminalPrMetadata)

theorem published_pr_metadata_uses_all_four_terminal_fields (prior : List Nat) (terminal : TerminalPrMetadata) :
    (observeTerminalPrMetadata prior false (some terminal)).1 =
      [terminal.title, terminal.url, terminal.headRefName, terminal.baseRefName] := rfl

theorem unreadable_terminal_pr_metadata_keeps_prior (prior : List Nat) :
    observeTerminalPrMetadata prior false none = (prior, false) := rfl

theorem independent_exclusion_can_publish_without_terminal_pr_metadata (prior : List Nat) :
    observeTerminalPrMetadata prior true none = observe prior (some []) := rfl

theorem defaulting_unreadable_terminal_metadata_can_publish_a_false_change :
    observeTerminalPrMetadata [1, 2, 3, 4] false none = ([1, 2, 3, 4], false) ∧
    observeTerminalPrMetadata [1, 2, 3, 4] false (some ⟨0, 0, 0, 0⟩) = ([0, 0, 0, 0], true) := by
  decide

theorem terminal_metadata_readbacks_bound_added_and_total_fields (previousPrs : Nat) (previousCap : previousPrs ≤ 95) :
    4 * previousPrs ≤ 380 ∧ (4 + 4) * previousPrs ≤ 760 := by
  omega

/- Each pair stands for one PR number and its complete supplement certificate,
   including head, revision, latest window and cursor-bound older pages. The
   readbacks are the aliases read together in one response. -/
def corroborateCommentSupplements (provisional readbacks : List (Nat × List Nat)) (jointAllowed : Bool) :
    List (Nat × List Nat) :=
  if provisional.length ≤ 1 then provisional
  else if jointAllowed then provisional.filter (fun row => decide (row ∈ readbacks)) else []

def observeCommentSupplementScope (prior rows required : List Nat) (certified : List (Nat × List Nat)) : List Nat × Bool :=
  observe prior (if required.all (fun number => certified.any (fun item => item.1 == number)) then some rows else none)

theorem multi_pr_supplement_needs_a_matching_joint_readback
    (provisional readbacks : List (Nat × List Nat)) (row : Nat × List Nat)
    (multiple : 1 < provisional.length) (used : row ∈ corroborateCommentSupplements provisional readbacks true) :
    row ∈ provisional ∧ row ∈ readbacks := by
  have notSingle : ¬ provisional.length ≤ 1 := by omega
  simpa [corroborateCommentSupplements, notSingle] using used

theorem single_pr_supplement_keeps_its_existing_readback (row : Nat × List Nat) :
    corroborateCommentSupplements [row] [] false = [row] := rfl

theorem missing_joint_budget_leaves_multi_pr_supplements_unpublished (first second : Nat × List Nat) :
    corroborateCommentSupplements [first, second] [] false = [] := rfl

theorem independently_excluded_supplement_does_not_block_verified_prs :
    let certified := corroborateCommentSupplements [(1, [1]), (21, [1])] [(1, []), (21, [1])] true
    observeCommentSupplementScope [1] [21] [21] certified = ([21], true) := by
  decide

theorem sequential_comment_supplements_can_publish_a_mixed_scope :
    let provisional := [(1, [1]), (21, [1])]
    let current := [(1, []), (21, [1])]
    observeCommentSupplementScope [1] [1, 21] [1, 21] provisional = ([1, 21], true) ∧
    observeCommentSupplementScope [1] [1, 21] [1, 21]
      (corroborateCommentSupplements provisional current true) = ([1], false) := by
  decide

theorem joint_comment_readback_uses_one_remaining_request (used budget : Nat) (available : used < budget) :
    used + 1 ≤ budget := by
  omega

theorem joint_comment_readback_row_budget (prs olderPages : Nat) (nonemptyEvidence : prs ≤ olderPages)
    (bounded : 20 * prs + 50 * olderPages ≤ 3400) : prs ≤ 48 ∧ olderPages ≤ 68 := by
  omega

/- A certificate stands for the PR identity, revision, and all compared windows.
   Both projections of the readback are taken from the same response. -/
structure SupplementReadback where
  review : Option (List Nat)
  comment : Option (List Nat)
  deriving DecidableEq

def corroborateSupplementReadback (jointNeeded jointAllowed : Bool)
    (provisional current : SupplementReadback) : SupplementReadback :=
  if !jointNeeded then provisional
  else if !jointAllowed then ⟨none, none⟩
  else
    let review := if provisional.review = current.review then provisional.review else none
    let comment :=
      if (provisional.review.isNone || review.isSome) && provisional.comment == current.comment
      then provisional.comment else none
    ⟨review, comment⟩

theorem multi_pr_review_supplement_requires_exact_joint_readback
    (review : List Nat) (comment : Option (List Nat)) (current : SupplementReadback)
    (changed : some review ≠ current.review) :
    (corroborateSupplementReadback true true ⟨some review, comment⟩ current).review = none := by
  simp [corroborateSupplementReadback, changed]

theorem changed_review_discards_dependent_comment_even_if_comment_matches
    (review comment : List Nat) (currentReview : Option (List Nat)) (changed : some review ≠ currentReview) :
    corroborateSupplementReadback true true ⟨some review, some comment⟩ ⟨currentReview, some comment⟩ =
      ⟨none, none⟩ := by
  simp [corroborateSupplementReadback, changed]

theorem matching_review_survives_changed_comment
    (review comment : List Nat) (currentComment : Option (List Nat)) (changed : some comment ≠ currentComment) :
    corroborateSupplementReadback true true ⟨some review, some comment⟩ ⟨some review, currentComment⟩ =
      ⟨some review, none⟩ := by
  simp [corroborateSupplementReadback, changed]

theorem missing_common_readback_keeps_both_supplements_unpublished (provisional current : SupplementReadback) :
    corroborateSupplementReadback true false provisional current = ⟨none, none⟩ := rfl

theorem single_pr_readbacks_keep_their_existing_path (provisional current : SupplementReadback) :
    corroborateSupplementReadback false false provisional current = provisional := rfl

theorem sequential_review_supplements_can_publish_a_mixed_scope :
    let first : SupplementReadback := ⟨some [1], none⟩
    let second : SupplementReadback := ⟨some [21], none⟩
    let firstJoint := corroborateSupplementReadback true true first ⟨some [], none⟩
    let secondJoint := corroborateSupplementReadback true true second second
    observe [1] (if first.review.isSome && second.review.isSome then some [1, 21] else none) = ([1, 21], true) ∧
    observe [1] (if firstJoint.review.isSome && secondJoint.review.isSome then some [1, 21] else none) = ([1], false) := by
  decide

theorem mixed_readback_keeps_a_matching_independent_comment :
    let first : SupplementReadback := ⟨some [1], some [2]⟩
    let second : SupplementReadback := ⟨none, some [21]⟩
    corroborateSupplementReadback true true first ⟨some [], some [2]⟩ = ⟨none, none⟩ ∧
    corroborateSupplementReadback true true second second = second := by
  decide

theorem joint_supplement_readback_budgets
    (reviewPrs reviewOlder commentPrs commentOlder : Nat) (nonemptyReviews : reviewPrs ≤ reviewOlder)
    (nonemptyComments : commentPrs ≤ commentOlder)
    (boundedReviews : 20 * (reviewPrs + reviewOlder) ≤ 400)
    (boundedRows : 20 * (reviewPrs + reviewOlder) + 20 * commentPrs + 50 * commentOlder ≤ 3400) :
    reviewPrs ≤ 10 ∧ reviewPrs + reviewOlder ≤ 20 ∧ commentPrs ≤ 48 ∧ commentOlder ≤ 68 := by
  omega

/- The first field represents the ordered, cursor-bound open windows. The second
   represents the normalized terminal PR projections, including unsupplemented rows. -/
structure RepositoryReadback where
  windows : List (List Nat)
  terminalRows : List (Nat × List Nat)
  deriving DecidableEq

def needsRepositorySupplementReadback (prCount supplementCount : Nat) : Bool :=
  decide (0 < supplementCount ∧ (1 < prCount ∨ 1 < supplementCount))

def allowsRepositorySupplement (prCount supplementCount : Nat) (hasBudget : Bool) (terminal : RepositoryReadback)
    (joint : Option RepositoryReadback) : Bool :=
  if needsRepositorySupplementReadback prCount supplementCount then hasBudget && decide (joint = some terminal) else true

theorem multi_pr_supplement_requires_matching_repository_readback
    (prCount supplementCount : Nat) (hasBudget : Bool) (terminal : RepositoryReadback) (joint : Option RepositoryReadback)
    (multi : 1 < prCount) (supplements : 0 < supplementCount) :
    allowsRepositorySupplement prCount supplementCount hasBudget terminal joint = true ↔
      hasBudget = true ∧ joint = some terminal := by
  simp [allowsRepositorySupplement, needsRepositorySupplementReadback, supplements, multi]

theorem changed_terminal_projection_precludes_older_supplement
    (prCount : Nat) (terminal current : RepositoryReadback) (multi : 1 < prCount)
    (changed : current.terminalRows ≠ terminal.terminalRows) :
    allowsRepositorySupplement prCount 1 true terminal (some current) = false := by
  have different : current ≠ terminal := fun same => changed (congrArg RepositoryReadback.terminalRows same)
  simp [allowsRepositorySupplement, needsRepositorySupplementReadback, multi, different]

theorem changed_open_window_precludes_older_supplement
    (prCount : Nat) (terminal current : RepositoryReadback) (multi : 1 < prCount)
    (changed : current.windows ≠ terminal.windows) :
    allowsRepositorySupplement prCount 1 true terminal (some current) = false := by
  have different : current ≠ terminal := fun same => changed (congrArg RepositoryReadback.windows same)
  simp [allowsRepositorySupplement, needsRepositorySupplementReadback, multi, different]

theorem single_pr_one_supplement_keeps_its_existing_readback
    (terminal : RepositoryReadback) :
    allowsRepositorySupplement 1 1 false terminal none = true := rfl

theorem no_supplement_needs_no_joint_readback (prCount : Nat) (terminal : RepositoryReadback) :
    allowsRepositorySupplement prCount 0 false terminal none = true := by
  simp [allowsRepositorySupplement, needsRepositorySupplementReadback]

theorem both_older_sources_on_one_pr_need_a_budgeted_repository_readback
    (hasBudget : Bool) (terminal : RepositoryReadback) (joint : Option RepositoryReadback) :
    allowsRepositorySupplement 1 2 hasBudget terminal joint = true ↔
      hasBudget = true ∧ joint = some terminal := by
  simp [allowsRepositorySupplement, needsRepositorySupplementReadback]

theorem one_supplement_mixed_with_a_terminal_pr_can_false_publish :
    let terminal : RepositoryReadback := ⟨[[1], [21]], [(1, []), (21, [1])]⟩
    let current : RepositoryReadback := ⟨[[1], [21]], [(1, []), (21, [])]⟩
    observe [21] (some [1, 21]) = ([1, 21], true) ∧
    observe [21] (if allowsRepositorySupplement 21 1 true terminal (some current) then some [1, 21] else none) =
      ([21], false) := by
  decide

def singlePrReplyScope (readback : SupplementReadback) : Option (List Nat) :=
  match readback.review, readback.comment with
  | some [anchor], some [reply] => some (if anchor < reply then [1] else [])
  | _, _ => none

/- The first older page supplies the request-changes clock. The second supplies
   the reply clock. The scope only publishes after both certificates survive. -/
def observeSinglePrOlderReply (prior : List Nat) (budget : Bool) (terminal : RepositoryReadback)
    (joint : Option RepositoryReadback) (provisional current : SupplementReadback) : List Nat × Bool :=
  let allowed := allowsRepositorySupplement 1 2 budget terminal joint
  let evidence := corroborateSupplementReadback (needsRepositorySupplementReadback 1 2) allowed provisional current
  observe prior (singlePrReplyScope evidence)

theorem single_pr_two_older_sources_keep_prior_without_budget (prior : List Nat) (terminal : RepositoryReadback)
    (joint : Option RepositoryReadback) (provisional current : SupplementReadback) :
    observeSinglePrOlderReply prior false terminal joint provisional current = (prior, false) := rfl

theorem coherent_single_pr_older_replies_still_select_the_pr (terminal : RepositoryReadback) :
    let earlier : SupplementReadback := ⟨some [480], some [510]⟩
    let later : SupplementReadback := ⟨some [600], some [630]⟩
    observeSinglePrOlderReply [] true terminal (some terminal) earlier earlier = ([1], true) ∧
    observeSinglePrOlderReply [] true terminal (some terminal) later later = ([1], true) := by
  simp [observeSinglePrOlderReply, allowsRepositorySupplement, needsRepositorySupplementReadback,
    corroborateSupplementReadback, singlePrReplyScope, observe]

theorem mixing_one_pr_older_review_and_comment_can_false_remove :
    let terminal : RepositoryReadback := ⟨[[1]], [(1, [])]⟩
    let mixed : SupplementReadback := ⟨some [600], some [510]⟩
    let current : SupplementReadback := ⟨some [600], some [630]⟩
    observe [1] (singlePrReplyScope mixed) = ([], true) ∧
    observeSinglePrOlderReply [1] true terminal (some terminal) mixed current = ([1], false) := by
  decide

theorem matching_older_comment_cannot_use_a_different_review_anchor :
    let terminal : RepositoryReadback := ⟨[[1]], [(1, [])]⟩
    let mixed : SupplementReadback := ⟨some [480], some [630]⟩
    let current : SupplementReadback := ⟨some [600], some [630]⟩
    let certified := corroborateSupplementReadback (needsRepositorySupplementReadback 1 2)
      (allowsRepositorySupplement 1 2 true terminal (some terminal)) mixed current
    certified = ⟨none, none⟩ ∧
    observeSinglePrOlderReply [1] true terminal (some terminal) mixed current = ([1], false) := by
  decide

theorem repository_joint_readback_accounts_for_terminal_rows
    (supplementReviews terminalReviews comments checks aliases windows : Nat)
    (reviewBound : supplementReviews + terminalReviews ≤ 400)
    (payloadBound : supplementReviews + terminalReviews + comments + checks + aliases + windows ≤ 3400) :
    terminalReviews ≤ 400 ∧ checks + aliases + windows ≤ 3400 - (supplementReviews + terminalReviews + comments) := by
  omega

inductive OlderReplySource where
  | reviews
  | comments

def recentReplyClock (source : OlderReplySource) (anchor reply : Nat) : Nat :=
  match source with
  | .reviews => reply
  | .comments => anchor

/- Equality represents matching the other recent window in the same response
   that verifies the older pages. Independent verdict evidence has its own
   provenance: the verified review supplement or the original complete reviews. -/
def observeOlderReplyWithRecentWindow (prior : List Nat) (source : OlderReplySource)
    (olderVerified : Bool) (anchor reply : Nat) (recentReadback : Option Nat) :
    (List Nat × Bool) × Bool :=
  let replyCertified := olderVerified && (recentReadback == some (recentReplyClock source anchor reply))
  let verdictCertified := match source with
    | .reviews => olderVerified
    | .comments => true
  let replyItems := if replyCertified then singlePrReplyScope ⟨some [anchor], some [reply]⟩ else none
  (observe prior replyItems, verdictCertified)

theorem changed_recent_window_keeps_prior_and_independent_verdict (prior : List Nat)
    (source : OlderReplySource) (anchor reply : Nat) (readback : Option Nat)
    (changed : readback ≠ some (recentReplyClock source anchor reply)) :
    observeOlderReplyWithRecentWindow prior source true anchor reply readback = ((prior, false), true) := by
  cases source <;> simp [observeOlderReplyWithRecentWindow, recentReplyClock, observe] at changed ⊢
  all_goals simp [changed]

theorem missing_recent_window_keeps_prior_in_both_directions (prior : List Nat)
    (source : OlderReplySource) (anchor reply : Nat) :
    observeOlderReplyWithRecentWindow prior source true anchor reply none = ((prior, false), true) := by
  apply changed_recent_window_keeps_prior_and_independent_verdict
  simp

theorem coherent_older_and_recent_reply_evidence_publishes (source : OlderReplySource) :
    observeOlderReplyWithRecentWindow [] source true 480 510 (some (recentReplyClock source 480 510)) =
      (([1], true), true) ∧
    observeOlderReplyWithRecentWindow [] source true 600 630 (some (recentReplyClock source 600 630)) =
      (([1], true), true) := by
  cases source <;> decide

theorem mixing_older_review_with_stale_recent_reply_can_false_remove :
    observe [1] (singlePrReplyScope ⟨some [600], some [510]⟩) = ([], true) ∧
    observeOlderReplyWithRecentWindow [1] .reviews true 600 510 (some 630) = (([1], false), true) := by
  decide

theorem mixing_older_reply_with_stale_recent_review_can_false_remove :
    observe [1] (singlePrReplyScope ⟨some [600], some [510]⟩) = ([], true) ∧
    observeOlderReplyWithRecentWindow [1] .comments true 600 510 (some 480) = (([1], false), true) := by
  decide

theorem supplemental_request_includes_both_recent_windows_with_bounded_rows (olderPages : Nat)
    (bounded : olderPages ≤ 3) :
    20 + 20 + 20 * olderPages ≤ 100 ∧ 20 + 20 + 50 * olderPages ≤ 190 := by
  omega

structure RepositoryMonitorState where
  trustedPrs : List Nat
  independentHash : Option Nat
  pollCount : Nat
  deriving DecidableEq

/-
  This step assumes an unavailable repository and an eligible original Turn.
  The trusted PRs come from the last committed observation.
  A supplied independent hash denotes enabled, readable independent sources.
  The retry flag records whether the original Turn has already used its one recovery.
-/
def unavailableRepositoryStep (state : RepositoryMonitorState) (independent : Option Nat) (retried : Bool) :
    RepositoryMonitorState × Bool × Bool :=
  if independent.isSome && independent != state.independentHash then
    ({ state with independentHash := independent, pollCount := state.pollCount + 1 }, true, false)
  else (state, false, !retried)

theorem repository_only_unavailability_preserves_poll_state (state : RepositoryMonitorState) :
    unavailableRepositoryStep state none false = (state, false, true) := rfl

theorem repository_only_repeat_failure_leaves_the_next_due_monitor_eligible (state : RepositoryMonitorState) :
    unavailableRepositoryStep state none true = (state, false, false) := rfl

theorem combined_independent_change_polls_once_without_replacing_prs
    (state : RepositoryMonitorState) (independent : Nat) (retried : Bool)
    (changed : some independent ≠ state.independentHash) :
    unavailableRepositoryStep state (some independent) retried =
      ({ state with independentHash := some independent, pollCount := state.pollCount + 1 }, true, false) := by
  simp [unavailableRepositoryStep, changed]

theorem unchanged_independent_sources_do_not_consume_a_poll
    (state : RepositoryMonitorState) (retried : Bool) :
    unavailableRepositoryStep state state.independentHash retried = (state, false, !retried) := by
  simp [unavailableRepositoryStep]

theorem unavailable_repository_always_retains_the_trusted_prs
    (state : RepositoryMonitorState) (independent : Option Nat) (retried : Bool) :
    (unavailableRepositoryStep state independent retried).1.trustedPrs = state.trustedPrs := by
  unfold unavailableRepositoryStep
  split <;> rfl

theorem combined_scope_publishes_independent_change_without_recovery :
    let prior : RepositoryMonitorState := ⟨[42], some 9, 1⟩
    unavailableRepositoryStep prior (some 10) false = (⟨[42], some 10, 2⟩, true, false) := by
  decide

structure FencedRepositorySnapshot where
  poll : Nat
  resultHash : Nat
  prs : List Nat
  deriving DecidableEq

structure SignalSnapshotSlots where
  published : Option FencedRepositorySnapshot
  pending : Option FencedRepositorySnapshot
  deriving DecidableEq

/- The receipt is available only after the quota index committed the original
   poll. The poll number stands for the exact Goal, agent, Todo and Turn tuple. -/
def selectCommittedSnapshot (slots : SignalSnapshotSlots) (receipt : Option (Nat × Nat)) :
    Option FencedRepositorySnapshot :=
  match slots.pending with
  | some draft =>
    if receipt = some (draft.poll, draft.resultHash) then some draft else slots.published
  | none => slots.published

def stageSignalSnapshot (slots : SignalSnapshotSlots) (receipt : Option (Nat × Nat))
    (next : FencedRepositorySnapshot) : SignalSnapshotSlots :=
  ⟨selectCommittedSnapshot slots receipt, some next⟩

theorem rejected_poll_cannot_replace_a_published_snapshot
    (previous candidate : FencedRepositorySnapshot) :
    selectCommittedSnapshot ⟨some previous, some candidate⟩ none = some previous := by
  simp [selectCommittedSnapshot]

theorem matching_hash_from_another_poll_cannot_publish
    (previous candidate : FencedRepositorySnapshot) (other : Nat) (different : other ≠ candidate.poll) :
    selectCommittedSnapshot ⟨some previous, some candidate⟩ (some (other, candidate.resultHash)) =
      some previous := by
  simp [selectCommittedSnapshot, different]

theorem matching_poll_with_another_hash_cannot_publish
    (previous candidate : FencedRepositorySnapshot) (other : Nat) (different : other ≠ candidate.resultHash) :
    selectCommittedSnapshot ⟨some previous, some candidate⟩ (some (candidate.poll, other)) =
      some previous := by
  simp [selectCommittedSnapshot, different]

theorem a_lost_poll_reply_recovers_the_exact_committed_snapshot
    (previous candidate : FencedRepositorySnapshot) :
    selectCommittedSnapshot ⟨some previous, some candidate⟩ (some (candidate.poll, candidate.resultHash)) =
      some candidate := by
  simp [selectCommittedSnapshot]

theorem staging_another_poll_keeps_a_recovered_commit
    (previous recovered next : FencedRepositorySnapshot) :
    let slots := stageSignalSnapshot ⟨some previous, some recovered⟩
      (some (recovered.poll, recovered.resultHash)) next
    selectCommittedSnapshot slots none = some recovered := by
  simp [stageSignalSnapshot, selectCommittedSnapshot]

theorem uncommitted_pr_43_does_not_replace_committed_pr_42 :
    let previous : FencedRepositorySnapshot := ⟨1, 7, [42]⟩
    let rejected : FencedRepositorySnapshot := ⟨2, 9, [43]⟩
    selectCommittedSnapshot ⟨some previous, some rejected⟩ none = some previous := by
  decide

structure ScopedPollObservation where
  scope : List Nat
  prs : List Nat
  resultHash : Nat
  checkedAt : Nat
  nextDue : Nat
  deriving DecidableEq

structure ScopedPollState where
  currentScope : List Nat
  published : ScopedPollObservation
  polls : Nat
  deriving DecidableEq

def writeMonitorSignalScope (state : ScopedPollState) (scope : List Nat) : ScopedPollState :=
  { state with currentScope := scope }

/- A shared lock linearizes the normalized scope write and the check with
   the durable poll commit. Tokens represent the full normalized scope. -/
def commitScopedObservation (state : ScopedPollState) (candidate : ScopedPollObservation) : ScopedPollState :=
  if state.currentScope = candidate.scope then
    { state with published := candidate, polls := state.polls + 1 }
  else state

theorem changed_monitor_scope_preserves_poll_snapshot_and_due_time
    (state : ScopedPollState) (candidate : ScopedPollObservation)
    (changed : state.currentScope ≠ candidate.scope) :
    commitScopedObservation state candidate = state := by
  simp [commitScopedObservation, changed]

theorem equivalent_normalized_scope_allows_the_poll
    (state : ScopedPollState) (candidate : ScopedPollObservation) (scope : List Nat)
    (equivalent : scope = state.currentScope) (captured : state.currentScope = candidate.scope) :
    (commitScopedObservation (writeMonitorSignalScope state scope) candidate).published = candidate := by
  simp [writeMonitorSignalScope, commitScopedObservation, equivalent, captured]

theorem scope_edit_first_rejects_old_read_and_recovery_commits_once
    (state : ScopedPollState) (old fresh : ScopedPollObservation)
    (changed : fresh.scope ≠ old.scope) :
    let edited := writeMonitorSignalScope state fresh.scope
    let recovered := commitScopedObservation (commitScopedObservation edited old) fresh
    recovered.published = fresh ∧ recovered.polls = state.polls + 1 := by
  simp [writeMonitorSignalScope, commitScopedObservation, changed]

theorem poll_first_remains_committed_when_the_editor_runs_afterward
    (state : ScopedPollState) (candidate : ScopedPollObservation) (newScope : List Nat)
    (captured : state.currentScope = candidate.scope) :
    let edited := writeMonitorSignalScope (commitScopedObservation state candidate) newScope
    edited.currentScope = newScope ∧ edited.published = candidate ∧ edited.polls = state.polls + 1 := by
  simp [writeMonitorSignalScope, commitScopedObservation, captured]

theorem excluding_drafts_cannot_commit_the_stale_draft_pr_43 :
    let prior : ScopedPollObservation := ⟨[0], [42], 1, 10, 20⟩
    let stale : ScopedPollObservation := ⟨[0], [43], 2, 20, 30⟩
    let edited : ScopedPollState := ⟨[1], prior, 1⟩
    commitScopedObservation edited stale = edited := by
  decide

/- None is an unguarded legacy request. Some none binds an observation to
   the absence of a repository. A bound selector is checked on the writeback
   Todo head, with the provider revision fencing the subsequent commit. -/
def commitRepositoryObservation (live : Option Nat) (observed : Option (Option Nat))
    (previous candidate : ScopedPollObservation) : ScopedPollObservation × Bool :=
  match observed with
  | none => (candidate, true)
  | some captured => if live = captured then (candidate, true) else (previous, false)

theorem repository_change_rejects_without_advancing_poll_state
    (previous candidate : ScopedPollObservation) (live captured : Option Nat)
    (changed : live ≠ captured) :
    commitRepositoryObservation live (some captured) previous candidate = (previous, false) := by
  simp [commitRepositoryObservation, changed]

theorem observed_no_repository_rejects_a_new_selector
    (previous candidate : ScopedPollObservation) (repository : Nat) :
    commitRepositoryObservation (some repository) (some none) previous candidate = (previous, false) := by
  simp [commitRepositoryObservation]

theorem matching_repository_selector_commits
    (previous candidate : ScopedPollObservation) (selector : Option Nat) :
    commitRepositoryObservation selector (some selector) previous candidate = (candidate, true) := by
  simp [commitRepositoryObservation]

theorem unguarded_legacy_monitor_keeps_its_request_behavior
    (previous candidate : ScopedPollObservation) (selector : Option Nat) :
    commitRepositoryObservation selector none previous candidate = (candidate, true) := rfl

theorem retry_under_the_new_repository_commits_the_fresh_observation
    (previous stale fresh : ScopedPollObservation) (old new : Option Nat) (changed : new ≠ old) :
    let rejected := commitRepositoryObservation new (some old) previous stale
    rejected = (previous, false) ∧
    commitRepositoryObservation new (some new) rejected.1 fresh = (fresh, true) := by
  simp [commitRepositoryObservation, changed]

theorem switched_repository_cannot_publish_old_repository_pr_43 :
    let previous : ScopedPollObservation := ⟨[0], [42], 1, 10, 20⟩
    let stale : ScopedPollObservation := ⟨[0], [43], 2, 20, 30⟩
    commitRepositoryObservation (some 2) (some (some 1)) previous stale = (previous, false) := by
  decide

/- Restaging a different repository for the same Turn requires the absence
   of its durable reservation. The original commit index still gates reuse. -/
def canRestageChangedRepository (reservationExists : Bool) (old new : Option Nat) : Bool :=
  !reservationExists && decide (old ≠ new)

theorem aborted_repository_poll_can_restage_after_losing_its_reply
    (old new : Option Nat) (changed : old ≠ new) :
    canRestageChangedRepository false old new = true := by
  simp [canRestageChangedRepository, changed]

theorem a_reserved_poll_keeps_its_original_snapshot_candidate (old new : Option Nat) :
    canRestageChangedRepository true old new = false := rfl

structure AdvancementEffectEvidence where
  stateWritten : Option Bool
  quotaSpent : Option Bool
  schedulerAcknowledged : Option Bool
  deriving DecidableEq

def explicitlyNoEffects (facts : AdvancementEffectEvidence) : Bool :=
  facts.stateWritten == some false && facts.quotaSpent == some false && facts.schedulerAcknowledged == some false

/- Replay flags describe only the current call. Original effects come from
   the typed journal projection, with null denoting unresolved evidence. -/
def authorizeAdvancementRetry (current : AdvancementEffectEvidence) (replayed durableEffect : Bool)
    (original : Option AdvancementEffectEvidence) : Bool :=
  explicitlyNoEffects current && !durableEffect &&
    ((!replayed && original.isNone) || original.any explicitlyNoEffects)

theorem missing_effect_evidence_blocks_advancement_retry
    (written acknowledged : Option Bool) (replayed durableEffect : Bool) (original : Option AdvancementEffectEvidence) :
    authorizeAdvancementRetry ⟨written, none, acknowledged⟩ replayed durableEffect original = false := by
  cases written <;> simp [authorizeAdvancementRetry, explicitlyNoEffects]

theorem fresh_zero_effect_evidence_allows_bounded_retry :
    authorizeAdvancementRetry ⟨some false, some false, some false⟩ false false none = true := rfl

theorem replay_requires_original_turn_effects :
    authorizeAdvancementRetry ⟨some false, some false, some false⟩ true false none = false := rfl

theorem replay_with_verified_zero_original_effects_can_retry :
    authorizeAdvancementRetry ⟨some false, some false, some false⟩ true false
      (some ⟨some false, some false, some false⟩) = true := rfl

theorem original_quota_use_blocks_a_replay_despite_current_zero_effects :
    authorizeAdvancementRetry ⟨some false, some false, some false⟩ true false
      (some ⟨some false, some true, some false⟩) = false := rfl

theorem durable_spend_overrides_current_and_original_zero_flags :
    authorizeAdvancementRetry ⟨some false, some false, some false⟩ true true
      (some ⟨some false, some false, some false⟩) = false := rfl

def mergeEffectFact (before later : Option Bool) : Option Bool :=
  match before, later with
  | some true, _ | _, some true => some true
  | some false, some false => some false
  | _, _ => none

theorem merging_unknown_governance_spend_cannot_authorize_retry :
    authorizeAdvancementRetry ⟨some false, mergeEffectFact (some false) none, some false⟩ false false none =
      false := rfl

theorem merging_two_proven_zero_governance_results_preserves_retry :
    let zero := mergeEffectFact (some false) (some false)
    authorizeAdvancementRetry ⟨zero, zero, zero⟩ false false none = true := rfl

/- The outer Chat Turn persists four null markers before launch. An absent
   field is modeled as none and a persisted null as some none. A missing or
   malformed delta count is none. The caller establishes failure eligibility
   and cooldown separately. -/
structure PreDispatchEvidence where
  response : Option (Option Nat)
  upstreamTurn : Option (Option Nat)
  startedAt : Option (Option Nat)
  firstEventAt : Option (Option Nat)
  deltaCount : Option Nat
  claimed : Bool
  dispatchRecorded : Bool

def authorizePreDispatchRetry (facts : PreDispatchEvidence) (eligibleFailure cooldownElapsed : Bool) : Bool :=
  eligibleFailure && facts.response == some none && facts.upstreamTurn == some none &&
    facts.startedAt == some none && facts.firstEventAt == some none &&
    !facts.claimed && !facts.dispatchRecorded && facts.deltaCount == some 0 && cooldownElapsed

theorem pre_dispatch_retry_requires_exact_evidence
    (facts : PreDispatchEvidence) (eligibleFailure cooldownElapsed : Bool) :
    authorizePreDispatchRetry facts eligibleFailure cooldownElapsed = true ↔
      eligibleFailure = true ∧ facts.response = some none ∧ facts.upstreamTurn = some none ∧
      facts.startedAt = some none ∧ facts.firstEventAt = some none ∧ facts.claimed = false ∧
      facts.dispatchRecorded = false ∧ facts.deltaCount = some 0 ∧ cooldownElapsed = true := by
  simp [authorizePreDispatchRetry, and_assoc]

theorem pre_dispatch_missing_start_holds_even_when_other_fields_are_complete :
    authorizePreDispatchRetry ⟨some none, some none, none, some none, some 0, false, false⟩ true true =
      false := rfl

theorem pre_dispatch_known_start_holds_even_when_other_fields_are_complete (start : Nat) :
    authorizePreDispatchRetry ⟨some none, some none, some (some start), some none, some 0, false, false⟩
      true true = false := rfl

theorem pre_dispatch_persisted_unstarted_failure_waits_for_cooldown (cooldownElapsed : Bool) :
    authorizePreDispatchRetry ⟨some none, some none, some none, some none, some 0, false, false⟩
      true cooldownElapsed = cooldownElapsed := rfl

inductive MonitorJournalEvent where
  | queued | failed | poll | other | replay
  deriving BEq, DecidableEq

def monitorSequencesAreComplete (events : List (Nat × MonitorJournalEvent)) : Bool :=
  (events.zipIdx 1).all fun (row, expected) => row.1 == expected

def originalMonitorJournalComplete (events : List (Nat × MonitorJournalEvent)) : Bool :=
  decide (events.head?.map Prod.snd = some .queued) &&
  decide (events.getLast?.map Prod.snd = some .failed) &&
  monitorSequencesAreComplete events

/- A missing or unreadable journal has no observation. The decoder supplies
   typed sequences and kinds before the selector checks journal completeness. -/
def authorizeLegacyMonitorRetry (eligibleFailure : Bool)
    (journal : Option (List (Nat × MonitorJournalEvent))) : Bool :=
  eligibleFailure && journal.any fun events =>
    originalMonitorJournalComplete events && !(events.any fun row => row.2 == .poll)

theorem legacy_monitor_retry_requires_complete_no_poll_journal
    (eligibleFailure : Bool) (events : List (Nat × MonitorJournalEvent)) :
    authorizeLegacyMonitorRetry eligibleFailure (some events) = true ↔
      eligibleFailure = true ∧ events.head?.map Prod.snd = some .queued ∧
      events.getLast?.map Prod.snd = some .failed ∧ monitorSequencesAreComplete events = true ∧
      (events.any fun row => row.2 == .poll) = false := by
  simp [authorizeLegacyMonitorRetry, originalMonitorJournalComplete, and_assoc]

theorem legacy_monitor_retry_requires_readable_journal (eligibleFailure : Bool) :
    authorizeLegacyMonitorRetry eligibleFailure none = false := by
  simp [authorizeLegacyMonitorRetry]

theorem legacy_monitor_retry_rejects_a_missing_poll_row :
    authorizeLegacyMonitorRetry true (some [(1, .queued), (3, .failed)]) = false := by decide

theorem legacy_monitor_retry_holds_when_a_poll_was_recorded :
    authorizeLegacyMonitorRetry true (some [(1, .queued), (2, .poll), (3, .failed)]) = false := by decide

theorem legacy_monitor_retry_requires_the_terminal_failure :
    authorizeLegacyMonitorRetry true (some [(1, .queued), (2, .other)]) = false := by decide

theorem legacy_monitor_retry_accepts_a_complete_unpolled_failure :
    authorizeLegacyMonitorRetry true (some [(1, .queued), (2, .other), (3, .failed)]) = true := by decide

/- Python projects a complete-journal observation. Typed admission also
   requires the existing worker, poll, lease and identity evidence. -/
def authorizeTypedMonitorRestart (otherwiseEligible : Bool) (journalComplete : Option Bool)
    (observedPoll : Bool) : Bool :=
  otherwiseEligible && journalComplete == some true && !observedPoll

def compactMonitorJournal (retainFailedNativeMonitor : Bool)
    (events : List (Nat × MonitorJournalEvent)) : List (Nat × MonitorJournalEvent) :=
  if retainFailedNativeMonitor then events else events.filter fun row => row.2 != .replay

theorem typed_monitor_restart_requires_positive_journal_evidence
    (otherwiseEligible observedPoll : Bool) (journalComplete : Option Bool) :
    authorizeTypedMonitorRestart otherwiseEligible journalComplete observedPoll = true ↔
      otherwiseEligible = true ∧ journalComplete = some true ∧ observedPoll = false := by
  simp [authorizeTypedMonitorRestart, and_assoc]

theorem typed_monitor_restart_rejects_a_missing_observation :
    authorizeTypedMonitorRestart true none false = false := rfl

theorem typed_monitor_restart_holds_a_gap_despite_other_clearance :
    authorizeTypedMonitorRestart true
      (some (originalMonitorJournalComplete [(1, .queued), (3, .failed)])) false = false := by decide

theorem monitor_compaction_retains_failed_native_evidence (events : List (Nat × MonitorJournalEvent)) :
    compactMonitorJournal true events = events := rfl

theorem an_aged_unpolled_watch_stays_recoverable_after_compaction :
    let events := [(1, .queued), (2, .replay), (3, .failed)]
    authorizeTypedMonitorRestart true
      (some (originalMonitorJournalComplete (compactMonitorJournal true events))) false = true := by decide

theorem a_previously_compacted_gap_is_still_unproven :
    let events := [(1, .queued), (2, .replay), (3, .failed)]
    authorizeTypedMonitorRestart true
      (some (originalMonitorJournalComplete (compactMonitorJournal false events))) false = false := by decide

structure ChatCompactionRow where
  sequence : Nat
  replayOnly : Bool
  deriving DecidableEq

def orderedChatCompactionRows (previous : Nat) : List ChatCompactionRow → Bool
  | [] => true
  | row :: rest => decide (previous < row.sequence) && orderedChatCompactionRows row.sequence rest

structure ChatCompactionWrites where
  flushBuffered : Bool
  replacement : Option (List ChatCompactionRow)
  markRevision : Bool
  deriving DecidableEq

/- Each observation comes from the lock-protected source immediately before
   the corresponding mutation. Malformed JSON or an invalid kind has no
   decoded rows. An absent journal reads as an empty list. -/
def planChatReplayCompaction (buffered : Bool)
    (beforeFlush beforeTrim : Option (List ChatCompactionRow)) : ChatCompactionWrites :=
  if buffered && !(beforeFlush.any (orderedChatCompactionRows 0)) then ⟨false, none, false⟩
  else match beforeTrim.filter (orderedChatCompactionRows 0) with
    | none => ⟨buffered, none, false⟩
    | some rows =>
      let retained := rows.filter (fun row => !row.replayOnly)
      ⟨buffered, if retained.length == rows.length then none else some retained, true⟩

theorem invalid_source_before_buffered_flush_preserves_all_persisted_bytes
    (beforeTrim : Option (List ChatCompactionRow)) :
    planChatReplayCompaction true none beforeTrim = ⟨false, none, false⟩ := rfl

theorem malformed_source_at_trim_withholds_replacement_and_marker
    (buffered : Bool) (beforeFlush : Option (List ChatCompactionRow)) :
    (planChatReplayCompaction buffered beforeFlush none).replacement = none ∧
    (planChatReplayCompaction buffered beforeFlush none).markRevision = false := by
  unfold planChatReplayCompaction
  split <;> simp

theorem duplicate_sequence_blocks_compaction_even_when_a_replay_row_exists :
    planChatReplayCompaction false none (some [⟨1, true⟩, ⟨1, false⟩]) =
      ⟨false, none, false⟩ := by decide

theorem valid_compaction_preserves_durable_rows_and_existing_sequence_gaps :
    planChatReplayCompaction true (some [⟨1, true⟩, ⟨3, false⟩])
      (some [⟨1, true⟩, ⟨3, false⟩, ⟨4, false⟩]) =
      ⟨true, some [⟨3, false⟩, ⟨4, false⟩], true⟩ := by decide

theorem valid_journal_without_replay_rows_only_marks_the_revision :
    planChatReplayCompaction false none (some [⟨3, false⟩, ⟨4, false⟩]) =
      ⟨false, none, true⟩ := by decide

structure ChatEventFileVersion where
  inode : Int
  size : Int
  mtime : Int
  ctime : Int

/- The filesystem supplies the identity and time values. The model covers
   changes visible in those fields without assuming content hashes. -/
def chatEventRevisionFields (version : Option ChatEventFileVersion) : List Int :=
  match version with
  | none => []
  | some stat => [stat.inode, stat.size, stat.mtime, stat.ctime]

def reuseChatEventObservation (observed : List Int) (current : Option ChatEventFileVersion) : Bool :=
  decide (observed = chatEventRevisionFields current)

theorem chat_replay_rejects_a_change_time_only_revision
    (inode size mtime before after : Int) (changed : before ≠ after) :
    reuseChatEventObservation (chatEventRevisionFields (some ⟨inode, size, mtime, before⟩))
      (some ⟨inode, size, mtime, after⟩) = false := by
  simp [reuseChatEventObservation, chatEventRevisionFields, changed]

theorem legacy_compaction_marker_cannot_skip_a_present_journal (inode size mtime ctime : Int) :
    reuseChatEventObservation [inode, size, mtime] (some ⟨inode, size, mtime, ctime⟩) = false := by
  simp [reuseChatEventObservation, chatEventRevisionFields]

theorem current_stamp_preserves_an_unchanged_replay_or_compaction_hit
    (version : Option ChatEventFileVersion) :
    reuseChatEventObservation (chatEventRevisionFields version) version = true := by
  simp [reuseChatEventObservation]

theorem absent_journal_marker_cannot_skip_a_present_journal (version : ChatEventFileVersion) :
    reuseChatEventObservation [] (some version) = false := by
  simp [reuseChatEventObservation, chatEventRevisionFields]

theorem absent_journal_marker_stays_compatible :
    reuseChatEventObservation [] none = true := rfl

/- This models a successful registry read during active backoff. The stamp
   controls cache reuse. The selected Goal's digest controls early retry. -/
def stewardRegistryWitnessFields (device inode mtime size ctime : Int) : List Int :=
  [device, inode, mtime, size, ctime]

def stewardRegistryGoalWitness (cachedStamp currentStamp : List Int)
    (cachedGoal currentGoal : Nat) : Nat :=
  if cachedStamp = currentStamp then cachedGoal else currentGoal

def stewardRetryAfterGoalEdit (failureGoal : Nat) (cachedStamp currentStamp : List Int)
    (cachedGoal currentGoal : Nat) : Bool :=
  decide (stewardRegistryGoalWitness cachedStamp currentStamp cachedGoal currentGoal ≠ failureGoal)

theorem steward_target_edit_retries_when_only_ctime_changes
    (device inode mtime size before after : Int) (cachedGoal currentGoal : Nat)
    (changedTime : before ≠ after) (changedGoal : currentGoal ≠ cachedGoal) :
    stewardRetryAfterGoalEdit cachedGoal
      (stewardRegistryWitnessFields device inode mtime size before)
      (stewardRegistryWitnessFields device inode mtime size after) cachedGoal currentGoal = true := by
  simp [stewardRetryAfterGoalEdit, stewardRegistryGoalWitness, stewardRegistryWitnessFields, changedTime, changedGoal]

theorem steward_unrelated_registry_edit_keeps_backoff
    (cachedStamp currentStamp : List Int) (goal : Nat) :
    stewardRetryAfterGoalEdit goal cachedStamp currentStamp goal goal = false := by
  unfold stewardRetryAfterGoalEdit stewardRegistryGoalWitness
  split <;> simp

theorem steward_unchanged_registry_stamp_reuses_the_goal_witness
    (stamp : List Int) (cachedGoal currentGoal : Nat) :
    stewardRegistryGoalWitness stamp stamp cachedGoal currentGoal = cachedGoal := by
  simp [stewardRegistryGoalWitness]

theorem steward_mtime_change_still_reloads_the_goal_witness
    (device inode size ctime before after : Int) (cachedGoal currentGoal : Nat) (changed : before ≠ after) :
    stewardRegistryGoalWitness
      (stewardRegistryWitnessFields device inode before size ctime)
      (stewardRegistryWitnessFields device inode after size ctime) cachedGoal currentGoal = currentGoal := by
  simp [stewardRegistryGoalWitness, stewardRegistryWitnessFields, changed]

inductive StewardRegistryRead where
  | unavailable (errorClass : Nat)
  | absent
  | loaded (selectedGoal : Option Nat)
  deriving DecidableEq

/- The lookup has already matched the file stamp, if any. Only a parsed
   snapshot supplies reusable per-Goal evidence, including a missing Goal. -/
def observeStewardRegistryRead (cached : Option StewardRegistryRead)
    (current : StewardRegistryRead) : StewardRegistryRead × Option StewardRegistryRead :=
  let witness := cached.getD current
  let retained := match witness with
    | .loaded _ => some witness
    | _ => none
  (witness, retained)

def stewardRegistryReadToken : StewardRegistryRead → Sum Nat (Option Nat)
  | .unavailable errorClass => .inl errorClass
  | .absent => .inr none
  | .loaded goal => .inr goal

def releaseStewardBackoffAfterRegistryRead (failure current : StewardRegistryRead) : Bool :=
  decide (stewardRegistryReadToken failure ≠ stewardRegistryReadToken current)

theorem steward_registry_read_error_is_not_cached (errorClass : Nat) :
    observeStewardRegistryRead none (.unavailable errorClass) =
      (.unavailable errorClass, none) := rfl

theorem steward_recovered_registry_read_releases_backoff_without_a_stamp_change
    (errorClass : Nat) (goal : Option Nat) :
    let failed := observeStewardRegistryRead none (.unavailable errorClass)
    let recovered := observeStewardRegistryRead failed.2 (.loaded goal)
    releaseStewardBackoffAfterRegistryRead failed.1 recovered.1 = true := rfl

theorem steward_same_registry_error_keeps_failure_backoff (errorClass : Nat) :
    let failed := observeStewardRegistryRead none (.unavailable errorClass)
    let stillUnavailable := observeStewardRegistryRead failed.2 (.unavailable errorClass)
    releaseStewardBackoffAfterRegistryRead failed.1 stillUnavailable.1 = false := by
  simp [observeStewardRegistryRead, releaseStewardBackoffAfterRegistryRead]

theorem steward_valid_registry_snapshot_reuses_its_goal_digest (goal : Option Nat) (ignored : StewardRegistryRead) :
    observeStewardRegistryRead (some (.loaded goal)) ignored =
      (.loaded goal, some (.loaded goal)) := rfl

theorem steward_absent_registry_is_not_a_cached_snapshot :
    observeStewardRegistryRead none .absent = (.absent, none) := rfl

/- None means the file read failed with absence before any bytes were
   decoded. Loaded none means the decoded file has no selected Goal. -/
def observeStewardRegistryFile (cached decoded : Option StewardRegistryRead) :
    StewardRegistryRead × Option StewardRegistryRead :=
  observeStewardRegistryRead cached (decoded.getD .absent)

theorem steward_registry_missing_bytes_are_not_a_parsed_empty_snapshot :
    observeStewardRegistryFile none none = (.absent, none) := rfl

theorem steward_decoded_registry_without_the_goal_is_reusable :
    let decoded := observeStewardRegistryFile none (some (.loaded none))
    decoded = (.loaded none, some (.loaded none)) ∧
      observeStewardRegistryFile decoded.2 none = decoded := by decide

theorem steward_transient_absence_does_not_hide_recovered_goal (goal : Nat) :
    let missing := observeStewardRegistryFile none none
    let recovered := observeStewardRegistryFile missing.2 (some (.loaded (some goal)))
    releaseStewardBackoffAfterRegistryRead missing.1 recovered.1 = true := rfl

theorem steward_restored_registry_without_the_goal_still_keeps_backoff :
    let missing := observeStewardRegistryFile none none
    let recovered := observeStewardRegistryFile missing.2 (some (.loaded none))
    releaseStewardBackoffAfterRegistryRead missing.1 recovered.1 = false := rfl

structure OpenRegistryRevision where
  stamp : List Int
  size : Nat
  deriving DecidableEq

/- The path stat is only a cache lookup hint. On a miss, descriptor
   observations before and after a complete read identify decoded bytes. -/
def bindOpenedRegistrySnapshot (_pathStamp opened finished : OpenRegistryRevision)
    (size goalDigest : Nat) : Option (OpenRegistryRevision × Nat) :=
  if opened = finished ∧ size = opened.size then some (opened, goalDigest) else none

def reuseOpenedRegistryWitness (entry : Option (OpenRegistryRevision × Nat))
    (current : OpenRegistryRevision) : Option Nat :=
  entry.bind fun (recorded, digest) => if recorded = current then some digest else none

theorem steward_stable_registry_read_binds_to_the_open_file
    (pathStamp opened : OpenRegistryRevision) (goalDigest : Nat) :
    bindOpenedRegistrySnapshot pathStamp opened opened opened.size goalDigest =
      some (opened, goalDigest) := by simp [bindOpenedRegistrySnapshot]

theorem steward_changed_open_registry_is_not_cached
    (pathStamp opened finished : OpenRegistryRevision) (size goalDigest : Nat)
    (changed : opened ≠ finished) :
    bindOpenedRegistrySnapshot pathStamp opened finished size goalDigest = none := by
  simp [bindOpenedRegistrySnapshot, changed]

theorem steward_short_registry_read_is_not_cached
    (pathStamp opened : OpenRegistryRevision) (size goalDigest : Nat)
    (incomplete : size ≠ opened.size) :
    bindOpenedRegistrySnapshot pathStamp opened opened size goalDigest = none := by
  simp [bindOpenedRegistrySnapshot, incomplete]

theorem steward_restored_registry_cannot_reuse_a_replacement_goal_digest
    (prior opened : OpenRegistryRevision) (goalDigest : Nat) (changed : opened ≠ prior) :
    reuseOpenedRegistryWitness
      (bindOpenedRegistrySnapshot prior opened opened opened.size goalDigest) prior = none := by
  simp [bindOpenedRegistrySnapshot, reuseOpenedRegistryWitness, changed]

theorem steward_unchanged_opened_registry_still_reuses_its_digest
    (prior opened : OpenRegistryRevision) (goalDigest : Nat) :
    reuseOpenedRegistryWitness
      (bindOpenedRegistrySnapshot prior opened opened opened.size goalDigest) opened = some goalDigest := by
  simp [bindOpenedRegistrySnapshot, reuseOpenedRegistryWitness]

abbrev ChatJournalCacheEntry := List Int × List Nat

/- The stamps are the filesystem observations. Rows are represented by
   their identities. Both read snapshots and incremental appends must
   carry the revision of the actual open file to the cache. -/
def observeOpenedChatJournal (_pathStamp opened finished : List Int)
    (expectedSize actualSize : Nat) (rows : List Nat) : Option ChatJournalCacheEntry :=
  if opened = finished ∧ expectedSize = actualSize then some (opened, rows) else none

def publishChatAppend (cached : Option ChatJournalCacheEntry) (before after _pathStamp : List Int)
    (appended : List Nat) : Option ChatJournalCacheEntry :=
  cached.bind fun (revision, rows) => if revision = before then some (after, rows ++ appended) else none

def replayChatJournal (entry : Option ChatJournalCacheEntry) (current : List Int) : Option (List Nat) :=
  entry.bind fun (stamp, rows) => if stamp = current then some rows else none

theorem chat_changed_descriptor_never_publishes_replay_rows (path opened finished : List Int)
    (expected actual : Nat) (rows : List Nat) (changed : opened ≠ finished) :
    observeOpenedChatJournal path opened finished expected actual rows = none := by
  simp [observeOpenedChatJournal, changed]

theorem chat_restored_route_cannot_reuse_rows_from_a_different_file (prior opened : List Int)
    (size : Nat) (rows : List Nat) (different : opened ≠ prior) :
    replayChatJournal (observeOpenedChatJournal prior opened opened size size rows) prior = none := by
  simp [observeOpenedChatJournal, replayChatJournal, different]

theorem chat_append_does_not_publish_rows_with_a_different_prefix (cached before after current : List Int)
    (rows appended : List Nat) (different : cached ≠ before) :
    publishChatAppend (some (cached, rows)) before after current appended = none := by
  simp [publishChatAppend, different]

theorem chat_post_append_path_switch_cannot_relabel_the_written_rows (cached written other : List Int)
    (rows appended : List Nat) (different : written ≠ other) :
    replayChatJournal (publishChatAppend (some (cached, rows)) cached written other appended) other = none := by
  simp [publishChatAppend, replayChatJournal, different]

theorem chat_stable_append_still_reuses_its_complete_ordered_prefix
    (cached written : List Int) (rows appended : List Nat) :
    replayChatJournal (publishChatAppend (some (cached, rows)) cached written written appended) written =
      some (rows ++ appended) := by
  simp [publishChatAppend, replayChatJournal]

structure ChatAppendWritePlan where
  repairTail : Bool
  appendRows : Bool
  retainPending : Bool
  deriving DecidableEq

/- The prefix revision is captured before allocating sequences. On the
   write side, none represents a successful exclusive creation. Normal
   callers hold the file lock while repairing and writing the descriptor. -/
def chatAppendWritePlan (expected opened : Option (List Int)) : ChatAppendWritePlan :=
  if expected = opened then ⟨true, true, false⟩ else ⟨false, false, true⟩

theorem chat_mismatched_append_descriptor_cannot_repair_or_write_the_alternate
    (expected opened : List Int) (different : expected ≠ opened) :
    chatAppendWritePlan (some expected) (some opened) = ⟨false, false, true⟩ := by
  simp [chatAppendWritePlan, different]

theorem chat_append_with_an_absent_prefix_cannot_write_a_newly_present_journal (opened : List Int) :
    chatAppendWritePlan none (some opened) = ⟨false, false, true⟩ := rfl

theorem chat_append_cannot_create_a_replacement_for_an_observed_journal (expected : List Int) :
    chatAppendWritePlan (some expected) none = ⟨false, false, true⟩ := rfl

theorem chat_append_still_repairs_and_writes_the_matching_descriptor (revision : List Int) :
    chatAppendWritePlan (some revision) (some revision) = ⟨true, true, false⟩ := by
  simp [chatAppendWritePlan]

theorem chat_append_still_creates_a_new_journal_for_an_absent_prefix :
    chatAppendWritePlan none none = ⟨true, true, false⟩ := rfl

/- A cooperative compactor checks the observed source under the journal
   lock immediately before publication. Its marker records either the
   validated output revision or the source of a no-op pass. -/
def canPublishChatCompaction (processed current : List Int) : Bool :=
  decide (processed = current)

def chatCompactionMarker (processed _laterPath : List Int) (published : Bool)
    (verifiedOutput : Option (List Int)) : Option (List Int) :=
  if published then verifiedOutput else some processed

def acceptsChatCompactionMarker (marker : Option (List Int)) (current : List Int) : Bool :=
  decide (marker = some current)

theorem chat_compaction_refuses_publication_after_source_replacement (processed current : List Int)
    (different : processed ≠ current) :
    canPublishChatCompaction processed current = false := by
  simp [canPublishChatCompaction, different]

theorem chat_compaction_still_publishes_from_the_current_source (source : List Int) :
    canPublishChatCompaction source source = true := by
  simp [canPublishChatCompaction]

theorem chat_compaction_marker_does_not_cover_a_replacement_after_verified_publication
    (source written current : List Int) (different : written ≠ current) :
    acceptsChatCompactionMarker (chatCompactionMarker source current true (some written)) current = false := by
  simp [chatCompactionMarker, acceptsChatCompactionMarker, different]

theorem chat_unverified_compaction_output_is_not_marked (source current : List Int) :
    chatCompactionMarker source current true none = none := rfl

theorem chat_noop_compaction_marks_only_the_observed_source (source current : List Int)
    (different : source ≠ current) :
    acceptsChatCompactionMarker (chatCompactionMarker source current false none) current = false := by
  simp [chatCompactionMarker, acceptsChatCompactionMarker, different]

abbrev ChatAppendIdentity := Nat × Nat

/- The compactor records the identities of removed durable rows in the
   replacement journal itself. A retry observes only that journal's live
   rows and receipts, with live evidence taking precedence. -/
def chatDurableAppendSequence (live compacted : List ChatAppendIdentity)
    (appendId : Nat) : Option Nat :=
  ((live ++ compacted).find? fun entry => entry.1 == appendId).map Prod.snd

def nextChatAppendSequence (liveLast compactedThrough : Nat) : Nat :=
  max liveLast compactedThrough + 1

theorem chat_compacted_append_retry_keeps_the_recorded_sequence (appendId sequence : Nat) :
    chatDurableAppendSequence [] [(appendId, sequence)] appendId = some sequence := by
  simp [chatDurableAppendSequence]

theorem chat_compacted_sequence_does_not_acknowledge_a_different_append_id :
    chatDurableAppendSequence [(3, 2)] [(7, 1)] 9 = none := by decide

theorem chat_live_append_evidence_takes_precedence_over_a_compacted_receipt :
    chatDurableAppendSequence [(7, 3)] [(7, 1)] 7 = some 3 := by decide

theorem chat_a_second_compaction_retains_the_first_append_identity :
    chatDurableAppendSequence [] ([(8, 3)] ++ [(7, 1)]) 7 = some 1 := by decide

theorem chat_fully_compacted_journal_allocates_above_the_sequence_floor (through : Nat) :
    nextChatAppendSequence 0 through = through + 1 := by simp [nextChatAppendSequence]

inductive ChatStartupAdapter where
  | codex | antigravity | other

/- The selected adapter owns its per-turn reader reset. Antigravity RPC
   validation permits direct loopback HTTP, with redirects disabled. -/
def loadsAntigravityTurnSetup : ChatStartupAdapter → Bool
  | .antigravity => true
  | _ => false

def permitsAntigravityLoopbackRpc (http loopback redirected _tlsAvailable : Bool) : Bool :=
  http && loopback && !redirected

theorem ordinary_queue_does_not_load_antigravity_turn_setup :
    loadsAntigravityTurnSetup .codex = false ∧ loadsAntigravityTurnSetup .other = false := by decide

theorem antigravity_turn_still_loads_its_reader_setup :
    loadsAntigravityTurnSetup .antigravity = true := rfl

theorem antigravity_loopback_http_does_not_require_tls_initialization :
    permitsAntigravityLoopbackRpc true true false false = true := rfl

theorem antigravity_rpc_rejects_nonloopback_or_https (tlsAvailable : Bool) :
    permitsAntigravityLoopbackRpc true false false tlsAvailable = false ∧
      permitsAntigravityLoopbackRpc false true false tlsAvailable = false := ⟨rfl, rfl⟩

theorem antigravity_rpc_does_not_follow_redirects (tlsAvailable : Bool) :
    permitsAntigravityLoopbackRpc true true true tlsAvailable = false := rfl

inductive AntigravityRpcBody where
  | blank | object | nonobject | malformed

inductive AntigravityRpcOutcome where
  | accepted | invalidResponse | httpFailure

/- HTTP errors keep their typed failure. A successful transport reply can
   carry its JSON object or the existing blank-body acknowledgement. -/
def classifyAntigravityRpcReply (httpOk : Bool) (body : AntigravityRpcBody) : AntigravityRpcOutcome :=
  if !httpOk then .httpFailure else
    match body with
    | .blank | .object => .accepted
    | .nonobject | .malformed => .invalidResponse

theorem antigravity_nonobject_json_cannot_acknowledge_a_request :
    classifyAntigravityRpcReply true .nonobject = .invalidResponse := rfl

theorem antigravity_blank_rpc_acknowledgement_remains_valid :
    classifyAntigravityRpcReply true .blank = .accepted := rfl

theorem antigravity_json_object_rpc_reply_remains_valid :
    classifyAntigravityRpcReply true .object = .accepted := rfl

theorem antigravity_malformed_json_remains_a_transport_failure :
    classifyAntigravityRpcReply true .malformed = .invalidResponse := rfl

theorem antigravity_http_error_precedes_response_shape (body : AntigravityRpcBody) :
    classifyAntigravityRpcReply false body = .httpFailure := rfl

/- The transport checks HTTP status before decoding. JSON classification
   receives text only when the entire response is valid UTF-8. -/
def classifyAntigravityEncodedReply (httpOk utf8Valid : Bool)
    (body : AntigravityRpcBody) : AntigravityRpcOutcome :=
  if !httpOk then .httpFailure
  else if !utf8Valid then .invalidResponse
  else classifyAntigravityRpcReply true body

theorem antigravity_invalid_utf8_cannot_acknowledge_an_object :
    classifyAntigravityEncodedReply true false .object = .invalidResponse := rfl

theorem antigravity_valid_unicode_object_still_acknowledges :
    classifyAntigravityEncodedReply true true .object = .accepted := rfl

theorem antigravity_valid_blank_encoded_reply_still_acknowledges :
    classifyAntigravityEncodedReply true true .blank = .accepted := rfl

theorem antigravity_valid_utf8_does_not_bypass_json_object_validation :
    classifyAntigravityEncodedReply true true .nonobject = .invalidResponse := rfl

theorem antigravity_http_error_precedes_encoding_validation (utf8Valid : Bool) (body : AntigravityRpcBody) :
    classifyAntigravityEncodedReply false utf8Valid body = .httpFailure := rfl

/- The JSON parser rejects nonstandard numeric constants at any depth
   before the decoded top-level object can acknowledge a call. -/
def classifyAntigravityNumericReply (httpOk utf8Valid standardNumbers : Bool)
    (body : AntigravityRpcBody) : AntigravityRpcOutcome :=
  if !httpOk then .httpFailure
  else if !standardNumbers then .invalidResponse
  else classifyAntigravityEncodedReply true utf8Valid body

theorem antigravity_nonstandard_numeric_token_cannot_acknowledge_an_object :
    classifyAntigravityNumericReply true true false .object = .invalidResponse := rfl

theorem antigravity_valid_numeric_object_still_acknowledges :
    classifyAntigravityNumericReply true true true .object = .accepted := rfl

theorem antigravity_blank_reply_needs_no_numeric_tokens :
    classifyAntigravityNumericReply true true true .blank = .accepted := rfl

theorem antigravity_standard_numbers_do_not_bypass_encoding_validation :
    classifyAntigravityNumericReply true false true .object = .invalidResponse := rfl

theorem antigravity_http_error_precedes_numeric_validation (utf8Valid standardNumbers : Bool)
    (body : AntigravityRpcBody) :
    classifyAntigravityNumericReply false utf8Valid standardNumbers body = .httpFailure := rfl

/- Standard numeric syntax may still yield a nonfinite host float.
   The transport acknowledges the object only if float conversion succeeds. -/
def classifyAntigravityRepresentableReply (httpOk utf8Valid standardNumbers finiteFloats : Bool)
    (body : AntigravityRpcBody) : AntigravityRpcOutcome :=
  match body, classifyAntigravityNumericReply httpOk utf8Valid standardNumbers body with
  | .object, .accepted => if finiteFloats then .accepted else .invalidResponse
  | _, outcome => outcome

theorem antigravity_float_overflow_cannot_acknowledge_an_object :
    classifyAntigravityRepresentableReply true true true false .object = .invalidResponse := rfl

theorem antigravity_representable_float_still_acknowledges_an_object :
    classifyAntigravityRepresentableReply true true true true .object = .accepted := rfl

theorem antigravity_blank_reply_needs_no_float_conversion (finiteFloats : Bool) :
    classifyAntigravityRepresentableReply true true true finiteFloats .blank = .accepted := rfl

theorem antigravity_finite_check_preserves_nonstandard_token_failure :
    classifyAntigravityRepresentableReply true true false true .object = .invalidResponse := rfl

theorem antigravity_http_error_precedes_float_overflow (utf8Valid standardNumbers finiteFloats : Bool)
    (body : AntigravityRpcBody) :
    classifyAntigravityRepresentableReply false utf8Valid standardNumbers finiteFloats body = .httpFailure := by
  cases body <;> rfl

/- Each list describes one object's decoded member names, including objects
   inside arrays. The JSON decoder supplies these lists before building maps. -/
def antigravityObjectNamesUnique : List String → Bool
  | [] => true
  | name :: rest => !rest.contains name && antigravityObjectNamesUnique rest

theorem antigravity_object_names_unique_iff (names : List String) :
    antigravityObjectNamesUnique names = true ↔ names.Nodup := by
  induction names with
  | nil => simp [antigravityObjectNamesUnique]
  | cons name rest ih => simp [antigravityObjectNamesUnique, ih, List.nodup_cons]

def classifyAntigravityUniqueObjectReply (previous : AntigravityRpcOutcome)
    (objects : List (List String)) : AntigravityRpcOutcome :=
  match previous with
  | .accepted => if objects.all antigravityObjectNamesUnique then .accepted else .invalidResponse
  | outcome => outcome

theorem antigravity_acknowledgment_preserved_iff_all_objects_have_unique_names
    (objects : List (List String)) :
    classifyAntigravityUniqueObjectReply .accepted objects = .accepted ↔
      ∀ names ∈ objects, List.Nodup names := by
  have allUnique : objects.all antigravityObjectNamesUnique = true ↔
      ∀ names ∈ objects, List.Nodup names := by
    simp [List.all_eq_true, antigravity_object_names_unique_iff]
  rw [← allUnique]
  by_cases unique : objects.all antigravityObjectNamesUnique = true <;>
    simp [classifyAntigravityUniqueObjectReply, unique]

theorem antigravity_duplicate_names_cannot_acknowledge_a_reply
    (objects : List (List String)) (names : List String) (inReply : names ∈ objects)
    (duplicate : ¬ names.Nodup) :
    classifyAntigravityUniqueObjectReply .accepted objects ≠ .accepted := by
  intro accepted
  exact duplicate ((antigravity_acknowledgment_preserved_iff_all_objects_have_unique_names objects).mp
    accepted names inReply)

theorem antigravity_same_name_in_separate_objects_still_acknowledges :
    classifyAntigravityUniqueObjectReply .accepted [["value"], ["value"]] = .accepted := rfl

theorem antigravity_blank_reply_has_no_object_names :
    classifyAntigravityUniqueObjectReply .accepted [] = .accepted := rfl

theorem antigravity_http_error_precedes_object_name_validation (objects : List (List String)) :
    classifyAntigravityUniqueObjectReply .httpFailure objects = .httpFailure := rfl

theorem antigravity_object_name_validation_preserves_invalid_replies (objects : List (List String)) :
    classifyAntigravityUniqueObjectReply .invalidResponse objects = .invalidResponse := rfl

/- Only JSON whitespace can bypass parsing after a successful UTF-8 decode.
   Nonblank bodies carry the outcome of the existing JSON parser. -/
def antigravityJsonWhitespace (character : Char) : Bool :=
  character == ' ' || character == '\t' || character == '\r' || character == '\n'

def antigravityBlankBody (body : List Char) : Bool :=
  body.all antigravityJsonWhitespace

def classifyAntigravityBlankBody (httpOk utf8Valid : Bool) (body : List Char)
    (parsed : AntigravityRpcOutcome) : AntigravityRpcOutcome :=
  if !httpOk then .httpFailure
  else if !utf8Valid then .invalidResponse
  else if antigravityBlankBody body then .accepted
  else parsed

theorem antigravity_blank_body_iff_json_whitespace (body : List Char) :
    antigravityBlankBody body = true ↔
      ∀ character ∈ body, character = ' ' ∨ character = '\t' ∨ character = '\r' ∨ character = '\n' := by
  simp [antigravityBlankBody, antigravityJsonWhitespace, or_assoc]

theorem antigravity_non_json_whitespace_keeps_parser_outcome
    (body : List Char) (parsed : AntigravityRpcOutcome) (character : Char)
    (present : character ∈ body) (outside : antigravityJsonWhitespace character = false) :
    classifyAntigravityBlankBody true true body parsed = parsed := by
  cases blank : antigravityBlankBody body with
  | false => simp [classifyAntigravityBlankBody, blank]
  | true =>
    have checked := List.all_eq_true.mp blank character present
    simp [outside] at checked

theorem antigravity_empty_body_still_acknowledges :
    classifyAntigravityBlankBody true true [] .invalidResponse = .accepted := rfl

theorem antigravity_json_whitespace_still_acknowledges :
    classifyAntigravityBlankBody true true [' ', '\t', '\r', '\n'] .invalidResponse = .accepted := rfl

theorem antigravity_form_feed_is_not_a_blank_acknowledgment :
    classifyAntigravityBlankBody true true [Char.ofNat 12] .invalidResponse = .invalidResponse := rfl

theorem antigravity_nonbreaking_space_is_not_a_blank_acknowledgment :
    classifyAntigravityBlankBody true true [' ', Char.ofNat 160] .invalidResponse = .invalidResponse := rfl

theorem antigravity_http_error_precedes_blank_body (utf8Valid : Bool) (body : List Char)
    (parsed : AntigravityRpcOutcome) :
    classifyAntigravityBlankBody false utf8Valid body parsed = .httpFailure := rfl

theorem antigravity_blank_body_requires_valid_utf8 (body : List Char) (parsed : AntigravityRpcOutcome) :
    classifyAntigravityBlankBody true false body parsed = .invalidResponse := rfl

/- The decoded tree supplies every string, including object keys and strings
   in nested arrays. Fin captures the Python code point range before validation. -/
abbrev AntigravityDecodedStrings := List (List (Fin 0x110000))

def antigravityCodePointIsScalar (point : Fin 0x110000) : Bool :=
  decide (point.val < 0xD800 ∨ 0xDFFF < point.val)

def antigravityAllDecodedStringsAreScalar (strings : AntigravityDecodedStrings) : Bool :=
  strings.all (fun text => text.all antigravityCodePointIsScalar)

def classifyAntigravityScalarReply (previous : AntigravityRpcOutcome)
    (strings : AntigravityDecodedStrings) : AntigravityRpcOutcome :=
  match previous with
  | .accepted => if antigravityAllDecodedStringsAreScalar strings then .accepted else .invalidResponse
  | outcome => outcome

theorem antigravity_scalar_strings_iff (strings : AntigravityDecodedStrings) :
    antigravityAllDecodedStringsAreScalar strings = true ↔
      ∀ text ∈ strings, ∀ point ∈ text, point.val < 0xD800 ∨ 0xDFFF < point.val := by
  simp [antigravityAllDecodedStringsAreScalar, antigravityCodePointIsScalar]

theorem antigravity_scalar_reply_acceptance_iff (strings : AntigravityDecodedStrings) :
    classifyAntigravityScalarReply .accepted strings = .accepted ↔
      ∀ text ∈ strings, ∀ point ∈ text, point.val < 0xD800 ∨ 0xDFFF < point.val := by
  rw [← antigravity_scalar_strings_iff strings]
  by_cases checked : antigravityAllDecodedStringsAreScalar strings = true <;>
    simp [classifyAntigravityScalarReply, checked]

theorem antigravity_surrogate_in_any_decoded_string_is_a_transport_failure
    (strings : AntigravityDecodedStrings) (text : List (Fin 0x110000)) (point : Fin 0x110000)
    (inReply : text ∈ strings) (inText : point ∈ text)
    (lower : 0xD800 ≤ point.val) (upper : point.val ≤ 0xDFFF) :
    classifyAntigravityScalarReply .accepted strings = .invalidResponse := by
  cases checked : antigravityAllDecodedStringsAreScalar strings with
  | false => simp [classifyAntigravityScalarReply, checked]
  | true =>
    have scalar := (antigravity_scalar_strings_iff strings).mp checked text inReply point inText
    omega

theorem antigravity_adjacent_scalars_and_supplementary_scalars_survive :
    classifyAntigravityScalarReply .accepted [[0xD7FF, 0xE000, 0x1F642, 0x10FFFF]] = .accepted := rfl

theorem antigravity_first_high_surrogate_is_rejected :
    classifyAntigravityScalarReply .accepted [[0xD800]] = .invalidResponse := rfl

theorem antigravity_last_low_surrogate_is_rejected :
    classifyAntigravityScalarReply .accepted [[0xDFFF]] = .invalidResponse := rfl

theorem antigravity_blank_reply_has_no_scalar_validation_failure :
    classifyAntigravityScalarReply .accepted [] = .accepted := rfl

theorem antigravity_http_failure_precedes_scalar_validation (strings : AntigravityDecodedStrings) :
    classifyAntigravityScalarReply .httpFailure strings = .httpFailure := rfl

theorem antigravity_scalar_validation_preserves_invalid_reply (strings : AntigravityDecodedStrings) :
    classifyAntigravityScalarReply .invalidResponse strings = .invalidResponse := rfl

/- The decoder supplies exact integers. Finite floats are represented by
   their rational values, since quota admission uses only order and zero. -/
inductive AntigravityQuotaFraction where
  | integer (value : Int)
  | finiteFloat (value : Rat)
  | nonFiniteFloat
  | nonNumber
  | omitted

def checkedAntigravityQuotaFraction : AntigravityQuotaFraction → Option Rat
  | .integer value => if 0 ≤ value ∧ value ≤ 1 then some (Rat.ofInt value) else none
  | .finiteFloat value => if 0 ≤ value ∧ value ≤ 1 then some value else none
  | .nonFiniteFloat | .nonNumber => none
  | .omitted => some 0

theorem antigravity_integer_quota_accepted_iff_zero_or_one (value : Int) :
    (checkedAntigravityQuotaFraction (.integer value)).isSome = true ↔ value = 0 ∨ value = 1 := by
  by_cases inRange : 0 ≤ value ∧ value ≤ 1 <;>
    simp [checkedAntigravityQuotaFraction, inRange] <;> omega

theorem antigravity_integer_quota_rejects_values_above_one (value : Int) (outside : 1 < value) :
    checkedAntigravityQuotaFraction (.integer value) = none := by
  simp [checkedAntigravityQuotaFraction]
  omega

theorem antigravity_integer_quota_rejects_negative_values (value : Int) (outside : value < 0) :
    checkedAntigravityQuotaFraction (.integer value) = none := by
  simp [checkedAntigravityQuotaFraction]
  omega

theorem antigravity_integer_quota_preserves_zero_and_one :
    checkedAntigravityQuotaFraction (.integer 0) = some 0 ∧
      checkedAntigravityQuotaFraction (.integer 1) = some 1 := ⟨rfl, rfl⟩

theorem antigravity_finite_quota_keeps_exact_value_in_range (value : Rat)
    (inRange : 0 ≤ value ∧ value ≤ 1) :
    checkedAntigravityQuotaFraction (.finiteFloat value) = some value := by
  simp [checkedAntigravityQuotaFraction, inRange]

theorem antigravity_finite_quota_rejects_values_out_of_range (value : Rat)
    (outside : ¬ (0 ≤ value ∧ value ≤ 1)) :
    checkedAntigravityQuotaFraction (.finiteFloat value) = none := by
  simp [checkedAntigravityQuotaFraction, outside]

theorem antigravity_quota_rejects_nonfinite_and_nonnumeric_values :
    checkedAntigravityQuotaFraction .nonFiniteFloat = none ∧
      checkedAntigravityQuotaFraction .nonNumber = none := ⟨rfl, rfl⟩

theorem antigravity_omitted_quota_fraction_preserves_zero_default :
    checkedAntigravityQuotaFraction .omitted = some 0 := rfl

/- Finite conversion is a host observation. The model checks the validation
   result before the adapter can attempt native discovery or start a turn. -/
inductive AntigravityTimeoutCheck where
  | omitted
  | nonNumber
  | finite (positive : Bool)
  | nonFinite
  | overflow
  deriving DecidableEq

inductive AntigravityTimeoutOutcome where
  | accepted
  | invalidArgument
  | arithmeticError
  deriving DecidableEq

def classifyAntigravityTimeout : AntigravityTimeoutCheck → AntigravityTimeoutOutcome
  | .omitted | .finite true => .accepted
  | .nonNumber | .finite false | .nonFinite | .overflow => .invalidArgument

theorem antigravity_timeout_acceptance_iff (check : AntigravityTimeoutCheck) :
    classifyAntigravityTimeout check = .accepted ↔ check = .omitted ∨ check = .finite true := by
  cases check with
  | finite positive => cases positive <;> decide
  | _ => decide

theorem antigravity_timeout_preserves_omission :
    classifyAntigravityTimeout .omitted = .accepted := rfl

theorem antigravity_timeout_preserves_positive_finite_conversion :
    classifyAntigravityTimeout (.finite true) = .accepted := rfl

theorem antigravity_timeout_rejects_nonpositive_finite_value :
    classifyAntigravityTimeout (.finite false) = .invalidArgument := rfl

theorem antigravity_timeout_rejects_nonfinite_value :
    classifyAntigravityTimeout .nonFinite = .invalidArgument := rfl

theorem antigravity_timeout_rejects_nonnumeric_value :
    classifyAntigravityTimeout .nonNumber = .invalidArgument := rfl

theorem antigravity_timeout_normalizes_overflow_to_invalid_argument :
    classifyAntigravityTimeout .overflow = .invalidArgument := rfl

theorem antigravity_timeout_validation_never_leaks_arithmetic_error (check : AntigravityTimeoutCheck) :
    classifyAntigravityTimeout check ≠ .arithmeticError := by
  cases check with
  | finite positive => cases positive <;> decide
  | _ => decide

/- The RPC decoder distinguishes an absent field, a JSON integer and every
   other representation. Rotation eligibility abstracts history and status. -/
inductive AntigravityDeclaredCount where
  | missing
  | integer (value : Int)
  | malformed

inductive AntigravityResumeOutcome where
  | resume
  | rotate
  | resumeFailed

def checkedAntigravityResumeCount (fallback : Option Nat) : AntigravityDeclaredCount → Option Nat
  | .missing => fallback
  | .integer value => if 0 ≤ value then some value.toNat else none
  | .malformed => none

def antigravityResumeMayRotate (eligible : Bool) (limit steps : Nat) : Bool :=
  eligible && decide (0 < limit ∧ limit ≤ steps)

def classifyAntigravityTrajectoryResume (declared : AntigravityDeclaredCount) (listLength : Nat)
    (eligible : Bool) (limit : Nat) : AntigravityResumeOutcome :=
  match checkedAntigravityResumeCount (some listLength) declared with
  | none => .resumeFailed
  | some steps => if antigravityResumeMayRotate eligible limit steps then .rotate else .resume

def classifyAntigravitySummaryResume (declared : AntigravityDeclaredCount)
    (eligible : Bool) (limit : Nat) : AntigravityResumeOutcome :=
  match checkedAntigravityResumeCount none declared with
  | none => .resumeFailed
  | some steps => if antigravityResumeMayRotate eligible limit steps then .rotate else .resumeFailed

theorem antigravity_malformed_trajectory_count_never_rotates (listLength limit : Nat) (eligible : Bool) :
    classifyAntigravityTrajectoryResume .malformed listLength eligible limit = .resumeFailed := rfl

theorem antigravity_malformed_summary_count_never_rotates (limit : Nat) (eligible : Bool) :
    classifyAntigravitySummaryResume .malformed eligible limit = .resumeFailed := rfl

theorem antigravity_negative_count_blocks_both_resume_reads (value : Int) (negative : value < 0)
    (listLength limit : Nat) (eligible : Bool) :
    classifyAntigravityTrajectoryResume (.integer value) listLength eligible limit = .resumeFailed ∧
      classifyAntigravitySummaryResume (.integer value) eligible limit = .resumeFailed := by
  have rejected : ¬ 0 ≤ value := by omega
  simp [classifyAntigravityTrajectoryResume, classifyAntigravitySummaryResume,
    checkedAntigravityResumeCount, rejected]

theorem antigravity_explicit_zero_count_ignores_nonempty_list (listLength : Nat) :
    classifyAntigravityTrajectoryResume (.integer 0) listLength true 1 = .resume := rfl

theorem antigravity_missing_trajectory_count_uses_step_list :
    classifyAntigravityTrajectoryResume .missing 3 true 3 = .rotate := rfl

theorem antigravity_missing_summary_count_never_rotates (limit : Nat) (eligible : Bool) :
    classifyAntigravitySummaryResume .missing eligible limit = .resumeFailed := rfl

theorem antigravity_valid_count_at_limit_rotates_on_both_reads :
    classifyAntigravityTrajectoryResume (.integer 3) 0 true 3 = .rotate ∧
      classifyAntigravitySummaryResume (.integer 3) true 3 = .rotate := ⟨rfl, rfl⟩

theorem antigravity_ineligible_rotation_preserves_only_trajectory_resume :
    classifyAntigravityTrajectoryResume (.integer 3) 0 false 3 = .resume ∧
      classifyAntigravitySummaryResume (.integer 3) false 3 = .resumeFailed := ⟨rfl, rfl⟩

theorem antigravity_summary_rotation_checks_threshold (declared : AntigravityDeclaredCount)
    (eligible : Bool) (limit : Nat)
    (rotated : classifyAntigravitySummaryResume declared eligible limit = .rotate) :
    ∃ steps, checkedAntigravityResumeCount none declared = some steps ∧
      eligible = true ∧ 0 < limit ∧ limit ≤ steps := by
  cases count : checkedAntigravityResumeCount none declared with
  | none => simp [classifyAntigravitySummaryResume, count] at rotated
  | some steps =>
    have allowed : eligible = true ∧ 0 < limit ∧ limit ≤ steps := by
      simpa [classifyAntigravitySummaryResume, count, antigravityResumeMayRotate] using rotated
    exact ⟨steps, rfl, allowed⟩

/- Before dispatch on an existing cascade, only a declared count can
   locate the input anchor. A rollover starts a separate anchor at zero. -/
def antigravityPreSendAnchor (idle : Bool) (declared : AntigravityDeclaredCount)
    (eligible : Bool) (limit : Nat) : Option Nat :=
  if idle then
    (checkedAntigravityResumeCount none declared).map fun steps =>
      if antigravityResumeMayRotate eligible limit steps then 0 else steps
  else none

theorem antigravity_malformed_count_cannot_emit_input_anchor (idle eligible : Bool) (limit : Nat) :
    antigravityPreSendAnchor idle .malformed eligible limit = none := by
  cases idle <;> rfl

theorem antigravity_missing_count_cannot_emit_input_anchor (idle eligible : Bool) (limit : Nat) :
    antigravityPreSendAnchor idle .missing eligible limit = none := by
  cases idle <;> rfl

theorem antigravity_negative_count_cannot_emit_input_anchor (idle eligible : Bool) (limit : Nat)
    (count : Int) (negative : count < 0) :
    antigravityPreSendAnchor idle (.integer count) eligible limit = none := by
  have rejected : ¬ 0 ≤ count := by omega
  simp [antigravityPreSendAnchor, checkedAntigravityResumeCount, rejected]

theorem antigravity_active_cascade_cannot_emit_input_anchor (declared : AntigravityDeclaredCount)
    (eligible : Bool) (limit : Nat) :
    antigravityPreSendAnchor false declared eligible limit = none := rfl

theorem antigravity_explicit_zero_is_valid_input_anchor :
    antigravityPreSendAnchor true (.integer 0) true 1 = some 0 := rfl

theorem antigravity_valid_count_below_limit_preserves_input_anchor :
    antigravityPreSendAnchor true (.integer 2) true 3 = some 2 := rfl

theorem antigravity_rollover_resets_admitted_input_anchor :
    antigravityPreSendAnchor true (.integer 3) true 3 = some 0 := rfl

theorem antigravity_input_anchor_requires_idle_and_valid_count (idle eligible : Bool)
    (declared : AntigravityDeclaredCount) (limit anchor : Nat)
    (emitted : antigravityPreSendAnchor idle declared eligible limit = some anchor) :
    idle = true ∧ (checkedAntigravityResumeCount none declared).isSome = true := by
  cases idle with
  | false => simp [antigravityPreSendAnchor] at emitted
  | true =>
    cases checked : checkedAntigravityResumeCount none declared with
    | none => simp [antigravityPreSendAnchor, checked] at emitted
    | some count => simp

/- A missing summary stepCount may use numTotalSteps. For a direct read,
   the alias is absent. Rejection hands the active turn to cancellation. -/
def checkedAntigravityPollCount (primary alias : AntigravityDeclaredCount) : Option Nat :=
  checkedAntigravityResumeCount (checkedAntigravityResumeCount none alias) primary

inductive AntigravityPollOutcome where
  | observe (count : Nat)
  | rejectAndCancel

def classifyAntigravityPollCount (primary alias : AntigravityDeclaredCount) : AntigravityPollOutcome :=
  match checkedAntigravityPollCount primary alias with
  | some count => .observe count
  | none => .rejectAndCancel

theorem antigravity_malformed_trajectory_poll_count_cancels :
    classifyAntigravityPollCount .malformed .missing = .rejectAndCancel := rfl

theorem antigravity_missing_trajectory_poll_count_cancels :
    classifyAntigravityPollCount .missing .missing = .rejectAndCancel := rfl

theorem antigravity_malformed_summary_poll_count_cannot_use_alias (alias : AntigravityDeclaredCount) :
    classifyAntigravityPollCount .malformed alias = .rejectAndCancel := rfl

theorem antigravity_negative_poll_count_cannot_use_alias (alias : AntigravityDeclaredCount)
    (count : Int) (negative : count < 0) :
    classifyAntigravityPollCount (.integer count) alias = .rejectAndCancel := by
  have rejected : ¬ 0 ≤ count := by omega
  simp [classifyAntigravityPollCount, checkedAntigravityPollCount,
    checkedAntigravityResumeCount, rejected]

theorem antigravity_missing_summary_poll_count_can_use_valid_alias :
    classifyAntigravityPollCount .missing (.integer 4) = .observe 4 := rfl

theorem antigravity_malformed_summary_alias_cancels :
    classifyAntigravityPollCount .missing .malformed = .rejectAndCancel := rfl

theorem antigravity_explicit_poll_zero_takes_precedence (alias : AntigravityDeclaredCount) :
    classifyAntigravityPollCount (.integer 0) alias = .observe 0 := rfl

theorem antigravity_valid_trajectory_poll_preserves_count :
    classifyAntigravityPollCount (.integer 3) .missing = .observe 3 := rfl

theorem antigravity_poll_observation_requires_checked_count (primary alias : AntigravityDeclaredCount)
    (count : Nat) (observed : classifyAntigravityPollCount primary alias = .observe count) :
    checkedAntigravityPollCount primary alias = some count := by
  cases checked : checkedAntigravityPollCount primary alias with
  | none => simp [classifyAntigravityPollCount, checked] at observed
  | some value => simpa [classifyAntigravityPollCount, checked] using observed

/- Cancellation is polled through a request already scoped to the target.
   Older replies may omit identity. Any declared identity must match. -/
inductive AntigravityCancelIdentity where
  | omitted
  | declared (cascadeId : String)
  | malformed

def antigravityCancelIdentityAllows (target : String) : AntigravityCancelIdentity → Bool
  | .omitted => true
  | .declared seen => seen == target
  | .malformed => false

def antigravityTrajectoryIdentityMatches (target : String)
    (top nested : AntigravityCancelIdentity) : Bool :=
  antigravityCancelIdentityAllows target top && antigravityCancelIdentityAllows target nested

def antigravityScopedTrajectoryIdle (idle : Bool) (target : String)
    (top nested : AntigravityCancelIdentity) : Bool :=
  idle && antigravityTrajectoryIdentityMatches target top nested

theorem antigravity_cancel_identity_acceptance_iff (target : String) (identity : AntigravityCancelIdentity) :
    antigravityCancelIdentityAllows target identity = true ↔
      identity = .omitted ∨ identity = .declared target := by
  cases identity <;> simp [antigravityCancelIdentityAllows]

theorem antigravity_cancel_ack_requires_idle_and_consistent_identity (idle : Bool) (target : String)
    (top nested : AntigravityCancelIdentity) :
    antigravityScopedTrajectoryIdle idle target top nested = true ↔
      idle = true ∧ (top = .omitted ∨ top = .declared target) ∧
        (nested = .omitted ∨ nested = .declared target) := by
  simp [antigravityScopedTrajectoryIdle, antigravityTrajectoryIdentityMatches,
    antigravity_cancel_identity_acceptance_iff]

theorem antigravity_matching_idle_identity_confirms_cancel (target : String) :
    antigravityScopedTrajectoryIdle true target (.declared target) (.declared target) = true := by
  simp [antigravityScopedTrajectoryIdle, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_status_only_idle_reply_can_confirm_cancel (target : String) :
    antigravityScopedTrajectoryIdle true target .omitted .omitted = true := rfl

theorem antigravity_active_status_never_confirms_cancel (target : String) (top nested : AntigravityCancelIdentity) :
    antigravityScopedTrajectoryIdle false target top nested = false := rfl

theorem antigravity_foreign_top_level_identity_cannot_confirm_cancel (target foreign : String)
    (different : foreign ≠ target) (nested : AntigravityCancelIdentity) :
    antigravityScopedTrajectoryIdle true target (.declared foreign) nested = false := by
  simp [antigravityScopedTrajectoryIdle, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_foreign_nested_identity_cannot_confirm_cancel (target foreign : String)
    (different : foreign ≠ target) (top : AntigravityCancelIdentity) :
    antigravityScopedTrajectoryIdle true target top (.declared foreign) = false := by
  simp [antigravityScopedTrajectoryIdle, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_malformed_trajectory_identity_cannot_confirm_cancel (target : String)
    (top : AntigravityCancelIdentity) :
    antigravityScopedTrajectoryIdle true target top .malformed = false := by
  simp [antigravityScopedTrajectoryIdle, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

/- A keyed summary remains decisive. A trajectory fetched for the target
   shares the same idle and identity check as cancellation confirmation. -/
inductive AntigravityIdleProbeFallback where
  | unavailable
  | trajectory (idle : Bool) (top nested : AntigravityCancelIdentity)

def antigravityIdleProbe (summaryIdle : Option Bool) (target : String)
    (fallback : AntigravityIdleProbeFallback) : Bool :=
  match summaryIdle with
  | some idle => idle
  | none =>
    match fallback with
    | .unavailable => false
    | .trajectory idle top nested => antigravityScopedTrajectoryIdle idle target top nested

theorem antigravity_idle_summary_is_decisive (target : String) (fallback : AntigravityIdleProbeFallback) :
    antigravityIdleProbe (some true) target fallback = true := rfl

theorem antigravity_running_summary_is_decisive (target : String) (fallback : AntigravityIdleProbeFallback) :
    antigravityIdleProbe (some false) target fallback = false := rfl

theorem antigravity_unavailable_idle_probe_is_not_idle (target : String) :
    antigravityIdleProbe none target .unavailable = false := rfl

theorem antigravity_status_only_fallback_can_report_idle (target : String) :
    antigravityIdleProbe none target (.trajectory true .omitted .omitted) = true := rfl

theorem antigravity_matching_trajectory_fallback_can_report_idle (target : String) :
    antigravityIdleProbe none target (.trajectory true (.declared target) (.declared target)) = true :=
  antigravity_matching_idle_identity_confirms_cancel target

theorem antigravity_foreign_top_level_fallback_is_not_idle (target foreign : String)
    (different : foreign ≠ target) (nested : AntigravityCancelIdentity) :
    antigravityIdleProbe none target (.trajectory true (.declared foreign) nested) = false :=
  antigravity_foreign_top_level_identity_cannot_confirm_cancel target foreign different nested

theorem antigravity_foreign_nested_fallback_is_not_idle (target foreign : String)
    (different : foreign ≠ target) (top : AntigravityCancelIdentity) :
    antigravityIdleProbe none target (.trajectory true top (.declared foreign)) = false :=
  antigravity_foreign_nested_identity_cannot_confirm_cancel target foreign different top

theorem antigravity_malformed_trajectory_fallback_is_not_idle (target : String)
    (top : AntigravityCancelIdentity) :
    antigravityIdleProbe none target (.trajectory true top .malformed) = false :=
  antigravity_malformed_trajectory_identity_cannot_confirm_cancel target top

theorem antigravity_idle_fallback_requires_status_and_identity (idle : Bool) (target : String)
    (top nested : AntigravityCancelIdentity) :
    antigravityIdleProbe none target (.trajectory idle top nested) = true ↔
      idle = true ∧ (top = .omitted ∨ top = .declared target) ∧
        (nested = .omitted ∨ nested = .declared target) :=
  antigravity_cancel_ack_requires_idle_and_consistent_identity idle target top nested

/- The caller looks up the target key. A declared identity independently
   confirms that key, while older entries may omit the identity field. -/
def checkedAntigravitySummaryIdle (key target : String) (identity : AntigravityCancelIdentity)
    (idle : Bool) : Option Bool :=
  if key == target && antigravityCancelIdentityAllows target identity then some idle else none

theorem antigravity_checked_summary_requires_key_and_identity (key target : String)
    (identity : AntigravityCancelIdentity) (idle : Bool) :
    (checkedAntigravitySummaryIdle key target identity idle).isSome = true ↔
      key = target ∧ (identity = .omitted ∨ identity = .declared target) := by
  have guard :
      (key == target && antigravityCancelIdentityAllows target identity) = true ↔
        key = target ∧ (identity = .omitted ∨ identity = .declared target) := by
    simp [antigravity_cancel_identity_acceptance_iff]
  rw [← guard]
  cases checked : key == target && antigravityCancelIdentityAllows target identity <;>
    simp [checkedAntigravitySummaryIdle, checked]

theorem antigravity_matching_summary_preserves_status (target : String) (idle : Bool) :
    checkedAntigravitySummaryIdle target target (.declared target) idle = some idle := by
  simp [checkedAntigravitySummaryIdle, antigravityCancelIdentityAllows]

theorem antigravity_omitted_summary_identity_preserves_status (target : String) (idle : Bool) :
    checkedAntigravitySummaryIdle target target .omitted idle = some idle := by
  simp [checkedAntigravitySummaryIdle, antigravityCancelIdentityAllows]

theorem antigravity_foreign_declared_summary_is_unavailable (target foreign : String)
    (different : foreign ≠ target) (idle : Bool) :
    checkedAntigravitySummaryIdle target target (.declared foreign) idle = none := by
  simp [checkedAntigravitySummaryIdle, antigravityCancelIdentityAllows, different]

theorem antigravity_malformed_summary_identity_is_unavailable (target : String) (idle : Bool) :
    checkedAntigravitySummaryIdle target target .malformed idle = none := by
  simp [checkedAntigravitySummaryIdle, antigravityCancelIdentityAllows]

theorem antigravity_foreign_summary_key_is_unavailable (key target : String)
    (different : key ≠ target) (identity : AntigravityCancelIdentity) (idle : Bool) :
    checkedAntigravitySummaryIdle key target identity idle = none := by
  simp [checkedAntigravitySummaryIdle, different]

theorem antigravity_foreign_summary_uses_readiness_fallback (target foreign : String)
    (different : foreign ≠ target) (idle : Bool) (fallback : AntigravityIdleProbeFallback) :
    antigravityIdleProbe (checkedAntigravitySummaryIdle target target (.declared foreign) idle)
      target fallback = antigravityIdleProbe none target fallback := by
  rw [antigravity_foreign_declared_summary_is_unavailable target foreign different idle]

theorem antigravity_valid_summary_stays_decisive (target : String) (idle : Bool)
    (fallback : AntigravityIdleProbeFallback) :
    antigravityIdleProbe (checkedAntigravitySummaryIdle target target (.declared target) idle)
      target fallback = idle := by
  simp [antigravityIdleProbe, antigravity_matching_summary_preserves_status]

/- Direct resume already requires a trajectory. Its identity gates both
   outcomes. Running status only rules out rotation. -/
def classifyAntigravityDirectResume (target : String) (top nested : AntigravityCancelIdentity)
    (declared : AntigravityDeclaredCount) (listLength limit : Nat) (hasHistory running : Bool) :
    AntigravityResumeOutcome :=
  if antigravityTrajectoryIdentityMatches target top nested then
    classifyAntigravityTrajectoryResume declared listLength (hasHistory && !running) limit
  else .resumeFailed

theorem antigravity_foreign_nested_identity_blocks_direct_resume (target foreign : String)
    (different : foreign ≠ target) (top : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount)
    (listLength limit : Nat) (hasHistory running : Bool) :
    classifyAntigravityDirectResume target top (.declared foreign) declared
      listLength limit hasHistory running = .resumeFailed := by
  simp [classifyAntigravityDirectResume, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_foreign_top_level_identity_blocks_direct_resume (target foreign : String)
    (different : foreign ≠ target) (nested : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount)
    (listLength limit : Nat) (hasHistory running : Bool) :
    classifyAntigravityDirectResume target (.declared foreign) nested declared
      listLength limit hasHistory running = .resumeFailed := by
  simp [classifyAntigravityDirectResume, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_malformed_nested_identity_blocks_direct_resume (target : String)
    (top : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount)
    (listLength limit : Nat) (hasHistory running : Bool) :
    classifyAntigravityDirectResume target top .malformed declared listLength limit hasHistory running = .resumeFailed := by
  simp [classifyAntigravityDirectResume, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_matching_running_identity_can_resume_at_the_limit (target : String) :
    classifyAntigravityDirectResume target .omitted (.declared target) (.integer 2) 0 2 true true = .resume := by
  simp [classifyAntigravityDirectResume, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows,
    classifyAntigravityTrajectoryResume, checkedAntigravityResumeCount, antigravityResumeMayRotate]

theorem antigravity_matching_idle_identity_can_rotate_at_the_limit (target : String) :
    classifyAntigravityDirectResume target .omitted (.declared target) (.integer 2) 0 2 true false = .rotate := by
  simp [classifyAntigravityDirectResume, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows,
    classifyAntigravityTrajectoryResume, checkedAntigravityResumeCount, antigravityResumeMayRotate]

theorem antigravity_omitted_identity_keeps_resume_list_fallback (target : String) :
    classifyAntigravityDirectResume target .omitted .omitted .missing 2 2 true false = .rotate := rfl

theorem antigravity_direct_resume_requires_compatible_identity (target : String)
    (top nested : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount)
    (listLength limit : Nat) (hasHistory running : Bool)
    (resumed : classifyAntigravityDirectResume target top nested declared listLength limit hasHistory running = .resume) :
    antigravityTrajectoryIdentityMatches target top nested = true := by
  cases checked : antigravityTrajectoryIdentityMatches target top nested with
  | false => simp [classifyAntigravityDirectResume, checked] at resumed
  | true => rfl

theorem antigravity_direct_rotation_requires_compatible_identity (target : String)
    (top nested : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount)
    (listLength limit : Nat) (hasHistory running : Bool)
    (rotated : classifyAntigravityDirectResume target top nested declared listLength limit hasHistory running = .rotate) :
    antigravityTrajectoryIdentityMatches target top nested = true := by
  cases checked : antigravityTrajectoryIdentityMatches target top nested with
  | false => simp [classifyAntigravityDirectResume, checked] at rotated
  | true => rfl

/- The pre-send identity check gates even a valid idle snapshot. Rollover
   and anchor selection are still governed by the checked count and status. -/
def antigravityScopedPreSendAnchor (target : String) (top nested : AntigravityCancelIdentity)
    (idle : Bool) (declared : AntigravityDeclaredCount) (eligible : Bool) (limit : Nat) : Option Nat :=
  if antigravityTrajectoryIdentityMatches target top nested then
    antigravityPreSendAnchor idle declared eligible limit
  else none

theorem antigravity_foreign_nested_pre_send_identity_blocks_anchor (target foreign : String)
    (different : foreign ≠ target) (top : AntigravityCancelIdentity)
    (idle eligible : Bool) (declared : AntigravityDeclaredCount) (limit : Nat) :
    antigravityScopedPreSendAnchor target top (.declared foreign) idle declared eligible limit = none := by
  simp [antigravityScopedPreSendAnchor, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_foreign_top_level_pre_send_identity_blocks_anchor (target foreign : String)
    (different : foreign ≠ target) (nested : AntigravityCancelIdentity)
    (idle eligible : Bool) (declared : AntigravityDeclaredCount) (limit : Nat) :
    antigravityScopedPreSendAnchor target (.declared foreign) nested idle declared eligible limit = none := by
  simp [antigravityScopedPreSendAnchor, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_malformed_pre_send_identity_blocks_anchor (target : String)
    (top : AntigravityCancelIdentity) (idle eligible : Bool) (declared : AntigravityDeclaredCount) (limit : Nat) :
    antigravityScopedPreSendAnchor target top .malformed idle declared eligible limit = none := by
  simp [antigravityScopedPreSendAnchor, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_legacy_pre_send_reply_keeps_zero_anchor (target : String) :
    antigravityScopedPreSendAnchor target .omitted .omitted true (.integer 0) true 2 = some 0 := rfl

theorem antigravity_matching_active_pre_send_reply_blocks_anchor (target : String)
    (declared : AntigravityDeclaredCount) (eligible : Bool) (limit : Nat) :
    antigravityScopedPreSendAnchor target .omitted (.declared target) false declared eligible limit = none := by
  simp [antigravityScopedPreSendAnchor, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, antigravityPreSendAnchor]

theorem antigravity_matching_pre_send_rollover_keeps_zero_anchor (target : String) :
    antigravityScopedPreSendAnchor target .omitted (.declared target) true (.integer 3) true 3 = some 0 := by
  simp [antigravityScopedPreSendAnchor, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, antigravity_rollover_resets_admitted_input_anchor]

theorem antigravity_scoped_pre_send_anchor_requires_identity (target : String)
    (top nested : AntigravityCancelIdentity) (idle eligible : Bool) (declared : AntigravityDeclaredCount)
    (limit anchor : Nat)
    (emitted : antigravityScopedPreSendAnchor target top nested idle declared eligible limit = some anchor) :
    antigravityTrajectoryIdentityMatches target top nested = true := by
  cases checked : antigravityTrajectoryIdentityMatches target top nested with
  | false => simp [antigravityScopedPreSendAnchor, checked] at emitted
  | true => rfl

theorem antigravity_matching_identity_preserves_pre_send_count_rules (target : String)
    (top nested : AntigravityCancelIdentity) (idle eligible : Bool) (declared : AntigravityDeclaredCount) (limit : Nat)
    (matched : antigravityTrajectoryIdentityMatches target top nested = true) :
    antigravityScopedPreSendAnchor target top nested idle declared eligible limit =
      antigravityPreSendAnchor idle declared eligible limit := by
  simp [antigravityScopedPreSendAnchor, matched]

/- A direct poll occurs after dispatch. Foreign identity blocks the count
   before it can drive reads or progress and enters the cancellation path. -/
def antigravityScopedPollCount (target : String) (top nested : AntigravityCancelIdentity)
    (declared : AntigravityDeclaredCount) : AntigravityPollOutcome :=
  if antigravityTrajectoryIdentityMatches target top nested then
    classifyAntigravityPollCount declared .missing
  else .rejectAndCancel

theorem antigravity_foreign_nested_poll_identity_cancels (target foreign : String)
    (different : foreign ≠ target) (top : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount) :
    antigravityScopedPollCount target top (.declared foreign) declared = .rejectAndCancel := by
  simp [antigravityScopedPollCount, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows, different]

theorem antigravity_foreign_top_level_poll_identity_cancels (target foreign : String)
    (different : foreign ≠ target) (nested : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount) :
    antigravityScopedPollCount target (.declared foreign) nested declared = .rejectAndCancel := by
  simp [antigravityScopedPollCount, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows, different]

theorem antigravity_malformed_poll_trajectory_identity_cancels (target : String)
    (top : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount) :
    antigravityScopedPollCount target top .malformed declared = .rejectAndCancel := by
  simp [antigravityScopedPollCount, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_matching_poll_identity_preserves_count (target : String) :
    antigravityScopedPollCount target .omitted (.declared target) (.integer 3) = .observe 3 := by
  simp [antigravityScopedPollCount, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, antigravity_valid_trajectory_poll_preserves_count]

theorem antigravity_omitted_poll_identity_preserves_count (target : String) :
    antigravityScopedPollCount target .omitted .omitted (.integer 3) = .observe 3 := rfl

theorem antigravity_matching_poll_identity_still_checks_count (target : String)
    (top nested : AntigravityCancelIdentity)
    (matched : antigravityTrajectoryIdentityMatches target top nested = true) :
    antigravityScopedPollCount target top nested .malformed = .rejectAndCancel := by
  simp [antigravityScopedPollCount, matched, antigravity_malformed_trajectory_poll_count_cancels]

theorem antigravity_poll_observation_requires_matching_identity (target : String)
    (top nested : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount) (count : Nat)
    (observed : antigravityScopedPollCount target top nested declared = .observe count) :
    antigravityTrajectoryIdentityMatches target top nested = true := by
  cases checked : antigravityTrajectoryIdentityMatches target top nested with
  | false => simp [antigravityScopedPollCount, checked] at observed
  | true => rfl

theorem antigravity_scoped_poll_observation_preserves_checked_count (target : String)
    (top nested : AntigravityCancelIdentity) (declared : AntigravityDeclaredCount) (count : Nat)
    (observed : antigravityScopedPollCount target top nested declared = .observe count) :
    checkedAntigravityPollCount declared .missing = some count := by
  have matched := antigravity_poll_observation_requires_matching_identity target top nested declared count observed
  apply antigravity_poll_observation_requires_checked_count declared .missing count
  simpa [antigravityScopedPollCount, matched] using observed

/- An active-turn read hands the caller a batch only after validating every
   page. This models reply identity and transport retry. Existing coverage
   checks still govern the decoded step indices. -/
inductive AntigravityStepPageOutcome where
  | accept
  | retry
  | rejectAndCancel

def antigravityStepPageBatch (target : String) :
    List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity)) → AntigravityStepPageOutcome
  | [] => .accept
  | none :: _ => .retry
  | some (top, nested) :: rest =>
    if antigravityTrajectoryIdentityMatches target top nested then
      antigravityStepPageBatch target rest
    else .rejectAndCancel

theorem antigravity_foreign_top_level_step_page_cancels (target foreign : String)
    (different : foreign ≠ target) (nested : AntigravityCancelIdentity) :
    antigravityStepPageBatch target [some (.declared foreign, nested)] = .rejectAndCancel := by
  simp [antigravityStepPageBatch, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows, different]

theorem antigravity_foreign_nested_step_page_cancels (target foreign : String)
    (different : foreign ≠ target) (top : AntigravityCancelIdentity) :
    antigravityStepPageBatch target [some (top, .declared foreign)] = .rejectAndCancel := by
  simp [antigravityStepPageBatch, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows, different]

theorem antigravity_malformed_step_page_cancels (target : String)
    (otherIdentity : AntigravityCancelIdentity) :
    antigravityStepPageBatch target [some (.malformed, otherIdentity)] = .rejectAndCancel ∧
    antigravityStepPageBatch target [some (otherIdentity, .malformed)] = .rejectAndCancel := by
  simp [antigravityStepPageBatch, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_matching_step_pages_are_accepted (target : String) :
    antigravityStepPageBatch target [some (.declared target, .omitted), some (.omitted, .declared target)] = .accept := by
  simp [antigravityStepPageBatch, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_legacy_step_pages_are_accepted (target : String) :
    antigravityStepPageBatch target [some (.omitted, .omitted), some (.omitted, .omitted)] = .accept := rfl

theorem antigravity_late_foreign_step_page_discards_partial_read (target foreign : String)
    (different : foreign ≠ target) :
    antigravityStepPageBatch target [some (.declared target, .omitted), some (.declared foreign, .omitted)] =
      .rejectAndCancel := by
  simp [antigravityStepPageBatch, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows, different]

theorem antigravity_late_transient_step_page_retries (target : String) :
    antigravityStepPageBatch target [some (.declared target, .omitted), none] = .retry := by
  simp [antigravityStepPageBatch, antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_step_batch_acceptance_requires_all_page_identities (target : String)
    (pages : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity)))
    (accepted : antigravityStepPageBatch target pages = .accept) :
    ∀ page ∈ pages, ∃ top nested,
      page = some (top, nested) ∧ antigravityTrajectoryIdentityMatches target top nested = true := by
  induction pages with
  | nil => simp
  | cons first rest ih =>
    cases first with
    | none => simp [antigravityStepPageBatch] at accepted
    | some identities =>
      obtain ⟨top, nested⟩ := identities
      cases matched : antigravityTrajectoryIdentityMatches target top nested with
      | false => simp [antigravityStepPageBatch, matched] at accepted
      | true =>
        have tailAccepted : antigravityStepPageBatch target rest = .accept := by
          simpa [antigravityStepPageBatch, matched] using accepted
        intro page member
        rcases List.mem_cons.mp member with firstPage | laterPage
        · exact ⟨top, nested, firstPage, matched⟩
        · exact ih tailAccepted page laterPage

/- The reader checks the envelope before handing its steps to either the
   pagination decoder or a direct confirmation read. The remaining proof
   rules, including stable rereads and native anchors, are represented by verified. -/
def antigravityReadOnlyStepProof (target : String)
    (initial confirmation : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity)))
    (verified : Bool) : Bool :=
  match antigravityStepPageBatch target (initial ++ confirmation) with
  | .accept => verified
  | .retry | .rejectAndCancel => false

theorem antigravity_read_only_foreign_first_page_withholds_proof (target foreign : String)
    (different : foreign ≠ target)
    (remaining : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity))) :
    antigravityReadOnlyStepProof target [some (.declared foreign, .omitted)] remaining true = false := by
  simp [antigravityReadOnlyStepProof, antigravityStepPageBatch, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_read_only_foreign_confirmation_withholds_proof (target foreign : String)
    (different : foreign ≠ target) :
    antigravityReadOnlyStepProof target [some (.declared target, .omitted)]
      [some (.omitted, .declared foreign)] true = false := by
  simp [antigravityReadOnlyStepProof, antigravityStepPageBatch, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_read_only_malformed_confirmation_withholds_proof (target : String) :
    antigravityReadOnlyStepProof target [some (.omitted, .omitted)]
      [some (.malformed, .omitted)] true = false := rfl

theorem antigravity_read_only_unavailable_confirmation_withholds_proof (target : String) :
    antigravityReadOnlyStepProof target [some (.omitted, .omitted)] [none] true = false := rfl

theorem antigravity_read_only_legacy_pages_preserve_proof (target : String) :
    antigravityReadOnlyStepProof target [some (.omitted, .omitted)] [some (.omitted, .omitted)] true = true := rfl

theorem antigravity_read_only_matching_pages_preserve_proof (target : String) :
    antigravityReadOnlyStepProof target [some (.declared target, .omitted)]
      [some (.omitted, .declared target)] true = true := by
  simp [antigravityReadOnlyStepProof, antigravityStepPageBatch, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows]

theorem antigravity_read_only_proof_requires_other_evidence (target : String)
    (initial confirmation : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity))) :
    antigravityReadOnlyStepProof target initial confirmation false = false := by
  cases pages : antigravityStepPageBatch target (initial ++ confirmation) <;>
    simp [antigravityReadOnlyStepProof, pages]

theorem antigravity_read_only_proof_requires_all_page_identities (target : String)
    (initial confirmation : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity)))
    (verified : Bool) (emitted : antigravityReadOnlyStepProof target initial confirmation verified = true) :
    ∀ page ∈ initial ++ confirmation, ∃ top nested,
      page = some (top, nested) ∧ antigravityTrajectoryIdentityMatches target top nested = true := by
  cases pages : antigravityStepPageBatch target (initial ++ confirmation) with
  | accept => exact antigravity_step_batch_acceptance_requires_all_page_identities target _ pages
  | retry => simp [antigravityReadOnlyStepProof, pages] at emitted
  | rejectAndCancel => simp [antigravityReadOnlyStepProof, pages] at emitted

/- Both independent readers check each page before decoding it. The remaining
   predicates include coverage and stable snapshots; retry input also matches
   the original text. An earlier retained report proof is outside this fresh read. -/
inductive AntigravityIndependentStepEvidence where
  | failedReport
  | retryInput

def antigravityIndependentStepObservation (kind : AntigravityIndependentStepEvidence) (target : String)
    (pages : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity)))
    (verified : Bool) : Option AntigravityIndependentStepEvidence :=
  if antigravityReadOnlyStepProof target pages [] verified then some kind else none

theorem antigravity_foreign_step_page_withholds_failed_report (target foreign : String)
    (different : foreign ≠ target) :
    antigravityIndependentStepObservation .failedReport target
      [some (.declared foreign, .omitted)] true = none := by
  simp [antigravityIndependentStepObservation, antigravity_read_only_foreign_first_page_withholds_proof, different]

theorem antigravity_later_foreign_step_page_withholds_retry_input (target foreign : String)
    (different : foreign ≠ target) :
    antigravityIndependentStepObservation .retryInput target
      [some (.declared target, .omitted), some (.omitted, .declared foreign)] true = none := by
  simp [antigravityIndependentStepObservation, antigravityReadOnlyStepProof, antigravityStepPageBatch,
    antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows, different]

theorem antigravity_independent_malformed_step_page_withholds_evidence
    (kind : AntigravityIndependentStepEvidence) (target : String) :
    antigravityIndependentStepObservation kind target
      [some (.omitted, .omitted), some (.malformed, .omitted)] true = none := rfl

theorem antigravity_independent_unavailable_step_page_withholds_evidence
    (kind : AntigravityIndependentStepEvidence) (target : String) :
    antigravityIndependentStepObservation kind target [some (.omitted, .omitted), none] true = none := rfl

theorem antigravity_independent_legacy_step_pages_preserve_evidence
    (kind : AntigravityIndependentStepEvidence) (target : String) :
    antigravityIndependentStepObservation kind target
      [some (.omitted, .omitted), some (.omitted, .omitted)] true = some kind := rfl

theorem antigravity_independent_matching_step_pages_preserve_evidence
    (kind : AntigravityIndependentStepEvidence) (target : String) :
    antigravityIndependentStepObservation kind target
      [some (.declared target, .omitted), some (.omitted, .declared target)] true = some kind := by
  simp [antigravityIndependentStepObservation, antigravityReadOnlyStepProof, antigravityStepPageBatch,
    antigravityTrajectoryIdentityMatches, antigravityCancelIdentityAllows]

theorem antigravity_independent_step_observation_requires_other_evidence
    (kind : AntigravityIndependentStepEvidence) (target : String)
    (pages : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity))) :
    antigravityIndependentStepObservation kind target pages false = none := by
  simp [antigravityIndependentStepObservation, antigravity_read_only_proof_requires_other_evidence]

theorem antigravity_independent_step_observation_requires_all_page_identities
    (kind emittedKind : AntigravityIndependentStepEvidence) (target : String)
    (pages : List (Option (AntigravityCancelIdentity × AntigravityCancelIdentity)))
    (verified : Bool) (emitted : antigravityIndependentStepObservation kind target pages verified = some emittedKind) :
    ∀ page ∈ pages, ∃ top nested,
      page = some (top, nested) ∧ antigravityTrajectoryIdentityMatches target top nested = true := by
  cases checked : antigravityReadOnlyStepProof target pages [] verified with
  | false => simp [antigravityIndependentStepObservation, checked] at emitted
  | true => simpa using antigravity_read_only_proof_requires_all_page_identities target pages [] verified checked

/- Evidence readers that already bind a snapshot through its nested ID require
   that declaration alongside any optional top-level ID. The standalone
   status probe also accepts a scoped legacy reply with no declaration. -/
def antigravityRequiredSnapshotIdentity (target : String) (top nested : AntigravityCancelIdentity) : Bool :=
  match nested with
  | .declared _ => antigravityTrajectoryIdentityMatches target top nested
  | _ => false

def antigravityScopedSnapshotPair (target : String) (beforeTop beforeNested afterTop afterNested :
    AntigravityCancelIdentity) (otherChecks : Bool) : Bool :=
  antigravityRequiredSnapshotIdentity target beforeTop beforeNested &&
    antigravityRequiredSnapshotIdentity target afterTop afterNested && otherChecks

def antigravityFailureSnapshotAllowsCapacity (target : String) (top nested : AntigravityCancelIdentity)
    (idle : Bool) : Bool :=
  idle && antigravityTrajectoryIdentityMatches target top nested

theorem antigravity_foreign_initial_snapshot_has_no_evidence (target foreign : String)
    (different : foreign ≠ target) (afterTop afterNested : AntigravityCancelIdentity) (otherChecks : Bool) :
    antigravityScopedSnapshotPair target (.declared foreign) (.declared target) afterTop afterNested otherChecks =
      false := by
  simp [antigravityScopedSnapshotPair, antigravityRequiredSnapshotIdentity, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_foreign_final_snapshot_has_no_evidence (target foreign : String)
    (different : foreign ≠ target) (beforeTop beforeNested : AntigravityCancelIdentity) (otherChecks : Bool) :
    antigravityScopedSnapshotPair target beforeTop beforeNested (.declared foreign) (.declared target) otherChecks =
      false := by
  simp [antigravityScopedSnapshotPair, antigravityRequiredSnapshotIdentity, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows, different]

theorem antigravity_null_final_snapshot_has_no_evidence (target : String)
    (beforeTop beforeNested : AntigravityCancelIdentity) (otherChecks : Bool) :
    antigravityScopedSnapshotPair target beforeTop beforeNested .malformed (.declared target) otherChecks =
      false := by
  simp [antigravityScopedSnapshotPair, antigravityRequiredSnapshotIdentity, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows]

theorem antigravity_top_level_match_cannot_replace_required_nested_identity (target : String) :
    antigravityRequiredSnapshotIdentity target (.declared target) .omitted = false := rfl

theorem antigravity_compatible_snapshots_preserve_other_checks (target : String) (otherChecks : Bool) :
    antigravityScopedSnapshotPair target .omitted (.declared target) (.declared target) (.declared target)
      otherChecks = otherChecks := by
  simp [antigravityScopedSnapshotPair, antigravityRequiredSnapshotIdentity, antigravityTrajectoryIdentityMatches,
    antigravityCancelIdentityAllows]

theorem antigravity_snapshot_evidence_requires_both_boundaries (target : String)
    (beforeTop beforeNested afterTop afterNested : AntigravityCancelIdentity) (otherChecks : Bool)
    (accepted : antigravityScopedSnapshotPair target beforeTop beforeNested afterTop afterNested otherChecks = true) :
    (antigravityRequiredSnapshotIdentity target beforeTop beforeNested = true ∧
      antigravityRequiredSnapshotIdentity target afterTop afterNested = true) ∧ otherChecks = true := by
  simpa [antigravityScopedSnapshotPair, Bool.and_eq_true] using accepted

theorem antigravity_legacy_failure_snapshot_can_read_capacity (target : String) :
    antigravityFailureSnapshotAllowsCapacity target .omitted .omitted true = true := rfl

theorem antigravity_incompatible_failure_snapshot_cannot_read_capacity (target : String)
    (top nested : AntigravityCancelIdentity) (idle : Bool)
    (conflict : antigravityTrajectoryIdentityMatches target top nested = false) :
    antigravityFailureSnapshotAllowsCapacity target top nested idle = false := by
  simp [antigravityFailureSnapshotAllowsCapacity, conflict]

theorem antigravity_running_failure_snapshot_cannot_read_capacity (target : String)
    (top nested : AntigravityCancelIdentity) :
    antigravityFailureSnapshotAllowsCapacity target top nested false = false := rfl

/- This models explicit nonblank planner answers in inline steps. Omitted
   inline steps follow the existing legacy observation. The request builder
   still enforces timeout, quota and the original retry limit. -/
inductive AntigravityTimeoutInlineStep where
  | nonFinal
  | toolProgress
  | plannerAnswer
  | modifiedPlannerAnswer

def antigravityTimeoutInlineShowsFinal : List AntigravityTimeoutInlineStep → Bool
  | [] => false
  | .plannerAnswer :: _ => true
  | .modifiedPlannerAnswer :: _ => true
  | _ :: rest => antigravityTimeoutInlineShowsFinal rest

def antigravityTimeoutCapacityAllowed (target : String) (top nested : AntigravityCancelIdentity)
    (idle : Bool) (inlineSteps : List AntigravityTimeoutInlineStep) : Bool :=
  antigravityFailureSnapshotAllowsCapacity target top nested idle && !antigravityTimeoutInlineShowsFinal inlineSteps

def antigravityTimeoutRetryAllowed (observation nativeTimeout quotaAvailable alreadyRetried : Bool) : Bool :=
  observation && nativeTimeout && quotaAvailable && !alreadyRetried

theorem antigravity_timeout_final_answer_suppresses_capacity (target : String)
    (top nested : AntigravityCancelIdentity) (idle : Bool) (rest : List AntigravityTimeoutInlineStep) :
    antigravityTimeoutCapacityAllowed target top nested idle (.plannerAnswer :: rest) = false := by
  simp [antigravityTimeoutCapacityAllowed, antigravityTimeoutInlineShowsFinal]

theorem antigravity_timeout_modified_answer_suppresses_capacity (target : String)
    (top nested : AntigravityCancelIdentity) (idle : Bool) (rest : List AntigravityTimeoutInlineStep) :
    antigravityTimeoutCapacityAllowed target top nested idle (.nonFinal :: .modifiedPlannerAnswer :: rest) =
      false := by
  simp [antigravityTimeoutCapacityAllowed, antigravityTimeoutInlineShowsFinal]

theorem antigravity_timeout_tool_progress_preserves_observation (target : String)
    (top nested : AntigravityCancelIdentity) (idle : Bool) :
    antigravityTimeoutCapacityAllowed target top nested idle [.nonFinal, .toolProgress] =
      antigravityFailureSnapshotAllowsCapacity target top nested idle := by
  simp [antigravityTimeoutCapacityAllowed, antigravityTimeoutInlineShowsFinal]

theorem antigravity_timeout_status_only_legacy_retry_is_available (target : String) :
    antigravityTimeoutRetryAllowed (antigravityTimeoutCapacityAllowed target .omitted .omitted true [])
      true true false = true := rfl

theorem antigravity_timeout_final_evidence_suppresses_retry (target : String)
    (top nested : AntigravityCancelIdentity) (idle : Bool) (inlineSteps : List AntigravityTimeoutInlineStep)
    (shown : antigravityTimeoutInlineShowsFinal inlineSteps = true) :
    antigravityTimeoutRetryAllowed (antigravityTimeoutCapacityAllowed target top nested idle inlineSteps)
      true true false = false := by
  simp [antigravityTimeoutRetryAllowed, antigravityTimeoutCapacityAllowed, shown]

theorem antigravity_timeout_observation_requires_compatible_idle_snapshot (target : String)
    (top nested : AntigravityCancelIdentity) (idle : Bool) (inlineSteps : List AntigravityTimeoutInlineStep)
    (allowed : antigravityTimeoutCapacityAllowed target top nested idle inlineSteps = true) :
    antigravityFailureSnapshotAllowsCapacity target top nested idle = true := by
  exact (Bool.and_eq_true_iff.mp allowed).1

theorem antigravity_timeout_retry_rechecks_timeout_and_quota (observation nativeTimeout quotaAvailable : Bool)
    (allowed : antigravityTimeoutRetryAllowed observation nativeTimeout quotaAvailable false = true) :
    nativeTimeout = true ∧ quotaAvailable = true := by
  simp [antigravityTimeoutRetryAllowed] at allowed
  exact ⟨allowed.1.2, allowed.2⟩

theorem antigravity_timeout_already_retried_cannot_retry (observation nativeTimeout quotaAvailable : Bool) :
    antigravityTimeoutRetryAllowed observation nativeTimeout quotaAvailable true = false := by
  simp [antigravityTimeoutRetryAllowed]

/- Missing page evidence includes timeouts, malformed or foreign pages and
   incomplete index coverage. Snapshot confirmation binds idle, identity and
   count; confirmed inline data can independently show a final answer. -/
def antigravityTimeoutPagedCapacityAllowed (initial : Bool) (total : Nat) (inlineCovered : Bool)
    (pages : Option (List AntigravityTimeoutInlineStep)) (sameSnapshot : Bool)
    (confirmedInline : List AntigravityTimeoutInlineStep) : Bool :=
  initial && (if total != 0 && !inlineCovered then
    match pages with
    | none => false
    | some steps => !antigravityTimeoutInlineShowsFinal steps && sameSnapshot &&
        !antigravityTimeoutInlineShowsFinal confirmedInline
  else true)

theorem antigravity_timeout_legacy_without_paging_preserves_inline_guard (initial : Bool) :
    antigravityTimeoutPagedCapacityAllowed initial 0 false none false [] = initial := by
  simp [antigravityTimeoutPagedCapacityAllowed]

theorem antigravity_timeout_verified_inline_coverage_does_not_require_pages (initial : Bool) (total : Nat) :
    antigravityTimeoutPagedCapacityAllowed initial total true none false [] = initial := by
  simp [antigravityTimeoutPagedCapacityAllowed]

theorem antigravity_timeout_unavailable_required_pages_withhold_capacity (initial : Bool) (additionalSteps : Nat) :
    antigravityTimeoutPagedCapacityAllowed initial (additionalSteps + 1) false none true [] = false := by
  simp [antigravityTimeoutPagedCapacityAllowed]

theorem antigravity_timeout_paged_final_answer_withholds_capacity (initial sameSnapshot : Bool)
    (additionalSteps : Nat) (rest : List AntigravityTimeoutInlineStep) :
    antigravityTimeoutPagedCapacityAllowed initial (additionalSteps + 1) false
      (some (.plannerAnswer :: rest)) sameSnapshot [] = false := by
  simp [antigravityTimeoutPagedCapacityAllowed, antigravityTimeoutInlineShowsFinal]

theorem antigravity_timeout_paged_modified_answer_withholds_capacity (initial sameSnapshot : Bool)
    (additionalSteps : Nat) (rest : List AntigravityTimeoutInlineStep) :
    antigravityTimeoutPagedCapacityAllowed initial (additionalSteps + 1) false
      (some (.nonFinal :: .modifiedPlannerAnswer :: rest)) sameSnapshot [] = false := by
  simp [antigravityTimeoutPagedCapacityAllowed, antigravityTimeoutInlineShowsFinal]

theorem antigravity_timeout_changed_snapshot_withholds_capacity (initial : Bool) (additionalSteps : Nat)
    (steps : List AntigravityTimeoutInlineStep) :
    antigravityTimeoutPagedCapacityAllowed initial (additionalSteps + 1) false (some steps) false [] = false := by
  simp [antigravityTimeoutPagedCapacityAllowed]

theorem antigravity_timeout_late_final_answer_withholds_capacity (initial : Bool) (additionalSteps : Nat)
    (steps : List AntigravityTimeoutInlineStep) :
    antigravityTimeoutPagedCapacityAllowed initial (additionalSteps + 1) false
      (some steps) true [.plannerAnswer] = false := by
  simp [antigravityTimeoutPagedCapacityAllowed, antigravityTimeoutInlineShowsFinal]

theorem antigravity_timeout_valid_paged_evidence_preserves_inline_guard (initial : Bool) (additionalSteps : Nat) :
    antigravityTimeoutPagedCapacityAllowed initial (additionalSteps + 1) false
      (some [.nonFinal, .toolProgress]) true [] = initial := by
  simp [antigravityTimeoutPagedCapacityAllowed, antigravityTimeoutInlineShowsFinal]

theorem antigravity_timeout_paged_retry_requires_complete_confirmed_evidence
    (initial sameSnapshot : Bool) (additionalSteps : Nat)
    (pages : Option (List AntigravityTimeoutInlineStep)) (confirmedInline : List AntigravityTimeoutInlineStep)
    (accepted : antigravityTimeoutRetryAllowed
      (antigravityTimeoutPagedCapacityAllowed initial (additionalSteps + 1) false pages sameSnapshot confirmedInline)
      true true false = true) :
    ∃ steps, pages = some steps ∧ antigravityTimeoutInlineShowsFinal steps = false ∧
      sameSnapshot = true ∧ antigravityTimeoutInlineShowsFinal confirmedInline = false := by
  cases pages with
  | none => simp [antigravityTimeoutRetryAllowed, antigravityTimeoutPagedCapacityAllowed] at accepted
  | some steps =>
    simp [antigravityTimeoutRetryAllowed, antigravityTimeoutPagedCapacityAllowed] at accepted
    exact ⟨steps, rfl, accepted.2.1.1, accepted.2.1.2, accepted.2.2⟩

/- The second read applies the same scoped inline or paged checks as the
   first. An eligible read is idle and contains no final or running step;
   its declared count must still match the one observed before quota. -/
inductive AntigravityTimeoutRecheckedEvidence where
  | unavailable
  | active
  | answered
  | eligible (count : Option Nat)

def antigravityTimeoutRetryAfterQuota (before nativeTimeout quotaAvailable alreadyRetried : Bool)
    (beforeCount : Option Nat) (after : AntigravityTimeoutRecheckedEvidence) : Bool :=
  match after with
  | .eligible afterCount =>
    antigravityTimeoutRetryAllowed before nativeTimeout quotaAvailable alreadyRetried && (beforeCount == afterCount)
  | _ => false

theorem antigravity_timeout_answer_during_quota_blocks_retry (beforeCount : Option Nat) :
    antigravityTimeoutRetryAfterQuota true true true false beforeCount .answered = false := rfl

theorem antigravity_timeout_activity_during_quota_blocks_retry (beforeCount : Option Nat) :
    antigravityTimeoutRetryAfterQuota true true true false beforeCount .active = false := rfl

theorem antigravity_timeout_missing_post_quota_evidence_blocks_retry (beforeCount : Option Nat) :
    antigravityTimeoutRetryAfterQuota true true true false beforeCount .unavailable = false := rfl

theorem antigravity_timeout_count_change_during_quota_blocks_retry (beforeCount afterCount : Nat)
    (different : beforeCount ≠ afterCount) :
    antigravityTimeoutRetryAfterQuota true true true false (some beforeCount) (.eligible (some afterCount)) =
      false := by
  simp [antigravityTimeoutRetryAfterQuota, antigravityTimeoutRetryAllowed, different]

theorem antigravity_timeout_count_omission_cannot_replace_declared_count (beforeCount : Nat) :
    antigravityTimeoutRetryAfterQuota true true true false (some beforeCount) (.eligible none) = false := rfl

theorem antigravity_timeout_unchanged_legacy_status_can_retry :
    antigravityTimeoutRetryAfterQuota true true true false none (.eligible none) = true := rfl

theorem antigravity_timeout_stable_declared_count_can_retry (count : Nat) :
    antigravityTimeoutRetryAfterQuota true true true false (some count) (.eligible (some count)) = true := by
  simp [antigravityTimeoutRetryAfterQuota, antigravityTimeoutRetryAllowed]

theorem antigravity_timeout_missing_quota_still_blocks_retry (count : Option Nat) :
    antigravityTimeoutRetryAfterQuota true true false false count (.eligible count) = false := by
  simp [antigravityTimeoutRetryAfterQuota, antigravityTimeoutRetryAllowed]

theorem antigravity_timeout_recheck_preserves_retry_limit (count : Option Nat) :
    antigravityTimeoutRetryAfterQuota true true true true count (.eligible count) = false := by
  simp [antigravityTimeoutRetryAfterQuota, antigravityTimeoutRetryAllowed]

theorem antigravity_timeout_retry_requires_matching_post_quota_evidence
    (before nativeTimeout quotaAvailable alreadyRetried : Bool) (beforeCount : Option Nat)
    (after : AntigravityTimeoutRecheckedEvidence)
    (allowed : antigravityTimeoutRetryAfterQuota before nativeTimeout quotaAvailable alreadyRetried beforeCount after =
      true) :
    after = .eligible beforeCount ∧ antigravityTimeoutRetryAllowed before nativeTimeout quotaAvailable alreadyRetried =
      true := by
  cases after with
  | unavailable | active | answered => simp [antigravityTimeoutRetryAfterQuota] at allowed
  | eligible afterCount =>
    simp [antigravityTimeoutRetryAfterQuota] at allowed
    exact ⟨congrArg AntigravityTimeoutRecheckedEvidence.eligible allowed.2.symm, allowed.1⟩

/- The categories represent native fields after decoding and trimming.
   This decides evidence of a final answer; visible rendering is separate. -/
inductive AntigravityReportAnswerField where
  | absent
  | empty
  | whitespace
  | truthyMalformed
  | nonblank

def antigravityReportAnswerIsNonblank : AntigravityReportAnswerField → Bool
  | .nonblank => true
  | _ => false

def antigravityLegacySelectedAnswer (original modified : AntigravityReportAnswerField) :
    AntigravityReportAnswerField :=
  match modified with
  | .absent | .empty => original
  | _ => modified

def antigravityPlannerHasFinalEvidence (toolProgress : Bool)
    (original modified : AntigravityReportAnswerField) : Bool :=
  !toolProgress && (antigravityReportAnswerIsNonblank original || antigravityReportAnswerIsNonblank modified)

theorem antigravity_whitespace_modification_preserves_original_final_evidence :
    antigravityPlannerHasFinalEvidence false .nonblank .whitespace = true := rfl

theorem antigravity_malformed_modification_preserves_original_final_evidence :
    antigravityPlannerHasFinalEvidence false .nonblank .truthyMalformed = true := rfl

theorem antigravity_valid_modified_answer_alone_is_final_evidence :
    antigravityPlannerHasFinalEvidence false .absent .nonblank = true := rfl

theorem antigravity_tool_progress_cannot_be_final_evidence (original modified : AntigravityReportAnswerField) :
    antigravityPlannerHasFinalEvidence true original modified = false := rfl

theorem antigravity_two_unusable_answer_fields_are_not_final (toolProgress : Bool)
    (original modified : AntigravityReportAnswerField)
    (originalUnusable : antigravityReportAnswerIsNonblank original = false)
    (modifiedUnusable : antigravityReportAnswerIsNonblank modified = false) :
    antigravityPlannerHasFinalEvidence toolProgress original modified = false := by
  simp [antigravityPlannerHasFinalEvidence, originalUnusable, modifiedUnusable]

theorem antigravity_final_evidence_requires_usable_text_without_tools (toolProgress : Bool)
    (original modified : AntigravityReportAnswerField) :
    antigravityPlannerHasFinalEvidence toolProgress original modified = true ↔
      toolProgress = false ∧ (antigravityReportAnswerIsNonblank original = true ∨
        antigravityReportAnswerIsNonblank modified = true) := by
  simp [antigravityPlannerHasFinalEvidence]

theorem antigravity_legacy_whitespace_masks_original_counterexample :
    antigravityReportAnswerIsNonblank (antigravityLegacySelectedAnswer .nonblank .whitespace) = false ∧
      antigravityPlannerHasFinalEvidence false .nonblank .whitespace = true := by
  constructor <;> rfl

theorem antigravity_legacy_malformed_modification_masks_original_counterexample :
    antigravityReportAnswerIsNonblank (antigravityLegacySelectedAnswer .nonblank .truthyMalformed) = false ∧
      antigravityPlannerHasFinalEvidence false .nonblank .truthyMalformed = true := by
  constructor <;> rfl

/- Missing and null fields represent optional text, while an explicitly
   malformed value invalidates the reply. The terminal model treats the
   provider's remaining completion checks as a supplied Boolean. -/
inductive AntigravityVisibleField where
  | omitted
  | null
  | text (value : String)
  | malformed

inductive AntigravityVisiblePlanner where
  | absent
  | nonObject
  | fields (original modified : AntigravityVisibleField)

def antigravityVisibleFieldText : AntigravityVisibleField → Option String
  | .omitted | .null => some ""
  | .text value => some value
  | .malformed => none

def antigravityVisiblePlannerText : AntigravityVisiblePlanner → Option String
  | .absent => some ""
  | .nonObject => none
  | .fields original modified => do
      let originalText ← antigravityVisibleFieldText original
      let modifiedText ← antigravityVisibleFieldText modified
      pure (if modifiedText.isEmpty then originalText else modifiedText)

def antigravityVisibleMayStream (planner : AntigravityVisiblePlanner) : Bool :=
  match antigravityVisiblePlannerText planner with
  | none => false
  | some text => !text.isEmpty

def antigravityVisibleMayComplete (planner : AntigravityVisiblePlanner) (normalStop : Bool) : Bool :=
  normalStop && antigravityVisibleMayStream planner

theorem antigravity_malformed_original_blocks_visible_events (modified : AntigravityVisibleField) :
    antigravityVisibleMayStream (.fields .malformed modified) = false ∧
      antigravityVisibleMayComplete (.fields .malformed modified) true = false := by
  constructor <;> rfl

theorem antigravity_malformed_modification_blocks_visible_events (original : AntigravityVisibleField) :
    antigravityVisibleMayStream (.fields original .malformed) = false ∧
      antigravityVisibleMayComplete (.fields original .malformed) true = false := by
  cases original <;> constructor <;> rfl

theorem antigravity_nonobject_planner_blocks_visible_events :
    antigravityVisibleMayStream .nonObject = false ∧
      antigravityVisibleMayComplete .nonObject true = false := by
  constructor <;> rfl

theorem antigravity_null_modification_selects_original_text (original : String) :
    antigravityVisiblePlannerText (.fields (.text original) .null) = some original := rfl

theorem antigravity_empty_modification_selects_original_text (original : String) :
    antigravityVisiblePlannerText (.fields (.text original) (.text "")) = some original := rfl

theorem antigravity_nonempty_valid_modification_takes_precedence (original modified : String)
    (nonempty : modified ≠ "") :
    antigravityVisiblePlannerText (.fields (.text original) (.text modified)) = some modified := by
  simp [antigravityVisiblePlannerText, antigravityVisibleFieldText, nonempty]

theorem antigravity_missing_planner_text_does_not_stream :
    antigravityVisibleMayStream (.fields .omitted .null) = false ∧
      antigravityVisibleMayStream .absent = false := by
  constructor <;> rfl

theorem antigravity_visible_text_does_not_override_terminal_checks (planner : AntigravityVisiblePlanner) :
    antigravityVisibleMayComplete planner false = false := rfl

def antigravityActivePlannerMayStream (cancelled : Bool) (planner : AntigravityVisiblePlanner) : Bool :=
  !cancelled && antigravityVisibleMayStream planner

theorem antigravity_cancelled_step_cannot_emit_visible_text (planner : AntigravityVisiblePlanner) :
    antigravityActivePlannerMayStream true planner = false := rfl

theorem antigravity_stream_requires_valid_nonempty_text (planner : AntigravityVisiblePlanner)
    (emitted : antigravityVisibleMayStream planner = true) :
    ∃ text, antigravityVisiblePlannerText planner = some text ∧ text.isEmpty = false := by
  cases decoded : antigravityVisiblePlannerText planner with
  | none => simp [antigravityVisibleMayStream, decoded] at emitted
  | some text =>
    simp [antigravityVisibleMayStream, decoded] at emitted
    exact ⟨text, rfl, emitted⟩

theorem antigravity_completion_requires_visible_text_and_terminal_checks
    (planner : AntigravityVisiblePlanner) (normalStop : Bool)
    (completed : antigravityVisibleMayComplete planner normalStop = true) :
    normalStop = true ∧ ∃ text, antigravityVisiblePlannerText planner = some text ∧ text.isEmpty = false := by
  have checks := Bool.and_eq_true_iff.mp completed
  exact ⟨checks.1, antigravity_stream_requires_valid_nonempty_text planner checks.2⟩

/- Each step supplies the characters of its previous raw text to the prefix
   guard. The pause applies to the whole preview. Terminal processing retains
   the validated final text and only flushes buffered data when still appending. -/
def antigravityAppendPreviewStep (paused : Bool) (previous incoming : List Char) : Bool × List Char :=
  if paused then (true, [])
  else if previous.isPrefixOf incoming then (false, incoming.drop previous.length)
  else (true, [])

def antigravityFinishAppendPreview (paused priorEmitted normalTerminal : Bool)
    (buffer finalText : String) : String × Option String :=
  if normalTerminal then
    (if paused then "" else if priorEmitted || !buffer.isEmpty then buffer else finalText, some finalText)
  else ("", none)

theorem antigravity_nonprefix_revision_pauses_preview (previous incoming : List Char)
    (rewritten : previous.isPrefixOf incoming = false) :
    antigravityAppendPreviewStep false previous incoming = (true, []) := by
  simp [antigravityAppendPreviewStep, rewritten]

theorem antigravity_paused_preview_emits_no_further_deltas (previous incoming : List Char) :
    antigravityAppendPreviewStep true previous incoming = (true, []) := rfl

theorem antigravity_ordinary_prefix_emits_only_suffix (previous incoming : List Char)
    (appended : previous.isPrefixOf incoming = true) :
    antigravityAppendPreviewStep false previous incoming = (false, incoming.drop previous.length) := by
  simp [antigravityAppendPreviewStep, appended]

theorem antigravity_repeated_snapshot_emits_no_delta :
    antigravityAppendPreviewStep false ['a', 'b'] ['a', 'b'] = (false, []) := by decide

theorem antigravity_new_step_can_start_an_unpaused_preview (incoming : List Char) :
    antigravityAppendPreviewStep false [] incoming = (false, incoming) := rfl

theorem antigravity_suffix_after_rewrite_stays_paused (previous replacement nextPrevious incoming : List Char)
    (rewritten : previous.isPrefixOf replacement = false) :
    antigravityAppendPreviewStep (antigravityAppendPreviewStep false previous replacement).1 nextPrevious incoming =
      (true, []) := by
  simp [antigravityAppendPreviewStep, rewritten]

theorem antigravity_paused_preview_drops_buffer_at_completion (emitted : Bool) (buffer finalText : String) :
    (antigravityFinishAppendPreview true emitted true buffer finalText).1 = "" := rfl

theorem antigravity_paused_preview_never_falls_back_to_delta (finalText : String) :
    antigravityFinishAppendPreview true false true "" finalText = ("", some finalText) := rfl

theorem antigravity_unpaused_completion_keeps_buffer_and_final (buffer finalText : String) :
    antigravityFinishAppendPreview false true true buffer finalText = (buffer, some finalText) := rfl

theorem antigravity_failed_turn_never_flushes_or_adopts_final (paused emitted : Bool) (buffer finalText : String) :
    antigravityFinishAppendPreview paused emitted false buffer finalText = ("", none) := rfl

/- Malformed tags distinguish non-text JSON values that used to enter the
   progress tuple. Both timeout and activity decisions first read optional text. -/
inductive AntigravityThinkingField where
  | absent
  | nonText (tag : Nat)
  | text (value : String)

def antigravityThinkingText : AntigravityThinkingField → Option String
  | .text value => some value
  | _ => none

def antigravityThinkingChanged (previous current : AntigravityThinkingField) : Bool :=
  antigravityThinkingText previous != antigravityThinkingText current

def antigravityThinkingProjectsActivity (field : AntigravityThinkingField) : Bool :=
  match antigravityThinkingText field with
  | none => false
  | some text => !text.isEmpty

def antigravityThinkingProgressTime (lastProgress observedAt : Nat)
    (otherProgress : Bool) (previous current : AntigravityThinkingField) : Nat :=
  if otherProgress || antigravityThinkingChanged previous current then observedAt else lastProgress

theorem antigravity_nontext_thinking_is_absent (tag : Nat) :
    antigravityThinkingText (.nonText tag) = antigravityThinkingText .absent := rfl

theorem antigravity_changing_nontext_thinking_is_not_progress (previous current : Nat) :
    antigravityThinkingChanged (.nonText previous) (.nonText current) = false := rfl

theorem antigravity_nontext_thinking_cannot_replace_absence_in_progress (tag : Nat) :
    antigravityThinkingChanged .absent (.nonText tag) = false := rfl

theorem antigravity_nontext_thinking_projects_no_activity (tag : Nat) :
    antigravityThinkingProjectsActivity (.nonText tag) = false := rfl

theorem antigravity_text_thinking_preserves_normal_comparison (previous current : String) :
    antigravityThinkingChanged (.text previous) (.text current) = (some previous != some current) := rfl

theorem antigravity_text_thinking_projects_normal_activity (text : String) :
    antigravityThinkingProjectsActivity (.text text) = !text.isEmpty := rfl

theorem antigravity_malformed_thinking_keeps_last_progress_time (lastProgress observedAt previous current : Nat) :
    antigravityThinkingProgressTime lastProgress observedAt false (.nonText previous) (.nonText current) =
      lastProgress := rfl

theorem antigravity_other_progress_still_extends_time (lastProgress observedAt : Nat)
    (previous current : AntigravityThinkingField) :
    antigravityThinkingProgressTime lastProgress observedAt true previous current = observedAt := rfl

/- The normalizer represents the activity projector's summary cleanup. Idle
   progress compares those summaries while status and tools remain separate. -/
def antigravityNormalizedThinkingText (normalize : String → String) (field : AntigravityThinkingField) : String :=
  match antigravityThinkingText field with
  | none => ""
  | some text => normalize text

def antigravityNormalizedThinkingChanged (normalize : String → String)
    (previous current : AntigravityThinkingField) : Bool :=
  antigravityNormalizedThinkingText normalize previous != antigravityNormalizedThinkingText normalize current

def antigravityNormalizedThinkingProgressTime (normalize : String → String) (lastProgress observedAt : Nat)
    (otherProgress : Bool) (previous current : AntigravityThinkingField) : Nat :=
  if otherProgress || antigravityNormalizedThinkingChanged normalize previous current then observedAt else lastProgress

theorem antigravity_equivalent_thinking_summaries_are_not_progress (normalize : String → String)
    (previous current : String) (same : normalize previous = normalize current) :
    antigravityNormalizedThinkingChanged normalize (.text previous) (.text current) = false := by
  simp [antigravityNormalizedThinkingChanged, antigravityNormalizedThinkingText, antigravityThinkingText, same]

theorem antigravity_empty_normalized_thinking_is_absent (normalize : String → String)
    (text : String) (emptySummary : normalize text = "") :
    antigravityNormalizedThinkingText normalize (.text text) = antigravityNormalizedThinkingText normalize .absent := by
  simp [antigravityNormalizedThinkingText, antigravityThinkingText, emptySummary]

theorem antigravity_malformed_thinking_remains_absent_after_normalization (normalize : String → String) (tag : Nat) :
    antigravityNormalizedThinkingText normalize (.nonText tag) = antigravityNormalizedThinkingText normalize .absent :=
  rfl

theorem antigravity_distinct_normalized_summaries_are_progress (normalize : String → String)
    (previous current : String) (different : normalize previous ≠ normalize current) :
    antigravityNormalizedThinkingChanged normalize (.text previous) (.text current) = true := by
  simp [antigravityNormalizedThinkingChanged, antigravityNormalizedThinkingText, antigravityThinkingText, different]

theorem antigravity_cosmetic_thinking_keeps_last_progress_time (normalize : String → String)
    (lastProgress observedAt : Nat) (previous current : String) (same : normalize previous = normalize current) :
    antigravityNormalizedThinkingProgressTime normalize lastProgress observedAt false (.text previous) (.text current) =
      lastProgress := by
  simp [antigravityNormalizedThinkingProgressTime, antigravity_equivalent_thinking_summaries_are_not_progress, same]

theorem antigravity_other_progress_keeps_precedence_over_cosmetic_thinking (normalize : String → String)
    (lastProgress observedAt : Nat) (previous current : AntigravityThinkingField) :
    antigravityNormalizedThinkingProgressTime normalize lastProgress observedAt true previous current = observedAt :=
  rfl

theorem antigravity_raw_thinking_comparison_has_cosmetic_counterexample (normalize : String → String)
    (previous current : String) (different : previous ≠ current) (same : normalize previous = normalize current) :
    antigravityThinkingChanged (.text previous) (.text current) = true ∧
      antigravityNormalizedThinkingChanged normalize (.text previous) (.text current) = false := by
  constructor
  · simp [antigravityThinkingChanged, antigravityThinkingText, different]
  · exact antigravity_equivalent_thinking_summaries_are_not_progress normalize previous current same

theorem antigravity_empty_summary_preserves_existing_activity_choice (normalize : String → String)
    (text : String) (nonempty : text.isEmpty = false) (emptySummary : normalize text = "") :
    antigravityNormalizedThinkingChanged normalize .absent (.text text) = false ∧
      antigravityThinkingProjectsActivity (.text text) = true := by
  simp [antigravityNormalizedThinkingChanged, antigravityNormalizedThinkingText,
    antigravityThinkingProjectsActivity, antigravityThinkingText, nonempty, emptySummary]

/- Opaque eligible IDs are represented by Nat. The decoder supplies none for
   missing or malformed IDs. Only the first planner step can use an ID as
   evidence to leave the repeated-error fence. -/
def antigravityPlannedToolId (callId : Option Nat) (hasUsableName : Bool) : Option Nat :=
  if hasUsableName then callId else none

def antigravityObservePlannedTool (seen : List (Nat × Nat)) (step : Nat)
    (callId : Option Nat) (hasUsableName : Bool) : List (Nat × Nat) :=
  match antigravityPlannedToolId callId hasUsableName with
  | none => seen
  | some id => if seen.any (fun observed => observed.1 == id) then seen else (id, step) :: seen

def antigravityPlannedToolProgressTime (old now : Nat) (otherProgress : Bool)
    (seen observed : List (Nat × Nat)) : Nat :=
  if otherProgress || observed.length > seen.length then now else old

theorem antigravity_missing_tool_id_cannot_record_a_step (seen : List (Nat × Nat))
    (step : Nat) (hasUsableName : Bool) :
    antigravityObservePlannedTool seen step none hasUsableName = seen := by
  cases hasUsableName <;> rfl

theorem antigravity_missing_tool_name_cannot_record_a_step (seen : List (Nat × Nat))
    (step : Nat) (callId : Option Nat) :
    antigravityObservePlannedTool seen step callId false = seen := rfl

theorem antigravity_new_tool_id_records_first_step (seen : List (Nat × Nat))
    (id step : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    antigravityObservePlannedTool seen step (some id) true = (id, step) :: seen := by
  simp [antigravityObservePlannedTool, antigravityPlannedToolId, fresh]

theorem antigravity_known_tool_id_keeps_first_step (seen : List (Nat × Nat))
    (id step : Nat) (known : (seen.any fun entry => entry.1 == id) = true) :
    antigravityObservePlannedTool seen step (some id) true = seen := by
  simp [antigravityObservePlannedTool, antigravityPlannedToolId, known]

theorem antigravity_tool_id_replay_cannot_record_a_second_step (seen : List (Nat × Nat))
    (id first later : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    let recorded := antigravityObservePlannedTool seen first (some id) true
    antigravityObservePlannedTool recorded later (some id) true = recorded := by
  simp [antigravityObservePlannedTool, antigravityPlannedToolId, fresh]

theorem antigravity_new_tool_id_advances_idle_time (seen : List (Nat × Nat))
    (old now id step : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    antigravityPlannedToolProgressTime old now false seen
      (antigravityObservePlannedTool seen step (some id) true) = now := by
  simp [antigravityPlannedToolProgressTime, antigravity_new_tool_id_records_first_step, fresh]

theorem antigravity_replayed_tool_id_keeps_idle_time (seen : List (Nat × Nat))
    (old now id step : Nat) (known : (seen.any fun entry => entry.1 == id) = true) :
    antigravityPlannedToolProgressTime old now false seen
      (antigravityObservePlannedTool seen step (some id) true) = old := by
  simp [antigravityPlannedToolProgressTime, antigravity_known_tool_id_keeps_first_step, known]

theorem antigravity_other_progress_advances_time_with_tool_declarations (seen observed : List (Nat × Nat))
    (old now : Nat) :
    antigravityPlannedToolProgressTime old now true seen observed = now := rfl

/- The command projection remembers the last nonempty text for each native
   step. Status and exit-code changes enter the idle decision separately. -/
inductive AntigravityCommandOutput where
  | absent
  | nonText (tag : Nat)
  | text (content : String)

def antigravityObserveCommandOutput (previous : Option String)
    (current : AntigravityCommandOutput) : Option String :=
  match current with
  | .text content => if content.isEmpty then previous else some content
  | .absent | .nonText _ => previous

def antigravityCommandOutputProgressTime (old now : Nat) (otherProgress : Bool)
    (previous : Option String) (current : AntigravityCommandOutput) : Nat :=
  if otherProgress || antigravityObserveCommandOutput previous current != previous then now else old

def antigravityStoreCommandOutput (outputs : Nat → Option String) (step : Nat)
    (current : AntigravityCommandOutput) (lookup : Nat) : Option String :=
  if lookup = step then antigravityObserveCommandOutput (outputs step) current else outputs lookup

theorem antigravity_absent_command_output_preserves_observed_text (previous : Option String) :
    antigravityObserveCommandOutput previous .absent = previous := rfl

theorem antigravity_nontext_command_output_preserves_observed_text (previous : Option String) (tag : Nat) :
    antigravityObserveCommandOutput previous (.nonText tag) = previous := rfl

theorem antigravity_empty_command_output_preserves_observed_text (previous : Option String) :
    antigravityObserveCommandOutput previous (.text "") = previous := rfl

theorem antigravity_first_nonempty_command_output_records_text (content : String)
    (nonempty : content.isEmpty = false) :
    antigravityObserveCommandOutput none (.text content) = some content := by
  simp [antigravityObserveCommandOutput, nonempty]

theorem antigravity_new_nonempty_command_output_advances_time (old now : Nat)
    (previous : Option String) (content : String) (nonempty : content.isEmpty = false)
    (different : some content ≠ previous) :
    antigravityCommandOutputProgressTime old now false previous (.text content) = now := by
  simp [antigravityCommandOutputProgressTime, antigravityObserveCommandOutput, nonempty, different]

theorem antigravity_nontext_command_output_keeps_idle_time (old now tag : Nat) (previous : Option String) :
    antigravityCommandOutputProgressTime old now false previous (.nonText tag) = old := by
  simp [antigravityCommandOutputProgressTime, antigravityObserveCommandOutput]

theorem antigravity_command_output_replay_after_invalid_reply_keeps_idle_time
    (old now tag : Nat) (content : String) :
    antigravityCommandOutputProgressTime old now false
      (antigravityObserveCommandOutput (some content) (.nonText tag)) (.text content) = old := by
  simp [antigravityCommandOutputProgressTime, antigravityObserveCommandOutput]

theorem antigravity_other_progress_advances_time_with_command_output (old now : Nat)
    (previous : Option String) (current : AntigravityCommandOutput) :
    antigravityCommandOutputProgressTime old now true previous current = now := rfl

theorem antigravity_command_output_updates_only_its_step (outputs : Nat → Option String)
    (step lookup : Nat) (different : lookup ≠ step) (current : AntigravityCommandOutput) :
    antigravityStoreCommandOutput outputs step current lookup = outputs lookup := by
  simp [antigravityStoreCommandOutput, different]

/- Only native integers update a command's exit code. JSON booleans and
   other invalid types are represented by nonInteger. -/
inductive AntigravityExitCode where
  | absent
  | nonInteger (tag : Nat)
  | integer (code : Int)

def antigravityObserveExitCode (previous : Option Int) (current : AntigravityExitCode) : Option Int :=
  match current with
  | .integer code => some code
  | .absent | .nonInteger _ => previous

def antigravityExitCodeProgressTime (old now : Nat) (otherProgress : Bool)
    (previous : Option Int) (current : AntigravityExitCode) : Nat :=
  if otherProgress || antigravityObserveExitCode previous current != previous then now else old

theorem antigravity_absent_exit_code_preserves_observation (previous : Option Int) :
    antigravityObserveExitCode previous .absent = previous := rfl

theorem antigravity_noninteger_exit_code_preserves_observation (previous : Option Int) (tag : Nat) :
    antigravityObserveExitCode previous (.nonInteger tag) = previous := rfl

theorem antigravity_real_exit_code_is_observed (previous : Option Int) (code : Int) :
    antigravityObserveExitCode previous (.integer code) = some code := rfl

theorem antigravity_noninteger_exit_code_keeps_idle_time (old now tag : Nat) (previous : Option Int) :
    antigravityExitCodeProgressTime old now false previous (.nonInteger tag) = old := by
  simp [antigravityExitCodeProgressTime, antigravityObserveExitCode]

theorem antigravity_changed_real_exit_code_advances_idle_time (old now : Nat)
    (previous : Option Int) (code : Int) (different : some code ≠ previous) :
    antigravityExitCodeProgressTime old now false previous (.integer code) = now := by
  simp [antigravityExitCodeProgressTime, antigravityObserveExitCode, different]

theorem antigravity_invalid_exit_code_cannot_mask_real_zero (old now tag : Nat) :
    antigravityExitCodeProgressTime old now false
      (antigravityObserveExitCode none (.nonInteger tag)) (.integer 0) = now := rfl

theorem antigravity_exit_code_replay_after_invalid_reply_keeps_idle_time
    (old now tag : Nat) (code : Int) :
    antigravityExitCodeProgressTime old now false
      (antigravityObserveExitCode (some code) (.nonInteger tag)) (.integer code) = old := by
  simp [antigravityExitCodeProgressTime, antigravityObserveExitCode]

theorem antigravity_other_progress_advances_time_with_exit_code (old now : Nat)
    (previous : Option Int) (current : AntigravityExitCode) :
    antigravityExitCodeProgressTime old now true previous current = now := rfl

/- Native answer selection occurs before this projection. The cancellation
   guard applies to any selected field, including malformed JSON. Other
   progress represents independently observed status or activity changes. -/
def antigravityPlannerProgressAnswer {α : Type} (canceled : Bool) (answer : Option α) : Option α :=
  if canceled then none else answer

def antigravityPlannerAnswerProgressTime {α : Type} [BEq α] (old now : Nat)
    (otherProgress canceled : Bool) (before after : Option α) : Nat :=
  if otherProgress ||
      antigravityPlannerProgressAnswer canceled before != antigravityPlannerProgressAnswer canceled after
  then now else old

def antigravityPlannerReopensErrorFence (canceled : Bool) (answer : Option AntigravityReportAnswerField)
    (toolPlan : Bool) : Bool :=
  toolPlan || (antigravityPlannerProgressAnswer canceled answer).any antigravityReportAnswerIsNonblank

def antigravityPlannerAllowedByErrorFence (fenceActive : Bool) (settledRetries : Nat)
    (canceled : Bool) (answer : Option AntigravityReportAnswerField) (toolPlan : Bool) : Bool :=
  antigravityPlannerReopensErrorFence canceled answer toolPlan || !fenceActive || settledRetries < 1

theorem antigravity_canceled_progress_answer_is_absent {α : Type} (answer : Option α) :
    antigravityPlannerProgressAnswer true answer = none := rfl

theorem antigravity_active_progress_answer_preserves_selection {α : Type} (answer : Option α) :
    antigravityPlannerProgressAnswer false answer = answer := rfl

theorem antigravity_canceled_answer_changes_keep_idle_time {α : Type} [BEq α] (old now : Nat)
    (before after : Option α) :
    antigravityPlannerAnswerProgressTime old now false true before after = old := rfl

theorem antigravity_canceled_answer_preserves_other_idle_progress {α : Type} [BEq α] (old now : Nat)
    (before after : Option α) :
    antigravityPlannerAnswerProgressTime old now true true before after = now := rfl

theorem antigravity_changed_active_answer_advances_idle_time (old now : Nat)
    (before after : String) (different : before ≠ after) :
    antigravityPlannerAnswerProgressTime old now false false (some before) (some after) = now := by
  simp [antigravityPlannerAnswerProgressTime, antigravityPlannerProgressAnswer, different]

theorem antigravity_canceled_answer_preserves_tool_fence_decision (answer : Option AntigravityReportAnswerField)
    (toolPlan : Bool) :
    antigravityPlannerReopensErrorFence true answer toolPlan = toolPlan := by
  cases toolPlan <;> rfl

theorem antigravity_canceled_answer_cannot_admit_another_fenced_retry
    (settledRetries : Nat) (alreadySettled : 1 ≤ settledRetries) (answer : Option AntigravityReportAnswerField) :
    antigravityPlannerAllowedByErrorFence true settledRetries true answer false = false := by
  simp [antigravityPlannerAllowedByErrorFence, antigravity_canceled_answer_preserves_tool_fence_decision,
    Nat.not_lt.mpr alreadySettled]

theorem antigravity_active_nonblank_answer_can_leave_error_fence (settledRetries : Nat) :
    antigravityPlannerAllowedByErrorFence true settledRetries false (some .nonblank) false = true := rfl

/- Only declarations on noncanceled planners enter the per-turn set.
   An earlier accepted ID stays bound to its first step after cancellation. -/
def antigravityObserveToolOnPlanner (seen : List (Nat × Nat)) (step : Nat)
    (callId : Option Nat) (hasUsableName canceled : Bool) : List (Nat × Nat) :=
  if canceled then seen else antigravityObservePlannedTool seen step callId hasUsableName

def antigravityToolStepAdmitsRetry (seen : List (Nat × Nat)) (step : Nat) : Bool :=
  seen.any (fun entry => entry.2 == step)

theorem antigravity_canceled_tool_preserves_observations (seen : List (Nat × Nat))
    (step : Nat) (callId : Option Nat) (hasUsableName : Bool) :
    antigravityObserveToolOnPlanner seen step callId hasUsableName true = seen := rfl

theorem antigravity_canceled_tool_keeps_idle_time (seen : List (Nat × Nat))
    (old now step : Nat) (callId : Option Nat) (hasUsableName : Bool) :
    antigravityPlannedToolProgressTime old now false seen
      (antigravityObserveToolOnPlanner seen step callId hasUsableName true) = old := by
  simp [antigravityPlannedToolProgressTime, antigravityObserveToolOnPlanner]

theorem antigravity_canceled_tool_preserves_retry_decision (seen : List (Nat × Nat))
    (plannerStep fencedStep : Nat) (callId : Option Nat) (hasUsableName : Bool) :
    antigravityToolStepAdmitsRetry (antigravityObserveToolOnPlanner seen plannerStep callId hasUsableName true)
      fencedStep = antigravityToolStepAdmitsRetry seen fencedStep := rfl

theorem antigravity_noncanceled_tool_preserves_admission_rules (seen : List (Nat × Nat))
    (step : Nat) (callId : Option Nat) (hasUsableName : Bool) :
    antigravityObserveToolOnPlanner seen step callId hasUsableName false =
      antigravityObservePlannedTool seen step callId hasUsableName := rfl

theorem antigravity_tool_id_first_seen_canceled_can_enter_on_active_step (seen : List (Nat × Nat))
    (id canceledStep activeStep : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    antigravityObserveToolOnPlanner (antigravityObserveToolOnPlanner seen canceledStep (some id) true true)
      activeStep (some id) true false = (id, activeStep) :: seen :=
  antigravity_new_tool_id_records_first_step seen id activeStep fresh

theorem antigravity_valid_tool_after_canceled_observation_advances_time (seen : List (Nat × Nat))
    (old now id canceledStep activeStep : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    antigravityPlannedToolProgressTime old now false seen
      (antigravityObserveToolOnPlanner (antigravityObserveToolOnPlanner seen canceledStep (some id) true true)
        activeStep (some id) true false) = now :=
  antigravity_new_tool_id_advances_idle_time seen old now id activeStep fresh

theorem antigravity_admitted_tool_id_survives_cancellation_and_replay
    (seen : List (Nat × Nat)) (id first later : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    let admitted := antigravityObserveToolOnPlanner seen first (some id) true false
    antigravityObserveToolOnPlanner (antigravityObserveToolOnPlanner admitted first (some id) true true)
      later (some id) true false = admitted :=
  antigravity_tool_id_replay_cannot_record_a_second_step seen id first later fresh

theorem antigravity_canceled_tool_does_not_override_other_progress
    (seen : List (Nat × Nat)) (old now step : Nat) (callId : Option Nat) (hasUsableName : Bool) :
    antigravityPlannedToolProgressTime old now true seen
      (antigravityObserveToolOnPlanner seen step callId hasUsableName true) = now := rfl

/- The per-turn cache retains the first usable declaration of a tool ID.
   An interrupted snapshot contributes neither new IDs nor retry-fence
   evidence, even if the step owned an ID before the interruption. -/
inductive AntigravityToolPlannerStatus where
  | active | done | canceled | error

def antigravityPlannerToolInterrupted (status : AntigravityToolPlannerStatus) : Bool :=
  match status with
  | .canceled | .error => true
  | .active | .done => false

def antigravityObserveToolOnPlannerStatus (seen : List (Nat × Nat)) (step : Nat)
    (callId : Option Nat) (hasUsableName : Bool) (status : AntigravityToolPlannerStatus) : List (Nat × Nat) :=
  antigravityObserveToolOnPlanner seen step callId hasUsableName (antigravityPlannerToolInterrupted status)

def antigravityCurrentToolPlan (seen : List (Nat × Nat)) (step : Nat)
    (status : AntigravityToolPlannerStatus) : Bool :=
  !antigravityPlannerToolInterrupted status && antigravityToolStepAdmitsRetry seen step

theorem antigravity_errored_planner_tool_batch_preserves_observations
    (calls : List (Option Nat × Bool)) (seen : List (Nat × Nat)) (step : Nat) :
    calls.foldl (fun acc call => antigravityObserveToolOnPlannerStatus acc step call.1 call.2 .error) seen =
      seen := by
  induction calls with
  | nil => rfl
  | cons call remaining ih =>
    simpa [List.foldl, antigravityObserveToolOnPlannerStatus, antigravityObserveToolOnPlanner,
      antigravityPlannerToolInterrupted] using ih

theorem antigravity_errored_planner_new_tool_id_keeps_idle_time (seen : List (Nat × Nat)) (old now step id : Nat) :
    antigravityPlannedToolProgressTime old now false seen
      (antigravityObserveToolOnPlannerStatus seen step (some id) true .error) = old := by
  simp [antigravityPlannedToolProgressTime, antigravityObserveToolOnPlannerStatus, antigravityObserveToolOnPlanner,
    antigravityPlannerToolInterrupted]

theorem antigravity_current_error_blocks_previously_admitted_tool_plan (seen : List (Nat × Nat)) (step : Nat) :
    antigravityCurrentToolPlan seen step .error = false := rfl

theorem antigravity_current_cancel_blocks_previously_admitted_tool_plan (seen : List (Nat × Nat)) (step : Nat) :
    antigravityCurrentToolPlan seen step .canceled = false := rfl

theorem antigravity_errored_tool_plan_cannot_reopen_fenced_retry
    (seen : List (Nat × Nat)) (step settledRetries : Nat) (alreadySettled : 1 ≤ settledRetries) :
    antigravityPlannerAllowedByErrorFence true settledRetries false none
      (antigravityCurrentToolPlan seen step .error) = false := by
  simp [antigravityPlannerAllowedByErrorFence, antigravityPlannerReopensErrorFence,
    antigravityPlannerProgressAnswer, antigravity_current_error_blocks_previously_admitted_tool_plan,
    Nat.not_lt.mpr alreadySettled]

theorem antigravity_tool_id_first_seen_errored_can_enter_on_active_step (seen : List (Nat × Nat))
    (id failedStep activeStep : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    antigravityObserveToolOnPlannerStatus
      (antigravityObserveToolOnPlannerStatus seen failedStep (some id) true .error) activeStep (some id) true .active =
      (id, activeStep) :: seen :=
  antigravity_new_tool_id_records_first_step seen id activeStep fresh

theorem antigravity_admitted_tool_id_survives_error_and_replay
    (seen : List (Nat × Nat)) (id first later : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    let admitted := antigravityObserveToolOnPlannerStatus seen first (some id) true .active
    antigravityObserveToolOnPlannerStatus
      (antigravityObserveToolOnPlannerStatus admitted first (some id) true .error) later (some id) true .done =
      admitted :=
  antigravity_tool_id_replay_cannot_record_a_second_step seen id first later fresh

theorem antigravity_done_planner_first_tool_still_advances_time (seen : List (Nat × Nat))
    (old now id step : Nat) (fresh : (seen.any fun entry => entry.1 == id) = false) :
    antigravityPlannedToolProgressTime old now false seen
      (antigravityObserveToolOnPlannerStatus seen step (some id) true .done) = now :=
  antigravity_new_tool_id_advances_idle_time seen old now id step fresh

theorem antigravity_error_tool_keeps_independent_status_progress (seen : List (Nat × Nat)) (old now step id : Nat) :
    antigravityPlannedToolProgressTime old now true seen
      (antigravityObserveToolOnPlannerStatus seen step (some id) true .error) = now := rfl

/- Canceled planner summaries project as absent. Other progress covers
   independently observed status, tool, and command changes. -/
def antigravityIdleThinkingText (normalize : String → String) (canceled : Bool)
    (field : AntigravityThinkingField) : String :=
  if canceled then "" else antigravityNormalizedThinkingText normalize field

def antigravityCanceledThinkingProgressTime (normalize : String → String) (old now : Nat)
    (otherProgress previousCanceled currentCanceled : Bool)
    (previous current : AntigravityThinkingField) : Nat :=
  if otherProgress ||
      antigravityIdleThinkingText normalize previousCanceled previous !=
        antigravityIdleThinkingText normalize currentCanceled current
  then now else old

theorem antigravity_canceled_summary_projects_as_absent (normalize : String → String)
    (field : AntigravityThinkingField) :
    antigravityIdleThinkingText normalize true field = "" := rfl

theorem antigravity_noncanceled_summary_keeps_normalization (normalize : String → String)
    (field : AntigravityThinkingField) :
    antigravityIdleThinkingText normalize false field = antigravityNormalizedThinkingText normalize field := rfl

theorem antigravity_canceled_summary_change_keeps_idle_time (normalize : String → String)
    (old now : Nat) (previous current : AntigravityThinkingField) :
    antigravityCanceledThinkingProgressTime normalize old now false true true previous current = old := rfl

theorem antigravity_equivalent_active_summaries_keep_idle_time (normalize : String → String)
    (old now : Nat) (previous current : String) (same : normalize previous = normalize current) :
    antigravityCanceledThinkingProgressTime normalize old now false false false (.text previous) (.text current) =
      old := by
  simp [antigravityCanceledThinkingProgressTime, antigravityIdleThinkingText,
    antigravityNormalizedThinkingText, antigravityThinkingText, same]

theorem antigravity_changed_active_summary_advances_idle_time (normalize : String → String)
    (old now : Nat) (previous current : String) (different : normalize previous ≠ normalize current) :
    antigravityCanceledThinkingProgressTime normalize old now false false false (.text previous) (.text current) =
      now := by
  simp [antigravityCanceledThinkingProgressTime, antigravityIdleThinkingText,
    antigravityNormalizedThinkingText, antigravityThinkingText, different]

theorem antigravity_other_progress_advances_time_with_canceled_summaries (normalize : String → String)
    (old now : Nat) (previous current : AntigravityThinkingField) :
    antigravityCanceledThinkingProgressTime normalize old now true true true previous current = now := rfl

theorem antigravity_cancellation_status_change_advances_time (normalize : String → String)
    (old now : Nat) (previous current : AntigravityThinkingField) :
    antigravityCanceledThinkingProgressTime normalize old now true false true previous current = now := rfl

/- Each phase is keyed by one native planner step. Summary values represent
   redacted presentation text. DONE without usable text keeps the last
   published summary. Cancellation and failure ignore the terminal payload.
   A failed event carries the last published summary, with the failed state. -/
inductive AntigravityReasoningActivityState where
  | unseen
  | running (summary : Option String)
  | terminal

inductive AntigravityReasoningActivityObservation where
  | summary (redacted : Option String)
  | done (redacted : Option String)
  | canceled (late : Option String)
  | errored (late : Option String)

inductive AntigravityReasoningActivityEvent where
  | started (summary : Option String)
  | updated (summary : Option String)
  | ended (summary : Option String)
  | failed (summary : Option String)

def antigravityReasoningActivityStep :
    AntigravityReasoningActivityState → AntigravityReasoningActivityObservation →
      AntigravityReasoningActivityState × List AntigravityReasoningActivityEvent
  | .terminal, _ => (.terminal, [])
  | .unseen, .canceled _ => (.terminal, [])
  | .running summary, .canceled _ => (.terminal, [.ended summary])
  | .unseen, .errored _ => (.terminal, [])
  | .running summary, .errored _ => (.terminal, [.failed summary])
  | .unseen, .summary summary => (.running summary, [.started summary])
  | .running previous, .summary summary =>
    (.running summary, if previous == summary then [] else [.updated summary])
  | .unseen, .done none => (.terminal, [])
  | .running previous, .done none => (.terminal, [.ended previous])
  | .unseen, .done (some summary) => (.terminal, [.started (some summary), .ended (some summary)])
  | .running previous, .done (some summary) =>
    (.terminal, if previous == some summary then [.ended (some summary)]
      else [.updated (some summary), .ended (some summary)])

theorem antigravity_first_seen_cancel_emits_no_reasoning (late : Option String) :
    antigravityReasoningActivityStep .unseen (.canceled late) = (.terminal, []) := rfl

theorem antigravity_cancel_ends_reasoning_with_last_summary (observed late : Option String) :
    antigravityReasoningActivityStep (.running observed) (.canceled late) = (.terminal, [.ended observed]) := rfl

theorem antigravity_cancel_without_planner_body_ends_reasoning (observed : Option String) :
    antigravityReasoningActivityStep (.running observed) (.canceled none) = (.terminal, [.ended observed]) := rfl

theorem antigravity_cancel_replay_has_no_second_terminal_event (observed late replay : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep (.running observed) (.canceled late)).1
      (.canceled replay) = (.terminal, []) := rfl

theorem antigravity_late_summary_cannot_reopen_canceled_reasoning (late replay : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep .unseen (.canceled late)).1
      (.summary replay) = (.terminal, []) := rfl

theorem antigravity_active_reasoning_starts_normally (summary : Option String) :
    antigravityReasoningActivityStep .unseen (.summary summary) = (.running summary, [.started summary]) := rfl

theorem antigravity_done_reasoning_uses_new_valid_summary
    (previous : Option String) (summary : String) (different : previous ≠ some summary) :
    antigravityReasoningActivityStep (.running previous) (.done (some summary)) =
      (.terminal, [.updated (some summary), .ended (some summary)]) := by
  simp [antigravityReasoningActivityStep, different]

theorem antigravity_cancel_after_done_has_no_duplicate_event (observed late : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep .unseen (.done observed)).1
      (.canceled late) = (.terminal, []) := by
  cases observed <;> rfl

theorem antigravity_first_done_without_summary_emits_no_reasoning :
    antigravityReasoningActivityStep .unseen (.done none) = (.terminal, []) := rfl

theorem antigravity_done_without_summary_retains_last_reasoning (published : Option String) :
    antigravityReasoningActivityStep (.running published) (.done none) = (.terminal, [.ended published]) := rfl

theorem antigravity_done_without_summary_replay_adds_no_event (published : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep (.running published) (.done none)).1
      (.done none) = (.terminal, []) := rfl

theorem antigravity_late_active_summary_cannot_reopen_done_reasoning (late : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep .unseen (.done none)).1
      (.summary late) = (.terminal, []) := rfl

theorem antigravity_late_done_summary_cannot_replace_published_completion (published : Option String)
    (late : String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep (.running published) (.done none)).1
      (.done (some late)) = (.terminal, []) := rfl

theorem antigravity_first_done_with_summary_publishes_reasoning (summary : String) :
    antigravityReasoningActivityStep .unseen (.done (some summary)) =
      (.terminal, [.started (some summary), .ended (some summary)]) := rfl

theorem antigravity_done_with_matching_summary_ends_once (summary : String) :
    antigravityReasoningActivityStep (.running (some summary)) (.done (some summary)) =
      (.terminal, [.ended (some summary)]) := by
  simp [antigravityReasoningActivityStep]

theorem antigravity_first_seen_error_emits_no_reasoning (late : Option String) :
    antigravityReasoningActivityStep .unseen (.errored late) = (.terminal, []) := rfl

theorem antigravity_error_ends_reasoning_as_failed_with_last_summary (published late : Option String) :
    antigravityReasoningActivityStep (.running published) (.errored late) = (.terminal, [.failed published]) :=
  rfl

theorem antigravity_error_without_body_ends_observed_reasoning (published : Option String) :
    antigravityReasoningActivityStep (.running published) (.errored none) = (.terminal, [.failed published]) :=
  rfl

theorem antigravity_error_replay_has_no_second_failed_event (published late replay : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep (.running published) (.errored late)).1
      (.errored replay) = (.terminal, []) := rfl

theorem antigravity_late_summary_cannot_reopen_errored_reasoning (published late replay : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep (.running published) (.errored late)).1
      (.summary replay) = (.terminal, []) := rfl

theorem antigravity_late_done_cannot_replace_failed_reasoning (published late replay : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep (.running published) (.errored late)).1
      (.done replay) = (.terminal, []) := rfl

theorem antigravity_error_after_completed_reasoning_cannot_change_its_outcome (published late : Option String) :
    antigravityReasoningActivityStep (antigravityReasoningActivityStep .unseen (.done published)).1
      (.errored late) = (.terminal, []) := by
  cases published <;> rfl

/- The owner is the mapping for one exact native call ID. Row values stand
   for projected declaration descriptors. The Boolean permits a declaration
   to reach activity projection, where starts are deduplicated separately. -/
inductive AntigravityToolActivityOwner where
  | unknown
  | attached (row : Nat)
  | ambiguous

def antigravityRegisterToolOwner : AntigravityToolActivityOwner → Nat → AntigravityToolActivityOwner
  | .unknown, row => .attached row
  | .attached previous, row => if previous = row then .attached previous else .ambiguous
  | .ambiguous, _ => .ambiguous

def antigravityObserveToolActivity (owner : AntigravityToolActivityOwner) (row : Nat)
    (interrupted : Bool) : AntigravityToolActivityOwner × Bool :=
  if interrupted then (owner, false) else (antigravityRegisterToolOwner owner row, true)

def antigravityResolveToolOwner : AntigravityToolActivityOwner → Option Nat
  | .attached row => some row
  | .unknown | .ambiguous => none

theorem antigravity_terminal_tool_declaration_preserves_owner (owner : AntigravityToolActivityOwner)
    (row : Nat) : (antigravityObserveToolActivity owner row true).1 = owner := rfl

theorem antigravity_terminal_tool_declaration_cannot_project_activity (owner : AntigravityToolActivityOwner)
    (row : Nat) : (antigravityObserveToolActivity owner row true).2 = false := rfl

theorem antigravity_active_tool_can_claim_id_after_terminal_declaration (terminalRow activeRow : Nat) :
    antigravityResolveToolOwner
      ((antigravityObserveToolActivity (antigravityObserveToolActivity .unknown terminalRow true).1
        activeRow false).1) = some activeRow := rfl

theorem antigravity_terminal_tool_rewrite_preserves_existing_result_owner (published late : Nat) :
    antigravityResolveToolOwner (antigravityObserveToolActivity (.attached published) late true).1 = some published :=
  rfl

theorem antigravity_unknown_tool_result_retains_standalone_fallback :
    antigravityResolveToolOwner .unknown = none := rfl

theorem antigravity_ambiguous_active_tool_results_retain_standalone_fallback (first second : Nat)
    (different : first ≠ second) :
    antigravityResolveToolOwner (antigravityObserveToolActivity (.attached first) second false).1 = none := by
  simp [antigravityObserveToolActivity, antigravityRegisterToolOwner, antigravityResolveToolOwner, different]

theorem antigravity_repeated_active_tool_descriptor_keeps_result_owner (row : Nat) :
    antigravityResolveToolOwner (antigravityObserveToolActivity (.attached row) row false).1 = some row := by
  simp [antigravityObserveToolActivity, antigravityRegisterToolOwner, antigravityResolveToolOwner]

theorem antigravity_ambiguous_tool_cannot_be_reassigned_by_terminal_declaration (row : Nat) :
    antigravityResolveToolOwner (antigravityObserveToolActivity .ambiguous row true).1 = none := rfl

/- Descriptors stand for exact call ID and name within a planner, or
   for an unlinked declaration's position in a separate key namespace.
   Each planner reserves a row slot on the first observation. -/
structure AntigravityToolRowSlots where
  lookup : Nat → Option Nat
  next : Nat

def antigravityReserveToolRow (slots : AntigravityToolRowSlots) (descriptor : Nat) :
    AntigravityToolRowSlots × Nat :=
  match slots.lookup descriptor with
  | some row => (slots, row)
  | none => (⟨fun other => if other = descriptor then some slots.next else slots.lookup other,
      slots.next + 1⟩, slots.next)

def antigravityRegisterObservedToolOwner (owner : AntigravityToolActivityOwner) (row : Nat)
    (repeatedInSnapshot : Bool) : AntigravityToolActivityOwner :=
  if repeatedInSnapshot then .ambiguous else antigravityRegisterToolOwner owner row

theorem antigravity_replayed_tool_descriptor_reuses_row (slots : AntigravityToolRowSlots)
    (descriptor row : Nat) (known : slots.lookup descriptor = some row) :
    antigravityReserveToolRow slots descriptor = (slots, row) := by
  simp [antigravityReserveToolRow, known]

theorem antigravity_inserting_tool_descriptor_preserves_prior_lookup (slots : AntigravityToolRowSlots)
    (prior incoming row : Nat) (known : slots.lookup prior = some row) :
    (antigravityReserveToolRow slots incoming).1.lookup prior = some row := by
  by_cases same : prior = incoming
  · subst incoming
    simp [antigravityReserveToolRow, known]
  · cases found : slots.lookup incoming <;> simp [antigravityReserveToolRow, found, same, known]

theorem antigravity_fresh_tool_descriptor_allocates_distinct_row (slots : AntigravityToolRowSlots)
    (incoming oldRow : Nat) (fresh : slots.lookup incoming = none) (older : oldRow < slots.next) :
    (antigravityReserveToolRow slots incoming).2 ≠ oldRow := by
  simpa [antigravityReserveToolRow, fresh] using (Nat.ne_of_lt older).symm

theorem antigravity_fresh_tool_descriptor_registers_allocated_row (slots : AntigravityToolRowSlots)
    (incoming : Nat) (fresh : slots.lookup incoming = none) :
    (antigravityReserveToolRow slots incoming).1.lookup incoming = some slots.next := by
  simp [antigravityReserveToolRow, fresh]

theorem antigravity_reordered_tool_descriptor_keeps_result_owner (slots : AntigravityToolRowSlots)
    (descriptor row : Nat) (known : slots.lookup descriptor = some row) :
    antigravityResolveToolOwner
      (antigravityRegisterObservedToolOwner (.attached row) (antigravityReserveToolRow slots descriptor).2 false) =
      some row := by
  simp [antigravityReserveToolRow, known, antigravityRegisterObservedToolOwner,
    antigravityRegisterToolOwner, antigravityResolveToolOwner]

theorem antigravity_incompatible_tool_descriptor_still_falls_back (first second : Nat)
    (different : first ≠ second) :
    antigravityResolveToolOwner (antigravityRegisterObservedToolOwner (.attached first) second false) = none :=
  antigravity_ambiguous_active_tool_results_retain_standalone_fallback first second different

theorem antigravity_same_id_repeated_in_snapshot_falls_back (owner : AntigravityToolActivityOwner) (row : Nat) :
    antigravityResolveToolOwner (antigravityRegisterObservedToolOwner owner row true) = none := rfl

theorem antigravity_previously_ambiguous_tool_stays_unlinked_on_replay (row : Nat) :
    antigravityResolveToolOwner (antigravityRegisterObservedToolOwner .ambiguous row false) = none := rfl

/- These states refer to one exact nonempty native call ID. Rows are
   presentation identities, and an observed action retains its published row.
   Missing or conflicting evidence cannot suppress a distinct declaration. -/
inductive AntigravityCodeActionEvidence where
  | unobserved
  | unique (step : Nat)
  | conflicting

def antigravityRecordCodeAction : AntigravityCodeActionEvidence → Nat → AntigravityCodeActionEvidence
  | .unobserved, step => .unique step
  | .unique previous, step => if previous = step then .unique step else .conflicting
  | .conflicting, _ => .conflicting

def antigravityPickCodeActionRow (preserved : Option Nat) (evidence : AntigravityCodeActionEvidence)
    (owner : AntigravityToolActivityOwner) (fallback : Nat) : Nat :=
  let candidate := match evidence with
    | .unique _ => (antigravityResolveToolOwner owner).getD fallback
    | _ => fallback
  match preserved with
  | some row => row
  | none => candidate

def antigravitySuppressLateToolDeclaration (owner : AntigravityToolActivityOwner)
    (evidence : AntigravityCodeActionEvidence) (observedStandalone : Bool) : Bool :=
  match owner, evidence with
  | .attached _, .unique _ => observedStandalone
  | _, _ => false

theorem antigravity_replayed_code_action_preserves_unique_evidence (step : Nat) :
    antigravityRecordCodeAction (.unique step) step = .unique step := by
  simp [antigravityRecordCodeAction]

theorem antigravity_two_code_actions_for_one_id_are_conflicting (first second : Nat)
    (distinct : first ≠ second) :
    antigravityRecordCodeAction (.unique first) second = .conflicting := by
  simp [antigravityRecordCodeAction, distinct]

theorem antigravity_late_declaration_preserves_observed_action_row (oldRow declaredRow step : Nat) :
    antigravityPickCodeActionRow (some oldRow) (.unique step) (.attached declaredRow) oldRow = oldRow := rfl

theorem antigravity_existing_declaration_supplies_first_action_row (declaredRow fallback step : Nat) :
    antigravityPickCodeActionRow none (.unique step) (.attached declaredRow) fallback = declaredRow := rfl

theorem antigravity_second_conflicting_action_uses_separate_row (declaredRow fallback : Nat) :
    antigravityPickCodeActionRow none .conflicting (.attached declaredRow) fallback = fallback := rfl

theorem antigravity_unique_standalone_action_suppresses_duplicate_declaration (declaredRow step : Nat) :
    antigravitySuppressLateToolDeclaration (.attached declaredRow) (.unique step) true = true := rfl

theorem antigravity_conflicting_actions_preserve_declaration (declaredRow : Nat) :
    antigravitySuppressLateToolDeclaration (.attached declaredRow) .conflicting true = false := rfl

theorem antigravity_ambiguous_declaration_stays_visible (step : Nat) :
    antigravitySuppressLateToolDeclaration .ambiguous (.unique step) true = false := rfl

theorem antigravity_unobserved_action_preserves_declaration (declaredRow : Nat) :
    antigravitySuppressLateToolDeclaration (.attached declaredRow) .unobserved true = false := rfl

/- A binding refers to one validated CODE_ACTION coordinate in the current
   turn. ID state describes effective evidence: once conflicting, its
   candidate IDs remain ineligible. The row was already published. -/
inductive AntigravityActionCallEvidence where
  | missing
  | known (id : Nat)
  | conflicting

def antigravityEnrichActionCall : AntigravityActionCallEvidence → Option Nat → AntigravityActionCallEvidence
  | evidence, none => evidence
  | .missing, some id => .known id
  | .known previous, some id => if previous = id then .known previous else .conflicting
  | .conflicting, some _ => .conflicting

structure AntigravityPublishedAction where
  row : Nat
  callEvidence : AntigravityActionCallEvidence

def antigravityObserveLateCallId (action : AntigravityPublishedAction) (incoming : Option Nat) :
    AntigravityPublishedAction :=
  {action with callEvidence := antigravityEnrichActionCall action.callEvidence incoming}

def antigravitySameBatchDeclarationMatches (action : AntigravityPublishedAction) (incoming : Option Nat)
    (declared : Nat) (uniqueAcrossActions : Bool) : Bool :=
  uniqueAcrossActions && match (antigravityObserveLateCallId action incoming).callEvidence with
    | .known id => id == declared
    | _ => false

theorem antigravity_late_call_id_fills_absent_evidence (id : Nat) :
    antigravityEnrichActionCall .missing (some id) = .known id := rfl

theorem antigravity_missing_snapshot_field_preserves_action_evidence (evidence : AntigravityActionCallEvidence) :
    antigravityEnrichActionCall evidence none = evidence := rfl

theorem antigravity_repeated_action_id_preserves_evidence (id : Nat) :
    antigravityEnrichActionCall (.known id) (some id) = .known id := by
  simp [antigravityEnrichActionCall]

theorem antigravity_incompatible_action_id_is_conflicting (previous current : Nat) (different : previous ≠ current) :
    antigravityEnrichActionCall (.known previous) (some current) = .conflicting := by
  simp [antigravityEnrichActionCall, different]

theorem antigravity_conflicting_action_evidence_stays_ineligible (id : Nat) :
    antigravityEnrichActionCall .conflicting (some id) = .conflicting := rfl

theorem antigravity_late_call_observation_never_moves_published_row
    (action : AntigravityPublishedAction) (incoming : Option Nat) :
    (antigravityObserveLateCallId action incoming).row = action.row := rfl

theorem antigravity_exact_call_id_can_match_declaration_in_same_batch (row id : Nat) :
    antigravitySameBatchDeclarationMatches ⟨row, .missing⟩ (some id) id true = true := by
  simp [antigravitySameBatchDeclarationMatches, antigravityObserveLateCallId, antigravityEnrichActionCall]

theorem antigravity_absent_or_ambiguous_batch_cannot_claim_action (row id : Nat) :
    antigravitySameBatchDeclarationMatches ⟨row, .missing⟩ none id true = false ∧
      antigravitySameBatchDeclarationMatches ⟨row, .known id⟩ none id false = false := by
  constructor <;> rfl

theorem antigravity_conflicting_batch_id_cannot_claim_action (row previous current : Nat)
    (different : previous ≠ current) :
    antigravitySameBatchDeclarationMatches ⟨row, .known previous⟩ (some current) previous true = false := by
  simp [antigravitySameBatchDeclarationMatches, antigravityObserveLateCallId, antigravityEnrichActionCall, different]

theorem antigravity_replacement_batch_id_cannot_claim_conflicting_action (row previous current : Nat)
    (different : previous ≠ current) :
    antigravitySameBatchDeclarationMatches ⟨row, .known previous⟩ (some current) current true = false := by
  simp [antigravitySameBatchDeclarationMatches, antigravityObserveLateCallId, antigravityEnrichActionCall, different]

/- Each cancellation refers to one validated native action coordinate.
   The target is its published row or a uniquely associated declared row.
   Open visibility abstracts the producer's started and completed sets. -/
def antigravityCanceledActionTarget (observed : Option Nat) (owner : AntigravityToolActivityOwner)
    (available : Bool) : Option Nat :=
  match observed with
  | some row => some row
  | none => if available then antigravityResolveToolOwner owner else none

def antigravityObserveActionCancellation (alreadyCanceled : Bool) (observed : Option Nat)
    (owner : AntigravityToolActivityOwner) (available openRow : Bool) : Bool × Option Nat :=
  if alreadyCanceled then (true, none)
  else (true, if openRow then antigravityCanceledActionTarget observed owner available else none)

def antigravityCodeActionCanProject (alreadyCanceled : Bool) : Bool :=
  !alreadyCanceled

theorem antigravity_cancel_action_closes_observed_row_even_without_body
    (row : Nat) (owner : AntigravityToolActivityOwner) (available : Bool) :
    antigravityObserveActionCancellation false (some row) owner available true = (true, some row) := rfl

theorem antigravity_first_cancel_closes_exact_pending_tool_row (row : Nat) :
    antigravityObserveActionCancellation false none (.attached row) true true = (true, some row) := rfl

theorem antigravity_unseen_canceled_action_does_not_invent_row :
    antigravityObserveActionCancellation false none .unknown true false = (true, none) := rfl

theorem antigravity_competing_action_cannot_close_pending_tool_row (row : Nat) :
    antigravityObserveActionCancellation false none (.attached row) false true = (true, none) := rfl

theorem antigravity_ambiguous_canceled_action_cannot_close_tool_row :
    antigravityObserveActionCancellation false none .ambiguous true true = (true, none) := rfl

theorem antigravity_cancel_after_completion_has_no_second_event (row : Nat) :
    antigravityObserveActionCancellation false (some row) .unknown true false = (true, none) := rfl

theorem antigravity_repeated_action_cancel_has_no_second_event
    (observed : Option Nat) (owner : AntigravityToolActivityOwner) (available openRow : Bool) :
    antigravityObserveActionCancellation true observed owner available openRow = (true, none) := rfl

theorem antigravity_late_running_snapshot_cannot_reopen_canceled_action
    (observed : Option Nat) (owner : AntigravityToolActivityOwner) (available openRow : Bool) :
    antigravityCodeActionCanProject (antigravityObserveActionCancellation false observed owner available openRow).1 =
      false := rfl

/- A row holds only redacted presentation fields for one native command or
   file observation. Cancellation keeps that row and ignores its payload. -/
structure AntigravityNativeIoRow where
  id : Nat
  verb : String
  title : String

inductive AntigravityNativeIoActivity where
  | unseen
  | running (published : AntigravityNativeIoRow)
  | terminal

inductive AntigravityNativeIoObservation where
  | active (published : AntigravityNativeIoRow)
  | canceled (late : Option AntigravityNativeIoRow)
  | done (published : AntigravityNativeIoRow)
  | failed (published : AntigravityNativeIoRow)

inductive AntigravityNativeIoEvent where
  | started (row : AntigravityNativeIoRow)
  | ended (row : AntigravityNativeIoRow)
  | failed (row : AntigravityNativeIoRow)

def antigravityNativeIoActivityStep :
    AntigravityNativeIoActivity → AntigravityNativeIoObservation →
      AntigravityNativeIoActivity × List AntigravityNativeIoEvent
  | .terminal, _ => (.terminal, [])
  | .unseen, .canceled _ => (.terminal, [])
  | .running published, .canceled _ => (.terminal, [.ended published])
  | .unseen, .active row => (.running row, [.started row])
  | .running published, .active _ => (.running published, [])
  | .unseen, .done row => (.terminal, [.started row, .ended row])
  | .running _, .done row => (.terminal, [.ended row])
  | .unseen, .failed row => (.terminal, [.started row, .failed row])
  | .running _, .failed row => (.terminal, [.failed row])

theorem antigravity_unseen_canceled_io_has_no_phantom_row (late : Option AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep .unseen (.canceled late) = (.terminal, []) := rfl

theorem antigravity_io_cancel_without_body_ends_published_row (row : AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep (.running row) (.canceled none) = (.terminal, [.ended row]) := rfl

theorem antigravity_io_cancel_preserves_redacted_projection (row late : AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep (.running row) (.canceled (some late)) = (.terminal, [.ended row]) := rfl

theorem antigravity_io_cancel_replay_emits_no_duplicate (row : AntigravityNativeIoRow)
    (late replay : Option AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep (antigravityNativeIoActivityStep (.running row) (.canceled late)).1
      (.canceled replay) = (.terminal, []) := rfl

theorem antigravity_active_replay_cannot_open_canceled_io (row : AntigravityNativeIoRow)
    (late : Option AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep (antigravityNativeIoActivityStep .unseen (.canceled late)).1
      (.active row) = (.terminal, []) := rfl

theorem antigravity_done_replay_cannot_replace_canceled_io (published done : AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep (antigravityNativeIoActivityStep (.running published) (.canceled none)).1
      (.done done) = (.terminal, []) := rfl

theorem antigravity_normal_io_done_ends_observed_row (published done : AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep (.running published) (.done done) = (.terminal, [.ended done]) := rfl

theorem antigravity_normal_io_error_reports_failed_row (published failed : AntigravityNativeIoRow) :
    antigravityNativeIoActivityStep (.running published) (.failed failed) = (.terminal, [.failed failed]) := rfl

/- This cache stores the last accepted typed fields for one command step.
   Cancellation blocks writes, while independently observed status changes
   remain eligible to advance time. -/
def antigravityObserveCommandCache (previous : Option String × Option Int) (canceled : Bool)
    (output : AntigravityCommandOutput) (exitCode : AntigravityExitCode) : Option String × Option Int :=
  if canceled then previous else
    (antigravityObserveCommandOutput previous.1 output, antigravityObserveExitCode previous.2 exitCode)

def antigravityCommandCacheProgressTime (old now : Nat) (otherProgress : Bool)
    (previous current : Option String × Option Int) : Nat :=
  if otherProgress || previous != current then now else old

theorem antigravity_canceled_command_cache_preserves_previous
    (previous : Option String × Option Int) (output : AntigravityCommandOutput) (exitCode : AntigravityExitCode) :
    antigravityObserveCommandCache previous true output exitCode = previous := rfl

theorem antigravity_canceled_command_without_observation_keeps_empty_cache (output : String) (exitCode : Int) :
    antigravityObserveCommandCache (none, none) true (.text output) (.integer exitCode) = (none, none) := rfl

theorem antigravity_canceled_command_fields_do_not_extend_idle_time
    (old now : Nat) (previous : Option String × Option Int)
    (output : AntigravityCommandOutput) (exitCode : AntigravityExitCode) :
    antigravityCommandCacheProgressTime old now false previous
      (antigravityObserveCommandCache previous true output exitCode) = old := by
  simp [antigravityCommandCacheProgressTime, antigravityObserveCommandCache]

theorem antigravity_real_status_progress_advances_time_with_canceled_command
    (old now : Nat) (previous : Option String × Option Int)
    (output : AntigravityCommandOutput) (exitCode : AntigravityExitCode) :
    antigravityCommandCacheProgressTime old now true previous
      (antigravityObserveCommandCache previous true output exitCode) = now := rfl

theorem antigravity_active_command_output_still_extends_time
    (old now : Nat) (previousCode : Option Int) (text : String) (nonempty : text.isEmpty = false) :
    antigravityCommandCacheProgressTime old now false (none, previousCode)
      (antigravityObserveCommandCache (none, previousCode) false (.text text) .absent) = now := by
  simp [antigravityCommandCacheProgressTime, antigravityObserveCommandCache,
    antigravityObserveCommandOutput, antigravityObserveExitCode, nonempty]

theorem antigravity_active_command_exit_code_still_extends_time
    (old now : Nat) (previousOutput : Option String) (code : Int) :
    antigravityCommandCacheProgressTime old now false (previousOutput, none)
      (antigravityObserveCommandCache (previousOutput, none) false .absent (.integer code)) = now := by
  simp [antigravityCommandCacheProgressTime, antigravityObserveCommandCache,
    antigravityObserveCommandOutput, antigravityObserveExitCode]

theorem antigravity_partial_replay_preserves_accepted_command_cache
    (previous : Option String × Option Int) (lateOutput : AntigravityCommandOutput) (lateExit : AntigravityExitCode) :
    antigravityObserveCommandCache (antigravityObserveCommandCache previous true lateOutput lateExit)
      false .absent .absent = previous := rfl

theorem antigravity_replayed_command_fields_keep_deadline_after_cancellation
    (old now : Nat) (text : String) (code : Int) (nonempty : text.isEmpty = false)
    (lateOutput : AntigravityCommandOutput) (lateExit : AntigravityExitCode) :
    let previous := (some text, some code)
    let replayed := antigravityObserveCommandCache (antigravityObserveCommandCache previous true lateOutput lateExit)
      false .absent .absent
    antigravityCommandCacheProgressTime old now false replayed
      (antigravityObserveCommandCache replayed false (.text text) (.integer code)) = old := by
  simp [antigravityCommandCacheProgressTime, antigravityObserveCommandCache,
    antigravityObserveCommandOutput, antigravityObserveExitCode, nonempty]

/- The adapter keeps one cache record per step index. DONE and ERROR share
   the settled transition. CANCELED admits no fields. Missing or invalid
   values normalize to absence. Terminal status is modeled separately below. -/
structure AntigravityCommandProgress where
  output : Option String := none
  exitCode : Option Int := none
  settled : Bool := false
  outputFinal : Bool := false
  exitCodeFinal : Bool := false

inductive AntigravityCommandStatus where
  | active | settled | canceled

def antigravityObserveSettledCommand (previous : AntigravityCommandProgress)
    (status : AntigravityCommandStatus) (output : AntigravityCommandOutput)
    (exitCode : AntigravityExitCode) : AntigravityCommandProgress :=
  let accept (settled : Bool) : AntigravityCommandProgress :=
    { output := if previous.outputFinal then previous.output else antigravityObserveCommandOutput previous.output output
      exitCode := if previous.exitCodeFinal then previous.exitCode else antigravityObserveExitCode previous.exitCode exitCode
      settled
      outputFinal := previous.outputFinal || (settled && (antigravityObserveCommandOutput none output).isSome)
      exitCodeFinal := previous.exitCodeFinal || (settled && (antigravityObserveExitCode none exitCode).isSome) }
  match status with
  | .canceled => previous
  | .active => if previous.settled then previous else accept false
  | .settled => accept true

def antigravitySettledCommandFields (observation : AntigravityCommandProgress) : Option String × Option Int :=
  (observation.output, observation.exitCode)

theorem antigravity_first_final_command_fields_replace_active_values
    (previousOutput finalOutput : String) (previousCode finalCode : Int)
    (nonempty : finalOutput.isEmpty = false) :
    antigravityObserveSettledCommand ⟨some previousOutput, some previousCode, false, false, false⟩
      .settled (.text finalOutput) (.integer finalCode) = ⟨some finalOutput, some finalCode, true, true, true⟩ := by
  simp [antigravityObserveSettledCommand, antigravityObserveCommandOutput, antigravityObserveExitCode, nonempty]

theorem antigravity_incomplete_final_command_keeps_active_values
    (previousOutput : Option String) (previousCode : Option Int) (tag : Nat) :
    antigravityObserveSettledCommand ⟨previousOutput, previousCode, false, false, false⟩
      .settled (.text "") (.nonInteger tag) = ⟨previousOutput, previousCode, true, false, false⟩ := rfl

theorem antigravity_final_command_output_survives_late_exit
    (published : String) (oldCode : Option Int) (later : AntigravityCommandOutput) :
    antigravityObserveSettledCommand ⟨some published, oldCode, true, true, false⟩
      .settled later (.integer 0) = ⟨some published, some 0, true, true, true⟩ := rfl

theorem antigravity_final_command_exit_survives_late_output
    (oldOutput : Option String) (published : Int) (later : AntigravityExitCode)
    (output : String) (nonempty : output.isEmpty = false) :
    antigravityObserveSettledCommand ⟨oldOutput, some published, true, false, true⟩
      .settled (.text output) later = ⟨some output, some published, true, true, true⟩ := by
  simp [antigravityObserveSettledCommand, antigravityObserveCommandOutput, nonempty]

theorem antigravity_final_command_replay_keeps_idle_time
    (old now : Nat) (output : String) (code : Int)
    (laterOutput : AntigravityCommandOutput) (laterCode : AntigravityExitCode) :
    let previous : AntigravityCommandProgress := ⟨some output, some code, true, true, true⟩
    antigravityCommandCacheProgressTime old now false (antigravitySettledCommandFields previous)
      (antigravitySettledCommandFields (antigravityObserveSettledCommand previous .settled laterOutput laterCode)) =
      old := by
  simp [antigravityCommandCacheProgressTime, antigravitySettledCommandFields, antigravityObserveSettledCommand]

theorem antigravity_stale_active_command_preserves_settled_observation
    (previous : AntigravityCommandProgress) (settled : previous.settled = true)
    (output : AntigravityCommandOutput) (code : AntigravityExitCode) :
    antigravityObserveSettledCommand previous .active output code = previous := by
  simp [antigravityObserveSettledCommand, settled]

theorem antigravity_cancellation_preserves_final_command_state
    (previous : AntigravityCommandProgress) (output : AntigravityCommandOutput) (code : AntigravityExitCode) :
    antigravityObserveSettledCommand previous .canceled output code = previous := rfl

theorem antigravity_first_final_exit_extends_idle_time
    (old now : Nat) (output : Option String) :
    let previous : AntigravityCommandProgress := ⟨output, none, true, false, false⟩
    antigravityCommandCacheProgressTime old now false (antigravitySettledCommandFields previous)
      (antigravitySettledCommandFields (antigravityObserveSettledCommand previous .settled .absent (.integer 0))) =
      now := by
  simp [antigravityCommandCacheProgressTime, antigravitySettledCommandFields, antigravityObserveSettledCommand,
    antigravityObserveCommandOutput, antigravityObserveExitCode]

theorem antigravity_real_status_progress_advances_time_with_final_command
    (old now : Nat) (previous : AntigravityCommandProgress) (output : AntigravityCommandOutput)
    (code : AntigravityExitCode) :
    antigravityCommandCacheProgressTime old now true (antigravitySettledCommandFields previous)
      (antigravitySettledCommandFields (antigravityObserveSettledCommand previous .settled output code)) = now := rfl

/- For idle progress, the existing reasoning observer retains the last digest
   of a nonempty normalized summary per native planner index. Here some
   represents that digest, and none represents absent or unusable input.
   The native status is compared separately from the retained digest. -/
structure AntigravityReasoningProgress where
  settled : Bool
  digest : Option String

def antigravityObserveReasoningProgress (prior : AntigravityReasoningProgress)
    (observation : AntigravityReasoningActivityObservation) : AntigravityReasoningProgress :=
  if prior.settled then prior else
    match observation with
    | .summary digest => ⟨false, digest.or prior.digest⟩
    | .done digest => ⟨true, digest.or prior.digest⟩
    | .canceled _ | .errored _ => ⟨true, prior.digest⟩

def antigravityObservedReasoningTime (old now : Nat) (otherProgress : Bool)
    (before after : AntigravityReasoningProgress) : Nat :=
  if otherProgress || before.digest != after.digest then now else old

theorem antigravity_failed_reasoning_ignores_terminal_payload (published late : Option String) :
    antigravityObserveReasoningProgress ⟨false, published⟩ (.errored late) = ⟨true, published⟩ := rfl

theorem antigravity_canceled_reasoning_keeps_observed_digest (published late : Option String) :
    antigravityObserveReasoningProgress ⟨false, published⟩ (.canceled late) = ⟨true, published⟩ := rfl

theorem antigravity_done_reasoning_records_first_usable_digest (published : Option String) (digest : String) :
    antigravityObserveReasoningProgress ⟨false, published⟩ (.done (some digest)) = ⟨true, some digest⟩ := rfl

theorem antigravity_done_without_summary_keeps_evidence (published : Option String) :
    antigravityObserveReasoningProgress ⟨false, published⟩ (.done none) = ⟨true, published⟩ := rfl

theorem antigravity_settled_reasoning_replays_preserve_digest
    (replays : List AntigravityReasoningActivityObservation) (published : Option String) :
    replays.foldl antigravityObserveReasoningProgress ⟨true, published⟩ = ⟨true, published⟩ := by
  induction replays with
  | nil => rfl
  | cons observation rest ih =>
    simpa [List.foldl, antigravityObserveReasoningProgress] using ih

theorem antigravity_done_reasoning_rewrite_keeps_idle_time (old now : Nat) (original rewrite : String) :
    let accepted := antigravityObserveReasoningProgress ⟨false, none⟩ (.done (some original))
    antigravityObservedReasoningTime old now false accepted
      (antigravityObserveReasoningProgress accepted (.done (some rewrite))) = old := by
  simp [antigravityObservedReasoningTime, antigravityObserveReasoningProgress]

theorem antigravity_failed_reasoning_rewrite_keeps_idle_time (old now : Nat) (published late : Option String) :
    let prior : AntigravityReasoningProgress := ⟨false, published⟩
    antigravityObservedReasoningTime old now false prior (antigravityObserveReasoningProgress prior (.errored late)) =
      old := by
  simp [antigravityObservedReasoningTime, antigravityObserveReasoningProgress]

theorem antigravity_partial_active_summary_replay_keeps_idle_time (old now : Nat) (digest : String) :
    let prior : AntigravityReasoningProgress := ⟨false, some digest⟩
    let partialPoll := antigravityObserveReasoningProgress prior (.summary none)
    antigravityObservedReasoningTime old now false partialPoll
      (antigravityObserveReasoningProgress partialPoll (.summary (some digest))) = old := by
  simp [antigravityObservedReasoningTime, antigravityObserveReasoningProgress]

theorem antigravity_new_active_reasoning_digest_advances_idle_time (old now : Nat)
    (published digest : String) (changed : published ≠ digest) :
    let prior : AntigravityReasoningProgress := ⟨false, some published⟩
    antigravityObservedReasoningTime old now false prior
      (antigravityObserveReasoningProgress prior (.summary (some digest))) = now := by
  simp [antigravityObservedReasoningTime, antigravityObserveReasoningProgress, changed]

theorem antigravity_native_status_progress_keeps_precedence_over_reasoning
    (old now : Nat) (prior : AntigravityReasoningProgress) (observation : AntigravityReasoningActivityObservation) :
    antigravityObservedReasoningTime old now true prior (antigravityObserveReasoningProgress prior observation) =
      now := rfl

/- The preview stores the admitted text by native step for one turn.
   The candidate represents text that reached the preview admission rule.
   Absence covers partial replies and text withheld before admission.
   The pause is global, and final native verification uses its own text. -/
structure AntigravityAnswerPreview where
  paused : Bool
  textAt : Nat → String

def antigravityObserveAnswerPreview (prior : AntigravityAnswerPreview)
    (step : Nat) (candidate : Option String) : AntigravityAnswerPreview :=
  if prior.paused then prior else
    match candidate with
    | none => prior
    | some text =>
      if (prior.textAt step).isPrefixOf text then
        ⟨false, fun index => if index == step then text else prior.textAt index⟩
      else { prior with paused := true }

def antigravityAdmittedAnswerText (state : AntigravityAnswerPreview) (step : Nat) (canceled : Bool) : String :=
  if canceled then "" else state.textAt step

def antigravityAnswerPreviewTime (old now step : Nat) (otherProgress canceled : Bool)
    (before after : AntigravityAnswerPreview) : Nat :=
  if otherProgress ||
    antigravityAdmittedAnswerText before step canceled != antigravityAdmittedAnswerText after step canceled
  then now else old

theorem antigravity_absent_preview_keeps_state (prior : AntigravityAnswerPreview) (step : Nat) :
    antigravityObserveAnswerPreview prior step none = prior := by
  cases h : prior.paused <;> simp [antigravityObserveAnswerPreview, h]

theorem antigravity_nonappend_answer_pauses_without_overwriting
    (prior : AntigravityAnswerPreview) (step : Nat) (rewrite : String)
    (openPreview : prior.paused = false) (nonappend : (prior.textAt step).isPrefixOf rewrite = false) :
    antigravityObserveAnswerPreview prior step (some rewrite) = { prior with paused := true } := by
  simp [antigravityObserveAnswerPreview, openPreview, nonappend]

theorem antigravity_paused_preview_preserves_every_step
    (prior : AntigravityAnswerPreview) (closed : prior.paused = true)
    (observations : List (Nat × Option String)) :
    observations.foldl (fun current pair => antigravityObserveAnswerPreview current pair.1 pair.2) prior = prior := by
  induction observations with
  | nil => rfl
  | cons observation rest ih =>
    simpa [List.foldl, antigravityObserveAnswerPreview, closed] using ih

theorem antigravity_append_answer_updates_only_its_step
    (prior : AntigravityAnswerPreview) (step other : Nat) (text : String)
    (openPreview : prior.paused = false) (appendOnly : (prior.textAt step).isPrefixOf text = true)
    (distinct : other ≠ step) :
    let result := antigravityObserveAnswerPreview prior step (some text)
    result.textAt step = text ∧ result.textAt other = prior.textAt other := by
  simp [antigravityObserveAnswerPreview, openPreview, appendOnly, distinct]

theorem antigravity_same_preview_text_keeps_idle_time
    (prior : AntigravityAnswerPreview) (old now step : Nat) :
    antigravityAnswerPreviewTime old now step false false prior
      (antigravityObserveAnswerPreview prior step (some (prior.textAt step))) = old := by
  cases closed : prior.paused <;> simp [antigravityAnswerPreviewTime, antigravityAdmittedAnswerText,
    antigravityObserveAnswerPreview, closed]
  split <;> simp

theorem antigravity_omitted_then_replayed_answer_keeps_idle_time
    (prior : AntigravityAnswerPreview) (old now step : Nat) :
    let afterOmission := antigravityObserveAnswerPreview prior step none
    antigravityAnswerPreviewTime old now step false false prior afterOmission = old ∧
      antigravityAnswerPreviewTime old now step false false afterOmission
        (antigravityObserveAnswerPreview afterOmission step (some (prior.textAt step))) = old := by
  simp only [antigravity_absent_preview_keeps_state]
  constructor
  · simp [antigravityAnswerPreviewTime]
  · exact antigravity_same_preview_text_keeps_idle_time prior old now step

theorem antigravity_preview_rewrite_keeps_idle_time
    (prior : AntigravityAnswerPreview) (old now step : Nat) (rewrite : String)
    (openPreview : prior.paused = false) (nonappend : (prior.textAt step).isPrefixOf rewrite = false) :
    antigravityAnswerPreviewTime old now step false false prior
      (antigravityObserveAnswerPreview prior step (some rewrite)) = old := by
  simp [antigravityAnswerPreviewTime, antigravityAdmittedAnswerText,
    antigravity_nonappend_answer_pauses_without_overwriting prior step rewrite openPreview nonappend]

theorem antigravity_admitted_append_advances_idle_time
    (prior : AntigravityAnswerPreview) (old now step : Nat) (text : String)
    (openPreview : prior.paused = false) (appendOnly : (prior.textAt step).isPrefixOf text = true)
    (changed : prior.textAt step ≠ text) :
    antigravityAnswerPreviewTime old now step false false prior
      (antigravityObserveAnswerPreview prior step (some text)) = now := by
  simp [antigravityAnswerPreviewTime, antigravityAdmittedAnswerText, antigravityObserveAnswerPreview,
    openPreview, appendOnly, changed]

theorem antigravity_canceled_planner_cannot_reuse_admitted_answer
    (prior : AntigravityAnswerPreview) (step : Nat) :
    antigravityAdmittedAnswerText prior step true = "" := rfl

theorem antigravity_unadmitted_paused_answer_cannot_reopen_retry
    (prior : AntigravityAnswerPreview) (step : Nat) (text : String)
    (closed : prior.paused = true) (unseen : prior.textAt step = "") :
    let observed := antigravityObserveAnswerPreview prior step (some text)
    antigravityPlannerAllowedByErrorFence true 1 false
      (if (antigravityAdmittedAnswerText observed step false).isEmpty then none else some .nonblank) false =
      false := by
  simp [antigravityObserveAnswerPreview, closed, antigravityAdmittedAnswerText, unseen,
    antigravityPlannerAllowedByErrorFence, antigravityPlannerReopensErrorFence, antigravityPlannerProgressAnswer]

theorem antigravity_preview_preserves_real_status_progress
    (prior : AntigravityAnswerPreview) (old now step : Nat) (candidate : Option String) (canceled : Bool) :
    antigravityAnswerPreviewTime old now step true canceled prior
      (antigravityObserveAnswerPreview prior step candidate) = now := rfl

/- The cache remembers the first DONE, ERROR, or CANCELED status at a native command
   index. Active statuses remain observable before that decision. The
   existing field admission rule can still fill missing terminal evidence. -/
inductive AntigravityNativeCommandStatus where
  | generating | running | done | error | canceled | cleared | other (tag : Nat)
  deriving DecidableEq

def antigravityRememberCommandTerminal (confirmed : Option AntigravityNativeCommandStatus)
    (reported : AntigravityNativeCommandStatus) : Option AntigravityNativeCommandStatus :=
  confirmed.or (match reported with
    | .done => some .done
    | .error => some .error
    | .canceled => some .canceled
    | _ => none)

def antigravityCommandIdleStatus (confirmed : Option AntigravityNativeCommandStatus)
    (reported : AntigravityNativeCommandStatus) : AntigravityNativeCommandStatus :=
  (antigravityRememberCommandTerminal confirmed reported).getD reported

def antigravityCommandIdleObservationTime (old now : Nat) (beforeStatus afterStatus : AntigravityNativeCommandStatus)
    (beforeFields afterFields : AntigravityCommandProgress) : Nat :=
  antigravityCommandCacheProgressTime old now (decide (beforeStatus ≠ afterStatus))
    (antigravitySettledCommandFields beforeFields) (antigravitySettledCommandFields afterFields)

theorem antigravity_first_done_command_is_remembered :
    antigravityRememberCommandTerminal none .done = some .done := rfl

theorem antigravity_first_failed_command_is_remembered :
    antigravityRememberCommandTerminal none .error = some .error := rfl

theorem antigravity_canceled_command_keeps_terminal_status_on_running_replay :
    antigravityCommandIdleStatus (antigravityRememberCommandTerminal none .canceled) .running = .canceled := rfl

theorem antigravity_command_terminal_status_survives_arbitrary_replays
    (confirmed : AntigravityNativeCommandStatus) (reports : List AntigravityNativeCommandStatus) :
    reports.foldl antigravityRememberCommandTerminal (some confirmed) = some confirmed := by
  induction reports with
  | nil => rfl
  | cons reported rest ih =>
    simpa [List.foldl, antigravityRememberCommandTerminal] using ih

theorem antigravity_command_idle_uses_confirmed_terminal_status
    (confirmed reported : AntigravityNativeCommandStatus) :
    antigravityCommandIdleStatus (some confirmed) reported = confirmed := rfl

theorem antigravity_forward_command_running_status_advances_time (old now : Nat)
    (fields : AntigravityCommandProgress) :
    antigravityCommandIdleObservationTime old now
      (antigravityCommandIdleStatus none .generating) (antigravityCommandIdleStatus none .running)
      fields fields = now := rfl

theorem antigravity_first_command_terminal_advances_time_without_fields (old now : Nat)
    (fields : AntigravityCommandProgress) :
    antigravityCommandIdleObservationTime old now
      (antigravityCommandIdleStatus none .running) (antigravityCommandIdleStatus none .done)
      fields fields = now := rfl

theorem antigravity_stale_running_after_terminal_does_not_renew_idle
    (old now : Nat) (confirmed : AntigravityNativeCommandStatus) (fields : AntigravityCommandProgress)
    (settled : fields.settled = true) (output : AntigravityCommandOutput) (code : AntigravityExitCode) :
    antigravityCommandIdleObservationTime old now confirmed
      (antigravityCommandIdleStatus (some confirmed) .running) fields
      (antigravityObserveSettledCommand fields .active output code) = old := by
  simp [antigravityCommandIdleObservationTime, antigravityCommandCacheProgressTime,
    antigravity_command_idle_uses_confirmed_terminal_status,
    antigravity_stale_active_command_preserves_settled_observation fields settled output code]

theorem antigravity_conflicting_terminal_status_does_not_renew_idle
    (old now : Nat) (fields : AntigravityCommandProgress) :
    antigravityCommandIdleObservationTime old now .error
      (antigravityCommandIdleStatus (some .error) .done) fields fields = old := by
  simp [antigravityCommandIdleObservationTime, antigravityCommandCacheProgressTime, antigravityCommandIdleStatus,
    antigravityRememberCommandTerminal]

theorem antigravity_first_terminal_exit_still_renews_idle_after_active_replay
    (old now : Nat) (output : Option String) (replay : AntigravityCommandOutput) (code : Int) :
    let previous : AntigravityCommandProgress := ⟨output, none, true, false, false⟩
    let replayed := antigravityObserveSettledCommand previous .active replay (.integer code)
    antigravityCommandIdleObservationTime old now
      (antigravityCommandIdleStatus (some .done) .running) (antigravityCommandIdleStatus (some .done) .done)
      replayed (antigravityObserveSettledCommand replayed .settled .absent (.integer 0)) = now := by
  simpa [antigravityCommandIdleObservationTime, antigravityObserveSettledCommand,
    antigravityCommandIdleStatus, antigravityRememberCommandTerminal]
    using antigravity_first_final_exit_extends_idle_time old now output

/- This is the status projection of the per-turn native I/O cache.
   The native index alone does not identify a tool. Payload admission for
   commands still follows antigravityObserveSettledCommand above. The
   status transition takes neither a payload nor a subscriber. -/
inductive AntigravityNativeIoKind where
  | command | viewFile | codeAction
  deriving DecidableEq

abbrev AntigravityNativeIoKey := Nat × AntigravityNativeIoKind

def antigravityRememberNativeIoTerminal
    (confirmed : AntigravityNativeIoKey → Option AntigravityNativeCommandStatus)
    (key : AntigravityNativeIoKey) (reported : AntigravityNativeCommandStatus) :
      AntigravityNativeIoKey → Option AntigravityNativeCommandStatus :=
  fun other =>
    if other = key ∧ (reported ≠ .canceled ∨ key.2 = .command) then
      antigravityRememberCommandTerminal (confirmed key) reported
    else confirmed other

def antigravityNativeIoIdleEvidence
    (confirmed : AntigravityNativeIoKey → Option AntigravityNativeCommandStatus)
    (key : AntigravityNativeIoKey) (reported : AntigravityNativeCommandStatus) :
      AntigravityNativeIoKey × AntigravityNativeCommandStatus :=
  (key, (confirmed key).getD reported)

def antigravityNativeIoIdleTime (old now : Nat)
    (previous current : AntigravityNativeIoKey × AntigravityNativeCommandStatus) : Nat :=
  if previous = current then old else now

theorem antigravity_native_io_remembers_first_error_without_payload (key : AntigravityNativeIoKey) :
    antigravityRememberNativeIoTerminal (fun _ => none) key .error key = some .error := by
  simp [antigravityRememberNativeIoTerminal, antigravityRememberCommandTerminal]

theorem antigravity_native_io_retains_first_terminal
    (confirmed : AntigravityNativeIoKey → Option AntigravityNativeCommandStatus)
    (key : AntigravityNativeIoKey) (reported terminalState : AntigravityNativeCommandStatus)
    (seen : confirmed key = some terminalState) :
    antigravityRememberNativeIoTerminal confirmed key reported key = some terminalState := by
  simp [antigravityRememberNativeIoTerminal, antigravityRememberCommandTerminal, seen]

theorem antigravity_native_io_updates_only_the_observed_key
    (confirmed : AntigravityNativeIoKey → Option AntigravityNativeCommandStatus)
    (key other : AntigravityNativeIoKey) (different : other ≠ key) (reported : AntigravityNativeCommandStatus) :
    antigravityRememberNativeIoTerminal confirmed key reported other = confirmed other := by
  simp [antigravityRememberNativeIoTerminal, different]

theorem antigravity_native_io_new_kind_at_same_index_stays_active (index : Nat) :
    let confirmed := antigravityRememberNativeIoTerminal (fun _ => none) (index, .viewFile) .done
    antigravityNativeIoIdleEvidence confirmed (index, .codeAction) .running =
      ((index, .codeAction), .running) := by
  simp [antigravityNativeIoIdleEvidence, antigravityRememberNativeIoTerminal]

theorem antigravity_native_io_late_running_replay_keeps_idle_time
    (old now : Nat) (key : AntigravityNativeIoKey) (terminalState : AntigravityNativeCommandStatus)
    (confirmed : AntigravityNativeIoKey → Option AntigravityNativeCommandStatus)
    (seen : confirmed key = some terminalState) :
    antigravityNativeIoIdleTime old now (key, terminalState)
      (antigravityNativeIoIdleEvidence confirmed key .running) = old := by
  simp [antigravityNativeIoIdleTime, antigravityNativeIoIdleEvidence, seen]

theorem antigravity_native_io_first_terminal_advances_idle (old now : Nat) (key : AntigravityNativeIoKey) :
    let confirmed := antigravityRememberNativeIoTerminal (fun _ => none) key .done
    antigravityNativeIoIdleTime old now
      (antigravityNativeIoIdleEvidence (fun _ => none) key .running)
      (antigravityNativeIoIdleEvidence confirmed key .done) = now := by
  simp [antigravityNativeIoIdleTime, antigravityNativeIoIdleEvidence, antigravityRememberNativeIoTerminal,
    antigravityRememberCommandTerminal]

theorem antigravity_native_io_kind_change_advances_idle_with_same_status
    (old now index : Nat) (reported : AntigravityNativeCommandStatus)
    (first next : AntigravityNativeIoKind) (different : first ≠ next) :
    antigravityNativeIoIdleTime old now
      (antigravityNativeIoIdleEvidence (fun _ => none) (index, first) reported)
      (antigravityNativeIoIdleEvidence (fun _ => none) (index, next) reported) = now := by
  simp [antigravityNativeIoIdleTime, antigravityNativeIoIdleEvidence, different]

theorem antigravity_non_command_io_cancel_does_not_claim_status
    (key : AntigravityNativeIoKey) (nonCommand : key.2 ≠ .command) :
    let confirmed := antigravityRememberNativeIoTerminal (fun _ => none) key .canceled
    confirmed key = none ∧ antigravityNativeIoIdleEvidence confirmed key .canceled = (key, .canceled) := by
  simp [antigravityRememberNativeIoTerminal, antigravityNativeIoIdleEvidence, nonCommand]

/- The native step cache also recognizes CLEARED as a planner terminal status.
   The projected state governs idle and the retry fence. Tool declarations
   additionally require an eligible reported state, so a stale running
   reply cannot admit tools after an observed error. -/
def antigravityRememberPlannerTerminal (confirmed : Option AntigravityNativeCommandStatus)
    (reported : AntigravityNativeCommandStatus) : Option AntigravityNativeCommandStatus :=
  if reported = .cleared then
    if confirmed = some .done then some .cleared else confirmed.or (some .cleared)
  else antigravityRememberCommandTerminal confirmed reported

def antigravityPlannerIdleStatus (confirmed : Option AntigravityNativeCommandStatus)
    (reported : AntigravityNativeCommandStatus) : AntigravityNativeCommandStatus :=
  (antigravityRememberPlannerTerminal confirmed reported).getD reported

def antigravityInterruptedPlannerStatus : AntigravityNativeCommandStatus → Bool
  | .canceled | .error | .cleared => true
  | _ => false

def antigravityPlannerAdmitsNewTool (confirmed : Option AntigravityNativeCommandStatus)
    (reported : AntigravityNativeCommandStatus) : Bool :=
  !antigravityInterruptedPlannerStatus reported &&
    !antigravityInterruptedPlannerStatus (antigravityPlannerIdleStatus confirmed reported)

def antigravityPlannerUsesAcceptedTool (confirmed : Option AntigravityNativeCommandStatus)
    (reported : AntigravityNativeCommandStatus) (accepted : Bool) : Bool :=
  accepted && !antigravityInterruptedPlannerStatus (antigravityPlannerIdleStatus confirmed reported)

def antigravityPlannerCountsAsSettled : AntigravityNativeCommandStatus → Bool
  | .generating | .running => false
  | _ => true

def antigravityPlannerStatusIdleTime (old now : Nat) (previous : AntigravityNativeCommandStatus)
    (confirmed : Option AntigravityNativeCommandStatus) (reported : AntigravityNativeCommandStatus)
    (otherProgress : Bool) : Nat :=
  if otherProgress || decide (previous ≠ antigravityPlannerIdleStatus confirmed reported) then now else old

theorem antigravity_planner_replayed_running_keeps_done_idle_time (old now : Nat) :
    antigravityPlannerStatusIdleTime old now .done (some .done) .running false = old := rfl

theorem antigravity_planner_replayed_running_keeps_error_idle_time (old now : Nat) :
    antigravityPlannerStatusIdleTime old now .error (some .error) .running false = old := rfl

theorem antigravity_planner_forward_active_status_advances_idle_time (old now : Nat) :
    antigravityPlannerStatusIdleTime old now .generating none .running false = now := rfl

theorem antigravity_planner_first_terminal_advances_idle_time (old now : Nat) :
    antigravityPlannerStatusIdleTime old now .running none .done false = now := rfl

theorem antigravity_planner_terminal_replay_keeps_retry_fence_closed :
    let settled := antigravityPlannerCountsAsSettled (antigravityPlannerIdleStatus (some .done) .running)
    antigravityPlannerAllowedByErrorFence true (if settled then 1 else 0) false none false = false := rfl

theorem antigravity_planner_remembered_error_rejects_late_running_tool :
    antigravityPlannerAdmitsNewTool (some .error) .running = false := rfl

theorem antigravity_planner_reported_error_rejects_tool_after_done :
    antigravityPlannerAdmitsNewTool (some .done) .error = false := rfl

theorem antigravity_planner_late_done_tool_remains_admissible :
    antigravityPlannerAdmitsNewTool (some .done) .done = true := rfl

theorem antigravity_planner_done_tool_survives_conflicting_error_snapshot :
    antigravityPlannerUsesAcceptedTool (some .done) .error true = true := rfl

theorem antigravity_planner_independent_answer_progress_still_advances_idle_time
    (old now : Nat) (previous reported : AntigravityNativeCommandStatus)
    (confirmed : Option AntigravityNativeCommandStatus) :
    antigravityPlannerStatusIdleTime old now previous confirmed reported true = now := rfl

/- Activity and idle checks share planner admission. A false result
   reaches neither the row allocator nor the exact-ID owner registry.
   The owner is for one exact ID, and row numbers abstract the complete
   activity identities across native steps. -/
def antigravityObserveAdmittedPlannerTool (owner : AntigravityToolActivityOwner) (row : Nat)
    (confirmed : Option AntigravityNativeCommandStatus) (reported : AntigravityNativeCommandStatus) :
      AntigravityToolActivityOwner × Bool :=
  antigravityObserveToolActivity owner row (!antigravityPlannerAdmitsNewTool confirmed reported)

theorem antigravity_late_running_after_planner_error_preserves_tool_owner
    (owner : AntigravityToolActivityOwner) (row : Nat) :
    antigravityObserveAdmittedPlannerTool owner row (some .error) .running = (owner, false) := rfl

theorem antigravity_reported_planner_error_cannot_publish_tool_after_done
    (owner : AntigravityToolActivityOwner) (row : Nat) :
    antigravityObserveAdmittedPlannerTool owner row (some .done) .error = (owner, false) := rfl

theorem antigravity_reported_planner_cancel_cannot_publish_tool_after_done
    (owner : AntigravityToolActivityOwner) (row : Nat) :
    antigravityObserveAdmittedPlannerTool owner row (some .done) .canceled = (owner, false) := rfl

theorem antigravity_late_done_planner_can_register_tool_activity (row : Nat) :
    antigravityObserveAdmittedPlannerTool .unknown row (some .done) .done = (.attached row, true) := rfl

theorem antigravity_cleared_planner_cannot_replace_observed_tool_owner
    (owner : AntigravityToolActivityOwner) (row : Nat) :
    antigravityObserveAdmittedPlannerTool owner row (some .done) .cleared = (owner, false) ∧
    antigravityObserveAdmittedPlannerTool owner row
      (antigravityRememberPlannerTerminal (some .done) .cleared) .running = (owner, false) := by
  constructor <;> rfl

theorem antigravity_stale_planner_tool_does_not_claim_id_before_new_planner (stale fresh : Nat) :
    let prior := antigravityObserveAdmittedPlannerTool .unknown stale (some .error) .running
    antigravityObserveAdmittedPlannerTool prior.1 fresh none .running = (.attached fresh, true) := rfl

theorem antigravity_stale_planner_rewrite_preserves_code_action_target (published stale action fallback : Nat) :
    let owner := (antigravityObserveAdmittedPlannerTool (.attached published) stale (some .error) .running).1
    antigravityPickCodeActionRow none (.unique action) owner fallback = published := rfl

theorem antigravity_two_eligible_planners_still_leave_conflicting_id_unresolved
    (published conflicting : Nat) (distinct : published ≠ conflicting) :
    antigravityResolveToolOwner
      (antigravityObserveAdmittedPlannerTool (.attached published) conflicting none .running).1 = none :=
  antigravity_ambiguous_active_tool_results_retain_standalone_fallback published conflicting distinct

theorem antigravity_repeated_stale_planner_tools_preserve_activity_owner
    (owner : AntigravityToolActivityOwner) (rows : List Nat) :
    rows.foldl (fun current row => (antigravityObserveAdmittedPlannerTool current row (some .error) .running).1)
      owner = owner := by
  induction rows with
  | nil => rfl
  | cons row rest ih =>
    simpa [List.foldl, antigravity_late_running_after_planner_error_preserves_tool_owner] using ih

/- Preview input uses the reported and retained status. Verified final
   text is read from the native completion independently of this gate;
   verified abstracts the existing raw completion and text checks. -/
def antigravityPlannerAllowsPreview (confirmed : Option AntigravityNativeCommandStatus)
    (reported : AntigravityNativeCommandStatus) : Bool :=
  decide (reported ≠ .canceled ∧ confirmed ≠ some .canceled)

def antigravityVerifiedPlannerText (verified : Bool) (nativeAnswer : Option String) : Option String :=
  if verified then nativeAnswer else none

theorem antigravity_planner_remembers_first_canceled_status :
    antigravityRememberPlannerTerminal none .canceled = some .canceled := rfl

theorem antigravity_planner_first_cancel_advances_idle_time (old now : Nat) :
    antigravityPlannerStatusIdleTime old now .running none .canceled false = now := rfl

theorem antigravity_canceled_planner_running_replay_keeps_idle_time (old now : Nat) :
    let confirmed := antigravityRememberPlannerTerminal none .canceled
    antigravityPlannerStatusIdleTime old now .canceled confirmed .running false = old := rfl

theorem antigravity_canceled_planner_late_done_does_not_replace_idle_status :
    let confirmed := antigravityRememberPlannerTerminal none .canceled
    antigravityPlannerIdleStatus confirmed .done = .canceled := rfl

theorem antigravity_canceled_planner_running_replay_preserves_tool_owner
    (owner : AntigravityToolActivityOwner) (row : Nat) :
    let confirmed := antigravityRememberPlannerTerminal none .canceled
    antigravityObserveAdmittedPlannerTool owner row confirmed .running = (owner, false) := rfl

theorem antigravity_distinct_planner_can_claim_tool_after_canceled_replay (stale fresh : Nat) :
    let confirmed := antigravityRememberPlannerTerminal none .canceled
    let prior := antigravityObserveAdmittedPlannerTool .unknown stale confirmed .running
    antigravityObserveAdmittedPlannerTool prior.1 fresh none .running = (.attached fresh, true) := rfl

theorem antigravity_canceled_planner_replay_cannot_publish_preview :
    let confirmed := antigravityRememberPlannerTerminal none .canceled
    antigravityPlannerAllowsPreview confirmed .running = false := rfl

theorem antigravity_reported_cancel_still_blocks_preview_after_confirmed_done :
    antigravityPlannerAllowsPreview (some .done) .canceled = false := rfl

theorem antigravity_verified_final_text_is_independent_of_canceled_preview (text : String) :
    let confirmed := antigravityRememberPlannerTerminal none .canceled
    antigravityPlannerAllowsPreview confirmed .done = false ∧
      antigravityVerifiedPlannerText true (some text) = some text := by
  exact ⟨rfl, rfl⟩

theorem antigravity_blocked_preview_cannot_supply_unverified_result (text : String) :
    antigravityVerifiedPlannerText false (some text) = none := rfl

#print axioms complete_has_bounded_terminal
#print axioms incomplete_keeps_previous
#print axioms repeated_cursor_is_unavailable
#print axioms capped_prefix_counterexample
#print axioms terminal_on_last_allowed_page_is_complete
#print axioms validated_nodes_keep_every_positive_number
#print axioms invalid_page_discards_the_prefix
#print axioms null_node_on_terminal_page_counterexample
#print axioms genuine_empty_terminal_page_is_complete
#print axioms accepted_distinct_count_matches_report
#print axioms count_drift_preserves_prior_signal
#print axioms overlap_hides_missing_pr_counterexample
#print axioms complete_overlap_and_valid_empty_are_accepted
#print axioms adaptive_plan_respects_page_and_row_limits
#print axioms ordinary_repository_keeps_standard_pages
#print axioms adaptive_pages_recover_111_prs
#print axioms out_of_capacity_keeps_prior_signal
#print axioms comment_backfill_preserves_scan_limit
#print axioms request_fits_both_budgets
#print axioms exhausted_deadline_admits_no_request
#print axioms late_list_reply_keeps_prior_result
#print axioms late_comment_does_not_replace_list_or_complete_coverage
#print axioms comment_deadline_counterexample
#print axioms backfill_targets_exactly_matching_incomplete_comments
#print axioms unmatched_pr_cannot_consume_first_comment_request
#print axioms only_remaining_request_reaches_matching_pr_counterexample
#print axioms required_coverage_at_completion_is_in_the_plan
#print axioms skip_only_below_the_threshold
#print axioms exact_threshold_keeps_coverage
#print axioms unknown_anchor_or_possible_bypass_keeps_coverage
#print axioms using_plan_time_alone_loses_a_threshold_crossing
#print axioms unknown_comment_flag_cannot_establish_coverage
#print axioms unknown_comment_flag_keeps_independent_coverage
#print axioms complete_comment_terminal_page_needs_no_cursor
#print axioms older_comment_request_needs_explicit_continuation
#print axioms missing_terminal_marker_counterexample
#print axioms unreadable_node_blocks_coverage_from_the_whole_page
#print axioms unreadable_comment_page_preserves_prior_evidence
#print axioms missing_comment_connection_cannot_change_coverage
#print axioms genuine_empty_comment_page_differs_from_unreadable_row
#print axioms readable_comment_reply_still_supplies_independent_coverage
#print axioms newer_unidentified_reply_keeps_the_prior_signal
#print axioms older_unidentified_reply_cannot_change_a_verified_reply
#print axioms verified_author_at_same_time_is_decisive
#print axioms maintainer_at_same_time_cannot_resolve_unknown_actor
#print axioms treating_unknown_member_as_maintainer_changes_coverage
#print axioms absent_creator_does_not_establish_reply_role
#print axioms restoring_creator_identity_can_change_the_reply_role
#print axioms absent_creator_keeps_the_verified_signal
#print axioms known_bot_is_ignored_without_creator_even_with_association
#print axioms known_different_creator_preserves_irrelevant_reply
#print axioms unknown_author_keeps_verified_scope
#print axioms known_author_membership_remains_dual
#print axioms independent_exclusion_needs_no_author_evidence
#print axioms unfiltered_scope_needs_no_author_evidence
#print axioms unknown_membership_backfill_only_when_age_could_exclude
#print axioms invalid_repository_items_keep_the_verified_result
#print axioms unavailable_repository_keeps_the_verified_result
#print axioms genuinely_empty_repository_can_publish_a_removal
#print axioms no_repository_has_a_distinct_complete_input
#print axioms old_empty_fallback_changes_the_result_of_invalid_items
#print axioms repository_row_check_is_sound_and_complete
#print axioms valid_repository_rows_keep_every_number_in_order
#print axioms invalid_repository_rows_preserve_the_verified_result
#print axioms valid_repository_rows_publish_the_verified_input
#print axioms verified_empty_rows_can_publish_a_removal
#print axioms dropping_an_unreadable_row_can_publish_a_false_removal
#print axioms duplicate_repository_numbers_preserve_the_verified_result
#print axioms unordered_request_changes_time_remains_unknown
#print axioms known_absence_and_unknown_request_changes_time_are_distinct
#print axioms independently_excluded_rows_remain_excluded
#print axioms unknown_age_is_included_iff_verified_author_reply_can_bypass
#print axioms unknown_age_cannot_establish_a_verified_exclusion
#print axioms unknown_age_preserves_prior_without_reply_bypass
#print axioms treating_unknown_age_as_recent_can_publish_a_false_removal
#print axioms unknown_age_comment_backfill_requires_available_reply_bypass_and_known_author
#print axioms unresolved_reply_times_agree_iff_matching_roles
#print axioms undated_reply_decision_is_sound_and_complete
#print axioms same_role_undated_reply_preserves_the_known_decision
#print axioms undated_unknown_actor_cannot_qualify_reply
#print axioms unreadable_maintainer_time_preserves_prior
#print axioms skipping_an_undated_maintainer_can_publish_a_false_bypass
#print axioms review_window_check_is_sound_and_complete
#print axioms truncated_and_verified_empty_review_windows_are_distinct
#print axioms a_null_review_cannot_be_covered_by_a_matching_count
#print axioms duplicate_reviews_cannot_supply_distinct_coverage
#print axioms review_scope_can_publish_iff_coverage_is_sufficient
#print axioms incomplete_required_reviews_keep_the_prior_result
#print axioms independent_exclusion_survives_unreadable_reviews
#print axioms interpreting_an_unreadable_window_as_absence_can_publish_a_false_removal
#print axioms recovered_older_reviews_have_exact_distinct_coverage
#print axioms older_review_recovery_requires_terminal_within_budget
#print axioms head_or_count_drift_or_late_review_preserves_prior
#print axioms cross_page_duplicate_review_cannot_replace_prior
#print axioms repeated_older_review_cursor_cannot_replace_prior
#print axioms one_verified_older_page_can_recover_review_twenty_one
#print axioms review_and_comment_reads_share_both_budgets
#print axioms accepted_older_comments_have_exact_pr_and_head
#print axioms unbound_older_comments_preserve_prior
#print axioms verified_matching_older_comments_preserve_their_decision
#print axioms matching_maintainer_reply_keeps_a_verified_exclusion
#print axioms ignoring_comment_head_can_publish_a_false_author_bypass
#print axioms a_visited_comment_cursor_cannot_contribute_payload
#print axioms looping_comment_backfill_preserves_prior
#print axioms independent_reply_on_fresh_page_survives_a_cyclic_continuation
#print axioms distinct_comments_can_reach_verified_end_at_budget
#print axioms accepted_reviews_require_observable_revision_agreement
#print axioms any_older_review_revision_mismatch_preserves_prior
#print axioms changed_review_decision_with_equal_timestamp_cannot_publish
#print axioms changed_review_timestamp_with_equal_decision_cannot_remove
#print axioms consistent_nullable_decisions_preserve_recovered_coverage
#print axioms missing_last_review_revision_cannot_be_treated_as_a_null_decision
#print axioms accepted_older_reviews_require_an_unchanged_first_window
#print axioms same_review_id_with_changed_fields_preserves_prior
#print axioms missing_last_first_window_readback_preserves_prior
#print axioms verified_first_windows_allow_terminal_recovery
#print axioms changed_first_window_order_or_boundary_cannot_complete
#print axioms accepted_recovery_requires_every_consumed_review_page_to_agree
#print axioms changed_consumed_review_pages_preserve_prior
#print axioms matching_consumed_review_pages_preserve_verified_coverage
#print axioms changed_first_consumed_review_is_detected_after_a_matching_second_readback
#print axioms missing_consumed_review_readback_cannot_complete
#print axioms older_review_request_bounds_rows_including_readbacks
#print axioms accepted_nested_checks_require_matching_head
#print axioms foreign_or_unbound_checks_preserve_prior
#print axioms verified_empty_head_checks_and_missing_checks_have_distinct_results
#print axioms direct_pr_checks_remain_authoritative
#print axioms independent_exclusion_survives_unavailable_checks
#print axioms genuine_current_head_check_failure_can_publish
#print axioms check_context_window_check_is_sound_and_complete
#print axioms incomplete_check_context_window_preserves_prior
#print axioms terminal_check_window_at_cap_differs_from_truncated_prefix
#print axioms duplicate_check_ids_do_not_establish_complete_coverage
#print axioms absent_terminal_marker_and_verified_empty_checks_are_distinct
#print axioms matching_reported_count_cannot_override_a_check_continuation
#print axioms over_cap_checks_cannot_be_verified_as_a_requested_window
#print axioms published_check_tally_counts_every_observed_check
#print axioms an_unclassified_check_blocks_a_complete_tally
#print axioms unresolved_check_conclusion_preserves_prior_failure
#print axioms known_failure_with_an_unclassified_check_preserves_prior
#print axioms known_check_outcomes_keep_their_counts
#print axioms selected_nested_clock_requires_matching_head
#print axioms direct_head_clock_takes_precedence
#print axioms verified_head_clock_can_reset_stall
#print axioms foreign_head_clock_cannot_reset_stall
#print axioms unavailable_head_clock_is_material_iff_it_can_advance_the_anchor
#print axioms a_known_stall_anchor_is_the_maximum_of_trusted_clocks
#print axioms unresolved_head_clock_preserves_any_prior_scope
#print axioms independent_exclusion_can_publish_despite_unresolved_head_clock
#print axioms accepting_or_dropping_an_unbound_clock_can_publish_unsupported_scope
#print axioms older_comment_decision_checks_revision_and_all_windows
#print axioms changed_comment_readback_keeps_the_previous_scope
#print axioms matching_comment_readbacks_allow_independent_or_terminal_coverage
#print axioms equal_comment_revision_can_hide_a_changed_latest_window
#print axioms missing_first_consumed_comment_page_is_detected_with_a_matching_second
#print axioms older_comment_request_bounds_rows_including_readbacks
#print axioms published_open_pr_list_requires_all_consumed_windows
#print axioms changed_open_pr_window_keeps_the_previous_observation
#print axioms one_page_open_pr_list_needs_no_readbacks
#print axioms complete_distinct_count_can_hide_an_open_pr_generation_change
#print axioms matching_latest_readback_cannot_hide_a_changed_first_open_pr_window
#print axioms open_pr_request_bounds_rows_including_readbacks
#print axioms carried_check_tally_is_published_iff_both_reads_agree
#print axioms changed_or_unreadable_carried_checks_keep_prior
#print axioms independently_excluded_carried_checks_allow_an_observation
#print axioms same_check_total_can_hide_a_changed_carried_result
#print axioms a_page_without_check_readbacks_cannot_complete_when_below_capacity
#print axioms terminal_request_bounds_check_context_rows
#print axioms published_carried_review_requires_both_windows
#print axioms changed_or_missing_carried_review_keeps_prior
#print axioms independent_exclusion_with_unreadable_carried_review_can_publish
#print axioms corroborated_carried_review_keeps_older_recovery_decision
#print axioms unchanged_review_id_and_count_can_hide_a_changed_declaration
#print axioms terminal_request_bounds_nested_review_rows
#print axioms published_carried_reply_requires_both_readable_comment_windows
#print axioms changed_carried_comments_keep_reply_dependent_scope
#print axioms scope_independent_of_replies_can_publish_despite_comment_drift
#print axioms corroborated_carried_comments_keep_older_recovery_decision
#print axioms unchanged_comment_cursor_can_hide_a_changed_reply_actor
#print axioms terminal_request_bounds_nested_recent_comment_rows
#print axioms terminal_request_bounds_combined_nested_rows
#print axioms terminal_scope_can_include_iff_no_gate_is_unknown_or_excludes
#print axioms decisive_unknown_terminal_scope_retains_prior
#print axioms verified_terminal_exclusion_overrides_other_scope_unknowns
#print axioms verified_terminal_fields_may_reverse_an_earlier_scope_decision
#print axioms treating_unknown_mergeability_as_nonconflicting_can_publish_unsupported_scope
#print axioms terminal_request_bounds_scope_readback_fields
#print axioms approval_scope_with_unknown_author_retains_prior
#print axioms unreadable_terminal_merge_state_keeps_prior
#print axioms independent_exclusion_can_publish_without_terminal_merge_state
#print axioms terminal_merge_state_replaces_earlier_marker_preserving_other_gates
#print axioms treating_unknown_merge_state_as_clean_can_clear_a_published_block
#print axioms terminal_merge_state_readback_adds_at_most_95_scalar_fields
#print axioms published_pr_metadata_uses_all_four_terminal_fields
#print axioms unreadable_terminal_pr_metadata_keeps_prior
#print axioms independent_exclusion_can_publish_without_terminal_pr_metadata
#print axioms defaulting_unreadable_terminal_metadata_can_publish_a_false_change
#print axioms terminal_metadata_readbacks_bound_added_and_total_fields
#print axioms multi_pr_supplement_needs_a_matching_joint_readback
#print axioms single_pr_supplement_keeps_its_existing_readback
#print axioms missing_joint_budget_leaves_multi_pr_supplements_unpublished
#print axioms independently_excluded_supplement_does_not_block_verified_prs
#print axioms sequential_comment_supplements_can_publish_a_mixed_scope
#print axioms joint_comment_readback_uses_one_remaining_request
#print axioms joint_comment_readback_row_budget
#print axioms multi_pr_review_supplement_requires_exact_joint_readback
#print axioms changed_review_discards_dependent_comment_even_if_comment_matches
#print axioms matching_review_survives_changed_comment
#print axioms missing_common_readback_keeps_both_supplements_unpublished
#print axioms single_pr_readbacks_keep_their_existing_path
#print axioms sequential_review_supplements_can_publish_a_mixed_scope
#print axioms mixed_readback_keeps_a_matching_independent_comment
#print axioms joint_supplement_readback_budgets
#print axioms multi_pr_supplement_requires_matching_repository_readback
#print axioms changed_terminal_projection_precludes_older_supplement
#print axioms changed_open_window_precludes_older_supplement
#print axioms single_pr_one_supplement_keeps_its_existing_readback
#print axioms no_supplement_needs_no_joint_readback
#print axioms both_older_sources_on_one_pr_need_a_budgeted_repository_readback
#print axioms one_supplement_mixed_with_a_terminal_pr_can_false_publish
#print axioms single_pr_two_older_sources_keep_prior_without_budget
#print axioms coherent_single_pr_older_replies_still_select_the_pr
#print axioms mixing_one_pr_older_review_and_comment_can_false_remove
#print axioms matching_older_comment_cannot_use_a_different_review_anchor
#print axioms repository_joint_readback_accounts_for_terminal_rows
#print axioms changed_recent_window_keeps_prior_and_independent_verdict
#print axioms missing_recent_window_keeps_prior_in_both_directions
#print axioms coherent_older_and_recent_reply_evidence_publishes
#print axioms mixing_older_review_with_stale_recent_reply_can_false_remove
#print axioms mixing_older_reply_with_stale_recent_review_can_false_remove
#print axioms supplemental_request_includes_both_recent_windows_with_bounded_rows
#print axioms repository_only_unavailability_preserves_poll_state
#print axioms repository_only_repeat_failure_leaves_the_next_due_monitor_eligible
#print axioms combined_independent_change_polls_once_without_replacing_prs
#print axioms unchanged_independent_sources_do_not_consume_a_poll
#print axioms unavailable_repository_always_retains_the_trusted_prs
#print axioms combined_scope_publishes_independent_change_without_recovery
#print axioms rejected_poll_cannot_replace_a_published_snapshot
#print axioms matching_hash_from_another_poll_cannot_publish
#print axioms matching_poll_with_another_hash_cannot_publish
#print axioms a_lost_poll_reply_recovers_the_exact_committed_snapshot
#print axioms staging_another_poll_keeps_a_recovered_commit
#print axioms uncommitted_pr_43_does_not_replace_committed_pr_42
#print axioms changed_monitor_scope_preserves_poll_snapshot_and_due_time
#print axioms equivalent_normalized_scope_allows_the_poll
#print axioms scope_edit_first_rejects_old_read_and_recovery_commits_once
#print axioms poll_first_remains_committed_when_the_editor_runs_afterward
#print axioms excluding_drafts_cannot_commit_the_stale_draft_pr_43
#print axioms repository_change_rejects_without_advancing_poll_state
#print axioms observed_no_repository_rejects_a_new_selector
#print axioms matching_repository_selector_commits
#print axioms unguarded_legacy_monitor_keeps_its_request_behavior
#print axioms retry_under_the_new_repository_commits_the_fresh_observation
#print axioms switched_repository_cannot_publish_old_repository_pr_43
#print axioms aborted_repository_poll_can_restage_after_losing_its_reply
#print axioms a_reserved_poll_keeps_its_original_snapshot_candidate
#print axioms missing_effect_evidence_blocks_advancement_retry
#print axioms fresh_zero_effect_evidence_allows_bounded_retry
#print axioms replay_requires_original_turn_effects
#print axioms replay_with_verified_zero_original_effects_can_retry
#print axioms original_quota_use_blocks_a_replay_despite_current_zero_effects
#print axioms durable_spend_overrides_current_and_original_zero_flags
#print axioms merging_unknown_governance_spend_cannot_authorize_retry
#print axioms merging_two_proven_zero_governance_results_preserves_retry
#print axioms pre_dispatch_retry_requires_exact_evidence
#print axioms pre_dispatch_missing_start_holds_even_when_other_fields_are_complete
#print axioms pre_dispatch_known_start_holds_even_when_other_fields_are_complete
#print axioms pre_dispatch_persisted_unstarted_failure_waits_for_cooldown
#print axioms legacy_monitor_retry_requires_complete_no_poll_journal
#print axioms legacy_monitor_retry_requires_readable_journal
#print axioms legacy_monitor_retry_rejects_a_missing_poll_row
#print axioms legacy_monitor_retry_holds_when_a_poll_was_recorded
#print axioms legacy_monitor_retry_requires_the_terminal_failure
#print axioms legacy_monitor_retry_accepts_a_complete_unpolled_failure
#print axioms typed_monitor_restart_requires_positive_journal_evidence
#print axioms typed_monitor_restart_rejects_a_missing_observation
#print axioms typed_monitor_restart_holds_a_gap_despite_other_clearance
#print axioms monitor_compaction_retains_failed_native_evidence
#print axioms an_aged_unpolled_watch_stays_recoverable_after_compaction
#print axioms a_previously_compacted_gap_is_still_unproven
#print axioms invalid_source_before_buffered_flush_preserves_all_persisted_bytes
#print axioms malformed_source_at_trim_withholds_replacement_and_marker
#print axioms duplicate_sequence_blocks_compaction_even_when_a_replay_row_exists
#print axioms valid_compaction_preserves_durable_rows_and_existing_sequence_gaps
#print axioms valid_journal_without_replay_rows_only_marks_the_revision
#print axioms chat_replay_rejects_a_change_time_only_revision
#print axioms legacy_compaction_marker_cannot_skip_a_present_journal
#print axioms current_stamp_preserves_an_unchanged_replay_or_compaction_hit
#print axioms absent_journal_marker_cannot_skip_a_present_journal
#print axioms absent_journal_marker_stays_compatible
#print axioms steward_target_edit_retries_when_only_ctime_changes
#print axioms steward_unrelated_registry_edit_keeps_backoff
#print axioms steward_unchanged_registry_stamp_reuses_the_goal_witness
#print axioms steward_mtime_change_still_reloads_the_goal_witness
#print axioms steward_registry_read_error_is_not_cached
#print axioms steward_recovered_registry_read_releases_backoff_without_a_stamp_change
#print axioms steward_same_registry_error_keeps_failure_backoff
#print axioms steward_valid_registry_snapshot_reuses_its_goal_digest
#print axioms steward_absent_registry_is_not_a_cached_snapshot
#print axioms steward_registry_missing_bytes_are_not_a_parsed_empty_snapshot
#print axioms steward_decoded_registry_without_the_goal_is_reusable
#print axioms steward_transient_absence_does_not_hide_recovered_goal
#print axioms steward_restored_registry_without_the_goal_still_keeps_backoff
#print axioms steward_stable_registry_read_binds_to_the_open_file
#print axioms steward_changed_open_registry_is_not_cached
#print axioms steward_short_registry_read_is_not_cached
#print axioms steward_restored_registry_cannot_reuse_a_replacement_goal_digest
#print axioms steward_unchanged_opened_registry_still_reuses_its_digest
#print axioms chat_changed_descriptor_never_publishes_replay_rows
#print axioms chat_restored_route_cannot_reuse_rows_from_a_different_file
#print axioms chat_append_does_not_publish_rows_with_a_different_prefix
#print axioms chat_post_append_path_switch_cannot_relabel_the_written_rows
#print axioms chat_stable_append_still_reuses_its_complete_ordered_prefix
#print axioms chat_mismatched_append_descriptor_cannot_repair_or_write_the_alternate
#print axioms chat_append_with_an_absent_prefix_cannot_write_a_newly_present_journal
#print axioms chat_append_cannot_create_a_replacement_for_an_observed_journal
#print axioms chat_append_still_repairs_and_writes_the_matching_descriptor
#print axioms chat_append_still_creates_a_new_journal_for_an_absent_prefix
#print axioms chat_compaction_refuses_publication_after_source_replacement
#print axioms chat_compaction_still_publishes_from_the_current_source
#print axioms chat_compaction_marker_does_not_cover_a_replacement_after_verified_publication
#print axioms chat_unverified_compaction_output_is_not_marked
#print axioms chat_noop_compaction_marks_only_the_observed_source
#print axioms chat_compacted_append_retry_keeps_the_recorded_sequence
#print axioms chat_compacted_sequence_does_not_acknowledge_a_different_append_id
#print axioms chat_live_append_evidence_takes_precedence_over_a_compacted_receipt
#print axioms chat_a_second_compaction_retains_the_first_append_identity
#print axioms chat_fully_compacted_journal_allocates_above_the_sequence_floor
#print axioms ordinary_queue_does_not_load_antigravity_turn_setup
#print axioms antigravity_turn_still_loads_its_reader_setup
#print axioms antigravity_loopback_http_does_not_require_tls_initialization
#print axioms antigravity_rpc_rejects_nonloopback_or_https
#print axioms antigravity_rpc_does_not_follow_redirects
#print axioms antigravity_nonobject_json_cannot_acknowledge_a_request
#print axioms antigravity_blank_rpc_acknowledgement_remains_valid
#print axioms antigravity_json_object_rpc_reply_remains_valid
#print axioms antigravity_malformed_json_remains_a_transport_failure
#print axioms antigravity_http_error_precedes_response_shape
#print axioms antigravity_invalid_utf8_cannot_acknowledge_an_object
#print axioms antigravity_valid_unicode_object_still_acknowledges
#print axioms antigravity_valid_blank_encoded_reply_still_acknowledges
#print axioms antigravity_valid_utf8_does_not_bypass_json_object_validation
#print axioms antigravity_http_error_precedes_encoding_validation
#print axioms antigravity_nonstandard_numeric_token_cannot_acknowledge_an_object
#print axioms antigravity_valid_numeric_object_still_acknowledges
#print axioms antigravity_blank_reply_needs_no_numeric_tokens
#print axioms antigravity_standard_numbers_do_not_bypass_encoding_validation
#print axioms antigravity_http_error_precedes_numeric_validation
#print axioms antigravity_float_overflow_cannot_acknowledge_an_object
#print axioms antigravity_representable_float_still_acknowledges_an_object
#print axioms antigravity_blank_reply_needs_no_float_conversion
#print axioms antigravity_finite_check_preserves_nonstandard_token_failure
#print axioms antigravity_http_error_precedes_float_overflow
#print axioms antigravity_object_names_unique_iff
#print axioms antigravity_acknowledgment_preserved_iff_all_objects_have_unique_names
#print axioms antigravity_duplicate_names_cannot_acknowledge_a_reply
#print axioms antigravity_same_name_in_separate_objects_still_acknowledges
#print axioms antigravity_blank_reply_has_no_object_names
#print axioms antigravity_http_error_precedes_object_name_validation
#print axioms antigravity_object_name_validation_preserves_invalid_replies
#print axioms antigravity_blank_body_iff_json_whitespace
#print axioms antigravity_non_json_whitespace_keeps_parser_outcome
#print axioms antigravity_empty_body_still_acknowledges
#print axioms antigravity_json_whitespace_still_acknowledges
#print axioms antigravity_form_feed_is_not_a_blank_acknowledgment
#print axioms antigravity_nonbreaking_space_is_not_a_blank_acknowledgment
#print axioms antigravity_http_error_precedes_blank_body
#print axioms antigravity_blank_body_requires_valid_utf8
#print axioms antigravity_scalar_strings_iff
#print axioms antigravity_scalar_reply_acceptance_iff
#print axioms antigravity_surrogate_in_any_decoded_string_is_a_transport_failure
#print axioms antigravity_adjacent_scalars_and_supplementary_scalars_survive
#print axioms antigravity_first_high_surrogate_is_rejected
#print axioms antigravity_last_low_surrogate_is_rejected
#print axioms antigravity_blank_reply_has_no_scalar_validation_failure
#print axioms antigravity_http_failure_precedes_scalar_validation
#print axioms antigravity_scalar_validation_preserves_invalid_reply
#print axioms antigravity_integer_quota_accepted_iff_zero_or_one
#print axioms antigravity_integer_quota_rejects_values_above_one
#print axioms antigravity_integer_quota_rejects_negative_values
#print axioms antigravity_integer_quota_preserves_zero_and_one
#print axioms antigravity_finite_quota_keeps_exact_value_in_range
#print axioms antigravity_finite_quota_rejects_values_out_of_range
#print axioms antigravity_quota_rejects_nonfinite_and_nonnumeric_values
#print axioms antigravity_omitted_quota_fraction_preserves_zero_default
#print axioms antigravity_timeout_acceptance_iff
#print axioms antigravity_timeout_preserves_omission
#print axioms antigravity_timeout_preserves_positive_finite_conversion
#print axioms antigravity_timeout_rejects_nonpositive_finite_value
#print axioms antigravity_timeout_rejects_nonfinite_value
#print axioms antigravity_timeout_rejects_nonnumeric_value
#print axioms antigravity_timeout_normalizes_overflow_to_invalid_argument
#print axioms antigravity_timeout_validation_never_leaks_arithmetic_error
#print axioms antigravity_malformed_trajectory_count_never_rotates
#print axioms antigravity_malformed_summary_count_never_rotates
#print axioms antigravity_negative_count_blocks_both_resume_reads
#print axioms antigravity_explicit_zero_count_ignores_nonempty_list
#print axioms antigravity_missing_trajectory_count_uses_step_list
#print axioms antigravity_missing_summary_count_never_rotates
#print axioms antigravity_valid_count_at_limit_rotates_on_both_reads
#print axioms antigravity_ineligible_rotation_preserves_only_trajectory_resume
#print axioms antigravity_summary_rotation_checks_threshold
#print axioms antigravity_malformed_count_cannot_emit_input_anchor
#print axioms antigravity_missing_count_cannot_emit_input_anchor
#print axioms antigravity_negative_count_cannot_emit_input_anchor
#print axioms antigravity_active_cascade_cannot_emit_input_anchor
#print axioms antigravity_explicit_zero_is_valid_input_anchor
#print axioms antigravity_valid_count_below_limit_preserves_input_anchor
#print axioms antigravity_rollover_resets_admitted_input_anchor
#print axioms antigravity_input_anchor_requires_idle_and_valid_count
#print axioms antigravity_malformed_trajectory_poll_count_cancels
#print axioms antigravity_missing_trajectory_poll_count_cancels
#print axioms antigravity_malformed_summary_poll_count_cannot_use_alias
#print axioms antigravity_negative_poll_count_cannot_use_alias
#print axioms antigravity_missing_summary_poll_count_can_use_valid_alias
#print axioms antigravity_malformed_summary_alias_cancels
#print axioms antigravity_explicit_poll_zero_takes_precedence
#print axioms antigravity_valid_trajectory_poll_preserves_count
#print axioms antigravity_poll_observation_requires_checked_count
#print axioms antigravity_cancel_identity_acceptance_iff
#print axioms antigravity_cancel_ack_requires_idle_and_consistent_identity
#print axioms antigravity_matching_idle_identity_confirms_cancel
#print axioms antigravity_status_only_idle_reply_can_confirm_cancel
#print axioms antigravity_active_status_never_confirms_cancel
#print axioms antigravity_foreign_top_level_identity_cannot_confirm_cancel
#print axioms antigravity_foreign_nested_identity_cannot_confirm_cancel
#print axioms antigravity_malformed_trajectory_identity_cannot_confirm_cancel
#print axioms antigravity_idle_summary_is_decisive
#print axioms antigravity_running_summary_is_decisive
#print axioms antigravity_unavailable_idle_probe_is_not_idle
#print axioms antigravity_status_only_fallback_can_report_idle
#print axioms antigravity_matching_trajectory_fallback_can_report_idle
#print axioms antigravity_foreign_top_level_fallback_is_not_idle
#print axioms antigravity_foreign_nested_fallback_is_not_idle
#print axioms antigravity_malformed_trajectory_fallback_is_not_idle
#print axioms antigravity_idle_fallback_requires_status_and_identity
#print axioms antigravity_checked_summary_requires_key_and_identity
#print axioms antigravity_matching_summary_preserves_status
#print axioms antigravity_omitted_summary_identity_preserves_status
#print axioms antigravity_foreign_declared_summary_is_unavailable
#print axioms antigravity_malformed_summary_identity_is_unavailable
#print axioms antigravity_foreign_summary_key_is_unavailable
#print axioms antigravity_foreign_summary_uses_readiness_fallback
#print axioms antigravity_valid_summary_stays_decisive
#print axioms antigravity_foreign_nested_identity_blocks_direct_resume
#print axioms antigravity_foreign_top_level_identity_blocks_direct_resume
#print axioms antigravity_malformed_nested_identity_blocks_direct_resume
#print axioms antigravity_matching_running_identity_can_resume_at_the_limit
#print axioms antigravity_matching_idle_identity_can_rotate_at_the_limit
#print axioms antigravity_omitted_identity_keeps_resume_list_fallback
#print axioms antigravity_direct_resume_requires_compatible_identity
#print axioms antigravity_direct_rotation_requires_compatible_identity
#print axioms antigravity_foreign_nested_pre_send_identity_blocks_anchor
#print axioms antigravity_foreign_top_level_pre_send_identity_blocks_anchor
#print axioms antigravity_malformed_pre_send_identity_blocks_anchor
#print axioms antigravity_legacy_pre_send_reply_keeps_zero_anchor
#print axioms antigravity_matching_active_pre_send_reply_blocks_anchor
#print axioms antigravity_matching_pre_send_rollover_keeps_zero_anchor
#print axioms antigravity_scoped_pre_send_anchor_requires_identity
#print axioms antigravity_matching_identity_preserves_pre_send_count_rules
#print axioms antigravity_foreign_nested_poll_identity_cancels
#print axioms antigravity_foreign_top_level_poll_identity_cancels
#print axioms antigravity_malformed_poll_trajectory_identity_cancels
#print axioms antigravity_matching_poll_identity_preserves_count
#print axioms antigravity_omitted_poll_identity_preserves_count
#print axioms antigravity_matching_poll_identity_still_checks_count
#print axioms antigravity_poll_observation_requires_matching_identity
#print axioms antigravity_scoped_poll_observation_preserves_checked_count
#print axioms antigravity_foreign_top_level_step_page_cancels
#print axioms antigravity_foreign_nested_step_page_cancels
#print axioms antigravity_malformed_step_page_cancels
#print axioms antigravity_matching_step_pages_are_accepted
#print axioms antigravity_legacy_step_pages_are_accepted
#print axioms antigravity_late_foreign_step_page_discards_partial_read
#print axioms antigravity_late_transient_step_page_retries
#print axioms antigravity_step_batch_acceptance_requires_all_page_identities
#print axioms antigravity_read_only_foreign_first_page_withholds_proof
#print axioms antigravity_read_only_foreign_confirmation_withholds_proof
#print axioms antigravity_read_only_malformed_confirmation_withholds_proof
#print axioms antigravity_read_only_unavailable_confirmation_withholds_proof
#print axioms antigravity_read_only_legacy_pages_preserve_proof
#print axioms antigravity_read_only_matching_pages_preserve_proof
#print axioms antigravity_read_only_proof_requires_other_evidence
#print axioms antigravity_read_only_proof_requires_all_page_identities
#print axioms antigravity_foreign_step_page_withholds_failed_report
#print axioms antigravity_later_foreign_step_page_withholds_retry_input
#print axioms antigravity_independent_malformed_step_page_withholds_evidence
#print axioms antigravity_independent_unavailable_step_page_withholds_evidence
#print axioms antigravity_independent_legacy_step_pages_preserve_evidence
#print axioms antigravity_independent_matching_step_pages_preserve_evidence
#print axioms antigravity_independent_step_observation_requires_other_evidence
#print axioms antigravity_independent_step_observation_requires_all_page_identities
#print axioms antigravity_foreign_initial_snapshot_has_no_evidence
#print axioms antigravity_foreign_final_snapshot_has_no_evidence
#print axioms antigravity_null_final_snapshot_has_no_evidence
#print axioms antigravity_top_level_match_cannot_replace_required_nested_identity
#print axioms antigravity_compatible_snapshots_preserve_other_checks
#print axioms antigravity_snapshot_evidence_requires_both_boundaries
#print axioms antigravity_legacy_failure_snapshot_can_read_capacity
#print axioms antigravity_incompatible_failure_snapshot_cannot_read_capacity
#print axioms antigravity_running_failure_snapshot_cannot_read_capacity
#print axioms antigravity_timeout_final_answer_suppresses_capacity
#print axioms antigravity_timeout_modified_answer_suppresses_capacity
#print axioms antigravity_timeout_tool_progress_preserves_observation
#print axioms antigravity_timeout_status_only_legacy_retry_is_available
#print axioms antigravity_timeout_final_evidence_suppresses_retry
#print axioms antigravity_timeout_observation_requires_compatible_idle_snapshot
#print axioms antigravity_timeout_retry_rechecks_timeout_and_quota
#print axioms antigravity_timeout_already_retried_cannot_retry
#print axioms antigravity_timeout_legacy_without_paging_preserves_inline_guard
#print axioms antigravity_timeout_verified_inline_coverage_does_not_require_pages
#print axioms antigravity_timeout_unavailable_required_pages_withhold_capacity
#print axioms antigravity_timeout_paged_final_answer_withholds_capacity
#print axioms antigravity_timeout_paged_modified_answer_withholds_capacity
#print axioms antigravity_timeout_changed_snapshot_withholds_capacity
#print axioms antigravity_timeout_late_final_answer_withholds_capacity
#print axioms antigravity_timeout_valid_paged_evidence_preserves_inline_guard
#print axioms antigravity_timeout_paged_retry_requires_complete_confirmed_evidence
#print axioms antigravity_timeout_answer_during_quota_blocks_retry
#print axioms antigravity_timeout_activity_during_quota_blocks_retry
#print axioms antigravity_timeout_missing_post_quota_evidence_blocks_retry
#print axioms antigravity_timeout_count_change_during_quota_blocks_retry
#print axioms antigravity_timeout_count_omission_cannot_replace_declared_count
#print axioms antigravity_timeout_unchanged_legacy_status_can_retry
#print axioms antigravity_timeout_stable_declared_count_can_retry
#print axioms antigravity_timeout_missing_quota_still_blocks_retry
#print axioms antigravity_timeout_recheck_preserves_retry_limit
#print axioms antigravity_timeout_retry_requires_matching_post_quota_evidence
#print axioms antigravity_whitespace_modification_preserves_original_final_evidence
#print axioms antigravity_malformed_modification_preserves_original_final_evidence
#print axioms antigravity_valid_modified_answer_alone_is_final_evidence
#print axioms antigravity_tool_progress_cannot_be_final_evidence
#print axioms antigravity_two_unusable_answer_fields_are_not_final
#print axioms antigravity_final_evidence_requires_usable_text_without_tools
#print axioms antigravity_legacy_whitespace_masks_original_counterexample
#print axioms antigravity_legacy_malformed_modification_masks_original_counterexample
#print axioms antigravity_malformed_original_blocks_visible_events
#print axioms antigravity_malformed_modification_blocks_visible_events
#print axioms antigravity_nonobject_planner_blocks_visible_events
#print axioms antigravity_null_modification_selects_original_text
#print axioms antigravity_empty_modification_selects_original_text
#print axioms antigravity_nonempty_valid_modification_takes_precedence
#print axioms antigravity_missing_planner_text_does_not_stream
#print axioms antigravity_visible_text_does_not_override_terminal_checks
#print axioms antigravity_cancelled_step_cannot_emit_visible_text
#print axioms antigravity_stream_requires_valid_nonempty_text
#print axioms antigravity_completion_requires_visible_text_and_terminal_checks
#print axioms antigravity_nonprefix_revision_pauses_preview
#print axioms antigravity_paused_preview_emits_no_further_deltas
#print axioms antigravity_ordinary_prefix_emits_only_suffix
#print axioms antigravity_repeated_snapshot_emits_no_delta
#print axioms antigravity_new_step_can_start_an_unpaused_preview
#print axioms antigravity_suffix_after_rewrite_stays_paused
#print axioms antigravity_paused_preview_drops_buffer_at_completion
#print axioms antigravity_paused_preview_never_falls_back_to_delta
#print axioms antigravity_unpaused_completion_keeps_buffer_and_final
#print axioms antigravity_failed_turn_never_flushes_or_adopts_final
#print axioms antigravity_nontext_thinking_is_absent
#print axioms antigravity_changing_nontext_thinking_is_not_progress
#print axioms antigravity_nontext_thinking_cannot_replace_absence_in_progress
#print axioms antigravity_nontext_thinking_projects_no_activity
#print axioms antigravity_text_thinking_preserves_normal_comparison
#print axioms antigravity_text_thinking_projects_normal_activity
#print axioms antigravity_malformed_thinking_keeps_last_progress_time
#print axioms antigravity_other_progress_still_extends_time
#print axioms antigravity_equivalent_thinking_summaries_are_not_progress
#print axioms antigravity_empty_normalized_thinking_is_absent
#print axioms antigravity_malformed_thinking_remains_absent_after_normalization
#print axioms antigravity_distinct_normalized_summaries_are_progress
#print axioms antigravity_cosmetic_thinking_keeps_last_progress_time
#print axioms antigravity_other_progress_keeps_precedence_over_cosmetic_thinking
#print axioms antigravity_raw_thinking_comparison_has_cosmetic_counterexample
#print axioms antigravity_empty_summary_preserves_existing_activity_choice

#print axioms antigravity_missing_tool_id_cannot_record_a_step
#print axioms antigravity_missing_tool_name_cannot_record_a_step
#print axioms antigravity_new_tool_id_records_first_step
#print axioms antigravity_known_tool_id_keeps_first_step
#print axioms antigravity_tool_id_replay_cannot_record_a_second_step
#print axioms antigravity_new_tool_id_advances_idle_time
#print axioms antigravity_replayed_tool_id_keeps_idle_time
#print axioms antigravity_other_progress_advances_time_with_tool_declarations

#print axioms antigravity_absent_command_output_preserves_observed_text
#print axioms antigravity_nontext_command_output_preserves_observed_text
#print axioms antigravity_empty_command_output_preserves_observed_text
#print axioms antigravity_first_nonempty_command_output_records_text
#print axioms antigravity_new_nonempty_command_output_advances_time
#print axioms antigravity_nontext_command_output_keeps_idle_time
#print axioms antigravity_command_output_replay_after_invalid_reply_keeps_idle_time
#print axioms antigravity_other_progress_advances_time_with_command_output
#print axioms antigravity_command_output_updates_only_its_step

#print axioms antigravity_absent_exit_code_preserves_observation
#print axioms antigravity_noninteger_exit_code_preserves_observation
#print axioms antigravity_real_exit_code_is_observed
#print axioms antigravity_noninteger_exit_code_keeps_idle_time
#print axioms antigravity_changed_real_exit_code_advances_idle_time
#print axioms antigravity_invalid_exit_code_cannot_mask_real_zero
#print axioms antigravity_exit_code_replay_after_invalid_reply_keeps_idle_time
#print axioms antigravity_other_progress_advances_time_with_exit_code

#print axioms antigravity_canceled_progress_answer_is_absent
#print axioms antigravity_active_progress_answer_preserves_selection
#print axioms antigravity_canceled_answer_changes_keep_idle_time
#print axioms antigravity_canceled_answer_preserves_other_idle_progress
#print axioms antigravity_changed_active_answer_advances_idle_time
#print axioms antigravity_canceled_answer_preserves_tool_fence_decision
#print axioms antigravity_canceled_answer_cannot_admit_another_fenced_retry
#print axioms antigravity_active_nonblank_answer_can_leave_error_fence

#print axioms antigravity_canceled_tool_preserves_observations
#print axioms antigravity_canceled_tool_keeps_idle_time
#print axioms antigravity_canceled_tool_preserves_retry_decision
#print axioms antigravity_noncanceled_tool_preserves_admission_rules
#print axioms antigravity_tool_id_first_seen_canceled_can_enter_on_active_step
#print axioms antigravity_valid_tool_after_canceled_observation_advances_time
#print axioms antigravity_admitted_tool_id_survives_cancellation_and_replay
#print axioms antigravity_canceled_tool_does_not_override_other_progress

#print axioms antigravity_canceled_summary_projects_as_absent
#print axioms antigravity_noncanceled_summary_keeps_normalization
#print axioms antigravity_canceled_summary_change_keeps_idle_time
#print axioms antigravity_equivalent_active_summaries_keep_idle_time
#print axioms antigravity_changed_active_summary_advances_idle_time
#print axioms antigravity_other_progress_advances_time_with_canceled_summaries
#print axioms antigravity_cancellation_status_change_advances_time

#print axioms antigravity_first_seen_cancel_emits_no_reasoning
#print axioms antigravity_cancel_ends_reasoning_with_last_summary
#print axioms antigravity_cancel_without_planner_body_ends_reasoning
#print axioms antigravity_cancel_replay_has_no_second_terminal_event
#print axioms antigravity_late_summary_cannot_reopen_canceled_reasoning
#print axioms antigravity_active_reasoning_starts_normally
#print axioms antigravity_done_reasoning_uses_new_valid_summary
#print axioms antigravity_cancel_after_done_has_no_duplicate_event

#print axioms antigravity_first_done_without_summary_emits_no_reasoning
#print axioms antigravity_done_without_summary_retains_last_reasoning
#print axioms antigravity_done_without_summary_replay_adds_no_event
#print axioms antigravity_late_active_summary_cannot_reopen_done_reasoning
#print axioms antigravity_late_done_summary_cannot_replace_published_completion
#print axioms antigravity_first_done_with_summary_publishes_reasoning
#print axioms antigravity_done_with_matching_summary_ends_once

#print axioms antigravity_first_seen_error_emits_no_reasoning
#print axioms antigravity_error_ends_reasoning_as_failed_with_last_summary
#print axioms antigravity_error_without_body_ends_observed_reasoning
#print axioms antigravity_error_replay_has_no_second_failed_event
#print axioms antigravity_late_summary_cannot_reopen_errored_reasoning
#print axioms antigravity_late_done_cannot_replace_failed_reasoning
#print axioms antigravity_error_after_completed_reasoning_cannot_change_its_outcome

#print axioms antigravity_terminal_tool_declaration_preserves_owner
#print axioms antigravity_terminal_tool_declaration_cannot_project_activity
#print axioms antigravity_active_tool_can_claim_id_after_terminal_declaration
#print axioms antigravity_terminal_tool_rewrite_preserves_existing_result_owner
#print axioms antigravity_unknown_tool_result_retains_standalone_fallback
#print axioms antigravity_ambiguous_active_tool_results_retain_standalone_fallback
#print axioms antigravity_repeated_active_tool_descriptor_keeps_result_owner
#print axioms antigravity_ambiguous_tool_cannot_be_reassigned_by_terminal_declaration

#print axioms antigravity_replayed_tool_descriptor_reuses_row
#print axioms antigravity_inserting_tool_descriptor_preserves_prior_lookup
#print axioms antigravity_fresh_tool_descriptor_allocates_distinct_row
#print axioms antigravity_fresh_tool_descriptor_registers_allocated_row
#print axioms antigravity_reordered_tool_descriptor_keeps_result_owner
#print axioms antigravity_incompatible_tool_descriptor_still_falls_back
#print axioms antigravity_same_id_repeated_in_snapshot_falls_back
#print axioms antigravity_previously_ambiguous_tool_stays_unlinked_on_replay

#print axioms antigravity_replayed_code_action_preserves_unique_evidence
#print axioms antigravity_two_code_actions_for_one_id_are_conflicting
#print axioms antigravity_late_declaration_preserves_observed_action_row
#print axioms antigravity_existing_declaration_supplies_first_action_row
#print axioms antigravity_second_conflicting_action_uses_separate_row
#print axioms antigravity_unique_standalone_action_suppresses_duplicate_declaration
#print axioms antigravity_conflicting_actions_preserve_declaration
#print axioms antigravity_ambiguous_declaration_stays_visible
#print axioms antigravity_unobserved_action_preserves_declaration

#print axioms antigravity_late_call_id_fills_absent_evidence
#print axioms antigravity_missing_snapshot_field_preserves_action_evidence
#print axioms antigravity_repeated_action_id_preserves_evidence
#print axioms antigravity_incompatible_action_id_is_conflicting
#print axioms antigravity_conflicting_action_evidence_stays_ineligible
#print axioms antigravity_late_call_observation_never_moves_published_row
#print axioms antigravity_exact_call_id_can_match_declaration_in_same_batch
#print axioms antigravity_absent_or_ambiguous_batch_cannot_claim_action
#print axioms antigravity_conflicting_batch_id_cannot_claim_action

#print axioms antigravity_replacement_batch_id_cannot_claim_conflicting_action

#print axioms antigravity_cancel_action_closes_observed_row_even_without_body
#print axioms antigravity_first_cancel_closes_exact_pending_tool_row
#print axioms antigravity_unseen_canceled_action_does_not_invent_row
#print axioms antigravity_competing_action_cannot_close_pending_tool_row
#print axioms antigravity_ambiguous_canceled_action_cannot_close_tool_row
#print axioms antigravity_cancel_after_completion_has_no_second_event
#print axioms antigravity_repeated_action_cancel_has_no_second_event
#print axioms antigravity_late_running_snapshot_cannot_reopen_canceled_action

#print axioms antigravity_unseen_canceled_io_has_no_phantom_row
#print axioms antigravity_io_cancel_without_body_ends_published_row
#print axioms antigravity_io_cancel_preserves_redacted_projection
#print axioms antigravity_io_cancel_replay_emits_no_duplicate
#print axioms antigravity_active_replay_cannot_open_canceled_io
#print axioms antigravity_done_replay_cannot_replace_canceled_io
#print axioms antigravity_normal_io_done_ends_observed_row
#print axioms antigravity_normal_io_error_reports_failed_row

#print axioms antigravity_canceled_command_cache_preserves_previous
#print axioms antigravity_canceled_command_without_observation_keeps_empty_cache
#print axioms antigravity_canceled_command_fields_do_not_extend_idle_time
#print axioms antigravity_real_status_progress_advances_time_with_canceled_command
#print axioms antigravity_active_command_output_still_extends_time
#print axioms antigravity_active_command_exit_code_still_extends_time
#print axioms antigravity_partial_replay_preserves_accepted_command_cache
#print axioms antigravity_replayed_command_fields_keep_deadline_after_cancellation

#print axioms antigravity_first_final_command_fields_replace_active_values
#print axioms antigravity_incomplete_final_command_keeps_active_values
#print axioms antigravity_final_command_output_survives_late_exit
#print axioms antigravity_final_command_exit_survives_late_output
#print axioms antigravity_final_command_replay_keeps_idle_time
#print axioms antigravity_stale_active_command_preserves_settled_observation
#print axioms antigravity_cancellation_preserves_final_command_state
#print axioms antigravity_first_final_exit_extends_idle_time
#print axioms antigravity_real_status_progress_advances_time_with_final_command

#print axioms antigravity_errored_planner_tool_batch_preserves_observations
#print axioms antigravity_errored_planner_new_tool_id_keeps_idle_time
#print axioms antigravity_current_error_blocks_previously_admitted_tool_plan
#print axioms antigravity_current_cancel_blocks_previously_admitted_tool_plan
#print axioms antigravity_errored_tool_plan_cannot_reopen_fenced_retry
#print axioms antigravity_tool_id_first_seen_errored_can_enter_on_active_step
#print axioms antigravity_admitted_tool_id_survives_error_and_replay
#print axioms antigravity_done_planner_first_tool_still_advances_time
#print axioms antigravity_error_tool_keeps_independent_status_progress

#print axioms antigravity_failed_reasoning_ignores_terminal_payload
#print axioms antigravity_canceled_reasoning_keeps_observed_digest
#print axioms antigravity_done_reasoning_records_first_usable_digest
#print axioms antigravity_done_without_summary_keeps_evidence
#print axioms antigravity_settled_reasoning_replays_preserve_digest
#print axioms antigravity_done_reasoning_rewrite_keeps_idle_time
#print axioms antigravity_failed_reasoning_rewrite_keeps_idle_time
#print axioms antigravity_partial_active_summary_replay_keeps_idle_time
#print axioms antigravity_new_active_reasoning_digest_advances_idle_time
#print axioms antigravity_native_status_progress_keeps_precedence_over_reasoning

#print axioms antigravity_absent_preview_keeps_state
#print axioms antigravity_nonappend_answer_pauses_without_overwriting
#print axioms antigravity_paused_preview_preserves_every_step
#print axioms antigravity_append_answer_updates_only_its_step
#print axioms antigravity_same_preview_text_keeps_idle_time
#print axioms antigravity_omitted_then_replayed_answer_keeps_idle_time
#print axioms antigravity_preview_rewrite_keeps_idle_time
#print axioms antigravity_admitted_append_advances_idle_time
#print axioms antigravity_canceled_planner_cannot_reuse_admitted_answer
#print axioms antigravity_unadmitted_paused_answer_cannot_reopen_retry
#print axioms antigravity_preview_preserves_real_status_progress

#print axioms antigravity_first_done_command_is_remembered
#print axioms antigravity_first_failed_command_is_remembered
#print axioms antigravity_canceled_command_keeps_terminal_status_on_running_replay
#print axioms antigravity_command_terminal_status_survives_arbitrary_replays
#print axioms antigravity_command_idle_uses_confirmed_terminal_status
#print axioms antigravity_forward_command_running_status_advances_time
#print axioms antigravity_first_command_terminal_advances_time_without_fields
#print axioms antigravity_stale_running_after_terminal_does_not_renew_idle
#print axioms antigravity_conflicting_terminal_status_does_not_renew_idle
#print axioms antigravity_first_terminal_exit_still_renews_idle_after_active_replay

#print axioms antigravity_native_io_remembers_first_error_without_payload
#print axioms antigravity_native_io_retains_first_terminal
#print axioms antigravity_native_io_updates_only_the_observed_key
#print axioms antigravity_native_io_new_kind_at_same_index_stays_active
#print axioms antigravity_native_io_late_running_replay_keeps_idle_time
#print axioms antigravity_native_io_first_terminal_advances_idle
#print axioms antigravity_native_io_kind_change_advances_idle_with_same_status
#print axioms antigravity_non_command_io_cancel_does_not_claim_status

#print axioms antigravity_planner_replayed_running_keeps_done_idle_time
#print axioms antigravity_planner_replayed_running_keeps_error_idle_time
#print axioms antigravity_planner_forward_active_status_advances_idle_time
#print axioms antigravity_planner_first_terminal_advances_idle_time
#print axioms antigravity_planner_terminal_replay_keeps_retry_fence_closed
#print axioms antigravity_planner_remembered_error_rejects_late_running_tool
#print axioms antigravity_planner_reported_error_rejects_tool_after_done
#print axioms antigravity_planner_late_done_tool_remains_admissible
#print axioms antigravity_planner_done_tool_survives_conflicting_error_snapshot
#print axioms antigravity_planner_independent_answer_progress_still_advances_idle_time

#print axioms antigravity_late_running_after_planner_error_preserves_tool_owner
#print axioms antigravity_reported_planner_error_cannot_publish_tool_after_done
#print axioms antigravity_reported_planner_cancel_cannot_publish_tool_after_done
#print axioms antigravity_late_done_planner_can_register_tool_activity
#print axioms antigravity_cleared_planner_cannot_replace_observed_tool_owner
#print axioms antigravity_stale_planner_tool_does_not_claim_id_before_new_planner
#print axioms antigravity_stale_planner_rewrite_preserves_code_action_target
#print axioms antigravity_two_eligible_planners_still_leave_conflicting_id_unresolved
#print axioms antigravity_repeated_stale_planner_tools_preserve_activity_owner

#print axioms antigravity_planner_remembers_first_canceled_status
#print axioms antigravity_planner_first_cancel_advances_idle_time
#print axioms antigravity_canceled_planner_running_replay_keeps_idle_time
#print axioms antigravity_canceled_planner_late_done_does_not_replace_idle_status
#print axioms antigravity_canceled_planner_running_replay_preserves_tool_owner
#print axioms antigravity_distinct_planner_can_claim_tool_after_canceled_replay
#print axioms antigravity_canceled_planner_replay_cannot_publish_preview
#print axioms antigravity_reported_cancel_still_blocks_preview_after_confirmed_done
#print axioms antigravity_verified_final_text_is_independent_of_canceled_preview
#print axioms antigravity_blocked_preview_cannot_supply_unverified_result

end StewardPrSignalPagination
