"""Owned physical roots for current and historical CLI output probes."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile


_POWERSHELL_READER_WORDS = re.compile(r"'(?:''|[^'])*'|[^'\s]+")
_POWERSHELL_DOUBLED_QUOTE = re.compile(r"(['\u2018\u2019\u201a\u201b])\1")
_DIRECT_POWERSHELL_READER = re.compile(r"^([A-Za-z0-9_./-]+) '")


def _reader_argv(command: str) -> list[str]:
    """Decode the literal-only form of the generated read command into argv."""
    direct = _DIRECT_POWERSHELL_READER.match(command)
    if not command.startswith("& ") and not (
        direct and (os.name == "nt" or direct[1].lower().endswith(".ps1"))
    ):
        return shlex.split(command)
    # The host renderer uses '& ' only for a quoted executable. It also
    # selects PowerShell for .ps1 on POSIX. shlex drops its doubled quotes.
    literal_command = command.removeprefix("& ")
    words = _POWERSHELL_READER_WORDS.findall(literal_command)
    assert " ".join(words) == literal_command, "unexpected syntax in the generated reader command"
    return [
        _POWERSHELL_DOUBLED_QUOTE.sub(r"\1", word[1:-1])
        if word.startswith("'") and word.endswith("'") else word
        for word in words
    ]


def budget_fixture_parent() -> Path:
    # Keep the normal POSIX workload stable. In a sandbox, measure the full
    # physical path under the same output ceilings.
    if os.name == "nt" or not os.access("/tmp", os.W_OK | os.X_OK):
        return Path(tempfile.gettempdir())
    return Path("/tmp")


def budget_fixture_path(root: Path) -> Path:
    suffix = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:12]
    prefix = "lxb-" if os.name == "nt" else "loopx-cli-budget-"
    return budget_fixture_parent() / f"{prefix}{suffix}"


_ISOLATED_HOST_CLEARED_ENV_KEYS = (
    "CODEX_HOME",
    "ANTIGRAVITY_CONVERSATION_ID",
    "LOOPX_CHAT_CODEX_MODEL_PROVIDER",
    "GH_CONFIG_DIR",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "CODEX_SANDBOX_NETWORK_DISABLED",
    "LOOPX_OFFLINE",
    "LOOPX_AUTO_CAPABILITY_PROBE",
)


@contextlib.contextmanager
def isolated_probe_host_env(home: Path):
    """Prevent host-level auth/context env (e.g. gh hosts/tokens) from mutating isolated public fixtures."""
    home.mkdir(parents=True, exist_ok=True)
    managed = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "APPDATA": str(home / "AppData" / "Roaming"),
    }
    tracked_keys = (*managed.keys(), *_ISOLATED_HOST_CLEARED_ENV_KEYS)
    previous = {key: os.environ.get(key) for key in tracked_keys}
    os.environ.update(managed)
    for key in _ISOLATED_HOST_CLEARED_ENV_KEYS:
        os.environ.pop(key, None)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@contextlib.contextmanager
def stable_budget_fixture_root(root: Path):
    fixture = budget_fixture_path(root)
    if fixture.exists() or fixture.is_symlink():
        raise RuntimeError(f"refusing to replace existing fixture root: {fixture}")
    fixture.mkdir()
    try:
        yield fixture
    finally:
        shutil.rmtree(fixture)


def read_cli_context_for_oracle(text: str) -> tuple[str, dict[str, int]]:
    """Read a fixture's pinned recovery without another decision or admission.

    Full traversal is a test oracle, not a model read requirement or retention
    claim. Keep its cost separate from the original, untouched CLI stdout.
    """
    payload = json.loads(text)
    if not isinstance(payload, dict) or payload.get("schema_version") != "context_capture_navigation_v1":
        return text, {}
    body, calls, reader_bytes = read_pinned_cli_body(payload["recovery"]["command"])
    navigation_bytes = len(text.encode("utf-8"))
    return body, {
        "navigation_chars": len(text),
        "navigation_lines": len(text.splitlines()),
        "navigation_utf8_bytes": navigation_bytes,
        "reader_calls": calls,
        "reader_stdout_utf8_bytes": reader_bytes,
        "body_utf8_bytes": len(body.encode("utf-8")),
        "total_stdout_utf8_bytes": navigation_bytes + reader_bytes,
    }


def read_pinned_cli_body(command: str) -> tuple[str, int, int]:
    """Read one digest-bound fixture body and account for every reader response."""
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    observed = bytearray()
    reader_bytes = calls = 0
    identity = total = digest = None
    unpinned_initial_ref: tuple[Path, str] | None = None
    while True:
        words = _reader_argv(command)
        quota = words.index("quota")
        if words[quota + 1] != "context-read":
            raise AssertionError("context recovery must be a read, never another guard")
        # Pagination may change only its cursor and page budgets. Preserve the
        # producing program, globals and original capture/reference identity.
        scope = list(words)
        for flag in ("--offset", "--page-bytes", "--max-page-output-bytes"):
            if flag in scope:
                index = scope.index(flag)
                del scope[index:index + 2]
        if identity is None:
            identity = scope
            if "--initial-read" in scope and "--reference-file" in scope:
                ref_idx = scope.index("--reference-file")
                _, ref_doc = read_context_read_reference(scope[ref_idx + 1])
                unpinned_initial_ref = (Path(ref_doc["path"]).resolve(), str(ref_doc["sha256"]))
        elif (
            scope != identity
            and unpinned_initial_ref is not None
            and "--initial-read" not in scope
            and "--reference-file" in scope
        ):
            # Page 1 of an unpinned --initial-read recipe pins its resolved
            # selection into a sibling reference file bound to the exact same
            # capture file and digest; lock all subsequent pages to that pin.
            ref_idx = scope.index("--reference-file")
            id_without_initial = [word for word in identity if word != "--initial-read"]
            id_ref_idx = id_without_initial.index("--reference-file")
            if (
                scope[:ref_idx] == id_without_initial[:id_ref_idx]
                and scope[ref_idx + 2:] == id_without_initial[id_ref_idx + 2:]
            ):
                _, next_ref = read_context_read_reference(scope[ref_idx + 1])
                if (Path(next_ref["path"]).resolve(), str(next_ref["sha256"])) == unpinned_initial_ref:
                    identity = scope
                    unpinned_initial_ref = None
        assert scope == identity, ("context continuation changed its source or reader route", scope, identity)
        if words[0].lower().endswith(".ps1"):
            from loopx.command_invocation import command_argv

            words = command_argv(Path(words[0]), words[1:])
        result = subprocess.run(words, capture_output=True, text=True, encoding="utf-8",
            errors="strict", check=False, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        page = json.loads(result.stdout)
        assert page["ok"] is True and page["offset"] == len(observed)
        if total is None:
            total, digest = page["total_bytes"], page.get("sha256")
        assert page["total_bytes"] == total and page.get("sha256") == digest
        chunk = page["content"].encode("utf-8")
        assert chunk, "context reader made no progress"
        observed.extend(chunk)
        reader_bytes += len(result.stdout.encode("utf-8"))
        calls += 1
        if page["eof"] is True:
            assert len(observed) == total, "context reader ended before the complete body"
            body = observed.decode("utf-8")
            assert isinstance(json.loads(body), dict)
            return body, calls, reader_bytes
        assert page["next_offset"] == len(observed) < total
        command = page["next_command"]


def measure_cli_context_for_oracle(text, *, output_format, measure):
    """Keep body semantics and both observable output costs in one receipt."""
    measurement = measure(text, output_format=output_format)
    if output_format != "json":
        return measurement
    body, cost = read_cli_context_for_oracle(text)
    if cost:
        measurement["resolved_payload"] = json.loads(body)
        measurement["context_body"] = measure(body, output_format=output_format)
        measurement["context_delivery"] = cost
    return measurement
