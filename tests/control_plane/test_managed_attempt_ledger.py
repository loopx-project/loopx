"""Unit tests for the typed TS ManagedAttemptLedger state machine."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

REPO_ROOT = Path(__file__).resolve().parents[2]
LEDGER_TS = REPO_ROOT / "loopx" / "control_plane" / "collaboration" / "managed_attempt_ledger.ts"


def _run_node(script: str) -> dict:
    node = shutil.which("node") or "/opt/homebrew/opt/node@24/bin/node"
    proc = subprocess.run(
        [node, "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(REPO_ROOT),
    )
    return json.loads(proc.stdout)


def test_managed_attempt_ledger_slot_parsing_ordinals_and_backoff() -> None:
    digest = "a" * 40
    script = f"""
import * as ledger from {json.dumps(LEDGER_TS.as_uri())};

const boundPrimary = ledger.parseManagedAttemptSlot("advancement.{digest}.progress.4", {{review: false, choices: false}});
const choicePrecommit = ledger.parseManagedAttemptSlot("advancement.choice.{digest}.progress.4.precommit-retry", {{review: false, choices: true}});
const choicePrecommitAdm = ledger.parseManagedAttemptSlot("advancement.choice.{digest}.progress.4.precommit-retry.admission-retry", {{review: false, choices: true}});
const choiceQuota2 = ledger.parseManagedAttemptSlot("advancement.choice.{digest}.progress.4.quota-retry.2", {{review: false, choices: true}});
const replanQuota1 = ledger.parseManagedAttemptSlot("replan.{digest}.quota-retry.1", {{review: true, choices: false}});
const mismatchChoice = ledger.parseManagedAttemptSlot("advancement.{digest}", {{review: false, choices: true}});
const invalidReviewChoices = ledger.parseManagedAttemptSlot("replan.{digest}", {{review: true, choices: true}});

const completedMicros = 1_700_000_000_000_000n;
const early = ledger.evaluateManagedRetryDelay(completedMicros, 1_700_000_030_000, 60, "advancement.{digest}.quota-retry.1");
const ready = ledger.evaluateManagedRetryDelay(completedMicros, 1_700_000_060_000, 60, "advancement.{digest}.quota-retry.1");

console.log(JSON.stringify({{
  boundPrimary,
  boundPrimaryAttempt: ledger.computeManagedQuotaAttempt(boundPrimary),
  boundPrimaryNext: ledger.nextManagedRetryOperation(boundPrimary),
  choicePrecommitStage: choicePrecommit.stage,
  choicePrecommitAttempt: ledger.computeManagedQuotaAttempt(choicePrecommit),
  choicePrecommitNext: ledger.nextManagedRetryOperation(choicePrecommit),
  choicePrecommitAdmStage: choicePrecommitAdm.stage,
  choicePrecommitAdmAttempt: ledger.computeManagedQuotaAttempt(choicePrecommitAdm),
  choicePrecommitAdmNext: ledger.nextManagedRetryOperation(choicePrecommitAdm),
  choiceQuota2Attempt: ledger.computeManagedQuotaAttempt(choiceQuota2),
  choiceQuota2Next: ledger.nextManagedRetryOperation(choiceQuota2),
  replanQuota1Attempt: ledger.computeManagedQuotaAttempt(replanQuota1),
  replanQuota1Next: ledger.nextManagedRetryOperation(replanQuota1),
  mismatchChoice,
  invalidReviewChoices,
  backoffs: [1, 2, 3, 4, 7, 12].map(n => ledger.managedTransientBackoffSeconds(n)),
  early,
  ready,
}}));
"""
    out = _run_node(script)
    assert out["boundPrimary"]["stage"] == "primary"
    assert out["boundPrimary"]["is_primary"] is True
    assert out["boundPrimaryAttempt"] == 1
    assert out["boundPrimaryNext"] == f"advancement.{digest}.progress.4.precommit-retry"

    assert out["choicePrecommitStage"] == "precommit_retry"
    assert out["choicePrecommitAttempt"] == 2
    assert out["choicePrecommitNext"] == f"advancement.choice.{digest}.progress.4.quota-retry.1"

    assert out["choicePrecommitAdmStage"] == "precommit_admission_retry"
    assert out["choicePrecommitAdmAttempt"] == 3
    assert out["choicePrecommitAdmNext"] == f"advancement.choice.{digest}.progress.4.quota-retry.1"

    assert out["choiceQuota2Attempt"] == 4
    assert out["choiceQuota2Next"] == f"advancement.choice.{digest}.progress.4.quota-retry.3"

    assert out["replanQuota1Attempt"] == 2
    assert out["replanQuota1Next"] == f"replan.{digest}.quota-retry.2"

    assert out["mismatchChoice"] is None
    assert out["invalidReviewChoices"] is None
    assert out["backoffs"] == [60, 120, 240, 480, 3600, 3600]
    assert out["early"] == {"retry_allowed": False, "next_eligible_at_ms": 1_700_000_060_000}
    assert out["ready"] == {"retry_allowed": True, "retry_operation": f"advancement.{digest}.quota-retry.1"}


def test_managed_attempt_ledger_failure_predicates_and_negative_counterexamples() -> None:
    script = f"""
import * as ledger from {json.dumps(LEDGER_TS.as_uri())};

const preDispatchOk = ledger.isManagedPreDispatchFailure({{
  status: "failed", response: null, upstream_turn_id: null, delta_count: 0,
  first_event_at: null, error_code: "resume_failed",
}});
const preDispatchWithDelta = ledger.isManagedPreDispatchFailure({{
  status: "failed", response: null, upstream_turn_id: null, delta_count: 1,
  first_event_at: null, error_code: "resume_failed",
}});
const refusalOk = ledger.isManagedPreHostRefusalCode("lock_acquire_timeout");
const refusalBad = ledger.isManagedPreHostRefusalCode("quota_exhausted");
const rejectionBadAction = ledger.isManagedUnboundSelectionRejection({{
  selection_rejection: {{selected_todo_id: "t1", recovery_action: "stop"}},
}}, "t1");

console.log(JSON.stringify({{
  preDispatchOk,
  preDispatchWithDelta,
  refusalOk,
  refusalBad,
  rejectionBadAction,
}}));
"""
    out = _run_node(script)
    assert out == {
        "preDispatchOk": True,
        "preDispatchWithDelta": False,
        "refusalOk": True,
        "refusalBad": False,
        "rejectionBadAction": False,
    }
