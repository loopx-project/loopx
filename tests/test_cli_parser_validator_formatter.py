from __future__ import annotations

import argparse
import shutil

import pytest

from loopx.cli import build_parser
from loopx.cli_runtime import LoopXArgumentParser


def test_build_parser_skips_terminal_size_probes_and_preserves_metavar_and_help(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe_calls = 0
    orig_get_terminal_size = shutil.get_terminal_size

    def counted_terminal_size(*args, **kwargs):
        nonlocal probe_calls
        probe_calls += 1
        return orig_get_terminal_size(*args, **kwargs)

    monkeypatch.setattr(shutil, "get_terminal_size", counted_terminal_size)

    parser = build_parser()
    # Previously ~4,226 probes (one per add_argument); only ~46 add_subparsers prog
    # formatting calls remain.
    assert probe_calls < 100

    before_strict = probe_calls
    strict = LoopXArgumentParser(prog="loopx")
    for idx in range(25):
        strict.add_argument(f"--opt-{idx}", help=f"option {idx}")
    assert probe_calls == before_strict

    # Formatting help still uses the live formatter and terminal width.
    rendered = parser.format_help()
    assert "LoopX control-plane helper." in rendered
    assert probe_calls > before_strict

    # Invalid metavar tuple length still raises the exact argparse ValueError.
    with pytest.raises(ValueError, match="length of metavar tuple does not match nargs"):
        strict.add_argument("--pair", nargs=2, metavar=("ONLY_ONE",))

    # Custom formatter classes continue to bypass the shared HelpFormatter validator.
    custom_calls = 0

    class CustomFormatter(argparse.RawDescriptionHelpFormatter):
        def __init__(self, *args, **kwargs) -> None:
            nonlocal custom_calls
            custom_calls += 1
            super().__init__(*args, **kwargs)

    custom = LoopXArgumentParser(prog="loopx", formatter_class=CustomFormatter)
    custom.add_argument("--flag", help="custom formatter check")
    assert custom_calls >= 1


def test_get_formatter_forwards_stdlib_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[object] = []

    # Python 3.15's print_help() calls _get_formatter(file=...); emulate it on any version.
    def get_formatter(self: argparse.ArgumentParser, file: object = None) -> argparse.HelpFormatter:
        received.append(file)
        return self.formatter_class(prog=self.prog)

    monkeypatch.setattr(argparse.ArgumentParser, "_get_formatter", get_formatter)
    stream = object()
    LoopXArgumentParser(prog="loopx")._get_formatter(file=stream)
    assert received == [stream]
