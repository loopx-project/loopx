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

-- Directory-Inventory Out-of-Tree Seal & Pre/Post Tamper Rejection (TreeSeal)
structure FileObs where
  modeOk : Bool
  isRegular : Bool
  sizeMatch : Bool
  digestMatch : Bool
  deriving DecidableEq, Repr

structure DirAudit where
  manifestPresent : Bool
  manifestMatch : Bool
  manifestReadOnly : Bool
  dirReadOnly : Bool
  outsideSolver : Bool
  extraFiles : Nat
  extraDirs : Nat
  symlinks : Nat
  files : List FileObs
  deriving DecidableEq, Repr

def fileOk (f : FileObs) : Bool :=
  f.modeOk && f.isRegular && f.sizeMatch && f.digestMatch

def sealValid (a : DirAudit) : Bool :=
  a.manifestPresent && a.manifestMatch && a.manifestReadOnly && a.dirReadOnly &&
    a.outsideSolver && a.extraFiles == 0 && a.extraDirs == 0 && a.symlinks == 0 &&
    a.files.all fileOk

def freezeAdmitted (destOverlapsSolver entryEscapes : Bool) : Bool :=
  !destOverlapsSolver && !entryEscapes

def runAdmitted (pre post : DirAudit) : Bool :=
  sealValid pre && sealValid post

theorem sealValid_iff (a : DirAudit) :
    sealValid a = true ↔
      a.manifestPresent = true ∧ a.manifestMatch = true ∧
      a.manifestReadOnly = true ∧ a.dirReadOnly = true ∧
      a.outsideSolver = true ∧ a.extraFiles = 0 ∧
      a.extraDirs = 0 ∧ a.symlinks = 0 ∧
      ∀ f ∈ a.files, fileOk f = true := by
  simp [sealValid, List.all_eq_true, and_assoc]

theorem extraOrSymlinkRejects (a : DirAudit)
    (h : a.extraFiles ≠ 0 ∨ a.extraDirs ≠ 0 ∨ a.symlinks ≠ 0) :
    sealValid a = false := by
  cases hs : sealValid a with
  | false => rfl
  | true =>
    have ok := (sealValid_iff a).mp hs
    rcases h with hf | hd | hl
    · exact False.elim (hf ok.2.2.2.2.2.1)
    · exact False.elim (hd ok.2.2.2.2.2.2.1)
    · exact False.elim (hl ok.2.2.2.2.2.2.2.1)

theorem badFileRejects (a : DirAudit) {f : FileObs}
    (mem : f ∈ a.files) (bad : fileOk f = false) :
    sealValid a = false := by
  cases hs : sealValid a with
  | false => rfl
  | true =>
    have ok := (sealValid_iff a).mp hs
    have fok := ok.2.2.2.2.2.2.2.2 f mem
    rw [bad] at fok
    cases fok

theorem midRunTamperRejects (pre post : DirAudit)
    (hpre : sealValid pre = true) (hpost : sealValid post = false) :
    runAdmitted pre post = false := by
  simp [runAdmitted, hpre, hpost]

theorem overlapOrEscapeRejects (destOverlapsSolver entryEscapes : Bool)
    (h : destOverlapsSolver = true ∨ entryEscapes = true) :
    freezeAdmitted destOverlapsSolver entryEscapes = false := by
  rcases h with rfl | rfl <;> simp [freezeAdmitted]

end HoldoutParity
