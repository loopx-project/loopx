from __future__ import annotations

import atexit
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import errno
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable


OPERATOR_LOCAL_RESULT_FIELDS = frozenset(
    {
        "index_path",
        "json_path",
        "markdown_path",
        "registry",
        "runtime_root",
    }
)


PRIVATE_PATTERNS = [
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"/private/"),
    re.compile(r"[A-Za-z]:\\\\Users\\\\"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]+"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]


def assert_public_safe_payload(
    payload: dict[str, Any] | str,
    forbidden_values: Iterable[str] = (
        "full chat transcript", "raw platform post body", "secret-value", "credential-value",
    ),
) -> None:
    text = (
        payload
        if isinstance(payload, str)
        else json.dumps(payload, ensure_ascii=False, sort_keys=True)
    )
    for pattern in PRIVATE_PATTERNS:
        if pattern.search(text):
            raise AssertionError(f"payload matched private pattern {pattern.pattern!r}")
    leaked = [value for value in forbidden_values if value in text]
    assert not leaked, leaked


def _without_operator_local_result_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_operator_local_result_fields(item)
            for key, item in value.items()
            if key not in OPERATOR_LOCAL_RESULT_FIELDS
        }
    if isinstance(value, list):
        return [_without_operator_local_result_fields(item) for item in value]
    return value


def assert_public_result_projection(
    value: Any,
    *,
    forbidden_text: Iterable[str],
    max_chars: int,
) -> None:
    full_text = json.dumps(value, sort_keys=True) if not isinstance(value, str) else value
    projection = _without_operator_local_result_fields(value)
    projection_text = (
        json.dumps(projection, sort_keys=True)
        if not isinstance(projection, str)
        else projection
    )
    leaked = [marker for marker in forbidden_text if marker in projection_text]
    assert not leaked, leaked
    assert len(full_text) < max_chars, len(full_text)


def create_minimal_goal_registry(
    *,
    goal_id: str,
    objective: str,
) -> tuple[Path, Path]:
    root = Path(tempfile.mkdtemp(prefix="loopx-cli-registry-fixture-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    project = root / "project"
    runtime_root = root / "runtime"
    state_file = project / ".codex" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    registry_path = project / ".loopx" / "registry.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        f"# {goal_id}\n\n## Next Action\n\n- Run the fixture dry-run.\n",
        encoding="utf-8",
    )
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "registry_role": "project-local",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "objective": objective,
                        "domain": "smoke",
                        "repo": str(project),
                        "state_file": str(state_file.relative_to(project)),
                        "status": "connected-read-only",
                        "adapter": {
                            "kind": "read_only_project_map_v0",
                            "status": "connected-read-only",
                        },
                    }
                ],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return registry_path, runtime_root


def install_stub_executables_on_path(*names: str) -> tuple[Path, ...]:
    root = Path(tempfile.mkdtemp(prefix="loopx-executable-fixture-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    executables = []
    for name in names:
        executable = root / name
        executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        executable.chmod(0o755)
        executables.append(executable)
    os.environ["PATH"] = str(root) + os.pathsep + os.environ.get("PATH", "")
    return tuple(executables)


def install_minimal_goal_registry_environment(
    *,
    goal_id: str,
    objective: str,
) -> tuple[Path, Path]:
    registry_path, runtime_root = create_minimal_goal_registry(
        goal_id=goal_id,
        objective=objective,
    )
    os.environ["LOOPX_REGISTRY"] = str(registry_path)
    os.environ["LOOPX_RUNTIME_ROOT"] = str(runtime_root)
    return registry_path, runtime_root


def remove_install_fixture(root: Path) -> None:
    """Delete disjoint release subtrees after the fixture's runtimes have stopped."""
    from loopx.extensions.process_runtime import remove_owned_tree

    if sys.platform != "darwin" or not shutil.rmtree.avoids_symlink_attacks:
        remove_owned_tree(root)
        return

    with ExitStack() as directories:
        # Open each component under its parent descriptor. A link in the fixture
        # stays for the final rmtree, which removes the link itself.
        def open_directory(parent: int | None, *parts: str | Path) -> int | None:
            for part in parts:
                try:
                    parent = os.open(
                        part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent,
                    )
                except OSError as error:
                    if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                        raise
                    return None
                directories.callback(os.close, parent)
            return parent

        def directory_names(parent: int) -> list[str]:
            with os.scandir(parent) as entries:
                return [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]

        # Partition at the two dependency trees. Queue siblings (including
        # source and docs) alongside packages, never a parent and its child.
        subtrees: list[tuple[int, str]] = []

        def partition(parent: int, path: tuple[str, ...]) -> None:
            for name in directory_names(parent):
                child = path + (name,)
                if child not in branches and not (path in locations and name.startswith("@")):
                    subtrees.append((parent, name))
                    continue
                directory = open_directory(parent, name)
                if directory is not None:
                    partition(directory, child)

        locations = (("apps", "workbench", "node_modules"), ("loopx", "control_plane", "oar", "node_modules"))
        branches = {path[:i] for path in locations for i in range(1, len(path) + 1)}
        releases = open_directory(None, root, "home", ".local", "share", "loopx", "releases")
        if releases is not None:
            for release in directory_names(releases):
                directory = open_directory(releases, release)
                if directory is not None:
                    partition(directory, ())

        # The quickstart also owns a fresh checkout beside the installed tree.
        clone = open_directory(None, root, "loopx")
        if clone is not None:
            subtrees.extend((clone, name) for name in directory_names(clone))

        if subtrees:
            with ThreadPoolExecutor(max_workers=8) as pool:
                removals = [pool.submit(shutil.rmtree, name, dir_fd=parent) for parent, name in subtrees]
                for removal in removals:
                    removal.result()
    remove_owned_tree(root)
