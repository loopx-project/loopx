"""Initialize an already canonical provider for its independent consumer tests.

This fixture runs the real FileAuthorityStore in a Node process. It deliberately
does not claim that a shadow qualification can promote canonical authority.
Resolve TypeScript modules from the imported package so source and installed
wheel tests exercise the same Python and TypeScript build.
"""
from __future__ import annotations

import atexit
from collections import deque
from contextlib import contextmanager, redirect_stdout, suppress
import io
import json
import os
from datetime import datetime
from pathlib import Path
from queue import Empty, SimpleQueue
import subprocess
import tempfile
import threading
from time import monotonic
from typing import TYPE_CHECKING, Any

import loopx

if TYPE_CHECKING:
    import pytest


_WORKER_LOCK = threading.Lock()
_WORKERS: dict[tuple[int, str, bool], _CanonicalAuthorityWorker] = {}
_SHUTDOWN_REGISTERED = False
_WORKER_REQUEST_TIMEOUT_SECONDS = 45.0
_WORKER_SHUTDOWN_TIMEOUT_SECONDS = 3.0


class _CanonicalAuthorityWorker:
    """Persistent Node worker for disposable canonical authority fixture setups."""

    def __init__(self, key: tuple[int, str, bool]) -> None:
        self.key = key
        self.call_lock = threading.Lock()
        self._process = self._spawn(Path(key[1]))

    @staticmethod
    def _build_script(package: Path) -> str:
        module = package / "control_plane/coordination/file_authority_store.ts"
        provider_module = module.parent / "local_authority_provider.ts"
        fence_module = package / "control_plane/coordination/legacy_writer_fence.ts"
        codec_module = package / "control_plane/coordination/authority_store_codec.ts"
        planning = package / "control_plane/work_items/planning_inventory.ts"
        return (
            "import {createInterface} from 'node:readline';"
            f"import {{FileAuthorityStore}} from {json.dumps(module.as_uri())};"
            f"import {{selectLocalSqliteAuthority,openLocalAuthorityStore}} from {json.dumps(provider_module.as_uri())};"
            f"import {{engageLegacyCoordinationWriterFence}} from {json.dumps(fence_module.as_uri())};"
            f"import {{canonicalAuthoritySha256}} from {json.dumps(codec_module.as_uri())};"
            "const rl=createInterface({input:process.stdin,crlfDelay:Infinity});"
            "for await(const line of rl){"
            "if(!line)continue;"
            "try{"
            "const req=JSON.parse(line);"
            "let result;"
            "if(req.op==='init'){"
            "if(req.provider==='sqlite')await selectLocalSqliteAuthority(req.root,req.goal,true);"
            "const store=await openLocalAuthorityStore(req.root,req.goal);"
            "result=await store.commitAuthority({expected_provider_revision:null,operation_id:'canonical-fixture',"
            "events:[],next_projection:req.projection,receipts:[]});"
            "const fence=await engageLegacyCoordinationWriterFence({schema_version:'loopx_legacy_coordination_writer_fence_engage_request_v0',"
            "runtime_root:req.root,goal_id:req.goal,state_path:req.state_path,fence:{schema_version:'loopx_legacy_coordination_writer_fence_v0',"
            "state:'engaged',goal_id:req.goal,fence_id:'canonical-fixture',source_version:'canonical-fixture',"
            "source_projection_sha256:canonicalAuthoritySha256(req.projection),expected_shadow_provider_revision:result.provider_revision}});"
            "if(fence.status!=='applied')throw new Error(JSON.stringify(fence));"
            "}else if(req.op==='inventory'){"
            f"const {{continuationInventory}}=await import({json.dumps(planning.as_uri())});"
            "result=continuationInventory(req.todos,req.agent,req.scope);"
            "}else if(req.op==='advance'){"
            "const store=await openLocalAuthorityStore(req.root,req.goal);"
            "const head=await store.loadAuthority();"
            "if(head.status!=='loaded')throw new Error(JSON.stringify(head));"
            "result=await store.commitAuthority({expected_provider_revision:head.provider_revision,"
            "operation_id:req.operation_id,events:[],next_projection:req.projection,receipts:[]});"
            "}else{throw new Error('unsupported canonical fixture op');}"
            "process.stdout.write(JSON.stringify({ok:true,result})+'\\n');"
            "}catch(err){"
            "const msg=err instanceof Error?(err.stack||err.message):String(err);"
            "process.stdout.write(JSON.stringify({ok:false,error:msg})+'\\n');"
            "}}"
        )

    def _spawn(self, package: Path) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            ["node", "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e", self._build_script(package)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, stderr = proc.stdout, proc.stderr
        assert stdout is not None and stderr is not None
        responses: SimpleQueue[bytes | OSError] = SimpleQueue()
        stderr_tail: deque[str] = deque(maxlen=64)
        self._closed = False
        self._responses = responses
        self._stderr_tail = stderr_tail

        # Windows select() accepts sockets only. Drain the anonymous pipes in
        # readers owned by this child, and apply the deadline to the queue.
        def _drain_stdout() -> None:
            try:
                with stdout:
                    for line in stdout:
                        if not line.endswith(b"\n"):
                            break
                        responses.put(line)
            except OSError as exc:
                responses.put(exc)
            else:
                responses.put(b"")

        def _drain_stderr() -> None:
            with suppress(OSError), stderr:
                for raw_line in stderr:
                    stderr_tail.append(raw_line.decode("utf-8", errors="replace").rstrip())

        self._readers = (
            threading.Thread(target=_drain_stdout, daemon=True),
            threading.Thread(target=_drain_stderr, daemon=True),
        )
        for reader in self._readers:
            reader.start()
        return proc

    def _read_line(self, timeout_seconds: float) -> bytes:
        try:
            response = self._responses.get(timeout=timeout_seconds)
        except Empty:
            raise TimeoutError("canonical authority worker timed out waiting for response") from None
        if isinstance(response, OSError):
            raise response
        if not response:
            raise EOFError("canonical authority worker closed stdout")
        return response

    def request(self, payload: dict[str, object]) -> dict:
        encoded = (json.dumps(payload) + "\n").encode("utf-8")
        with self.call_lock:
            for attempt in range(2):
                if self._closed or self._process.poll() is not None:
                    self.close()
                    self._process = self._spawn(Path(self.key[1]))
                try:
                    assert self._process.stdin is not None
                    self._process.stdin.write(encoded)
                    self._process.stdin.flush()
                    raw_line = self._read_line(_WORKER_REQUEST_TIMEOUT_SECONDS)
                except TimeoutError:
                    self.close()
                    raise
                except (EOFError, OSError):
                    self.close()
                    if attempt == 0:
                        self._process = self._spawn(Path(self.key[1]))
                        continue
                    stderr_text = "\n".join(self._stderr_tail)
                    raise AssertionError(f"canonical authority worker failed after respawn: {stderr_text}")
                response = json.loads(raw_line.decode("utf-8"))
                if not response.get("ok"):
                    raise AssertionError(response.get("error") or "\n".join(self._stderr_tail))
                return response["result"]
        raise AssertionError("unreachable")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        proc = self._process
        deadline = monotonic() + _WORKER_SHUTDOWN_TIMEOUT_SECONDS
        if proc.stdin is not None:
            with suppress(OSError):
                proc.stdin.close()
        grace = _WORKER_SHUTDOWN_TIMEOUT_SECONDS / 3
        for stop, wait_seconds in ((None, grace), (proc.terminate, grace), (proc.kill, _WORKER_SHUTDOWN_TIMEOUT_SECONDS)):
            if proc.poll() is not None:
                break
            if stop is not None:
                with suppress(ProcessLookupError):
                    stop()
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=min(wait_seconds, max(0.0, deadline - monotonic())))
                break
        # A descendant may still hold the output pipes after the worker exits.
        # Let each reader close its own stream when its pipe is released.
        for reader in self._readers:
            reader.join(timeout=max(0.0, deadline - monotonic()))


