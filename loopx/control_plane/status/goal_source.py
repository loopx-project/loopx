"""Read existing Goal authorities through local/SSH host/container IO.

This is a read transport.
The native CLI and Explore owner retain their semantics. A prepared source
scope never grants management or starts a worker, container, tunnel or daemon.
"""

from __future__ import annotations

import argparse
from ..runtime.json_clone import clone_json_value
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
from threading import Lock, RLock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..content_digest import BARE_SHA256_PATTERN
from ..effect_runtime import effect_runtime_request_scope
from ..quota.ledger_readback import _copied_goal_run_file_name
from ..runtime.time import parse_timestamp
from ...chat.completed_todos import CompletedTodoPages
from ...status_server import is_loopback_host
from .ssh_host_catalog import configured_ssh_host_aliases


_GOAL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,159}")
_MAX_BYTES = 16 * 1024 * 1024
_READ_LOG = """
import pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
path = (root / 'goals' / sys.argv[2] / 'explore-result-log.jsonl').resolve()
path.relative_to(root)
if path.exists():
    with path.open('rb') as f:
        data = f.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024: raise ValueError('log too large')
    sys.stdout.buffer.write(data)
"""
_READ_DOCUMENT = """
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
if not path.is_absolute():
    root = pathlib.Path(sys.argv[2])
    if not root.is_absolute(): raise ValueError('relative document needs its original repository')
    path = root / path
with path.open('rb') as f: data = f.read(128 * 1024 + 1)
if len(data) > 128 * 1024: raise ValueError('document too large')
print(json.dumps({'text': data.decode('utf-8')}))
"""
_READ_EXECUTION = """
import os, pathlib, stat, sys
root = pathlib.Path(sys.argv[1]).resolve(strict=True)
runs = root / 'goals' / sys.argv[2] / 'runs'
name = sys.argv[3]
if pathlib.Path(name).name != name or runs.resolve(strict=True) != runs:
    raise ValueError('invalid archive location')
path = runs / name
before = path.lstat()
if not stat.S_ISREG(before.st_mode):
    raise ValueError('execution artifact must be a regular file')
flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
with os.fdopen(os.open(path, flags), 'rb') as stream:
    opened = os.fstat(stream.fileno())
    if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
        raise ValueError('execution artifact changed before it was opened')
    limit = int(sys.argv[4])
    data = stream.read(limit + 1)
    after = os.fstat(stream.fileno())
    if len(data) > limit or (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('execution artifact is too large or changed while reading')
sys.stdout.buffer.write(data)
"""
_RUN_IDENTITY = ("goal_id", "generated_at", "agent_id", "classification", "turn_instance_id")
_RUN_DETAIL_FIELDS = (
    *_RUN_IDENTITY, "todo_id", "agent_vision", "vision_checkpoint",
    "delivery_outcome", "delivery_batch_scale", "delivery_boundary",
)


class SourceScopeError(ValueError):
    """A request is outside this prepared source's read authority."""


class SourceGoalNotFoundError(SourceScopeError):
    """Native readback has no registered match for this one Goal selector."""


def _text(value, field, limit=4096):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(char in value for char in "\x00\r\n")):
        raise ValueError(f"Invalid source {field}")
    return value


def _run(argv, *, env=None):
    from ...extensions.process_runtime import no_console_creationflags

    # Diagnostics can contain private paths; callers must not return stderr.
    result = subprocess.run(argv, env=env, capture_output=True, check=True, timeout=25,
                             creationflags=no_console_creationflags())
    if len(result.stdout) > _MAX_BYTES:
        raise ValueError("Source read exceeds the display limit")
    return result.stdout.decode("utf-8")


def _source_execution_ref(namespace, goal_id, run):
    if (not isinstance(run, dict) or run.get("goal_id") != goal_id
            or not isinstance(run.get("generated_at"), str) or not run["generated_at"]):
        return None
    # The normal status projection drops file paths. Match the same stable
    # identity against the native history window and reject ambiguous matches.
    identity = [namespace, *(run.get(field) for field in _RUN_IDENTITY)]
    return sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class GoalDocumentSnapshot:
    declared_path: str
    path: str
    sha256: str

    def __post_init__(self):
        _text(self.declared_path, "declared document path")
        _text(self.path, "captured document path")
        if not isinstance(self.sha256, str) or not BARE_SHA256_PATTERN.fullmatch(self.sha256):
            raise ValueError("Use the captured document's exact SHA-256")


