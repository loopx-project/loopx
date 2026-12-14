"""Private observation/worker IO for the existing update command.

An observer leaving does not cancel an installer. A kernel lock, held by the
worker (not the observer), prevents a reconnect from launching another update.
No Goal/Agent state is copied here. Installation decisions remain in self_update.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

from ..file_lock import exclusive_file_lock, process_is_alive
from .update_artifact import atomic_json


def operation_root(*, create: bool = True) -> Path:
    root = Path(os.environ.get("LOOPX_UPDATE_STATE_DIR") or Path.home() / ".local/state/loopx/updates")
    if create:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.chmod(0o700)
    return root


def installation_key() -> str:
    # Two registries updating the same executable must still share one lock.
    from ..self_update import _user_loopx_bin
    package_root = Path(__file__).resolve().parents[2]
    if (package_root / "release.json").is_file():
        entry = Path(os.environ.get("LOOPX_BIN_DIR") or _user_loopx_bin().parent) / "loopx"
        identity = str(entry.absolute())
    else:
        identity = str(Path(sys.executable).absolute()) + ":" + str(package_root)
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


_FULL_OPERATION_ID = re.compile(r"[a-f0-9]{32}")
_OPERATION_ID_PREFIX = re.compile(r"[a-f0-9]{8,32}")


def _resolve_operation_id(root: Path, operation_id: str) -> str | None:
    """Resolve a full 32-char operation id or an unambiguous 8..31-char hex prefix.

    Returns None when a valid short prefix matches no full 32-char operation directory,
    ensuring callers never open a non-canonical short-named directory.
    """
    if not isinstance(operation_id, str) or not _OPERATION_ID_PREFIX.fullmatch(operation_id):
        raise ValueError("Invalid update operation id")
    if len(operation_id) == 32:
        return operation_id
    matches: list[str] = []
    if root.is_dir():
        try:
            entries = sorted(root.iterdir(), key=lambda item: item.name)
        except OSError:
            entries = []
        for entry in entries:
            if (
                not entry.is_symlink()
                and entry.is_dir()
                and _FULL_OPERATION_ID.fullmatch(entry.name)
                and entry.name.startswith(operation_id)
            ):
                matches.append(entry.name)
                if len(matches) > 1:
                    raise ValueError(
                        "Ambiguous update operation id prefix; provide more characters or the full 32-character id"
                    )
    return matches[0] if len(matches) == 1 else None


def read_operation(operation_id: str | None = None) -> dict:
    root = operation_root(create=False)
    if operation_id is None:
        try:
            operation_id = json.loads((root / f"{installation_key()}.active.json").read_text(encoding="utf-8"))["operation_id"]
        except (OSError, ValueError, KeyError):
            return {"ok": True, "status": "none", "operation_id": None}
    resolved_id = _resolve_operation_id(root, operation_id)
    if resolved_id is None:
        return {"operation_id": operation_id, "status": "unavailable", "ok": False}
    operation_id = resolved_id
    folder = root / operation_id
    try:
        state = json.loads((folder / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {"operation_id": operation_id, "status": "unavailable", "ok": False}
    if not isinstance(state, dict) or state.get("operation_id") != operation_id:
        state = {"operation_id": operation_id, "status": "unavailable", "ok": False}
    result_file = folder / "result.json"
    if result_file.is_file():
        try:
            result = json.loads(result_file.read_text(encoding="utf-8"))
            state.update(status="succeeded" if result.get("ok") else "failed", ok=bool(result.get("ok")), result=result)
        except (OSError, ValueError):
            state.update(status="interrupted", ok=False)
    elif state.get("status") in {"running", "starting"}:
        # PID alone is not sufficient proof of work after a reboot/PID reuse.
        try:
            worker = json.loads((folder / "worker.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            worker = {}
        observed = process_is_alive(state.get("pid") or worker.get("pid")) and time.time() - state.get("updated_at", 0) < 30
        state.update(ok=observed, status="running" if observed else "interrupted")
    return state


def _argv(args: argparse.Namespace, registry_path: Path, registry_was_supplied: bool) -> list[str]:
    argv = ["--format", "json"]
    if registry_was_supplied:
        argv += ["--registry", str(registry_path)]
    if args.runtime_root:
        argv += ["--runtime-root", str(args.runtime_root)]
    argv += [args.command, "apply", "--timeout-seconds", str(args.timeout_seconds)]
    for name in ("repo", "ref", "archive_url"):
        if getattr(args, name, None):
            argv += ["--" + name.replace("_", "-"), str(getattr(args, name))]
    for name in ("source", "allow_downgrade"):
        if getattr(args, name, False):
            argv.append("--" + name.replace("_", "-"))
    return argv


def _worker_request(
    args: argparse.Namespace, registry_path: Path, registry_was_supplied: bool, key: str,
) -> dict:
    """Bind observation to the intended installation, operation and selected routes."""
    argv = _argv(args, registry_path, registry_was_supplied)
    # The worker inherits these inputs. Do not persist a second copy of local
    # routes or archive URLs in its status, or require the same terminal.
    routes = [str(registry_path.absolute())]
    for name in ("LOOPX_RUNTIME_ROOT", "LOOPX_RELEASES_DIR", "LOOPX_WORKBENCH_DIR", "LOOPX_WORKBENCH_HOME"):
        path = os.environ.get(name)
        routes.append(str(Path(path).expanduser().absolute()) if path else "")
    if args.runtime_root:
        routes.append(str(Path(args.runtime_root).expanduser().absolute()))
    for field in ("repo", "ref", "archive_url"):
        routes.append(getattr(args, field, None) or os.environ.get("LOOPX_" + field.upper(), ""))
    # The Desktop launch forwards the explicit runtime selector. Keep one
    # installation lock and bind only the observation to this selection.
    if args.command == "upgrade":
        executable = os.environ.get("LOOPX_BIN", "")
        routes.append(executable)
        if executable and not os.path.isabs(executable):
            routes.extend([os.getcwd(), os.environ.get("PATH", "") if not os.path.dirname(executable) else ""])
    fingerprint = hashlib.sha256(json.dumps(routes).encode()).hexdigest()
    return {"argv": argv, "installation_key": key, "routes_sha256": fingerprint}


class ActiveUpdateConflict(ValueError):
    """A concurrent installation cannot answer this request."""


def _reattach(root: Path, current: dict, request: dict) -> dict:
    operation_id = current.get("operation_id")
    if isinstance(operation_id, str) and re.fullmatch(r"[a-f0-9]{32}", operation_id):
        try:
            active = json.loads((root / operation_id / "request.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            active = None
        if active == request:
            return dict(current, reattached=True)
    raise ActiveUpdateConflict(
        "Another update is in progress and its request does not match or cannot be verified. "
        "Check the active operation with loopx update status, then retry your command."
    )


def start_or_observe(args: argparse.Namespace, registry_path: Path, *, registry_was_supplied: bool = False) -> dict:
    root = operation_root()
    key = installation_key()
    request = _worker_request(args, registry_path, registry_was_supplied, key)
    with exclusive_file_lock(root / (key + ".launch"), timeout_seconds=5, operation="update_launch"):
        current = read_operation()
        if current.get("status") == "running":
            return _reattach(root, current, request)
        try:
            with exclusive_file_lock(root / (key + ".worker"), timeout_seconds=0, operation="update_probe"):
                pass
        except TimeoutError:
            # A stale observation is not permission to replay an installation.
            return _reattach(root, dict(current, ok=True, status="running", observation_unavailable=True), request)
        operation_id = uuid4().hex
        folder = root / operation_id
        folder.mkdir(mode=0o700)
        atomic_json(folder / "request.json", request)
        atomic_json(folder / "status.json", {"schema_version": "loopx_update_progress_v1",
            "operation_id": operation_id, "status": "starting", "stage": "resolve", "updated_at": time.time()})
        # Separate process/session and files survive an Agent, terminal or HTTP
        # observer disconnect. No pipe backpressure can block the installation.
        with (folder / "worker.log").open("wb") as log:
            os.chmod(folder / "worker.log", 0o600)
            # The two creation flags exist only on Windows; the POSIX analyzer types
            # them out of `subprocess`, so resolve them the same way the other
            # platform-specific callers in this package do.
            options = {"start_new_session": True} if os.name != "nt" else {
                "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP")
                | getattr(subprocess, "DETACHED_PROCESS")}
            # Keep relative source/state routes in the caller's cwd, but import
            # the installation that admitted this update. Plain -m can load a
            # different LoopX checkout from cwd before the installed package.
            entry = (
                "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "import runpy; runpy.run_module('loopx.cli_commands.update_operation', run_name='__main__')"
            )
            child = subprocess.Popen([sys.executable, "-P", "-c", entry,
                str(Path(__file__).resolve().parents[2]), "--worker", operation_id],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
        atomic_json(root / f"{key}.active.json", {"operation_id": operation_id, "pid": child.pid})
        atomic_json(folder / "worker.json", {"pid": child.pid})
        return {"ok": True, "status": "running", "stage": "resolve", "operation_id": operation_id,
            "pid": child.pid, "reattached": False}


def observe(operation_id: str, *, json_output: bool = False) -> dict:
    from .support_control_update_progress import ProgressEmitter

    emitter = ProgressEmitter(json_output=json_output)
    while True:
        state = read_operation(operation_id)
        if not emitter.emit(state):
            return {"ok": True, "operation_id": operation_id, "status": "running", "observer_disconnected": True}
        if state.get("status") not in {"running", "starting"}:
            emitter.finish(state)
            result = state.get("result") or {"ok": False, "error": "Update worker interrupted; inspect this operation before retrying"}
            return dict(result, operation_id=operation_id, operation_status=state["status"])
        time.sleep(.25)


def worker(operation_id: str) -> int:
    folder = operation_root() / operation_id
    request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
    # The lifetime lock covers planning, downloading, install and readback.
    with exclusive_file_lock(operation_root() / (request["installation_key"] + ".worker"),
                             timeout_seconds=0, operation="update_worker"):
        os.environ["LOOPX_UPDATE_OPERATION_ID"] = operation_id
        os.environ["LOOPX_UPDATE_STATUS_PATH"] = str(folder / "status.json")
        os.environ["LOOPX_UPDATE_WORKER"] = "1"
        from ..cli import main
        from contextlib import redirect_stdout
        import io
        output = io.StringIO()
        try:
            with redirect_stdout(output):
                code = main(request["argv"])
            payload = json.loads(output.getvalue())
        except BaseException:
            payload = {"ok": False, "changes_applied": False,
                "error": "Update worker failed; inspect private worker.log and installed doctor before retrying"}
            code = 1
        # Publish the authoritative result before advertising completion. Readers
        # may observe either file write, and terminal progress is best-effort.
        atomic_json(folder / "result.json", payload)
        try:
            progress = json.loads((folder / "status.json").read_text(encoding="utf-8"))
            progress.update(status="succeeded" if payload.get("ok") else "failed", updated_at=time.time())
            atomic_json(folder / "status.json", progress)
        except (OSError, ValueError):
            pass
        return code or 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", required=True)
    raise SystemExit(worker(parser.parse_args().worker))