def _shutdown_canonical_fixture_workers() -> None:
    current_pid = os.getpid()
    with _WORKER_LOCK:
        owned = [key for key in _WORKERS if key[0] == current_pid]
        workers = [_WORKERS.pop(key) for key in owned]
    for worker in workers:
        worker.close()


def _get_canonical_authority_worker(package: Path) -> _CanonicalAuthorityWorker:
    global _SHUTDOWN_REGISTERED
    sqlite_enabled = "--experimental-sqlite" in os.environ.get("NODE_OPTIONS", "").split()
    key = (os.getpid(), str(package), sqlite_enabled)
    with _WORKER_LOCK:
        if not _SHUTDOWN_REGISTERED:
            atexit.register(_shutdown_canonical_fixture_workers)
            _SHUTDOWN_REGISTERED = True
        worker = _WORKERS.get(key)
        if worker is None:
            worker = _CanonicalAuthorityWorker(key)
            _WORKERS[key] = worker
        return worker


def assert_todo_read_unchanged(current, previous):
    """Compare complete readback except validated evaluator/observation clocks."""
    def stable(payload):
        payload = without_resume_observation_time(payload)
        envelope = payload["projection_envelope"]
        assert envelope["schema_version"] == "loopx_projection_envelope_v0"
        for key in ("observed_at", "served_at"):
            assert datetime.fromisoformat(envelope.pop(key).replace("Z", "+00:00")).tzinfo is not None
        for source in envelope["sources"]:
            assert datetime.fromisoformat(source.pop("last_read_at").replace("Z", "+00:00")).tzinfo is not None
        return payload

    assert stable(current) == stable(previous)