@dataclass(frozen=True)
class GoalSource:
    id: str
    label: str
    registry: str
    runtime_root: str
    cli: str
    python: str
    path: str
    connection: str
    environment: str
    goal_id: str | None
    host_alias: str | None = None
    container_id: str | None = None
    goal_document_snapshot: GoalDocumentSnapshot | None = None

    def __post_init__(self):
        if self.connection not in {"local", "ssh"} or self.environment not in {"host", "container"}:
            raise ValueError("Invalid source connection or environment")
        if self.connection == "ssh":
            _text(self.host_alias, "SSH alias", 255)
        elif self.host_alias is not None:
            raise ValueError("Local connections do not have an SSH alias")
        if self.environment == "container":
            if not isinstance(self.container_id, str) or not BARE_SHA256_PATTERN.fullmatch(self.container_id):
                raise ValueError("A full pinned container id is required")
        elif self.container_id is not None:
            raise ValueError("Host environments do not have a container id")
        if self.goal_id is not None and (not isinstance(self.goal_id, str) or not _GOAL_ID.fullmatch(self.goal_id)):
            raise ValueError("Invalid source Goal id")
        for key in ("id", "label", "registry", "runtime_root", "cli", "python", "path"):
            _text(getattr(self, key), key, 48 if key == "label" else 4096)
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", self.id):
            raise ValueError("Invalid source id")
        path_type = Path if self.connection == "local" and self.container_id is None else PurePosixPath
        if any(not path_type(getattr(self, key)).is_absolute() for key in ("registry", "runtime_root", "cli", "python")):
            raise ValueError("Source paths must be absolute")
        if self.goal_document_snapshot is not None:
            if self.goal_id is None or not isinstance(self.goal_document_snapshot, GoalDocumentSnapshot):
                raise ValueError("A document snapshot needs one original Goal")
            if not path_type(self.goal_document_snapshot.path).is_absolute():
                raise ValueError("Captured document paths must be absolute")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict):
            raise ValueError("A source must be an object")
        raw = dict(raw)
        connection = raw.pop("connection", None)
        environment = raw.pop("environment", None)
        scope = raw.pop("scope", None)
        document = raw.pop("goal_document_snapshot", None)
        if document is not None:
            if not isinstance(document, dict) or set(document) != {"declared_path", "path", "sha256"}:
                raise ValueError("Use an exact captured document binding")
            document = GoalDocumentSnapshot(**document)
        if not isinstance(connection, dict) or not isinstance(environment, dict):
            raise ValueError("Declare a connection and an execution environment")
        if connection.get("kind") == "local" and set(connection) == {"kind"}:
            host_alias = None
        elif connection.get("kind") == "ssh" and set(connection) == {"kind", "host_alias"}:
            host_alias = _text(connection["host_alias"], "SSH alias", 255)
        else:
            raise ValueError("Use a local connection or a configured SSH host alias")
        if environment.get("kind") == "host" and set(environment) == {"kind"}:
            container_id = None
        elif environment.get("kind") == "container" and set(environment) == {"kind", "container_id"}:
            container_id = environment["container_id"]
            if not isinstance(container_id, str) or not BARE_SHA256_PATTERN.fullmatch(container_id):
                raise ValueError("A full pinned container id is required")
        else:
            raise ValueError("Use a host or a pinned container environment")
        if isinstance(scope, dict) and set(scope) == {"all_registered"} and scope["all_registered"] is True:
            goal_id = None
        elif isinstance(scope, dict) and set(scope) == {"goal_id"}:
            goal_id = scope["goal_id"]
            if not isinstance(goal_id, str) or not _GOAL_ID.fullmatch(goal_id):
                raise ValueError("Invalid source Goal id")
        else:
            raise ValueError("Explicitly scope one Goal or all registered Goals")
        expected = {"id", "label", "registry", "runtime_root", "cli", "python", "path"}
        if set(raw) != expected:
            raise ValueError("Invalid or missing source manifest fields")
        return cls(**raw, connection=connection["kind"], environment=environment["kind"],
                   goal_id=goal_id, host_alias=host_alias, container_id=container_id,
                   goal_document_snapshot=document)

    @property
    def namespace(self):
        # A reused display id cannot retain another authority's cache or cursor.
        identity = asdict(self)
        # A captured document has its own checked content digest. Adding a
        # reading attachment must not rebind the physical Goal or its history.
        identity.pop("goal_document_snapshot")
        return sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def check_scope(self, goal_id=None):
        """Validate the prepared Goal selection without accessing its connection."""
        selected = self.goal_id if goal_id is None else goal_id
        if selected is not None and (not isinstance(selected, str) or not _GOAL_ID.fullmatch(selected)):
            raise SourceScopeError("Invalid source Goal id")
        if self.goal_id is not None and selected != self.goal_id:
            raise SourceScopeError("Goal is not in this source")
        return selected

    def check_access(self, goal_id=None):
        selected = self.check_scope(goal_id)
        # Recheck even on cached reads; a removed alias is not a retained grant.
        if self.connection == "ssh" and self.host_alias not in configured_ssh_host_aliases():
            raise SourceScopeError("The configured SSH source is unavailable")
        return selected

    def describe(self):
        return {"id": self.id, "namespace": self.namespace, "label": self.label,
                "connection": self.connection, "environment": self.environment}

    def _execute(self, argv):
        if self.environment == "container":
            argv = ["docker", "exec", "-e", "LOOPX_USAGE_PING=0", "-e", f"PATH={self.path}",
                    self.container_id, *argv]
        if self.connection == "ssh":
            if self.environment == "host":
                argv = ["env", "LOOPX_USAGE_PING=0", f"PATH={self.path}", *argv]
            return _run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                         self.host_alias, shlex.join(argv)])
        env = {**os.environ, "LOOPX_USAGE_PING": "0"}
        if self.environment == "host":
            env["PATH"] = self.path
        return _run(argv, env=env)

    def read_status(self, goal_id=None):
        selected = self.check_access(goal_id)
        args = [self.cli, "--registry", self.registry, "--runtime-root", self.runtime_root,
                "--format", "json", "status"]
        if selected is not None:
            args += ["--goal-id", selected]
        status = json.loads(self._execute(args))
        if not isinstance(status, dict):
            raise ValueError("Invalid native source status")
        history = status.get("run_history")
        goals = history.get("goals") if isinstance(history, dict) else None
        if (status.get("ok") is not True or not isinstance(goals, list)
                or any(not isinstance(goal, dict) or not isinstance(goal.get("id"), str)
                       or not _GOAL_ID.fullmatch(goal["id"]) for goal in goals)):
            raise ValueError("Invalid native source status")
        if selected is not None and not goals:
            raise SourceGoalNotFoundError("The source no longer exposes the selected Goal")
        if selected is not None and (len(goals) != 1 or goals[0]["id"] != selected):
            raise SourceScopeError("The source no longer exposes the selected Goal")
        if self.goal_id is None and (any(goal.get("registry_member") is not True for goal in goals)):
            if selected is not None:
                raise SourceGoalNotFoundError("Only registered Goals are in this source scope")
            raise SourceScopeError("Only registered Goals are in this source scope")
        return status

    def read_todo(self, goal_id, todo_id):
        self.check_access(goal_id)
        if not isinstance(todo_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", todo_id):
            raise SourceScopeError("Invalid source Task id")
        return json.loads(self._execute([
            self.cli, "--format", "json", "--registry", self.registry,
            "--runtime-root", self.runtime_root, "todo", "list",
            "--goal-id", goal_id, "--todo-id", todo_id,
        ]))

    def read_registry_goal(self, goal_id):
        selected = self.check_access(goal_id)
        if selected is None:
            raise SourceScopeError("Choose an original Goal before reading its declaration")
        # The native registry owner decodes legacy and strict envelopes and
        # enforces their protocol/digest. Do not add a second JSON decoder here.
        payload = json.loads(self._execute([
            self.cli, "--registry", self.registry, "--runtime-root", self.runtime_root,
            "--format", "json", "registry",
        ]))
        if payload.get("ok") is not True or not isinstance(payload.get("goals"), list):
            raise SourceScopeError("The original declaration is unavailable")
        return {"goals": [{"id": goal.get("id"), "repo": goal.get("repo"), "authority_sources": [
            {key: ref.get(key) for key in ("kind", "role", "path")} if isinstance(ref, dict) else None
            for ref in goal["authority_sources"]
        ] if isinstance(goal.get("authority_sources"), list) else None}
            for goal in payload["goals"] if isinstance(goal, dict) and goal.get("id") == selected]}

    def read_run_history(self, goal_id, *, window: tuple[datetime, datetime] | None = None):
        self.check_access(goal_id)
        # Native history owns index reduction and applies the time window before
        # its display limit. Whole-history callers retain their existing query.
        args = [
            self.cli, "--format", "json", "--registry", self.registry,
            "--runtime-root", self.runtime_root, "history", "--goal-id", goal_id,
            "--limit", "1000000",
        ]
        if window is not None:
            start, end = (stamp.isoformat() for stamp in window)
            args.extend(["--since", start, "--until", end])
        return json.loads(self._execute(args))

    def read_execution(self, goal_id, indexed_run):
        self.check_access(goal_id)
        recorded_path = indexed_run.get("json_path")
        name = _copied_goal_run_file_name(recorded_path, goal_id, ".json") if isinstance(recorded_path, str) else None
        if name is None:
            raise SourceScopeError("The execution artifact is outside the original Goal")
        raw = self._execute([self.python, "-c", _READ_EXECUTION, self.runtime_root, goal_id,
                             name, str(_MAX_BYTES)])
        record = json.loads(raw)
        if not isinstance(record, dict) or any(
            record.get(field) != indexed_run.get(field) for field in _RUN_IDENTITY
        ):
            raise SourceScopeError("The execution artifact differs from the indexed record")
        return {
            "sha256": sha256(raw.encode()).hexdigest(),
            "record": {key: record[key] for key in _RUN_DETAIL_FIELDS if key in record},
        }

    def read_completed_todos(self, goal_id):
        self.check_access(goal_id)
        return json.loads(self._execute([
            self.cli, "--format", "json", "--registry", self.registry,
            "--runtime-root", self.runtime_root, "todo", "list",
            "--goal-id", goal_id, "--role", "agent", "--status", "done",
            "--include-archived",
        ]))

    def read_events(self, goal_id):
        """Read JSON objects; the capability-owned projector verifies semantics."""
        selected = self.check_access(goal_id)
        if selected is None:
            raise SourceScopeError("Choose a Goal before reading history")
        log = self._execute([self.python, "-c", _READ_LOG, self.runtime_root, selected])
        events = []
        for line in log.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("Invalid native Explore record")
            events.append(event)
        return events


class GoalSourceReader:
    """One source's bounded read cache and source-bound history snapshots."""

    def __init__(self, source, *, history_projector):
        self.source = source
        self._history_projector = history_projector
        self._lock = RLock()
        self._page_lock = Lock()
        self._status = None
        self._read_at = 0.0
        self._selected = None
        self._pages = CompletedTodoPages()

    def _invalidate(self):
        self._status = None
        self._pages = CompletedTodoPages()

    def status(self, goal_id=None, *, fresh=False):
        # A bad selector belongs to this request, not the source's page snapshot.
        selected = self.source.check_scope(goal_id)
        with self._lock:
            try:
                self.source.check_access(selected)
                if (fresh or self._status is None or selected != self._selected
                        or monotonic() - self._read_at >= 2):
                    status = self.source.read_status(selected)
                    self._status = status
                    self._selected, self._read_at = selected, monotonic()
                return clone_json_value(self._status)
            except SourceGoalNotFoundError:
                # Missing another selector is not a failed source read. A
                # known loss of the current Goal still revokes its cache.
                if selected == self._selected:
                    self._invalidate()
                raise
            except (ValueError, OSError, subprocess.SubprocessError):
                self._invalidate()
                raise

    def describe(self):
        return {"ok": True, "source": self.source.describe(), "read_only": True,
                "scope": {"goal_id": self.source.goal_id} if self.source.goal_id else {"all_registered": True},
                "operations": {"goals": True, "status": True, "history": True, "strategies": True, "document": True,
                               "lifecycle": False, "conversation": False, "analysis": False}}

    def registered_status(self, goal_id, *, fresh=False):
        with self._lock:
            status = self.status(goal_id, fresh=fresh)
            if not any(goal["id"] == goal_id and goal.get("registry_member") is True
                       for goal in status["run_history"]["goals"]):
                # A runtime-only historical row must not poison a recovered
                # registered Goal's display or model-admission cache.
                self._invalidate()
                raise SourceScopeError("The original Goal is no longer registered")
            return status

    def goals(self, goal_id=None, *, fresh=False):
        status = self.status(goal_id, fresh=fresh)
        return {"ok": True, "source": self.source.describe(),
                "items": status["run_history"]["goals"]}

    def _read_page(self, goal_id, cursor, *, scope, load):
        # Keep page loads ordered without holding up an independent status read.
        with self._page_lock:
            with self._lock:
                self.status(goal_id)
                pages = self._pages
            try:
                page = pages.page(scope=scope, cursor=cursor, load=load)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                with self._lock:
                    if pages is self._pages and str(exc) != "history_cursor_expired":
                        self._invalidate()
                raise
            with self._lock:
                if pages is not self._pages:
                    raise ValueError("The original Goal source became unavailable during the read")
            return {**page, "source": self.source.describe(), "goal_id": goal_id}

    def history(self, goal_id, cursor=""):
        if goal_id is None:
            raise SourceScopeError("Choose a Goal before reading history")
        if not isinstance(cursor, str) or len(cursor) > 512:
            raise ValueError("history_cursor_expired")
        return self._read_page(goal_id, cursor, scope=(self.source.namespace, goal_id),
            load=lambda: self._history_projector(self.source.read_events(goal_id), goal_id=goal_id))

    def strategies(self, goal_id):
        if goal_id is None:
            raise SourceScopeError("Choose an original Goal before reading strategies")
        self.registered_status(goal_id)
        # Do not hold the status lock through long history IO. A fresh final
        # membership/access read qualifies this snapshot before it is returned.
        history = self.source.read_run_history(goal_id)
        from ..effect_runtime import effect_runtime_result
        projected = effect_runtime_result("presentation.goal_sources.strategies", {
            "history": history, "goal_id": goal_id, "namespace": self.source.namespace,
        })
        self.registered_status(goal_id, fresh=True)
        return {"ok": True, "goal_id": goal_id, "source": self.source.describe(), **projected}

    def execution(self, goal_id, execution_ref, generated_at):
        if not BARE_SHA256_PATTERN.fullmatch(execution_ref) or len(generated_at) > 128:
            raise SourceScopeError("Choose one recorded source execution")
        start = parse_timestamp(generated_at)
        if start is None:
            raise SourceScopeError("Choose one recorded source execution")
        try:
            end = start + timedelta(microseconds=1)
        except OverflowError as exc:
            raise SourceScopeError("The recorded execution timestamp is outside the history range") from exc
        self.registered_status(goal_id, fresh=True)
        source = self.source
        # The timestamp narrows the lookup. The ref still binds the exact
        # source, Goal, original timestamp text and execution identity.
        history = source.read_run_history(goal_id, window=(start, end))
        native, = history["goals"]
        if (history.get("ok") is not True or history.get("goal_filter") != goal_id
                or native.get("id") != goal_id or native.get("registry_member") is not True):
            raise SourceScopeError("The original Goal is no longer registered")
        candidates = native["latest_runs"]
        filter_used = history["time_filter"]
        if (filter_used["since_inclusive"] != start.isoformat()
                or filter_used["until_exclusive"] != end.isoformat()
                or native["unique_runs"] != len(candidates)):
            raise ValueError("Incomplete native execution history window")
        matches = [run for run in candidates if run.get("generated_at") == generated_at
                   and _source_execution_ref(source.namespace, goal_id, run) == execution_ref]
        if len(matches) != 1:
            raise SourceScopeError("The selected execution is unavailable in the original source")
        detail = source.read_execution(goal_id, matches[0])
        self.registered_status(goal_id, fresh=True)
        return {"ok": True, "goal_id": goal_id, "source": source.describe(),
                "execution_ref": execution_ref, **detail}

    @effect_runtime_request_scope()
    def document(self, goal_id):
        from ..effect_runtime import effect_runtime_result

        if goal_id is None:
            raise ValueError("Choose an original Goal before reading its document")
        self.registered_status(goal_id, fresh=True)
        source = self.source
        before = source.read_registry_goal(goal_id)
        plan = effect_runtime_result("presentation.goal_sources.document_plan", {
            "goal_id": goal_id, "registration": before,
            "snapshot": asdict(source.goal_document_snapshot) if source.goal_document_snapshot else None,
        })
        source.check_access(goal_id)
        document = json.loads(source._execute([
            source.python, "-c", _READ_DOCUMENT, plan["path"], plan["repo"],
        ]))
        after = source.read_registry_goal(goal_id)
        self.registered_status(goal_id, fresh=True)
        projected = effect_runtime_result("presentation.goal_sources.document", {
            "plan": plan, "registration": after, "document": document,
        })
        return {"ok": True, "goal_id": goal_id, "source": source.describe(), **projected}

    def findings(self, goal_id, cursor="", *, projector):
        """Read saved evidence; this transport has no complete task-list view."""
        if goal_id is None:
            raise SourceScopeError("Choose a Goal before reading findings")
        if not isinstance(cursor, str) or len(cursor) > 512:
            raise ValueError("history_cursor_expired")
        return self._read_page(goal_id, cursor, scope=(self.source.namespace, goal_id, "findings"),
            load=lambda: projector(self.source.read_events(goal_id), None, goal_id=goal_id))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def linked_source_goals(registry):
    """Project explicit source references without reading or creating a Goal."""
    raw = registry.get("goal_source_links", [])
    if not raw:
        return []
    if not isinstance(raw, list) or len(raw) > 32:
        raise ValueError("Invalid Goal source catalog")
    sources = []
    for link in raw:
        if (not isinstance(link, dict) or not {"parent_goal_id", "source"} <= link.keys()
                or link.keys() - {"parent_goal_id", "source", "workspace_goal_id"}):
            raise ValueError("Invalid Goal source link")
        source = GoalSource.parse(link["source"])
        if source.goal_id is None:
            raise ValueError("A child link must select one original Goal")
        sources.append({"goal_id": source.goal_id, "parent_goal_id": link["parent_goal_id"],
                        "namespace": source.namespace, "label": source.label,
                        **({"workspace_goal_id": link["workspace_goal_id"]}
                           if "workspace_goal_id" in link else {})})
    from ..effect_runtime import effect_runtime_result
    from ...registry import registry_goals

    return effect_runtime_result("presentation.goal_sources.project", {
        "local_goal_ids": [goal["id"] for goal in registry_goals(registry)], "links": sources,
    })["goals"]


class GoalSourceCatalog:
    """App IO over its existing registry's source links, not mirror Goals.

    The TS presentation owner qualifies organization/identity. Native sources
    retain all Task, state, history and execution authority. Analysis artifacts
    live locally under the same physical namespace used by prepared readers.
    """
    def __init__(self, registry_path, runtime_root, *, history_projector):
        self.registry_path = Path(registry_path)
        self.runtime_root = Path(runtime_root)
        self._history_projector = history_projector
        self._readers = {}
        self._lock = RLock()

    def resolve(self, goal_id, registry=None):
        from ...registry import load_registry

        registry = load_registry(self.registry_path) if registry is None else registry
        rows = linked_source_goals(registry)
        row = next((row for row in rows if row["id"] == goal_id), None)
        if row is None:
            return None
        raw = next(link["source"] for link in registry["goal_source_links"]
                   if link.get("workspace_goal_id", link["source"]["scope"].get("goal_id")) == goal_id)
        source = GoalSource.parse(raw)
        with self._lock:
            namespaces = {goal["source_access"]["namespace"] for goal in rows}
            self._readers = {key: value for key, value in self._readers.items() if key in namespaces}
            if source.namespace not in self._readers or self._readers[source.namespace].source != source:
                self._readers[source.namespace] = GoalSourceReader(source, history_projector=self._history_projector)
            reader = self._readers[source.namespace]
        return row, reader

    @effect_runtime_request_scope()
    def status(self, goal_id, registry=None):
        resolved = self.resolve(goal_id, registry)
        if resolved is None:
            return None
        row, reader = resolved
        original_goal_id = reader.source.goal_id
        status = reader.registered_status(original_goal_id)
        source_goal = next((goal for goal in status["run_history"]["goals"]
                            if goal["id"] == original_goal_id and goal.get("registry_member") is True), None)
        if source_goal is None:
            raise SourceScopeError("The original Goal is no longer registered")
        for run in source_goal.get("latest_runs", []):
            ref = _source_execution_ref(reader.source.namespace, original_goal_id, run)
            if ref is not None:
                run["execution_ref"] = ref
        from ..effect_runtime import effect_runtime_result
        return effect_runtime_result("presentation.goal_sources.status", {"status": status, "row": row})

    def analysis_scope(self, goal_id, *, namespace, fresh, verify_source=True):
        resolved = self.resolve(goal_id)
        if resolved is None:
            return None
        row, reader = resolved
        if namespace != reader.source.namespace:
            raise SourceScopeError("Analysis source identity changed")
        if verify_source:
            reader.registered_status(reader.source.goal_id, fresh=fresh)
        from ..runtime.file_paths import windows_extended_path
        return windows_extended_path(
            self.runtime_root / "goal-sources" / row["source_access"]["namespace"]
        )

    def update(self, *, parent_goal_id, raw_source, workspace_goal_id=None):
        from ...registry import load_registry
        from ..projects.registry_codec import mutate_project_registry

        source = GoalSource.parse(raw_source)
        link = {"parent_goal_id": parent_goal_id, "source": raw_source}
        if workspace_goal_id is not None:
            link["workspace_goal_id"] = workspace_goal_id
        selected = workspace_goal_id if workspace_goal_id is not None else source.goal_id

        def proposed(registry):
            links = list(registry.get("goal_source_links", []))
            existing = next((item for item in links
                if item.get("workspace_goal_id", item["source"]["scope"].get("goal_id")) == selected), None)
            if existing is not None and existing != link:
                # Only a reading attachment may change in place. The original
                # connection, Goal and parent must retain their exact contract.
                previous, proposed_link = clone_json_value(existing), clone_json_value(link)
                previous["source"].pop("goal_document_snapshot", None)
                proposed_link["source"].pop("goal_document_snapshot", None)
                if previous != proposed_link:
                    raise SourceScopeError("The original source identity and parent are already linked")
                links[links.index(existing)] = link
            if existing is None:
                links.append(link)
            return links

        def admitted(registry):
            links = proposed(registry)
            rows = linked_source_goals({**registry, "goal_source_links": links})
            if not any(row["id"] == selected for row in rows):
                raise SourceScopeError("Choose an existing local parent")
            return links

        before = load_registry(self.registry_path)
        admitted(before)
        # Qualify original membership after metadata admission, before writing.
        reader = GoalSourceReader(source, history_projector=lambda rows, **_: rows)
        rows = reader.goals(source.goal_id, fresh=True)["items"]
        if source.goal_id is None or not any(
            row["id"] == source.goal_id and row.get("registry_member") is True for row in rows
        ):
            raise SourceScopeError("Choose a registered original Goal")
        if source.goal_document_snapshot is not None:
            reader.document(source.goal_id)

        def apply(registry):
            registry["goal_source_links"] = admitted(registry)

        mutate_project_registry(self.registry_path, operation="goal_source_links", reducer=apply)
        return {"ok": True, "goals": linked_source_goals(load_registry(self.registry_path))}

    def remove(self, *, parent_goal_id, goal_id, namespace):
        from ..projects.registry_codec import mutate_project_registry

        def apply(registry):
            links = []
            for link in registry.get("goal_source_links", []):
                source = GoalSource.parse(link["source"])
                if (link.get("workspace_goal_id", source.goal_id) == goal_id
                        and link["parent_goal_id"] == parent_goal_id):
                    if source.namespace != namespace:
                        raise SourceScopeError("The source link changed; read its current identity")
                else:
                    links.append(link)
            registry["goal_source_links"] = links
            linked_source_goals(registry)

        mutate_project_registry(self.registry_path, operation="goal_source_unlink", reducer=apply)


def read_endpoint(endpoint, operation, *, goal_id=None, cursor="", source_namespace=None):
    """CLI/Agent client for the same read endpoints consumed by the App adapter."""
    url = urlparse(endpoint)
    if (url.scheme != "http" or not is_loopback_host(url.hostname or "") or url.username
            or url.password or url.path not in {"", "/", "/status.json"} or url.fragment):
        raise ValueError("Use the prepared reader's loopback HTTP endpoint")
    # A pinned status URL is also a usable client endpoint. Reject unrelated
    # query options instead of silently dropping caller scope.
    endpoint_query = parse_qs(url.query, keep_blank_values=True)
    if endpoint_query:
        if set(endpoint_query) != {"source_namespace"} or len(endpoint_query["source_namespace"]) != 1:
            raise ValueError("Use the prepared reader's loopback HTTP endpoint")
        pinned = endpoint_query["source_namespace"][0]
        if source_namespace is not None and source_namespace != pinned:
            raise ValueError("Conflicting source identities")
        source_namespace = pinned
    if operation not in {"describe", "goals", "status", "history", "strategies", "document"}:
        raise ValueError("Only describe, goals, status, history, strategies and document reads are supported")
    base = f"{url.scheme}://{url.netloc}/api/goal-source"
    opener = build_opener(_NoRedirect())

    def read(path):
        try:
            with opener.open(Request(path), timeout=30) as response:
                body = response.read(_MAX_BYTES + 1)
        except HTTPError as exc:
            try:
                error = json.loads(exc.read(_MAX_BYTES + 1))
            except (ValueError, OSError):
                error = {}
            message = error.get("error") if isinstance(error, dict) else None
            raise ValueError(message if isinstance(message, str) and len(message) <= 600
                             else "Goal source read failed") from exc
        except (OSError, URLError) as exc:
            raise ValueError("Goal source read failed; keep the original source and retry") from exc
        if len(body) > _MAX_BYTES:
            raise ValueError("Source read exceeds the display limit")
        payload = json.loads(body)
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise ValueError("Invalid Goal source read response")
        return payload

    description = read(base)
    source = description.get("source")
    namespace = source.get("namespace") if isinstance(source, dict) else None
    if not isinstance(namespace, str) or not BARE_SHA256_PATTERN.fullmatch(namespace):
        raise ValueError("The reader did not expose a source identity")
    if source_namespace is not None and source_namespace != namespace:
        raise ValueError("Goal source changed; do not reuse the previous selection")
    if operation == "describe":
        return description
    query = {"source_namespace": namespace}
    if goal_id is not None:
        query["goal_id"] = goal_id
    if cursor:
        query["cursor"] = cursor
    payload = read(f"{base}/{operation}?{urlencode(query)}")
    if not isinstance(payload.get("source"), dict) or payload["source"].get("namespace") != namespace:
        raise ValueError("Goal source changed during the read")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("describe", "goals", "status", "history", "strategies", "document"))
    parser.add_argument("--endpoint", required=True, help="Prepared owner-local reader URL")
    parser.add_argument("--goal-id")
    parser.add_argument("--cursor", default="")
    parser.add_argument("--source-namespace", help="Bind a previous source description")
    args = parser.parse_args()
    try:
        result = read_endpoint(args.endpoint, args.operation, goal_id=args.goal_id, cursor=args.cursor,
                               source_namespace=args.source_namespace)
    except (ValueError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
