"""The Chat capabilities route is decided once, by the server that dispatches on it.

``/api/chat/capabilities`` is a wire identity: the server routes on it, the
dashboard launcher uses it for capability checks and legacy readiness fallback,
and the shipped web client fetches it. A second Python binding can drift from
the first while every test that uses its own copy keeps passing, so the census
here is the only thing that connects the three spellings.

Two copies are deliberately *not* folded into the owner. The web client is a
separate runtime whose literal is declared below rather than ignored, and
tests/examples restate the expected route on purpose - if they read it from the
owner, a wrong owner would have nothing to fail against.
"""

from __future__ import annotations

import ast
import http.client
import os
from pathlib import Path

import pytest

from tests.architecture._repo_ast_cache import (
    iter_python_sources,
    parse_python_cached,
    read_text_cached,
)

from loopx import dashboard_launcher
from loopx.chat import server as chat_server
from tests.legacy_dashboard_paths import legacy_dashboard_relpath


REPO_ROOT = Path(__file__).resolve().parents[2]
OWNER_MODULE = "loopx/chat/server.py"
CONSTANT_NAME = "CHAT_CAPABILITIES_PATH"
ROUTE = "/api/chat/capabilities"
WEB_CLIENT_ROOTS = ("apps", "deprecated")
WEB_CLIENT_ROOT_PREFIXES = tuple(f"{root}/" for root in WEB_CLIENT_ROOTS)
# The browser build is a second runtime. Pinned by file and count so a new
# hardcoded fetch fails here instead of going unnoticed.
_LEGACY_DASHBOARD_CHAT_TS = f"{legacy_dashboard_relpath(REPO_ROOT)}/src/data/chat.ts"
DECLARED_WEB_CLIENT_RESTATEMENTS = {
    **(
        {_LEGACY_DASHBOARD_CHAT_TS: 1}
        if (REPO_ROOT / _LEGACY_DASHBOARD_CHAT_TS).is_file()
        else {}
    ),
    "apps/workbench/packages/web/src/loopx/lark-bridge.ts": 1,
    "apps/workbench/packages/web/src/loopx/executor-model.ts": 1,
    "apps/workbench/packages/daemon/src/adapters/loopx/managed-sessions.ts": 1,
}


def _python_modules(root: Path) -> list[Path]:
    return list(iter_python_sources(root / "loopx"))


def _web_sources(root: Path) -> list[Path]:
    def fail_on_source_error(error: OSError) -> None:
        raise error

    sources = []
    for base_name in WEB_CLIENT_ROOTS:
        web = root / base_name
        if not web.is_dir():
            continue
        for directory, directories, files in os.walk(web, onerror=fail_on_source_error):
            # Dependency installation can replace these directories during the
            # census. Prune dependencies and TypeScript test directories/files before
            # traversing; first-party I/O errors still fail.
            directories[:] = [
                name for name in directories if name not in {"node_modules", "test", "tests"}
            ]
            sources.extend(
                Path(directory) / name
                for name in files
                if name.endswith(".ts") and not name.endswith((".test.ts", ".spec.ts"))
            )
    return sorted(sources)


def test_web_census_excludes_typescript_test_files(tmp_path: Path) -> None:
    runtime = tmp_path / "apps" / "client" / "src" / "route.ts"
    runtime.parent.mkdir(parents=True)
    runtime.write_text("export const route = '/api/chat/capabilities';", encoding="utf-8")
    for ignored in (
        tmp_path / "apps" / "client" / "route.test.ts",
        tmp_path / "apps" / "client" / "route.spec.ts",
        tmp_path / "apps" / "client" / "test" / "route.ts",
        tmp_path / "apps" / "client" / "tests" / "route.ts",
    ):
        ignored.parent.mkdir(parents=True, exist_ok=True)
        ignored.write_text("export const route = '/api/chat/capabilities';", encoding="utf-8")
    assert _web_sources(tmp_path) == [runtime]


def test_web_census_never_enters_dependencies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "apps" / "client" / "route.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export const route = '/api/chat/capabilities';", encoding="utf-8")
    dependencies = source.parent / "node_modules"
    dependencies.mkdir()
    scan = os.scandir

    def guarded_scan(path):
        if Path(path) == dependencies:
            raise FileNotFoundError("dependency tree was concurrently replaced")
        return scan(path)

    # The fault belongs to the census, not pytest's later runtime cleanup scan.
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", guarded_scan)
        assert _web_sources(tmp_path) == [source]


def test_web_census_does_not_hide_first_party_io_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "apps"
    source_root.mkdir()

    def inaccessible_source(path):
        raise PermissionError("first-party source is unreadable")

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", inaccessible_source)
        with pytest.raises(PermissionError, match="first-party source"):
            _web_sources(tmp_path)


def _module_bindings(root: Path) -> dict[str, int]:
    """Name every module that binds the constant at module level."""
    offenders: dict[str, int] = {}
    for path in _python_modules(root):
        source = read_text_cached(path)
        if CONSTANT_NAME not in source:
            continue
        tree = parse_python_cached(path)
        lines = [
            node.lineno
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == CONSTANT_NAME
                for target in node.targets
            )
        ]
        if lines:
            offenders[path.relative_to(root).as_posix()] = len(lines)
    return offenders