def empty_todo_display(state_path: Path) -> None:
    """Remove display work without deleting Goal intent, acceptance or stops.

    Quota admission still requires those Goal sections. Empty Todo sections
    independently prove that the real provider owns work selection; a missing
    entire Goal is a different, deliberately fail-closed health case.
    """
    from loopx.control_plane.todos.machine_section_projection import render_canonical_todo_sections

    state_path.write_text(render_canonical_todo_sections(
        state_path.read_text(), [], provider_revision="synthetic-empty-display",
    ).markdown)


def without_resume_observation_time(value):
    """Compare all readback facts except the typed evaluator's observation time."""
    if isinstance(value, list):
        return [without_resume_observation_time(item) for item in value]
    if not isinstance(value, dict):
        return value
    is_resume = value.get("schema_version") == "todo_resume_condition_v0"
    if is_resume and "evaluated_at" in value:
        assert datetime.fromisoformat(value["evaluated_at"].replace("Z", "+00:00")).tzinfo is not None
    return {key: without_resume_observation_time(item) for key, item in value.items()
            if not (is_resume and key == "evaluated_at")}


def initialize_canonical_authority(runtime_root: Path, goal_id: str, projection: dict, *, state_path: Path, provider: str = "file") -> dict:
    if provider not in ("file", "sqlite"):
        raise ValueError("Canonical local fixtures support File/SQLite only; PostgreSQL requires its service-owned fixture")
    package = Path(loopx.__file__).resolve().parent
    worker = _get_canonical_authority_worker(package)
    result = worker.request({
        "op": "init",
        "root": str(runtime_root),
        "goal": goal_id,
        "projection": projection,
        "state_path": str(state_path),
        "provider": provider,
    })
    assert result["status"] == "applied", result
    return result


def read_fixture_todos(state_path: Path) -> list[dict]:
    """Read authored input before initializing a disposable canonical fixture."""
    from loopx.control_plane.todos.active_state_todo_parser import parse_todo_source
    from loopx.control_plane.todos.todo_summary import structured_todo_item

    # Attention summaries intentionally shorten text. Seeding their preview as
    # canonical authority would erase the tail before the consumer is tested.
    items, _, _ = parse_todo_source(state_path.read_text(encoding="utf-8"), state_path=state_path)
    return [
        structured_todo_item(item, role=role, source_section=item["source_section"], text_limit=None)
        for role in ("user", "agent") for item in items[role]
    ]


def advance_canonical_fixture_authority(
    runtime_root: Path, goal_id: str, projection: dict, *, operation_id: str,
) -> dict:
    """Advance an already initialized disposable store through its real CAS.

    Consumer fixtures may author a later synthetic state, but must not replace
    storage bytes, reset lineage, re-import Markdown or re-engage its fence.
    """
    package = Path(loopx.__file__).resolve().parent
    worker = _get_canonical_authority_worker(package)
    result = worker.request({
        "op": "advance",
        "root": str(runtime_root),
        "goal": goal_id,
        "projection": projection,
        "operation_id": operation_id,
    })
    assert result["status"] == "applied", result
    return result


def initialize_canonical_source_fixture(
    runtime_root: Path, goal_id: str, *, state_path: Path,
    provider: str = "file", handoff_mode: str = "soft_claim",
    leases: list[dict] | None = None,
) -> dict:
    """Finalize source authoring once; later changes use the canonical writer."""
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

    return initialize_canonical_authority(
        runtime_root, goal_id,
        build_todo_runtime_shadow_projection(
            goal_id=goal_id, todos=read_fixture_todos(state_path),
            handoff_mode=handoff_mode, leases=leases or [],
        ),
        state_path=state_path, provider=provider,
    )


