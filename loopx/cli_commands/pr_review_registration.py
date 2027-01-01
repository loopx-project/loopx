"""Exact PR targets, autonomous observation and private verification CLI flags."""

import argparse


def register_merge_authorization(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--self-merge-authorization", choices=("yes", "no", "unknown"), action="append",
        help="Report existing owner delegation for this PR once (required for --check-merge-readiness). "
             "Use unknown if unverified. Does not grant merge or admin authority.",
    )


def register_review_target_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--target-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Read only this exact PR head instead of scanning a lifecycle queue. "
            "Repeatable for a small explicit review batch."
        ),
    )
    parser.add_argument(
        "--fresh-audit-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Explicitly request a fresh evidence audit for one unchanged exact head "
            "that already has a valid conclusion or independent review. Repeatable."
        ),
    )
    parser.add_argument(
        "--autonomous-observation",
        action="store_true",
        help="Add a read-only autonomous queue observation and at most one exact-head candidate.",
    )
    parser.add_argument(
        "--previous-observation-json",
        help="Compare against a prior autonomous observation or full pr-review packet.",
    )
    parser.add_argument(
        "--observation-state-file",
        help=(
            "Atomically persist and reuse one public-safe autonomous observation "
            "checkpoint across Codex tasks."
        ),
    )
    parser.add_argument(
        "--projected-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Acknowledge that one previously emitted exact-head candidate was "
            "durably projected to its Todo target. Repeatable."
        ),
    )
    parser.add_argument(
        "--handled-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Record one externally completed exact-head candidate so an autonomous "
            "monitor can advance to the next unhandled PR. Repeatable."
        ),
    )
    parser.add_argument(
        "--run-private-verify-tree",
        metavar="NUMBER@HEAD_OID",
        help=(
            "Run one applicable machine-configured private VerifyTree pack in isolation "
            "against --core-repo (default: cwd) and emit a public-safe receipt bound to NUMBER@HEAD_OID."
        ),
    )
    parser.add_argument(
        "--verify-tree-pack",
        help="Optional mounted private VerifyTree pack_id for --run-private-verify-tree.",
    )
    parser.add_argument(
        "--verify-tree-suite",
        help="Optional suite filter for --run-private-verify-tree.",
    )
    parser.add_argument(
        "--verify-tree-preflight-only",
        action="store_true",
        help="Inspect mount and exact-head binding without executing private VerifyTree suites (cannot pass).",
    )
    parser.add_argument(
        "--core-repo",
        help="Core repository checkout path matching NUMBER@HEAD_OID for --run-private-verify-tree (default: cwd).",
    )