def _route_literals(root: Path) -> dict[str, int]:
    """Count source files that spell the route as a string literal."""
    counts: dict[str, int] = {}
    for path in _python_modules(root) + _web_sources(root):
        source = path.read_text(encoding="utf-8")
        hits = source.count(f'"{ROUTE}"') + source.count(f"'{ROUTE}'")
        if hits:
            counts[path.relative_to(root).as_posix()] = hits
    return counts


def test_owner_module_is_the_only_python_binding_of_the_route() -> None:
    assert _module_bindings(REPO_ROOT) == {OWNER_MODULE: 1}


def test_owner_value_is_the_route_the_protocol_documents() -> None:
    assert chat_server.CHAT_CAPABILITIES_PATH == ROUTE


def test_python_route_literals_are_only_the_owner_binding() -> None:
    census = _route_literals(REPO_ROOT)
    assert census[OWNER_MODULE] == 1
    assert {
        k: v for k, v in census.items() if not k.startswith(WEB_CLIENT_ROOT_PREFIXES)
    } == {OWNER_MODULE: 1}


def test_web_client_restatements_are_declared_not_ignored() -> None:
    census = _route_literals(REPO_ROOT)
    assert {
        k: v for k, v in census.items() if k.startswith(WEB_CLIENT_ROOT_PREFIXES)
    } == DECLARED_WEB_CLIENT_RESTATEMENTS


def test_migrated_deprecated_dashboard_route_stays_in_web_client_census(
    tmp_path: Path,
) -> None:
    owner = tmp_path / OWNER_MODULE
    owner.parent.mkdir(parents=True)
    owner.write_text(f'CHAT_CAPABILITIES_PATH = "{ROUTE}"\n', encoding="utf-8")
    deprecated_chat = tmp_path / "deprecated" / "dashboard" / "src" / "data" / "chat.ts"
    deprecated_chat.parent.mkdir(parents=True)
    deprecated_chat.write_text(f'export const P = "{ROUTE}";\n', encoding="utf-8")
    census = _route_literals(tmp_path)
    assert {
        k: v for k, v in census.items() if not k.startswith(WEB_CLIENT_ROOT_PREFIXES)
    } == {OWNER_MODULE: 1}
    assert {
        k: v for k, v in census.items() if k.startswith(WEB_CLIENT_ROOT_PREFIXES)
    } == {"deprecated/dashboard/src/data/chat.ts": 1}


@pytest.mark.parametrize("readiness_status", [599, 404])
def test_launcher_probes_the_owners_routes(
    monkeypatch: pytest.MonkeyPatch, readiness_status: int,
) -> None:
    """Readiness is primary; only its absence permits the legacy owner route."""
    requested: list[tuple[str, str]] = []

    class RecordingConnection:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def request(self, method: str, path: str, headers: object = None) -> None:
            requested.append((method, path))

        def getresponse(self) -> object:
            class Response:
                status = readiness_status if len(requested) == 1 else 599

                def read(self, _limit: int) -> bytes:
                    return b"{}"

            return Response()

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", RecordingConnection)
    assert dashboard_launcher._probe_existing_chat("127.0.0.1", 1) == "foreign"
    expected = [("GET", chat_server.CHAT_READINESS_PATH)]
    if readiness_status == 404:
        expected.append(("GET", chat_server.CHAT_CAPABILITIES_PATH))
    assert requested == expected


def test_launcher_holds_no_private_copy_of_the_route() -> None:
    assert CONSTANT_NAME not in vars(dashboard_launcher)


def test_generated_inventory_no_longer_counts_the_route_as_a_fork() -> None:
    from loopx.semantics.inventory import build_inventory

    forks = build_inventory(REPO_ROOT)["duplicate_definitions"]["same_runtime_forks"]
    assert CONSTANT_NAME not in {entry["name"] for entry in forks}


@pytest.fixture
def planted_tree(tmp_path: Path) -> Path:
    owner_dir = tmp_path / "loopx"
    (owner_dir / "chat").mkdir(parents=True)
    (tmp_path / OWNER_MODULE).write_text(
        f'CHAT_CAPABILITIES_PATH = "{ROUTE}"\n', encoding="utf-8"
    )
    (owner_dir / "launcher.py").write_text(
        f'CHAT_CAPABILITIES_PATH = "{ROUTE}"\nREQUEST = "{ROUTE}"\n',
        encoding="utf-8",
    )
    return tmp_path


def test_census_flags_a_planted_second_owner(planted_tree: Path) -> None:
    assert _module_bindings(planted_tree) == {
        "loopx/chat/server.py": 1,
        "loopx/launcher.py": 1,
    }
    assert _route_literals(planted_tree) == {
        "loopx/chat/server.py": 1,
        "loopx/launcher.py": 2,
    }


def test_census_is_quiet_when_the_consumer_imports_the_owner(
    planted_tree: Path,
) -> None:
    (planted_tree / "loopx" / "launcher.py").write_text(
        "from .chat.server import CHAT_CAPABILITIES_PATH\n\n"
        "REQUEST = CHAT_CAPABILITIES_PATH\n",
        encoding="utf-8",
    )
    assert _module_bindings(planted_tree) == {"loopx/chat/server.py": 1}
    assert _route_literals(planted_tree) == {"loopx/chat/server.py": 1}