def isolate_sqlite_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite")
    # Do not reuse an Effect runtime started by the minimum-Node CI step.
    # CLI subprocesses resolve their root from the environment; the current
    # process may already have cached a different root in tempfile.tempdir.
    # Patch both for the same lifetime, restoring the cache at fixture teardown.
    for variable in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(variable, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


@contextmanager
def managed_module_sqlite_runtime(tmp_path_factory, prefix: str):
    """Share one disposable SQLite/Effect runtime across a test module and tear it down cleanly."""
    import pytest
    from tests.managed_effect_runtime_fixture import (
        capture_disposable_effect_runtimes,
        inherit_implicit_tokenizer_cache,
        stop_disposable_effect_runtimes,
    )

    runtime_tmp = tmp_path_factory.mktemp(prefix)
    inherit_implicit_tokenizer_cache(runtime_tmp)
    mp = pytest.MonkeyPatch()
    isolate_sqlite_runtime(runtime_tmp, mp)
    try:
        yield runtime_tmp
    finally:
        captured = capture_disposable_effect_runtimes(runtime_tmp)
        mp.undo()
        stop_disposable_effect_runtimes(runtime_tmp, captured)


_MODULE_SQLITE_RUNTIME_STASH_KEY: Any = None


def _retire_shared_sqlite_runtime(runtime_root: Path, original_run: Any) -> None:
    import pytest
    from tests.managed_effect_runtime_fixture import (
        capture_disposable_effect_runtimes,
        stop_disposable_effect_runtimes,
    )

    with pytest.MonkeyPatch.context() as cleanup:
        cleanup.setattr(subprocess, "run", original_run)
        captured = capture_disposable_effect_runtimes(runtime_root)
        stop_disposable_effect_runtimes(runtime_root, captured)


def share_module_sqlite_runtime_for_request(
    tmp_path: Path,
    request: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    prefix: str,
) -> tuple[Path, bool]:
    """Share one disposable SQLite Effect runtime per pytest module across imported fixtures."""
    global _MODULE_SQLITE_RUNTIME_STASH_KEY
    import pytest
    from tests.managed_effect_runtime_fixture import inherit_implicit_tokenizer_cache

    node = getattr(request, "node", None)
    getparent = getattr(node, "getparent", None)
    getfixturevalue = getattr(request, "getfixturevalue", None)
    module_node = getparent(pytest.Module) if callable(getparent) else None
    if module_node is None or not callable(getfixturevalue):
        isolate_sqlite_runtime(tmp_path, monkeypatch)
        return tmp_path, False

    if _MODULE_SQLITE_RUNTIME_STASH_KEY is None:
        _MODULE_SQLITE_RUNTIME_STASH_KEY = pytest.StashKey[Path]()
    runtime_tmp = module_node.stash.get(_MODULE_SQLITE_RUNTIME_STASH_KEY, None)
    if runtime_tmp is None:
        tmp_path_factory = getfixturevalue("tmp_path_factory")
        runtime_tmp = tmp_path_factory.mktemp(f"{prefix}-{Path(module_node.name).stem[:20]}")
        inherit_implicit_tokenizer_cache(runtime_tmp)
        original_run = subprocess.run
        module_node.addfinalizer(lambda: _retire_shared_sqlite_runtime(runtime_tmp, original_run))
        module_node.stash[_MODULE_SQLITE_RUNTIME_STASH_KEY] = runtime_tmp
    isolate_sqlite_runtime(runtime_tmp, monkeypatch)
    return runtime_tmp, True


_REPO_ROOT = Path(__file__).resolve().parents[2]


def run_json_cli_inprocess(
    *args: str,
    registry_path: Path,
    runtime_root: Path | None = None,
    cwd: Path | None = None,
    env_overrides: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run loopx.cli.main in-process with cwd/env restoration and uniform SystemExit handling."""
    from loopx.cli import main as cli_main

    argv = ["--registry", str(registry_path), "--format", "json", *args]
    if runtime_root is not None:
        argv[2:2] = ["--runtime-root", str(runtime_root)]
    buffer = io.StringIO()
    target_cwd = _REPO_ROOT if cwd is None else cwd
    previous_cwd = Path.cwd()
    previous_env: dict[str, str | None] = {}
    if env_overrides:
        for key, value in env_overrides.items():
            previous_env[key] = os.environ.get(key)
            os.environ[key] = value
    os.chdir(target_cwd)
    try:
        with redirect_stdout(buffer):
            try:
                rc = cli_main(argv)
            except SystemExit as exc:
                code = exc.code
                rc = code if isinstance(code, int) else (0 if code is None else 1)
    finally:
        os.chdir(previous_cwd)
        for key, old_value in previous_env.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value
    payload = json.loads(buffer.getvalue())
    assert isinstance(payload, dict)
    return rc, payload


def single_snapshot_page(result: dict, goal_id: str = "goal-a") -> dict:
    """Encode small provider read fixtures as one complete transport page."""
    return {
        "schema_version": "loopx_canonical_snapshot_page_result_v0", "status": "page",
        "snapshot": {"goal_id": goal_id, "store_identity": "fixture-store",
                     "provider_revision": result["provider_revision"], "cursor": result["cursor"],
                     "query_sha256": "fixture-query", "todo_count": len(result["todos"]),
                     "lease_count": len(result.get("leases", []))},
        "metadata": {key: result[key] for key in (
            "todo_read_model", "goal_acceptance_contract", "handoff_mode", "projection_readback"
        ) if key in result},
        **{key: result[key] for key in (
            "todos", "leases", "goal_acceptance_work_guards", "source_authority",
            "decision_read_from_provider", "legacy_fallback_used"
        ) if key in result},
        "next": None,
    }


def promoted_create_fixture(
    tmp_path: Path,
    *,
    provider: str = "file",
    goal_id: str = "goal-a",
    handoff_mode: str = "soft_claim",
    registered_agents: list[str] | None = None,
) -> tuple[Path, Path, Path]:
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.coordination.coordination_state_contract import (
        TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION, TODO_DOMAIN_RECORD_FIELDS,
    )

    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    state_file = project / f".codex/goals/{goal_id}/ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        "# Goal\n\n## User Todo / Owner Review Reading Queue\n\n"
        "## Agent Todo\n\n## Completed Work Archive\n",
        encoding="utf-8",
    )
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "repo": str(project),
                        "state_file": f".codex/goals/{goal_id}/ACTIVE_GOAL_STATE.md",
                        "coordination": {
                            "registered_agents": (
                                registered_agents
                                if registered_agents is not None
                                else ["agent-a"]
                            )
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id=goal_id, todos=[], handoff_mode=handoff_mode
    )
    projection["todo_read_model"] = {
        **projection["todo_read_model"],
        "schema_version": TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION,
        "contract_fields": list(TODO_DOMAIN_RECORD_FIELDS),
    }
    initialize_canonical_authority(
        runtime_root, goal_id, projection, state_path=state_file, provider=provider
    )
    return registry_path, runtime_root, state_file


def ensure_unrelated_goal_in_registry(registry_path: Path, current_goal_id: str) -> str:
    """Add a second ordinary Goal to exercise shared-registry recovery."""
    from loopx.control_plane.projects.registry_codec import project_registry_transaction

    unrelated_goal_id = "unrelated-goal"
    with project_registry_transaction(
        registry_path, operation="test_add_unrelated_goal",
    ) as transaction:
        payload = transaction.payload_copy()
        goals = payload.get("goals")
        assert isinstance(goals, list)
        if not any(goal.get("id") == unrelated_goal_id for goal in goals if isinstance(goal, dict)):
            current = next(goal for goal in goals if isinstance(goal, dict) and goal.get("id") == current_goal_id)
            goals.append({
                "id": unrelated_goal_id,
                "repo": current["repo"],
                "state_file": current["state_file"],
                "title": "Unrelated Goal",
                "coordination": current.get("coordination", {}),
            })
        transaction.commit(payload)
    return unrelated_goal_id


def change_unrelated_goal_title(registry_path: Path, unrelated_goal_id: str = "unrelated-goal") -> None:
    """Change only an unrelated Goal title to move the shared registry digest."""
    from loopx.control_plane.projects.registry_codec import project_registry_transaction

    with project_registry_transaction(
        registry_path, operation="test_edit_unrelated_goal_title",
    ) as transaction:
        payload = transaction.payload_copy()
        goals = payload.get("goals")
        assert isinstance(goals, list)
        unrelated = next(
            goal for goal in goals
            if isinstance(goal, dict) and goal.get("id") == unrelated_goal_id
        )
        unrelated["title"] = "Renamed Unrelated Goal"
        transaction.commit(payload)


def continuation_inventory(rows):
    """Stub the store only. Keep the real scoped policy for synthetic wake inputs."""
    def read(_controller, actor, _holds, scope):
        worker = _get_canonical_authority_worker(Path(loopx.__file__).resolve().parent)
        return worker.request({"op": "inventory", "todos": rows, "agent": actor["agent_id"], "scope": scope})
    return read
