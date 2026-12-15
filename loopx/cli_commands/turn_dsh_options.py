"""CLI options for DSH Turns, readable without loading the native adapter."""

from __future__ import annotations

import argparse

from ..control_plane.turn_driver.host_binding import dsh_operation_module_path


def register_dsh_turn_options(parser: argparse.ArgumentParser) -> None:
    """Register the existing DSH options in the public run-once parser."""
    options = parser.add_argument_group("DeepSeek Harness")
    options.add_argument(
        "--dsh-provider",
        help=(
            "Provider for the built-in dsh host; defaults to the managed "
            "execution profile (LOOPX_TURN_PROVIDER)."
        ),
    )
    options.add_argument(
        "--dsh-model",
        help=(
            "Model for the built-in dsh host; defaults to the managed "
            "execution profile (LOOPX_TURN_MODEL)."
        ),
    )
    options.add_argument(
        "--dsh-reasoning-effort",
        help=(
            "Reasoning effort for the built-in dsh host; defaults to the "
            "managed execution profile (LOOPX_TURN_REASONING_EFFORT)."
        ),
    )
    options.add_argument(
        "--dsh-max-tokens",
        type=int,
        help=(
            "Per-model-request output-token cap; defaults to LoopX's bounded "
            "managed-host value. This is not a whole-Turn or tool-call budget."
        ),
    )
    options.add_argument(
        "--dsh-home",
        help=(
            "Explicit DeepSeek Harness home; defaults to DSH_HOME or "
            "<project>/.local/.dsh-sessions."
        ),
    )
    options.add_argument(
        "--dsh-cordis",
        help="cordis.yml used by the built-in dsh host runtime.",
    )
    options.add_argument("--dsh-runtime-bin")
    options.add_argument(
        "--dsh-context-pages",
        action="store_true",
        help="Use the built-in DSH read tool for line-sized pages of the original Turn context. "
        "A verified native resume can also read a saved-file delta. "
        "Available on the ordinary DSH SDK route. Omit to use the existing reader.",
    )
    options.add_argument(
        "--dsh-operation-module",
        help="Select an absolute compiled native-operation module for the DSH SDK, or 'oar' for built-in OAR tools. Custom --dsh-cordis patches require a native module.",
    )
    options.add_argument(
        "--dsh-runner",
        help=(
            "Explicit runner hook intended for hermetic tests; this is not a "
            "permission boundary. Path to a Python module exposing "
            "run_dsh_turn(...) used instead of the DeepSeek Harness SDK."
        ),
    )


def validate_dsh_turn_options(args: argparse.Namespace) -> tuple[str | None, bool]:
    """Return the operation module and whether the ordinary SDK owns the session."""
    selected = args.host == "dsh"
    operation_module = getattr(args, "dsh_operation_module", None)
    runner = getattr(args, "dsh_runner", None)
    ordinary_session = selected and not operation_module and not runner
    if getattr(args, "dsh_context_pages", False) and not ordinary_session:
        raise ValueError("--dsh-context-pages requires the ordinary DSH SDK host")
    if operation_module and (not selected or runner):
        raise ValueError("--dsh-operation-module requires the dsh SDK host without --dsh-runner")
    if operation_module:
        dsh_operation_module_path(operation_module, getattr(args, "dsh_cordis", None))
    return operation_module, ordinary_session
