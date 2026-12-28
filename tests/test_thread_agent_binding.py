from __future__ import annotations

import contextlib
import io
import json
import subprocess
from pathlib import Path

import pytest

from loopx.cli import main as cli_main
from loopx.global_registry import global_registry_path, sync_project_registry_to_global
from loopx.control_plane.runtime.public_safety import validate_public_safe_value
from loopx.thread_agent_binding import (
    ROUTE_MULTIPLE_CANDIDATES,
    ROUTE_NO_CANDIDATE,
    ROUTE_SINGLE_CANDIDATE,
    ThreadBindingRequestError,
    bind_thread_agent_in_registry,
    codex_thread_deep_link_locator,
    normalize_thread_id,
    resolve_registry_thread_agent_binding,
    resolve_thread_agent_binding,
    summarize_agent_binding_routes,
    unbind_thread_agent_in_registry,
)


def _registry(tmp_path: Path, agents: list[str]) -> Path:
    path = tmp_path / ".loopx" / "registry.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        "id": "goal",
                        "coordination": {"registered_agents": agents},
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_thread_id_is_bounded_and_opaque() -> None:
    assert normalize_thread_id(" thread-1 ") == "thread-1"
    assert normalize_thread_id(None) is None
    with pytest.raises(ValueError):
        normalize_thread_id("thread with spaces")
    with pytest.raises(ValueError):
        normalize_thread_id("x" * 129)


def test_codex_deep_link_is_a_locator_not_authority() -> None:
    assert codex_thread_deep_link_locator(
        "codex://threads/019fd0fe-42e0-7b21-accc-045333a7def9"
    ) == {
        "schema_version": "loopx_host_session_locator_v0",
        "kind": "codex_deep_link",
        "status": "parsed",
        "host_family": "codex",
        "thread_id": "019fd0fe-42e0-7b21-accc-045333a7def9",
        "deep_link": "codex://threads/019fd0fe-42e0-7b21-accc-045333a7def9",
        "context_scope_ref": (
            "host-session:codex:019fd0fe-42e0-7b21-accc-045333a7def9"
        ),
        "authority": "locator_only",
    }


@pytest.mark.parametrize(
    "thread_link",
    [
        "https://example.com/threads/thread-a",
        "codex://settings",
        "codex://threads/new",
        "codex://threads/thread-a/extra",
        "codex://threads/thread-a?host=other",
        "codex://threads/thread%2Fa",
        "codex://threads/thread:a",
        "codex://threads/线程-a",
    ],
)
def test_codex_deep_link_rejects_noncanonical_addresses(thread_link: str) -> None:
    with pytest.raises(ValueError):
        codex_thread_deep_link_locator(thread_link)


def test_binding_lookup_is_fail_closed_without_thread_id() -> None:
    goal = {
        "coordination": {
            "registered_agents": ["agent-a", "agent-b"],
            "thread_agent_bindings": [
                {
                    "thread_id": "thread-a",
                    "host_surface": "codex-app",
                    "agent_id": "agent-a",
                }
            ],
        }
    }
    assert (
        resolve_thread_agent_binding(goal, host_surface="codex-app", thread_id=None)[
            "status"
        ]
        == "unavailable"
    )
    assert (
        resolve_thread_agent_binding(
            goal, host_surface="codex-app", thread_id="thread-a"
        )["agent_id"]
        == "agent-a"
    )


def _bind_native_dsh_thread(*, registry_path, host_surface, thread_id, agent_id):
    return bind_thread_agent_in_registry(
        registry_path=registry_path,
        goal_id="goal",
        host_surface=host_surface,
        thread_id=thread_id,
        agent_id=agent_id,
        execute=True,
    )


def test_project_binding_resolution_returns_one_exact_goal_and_agent(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a"])
    assert _bind_native_dsh_thread(
        registry_path=path,
        host_surface="deepseek-harness-native",
        thread_id="dsh-session-1",
        agent_id="agent-a",
    )["ok"] is True

    resolved = resolve_registry_thread_agent_binding(
        registry_path=path,
        host_surface="deepseek-harness-native",
        thread_id="dsh-session-1",
    )
    assert resolved == {
        "ok": True,
        "schema_version": "loopx_thread_agent_binding_resolution_v0",
        "host_surface": "deepseek-harness-native",
        "thread_id": "dsh-session-1",
        "status": "bound",
        "goal_id": "goal",
        "agent_id": "agent-a",
        "matches": [{"goal_id": "goal", "agent_id": "agent-a"}],
    }
    missing = resolve_registry_thread_agent_binding(
        registry_path=path,
        host_surface="deepseek-harness-native",
        thread_id="another-session",
    )
    assert missing["ok"] is True
    assert missing["status"] == "missing"


def test_resolve_agent_thread_cli_is_read_only_and_path_free(tmp_path: Path) -> None:
    path = _registry(tmp_path, ["agent-a"])
    assert _bind_native_dsh_thread(
        registry_path=path,
        host_surface="deepseek-harness-native",
        thread_id="dsh-session-1",
        agent_id="agent-a",
    )["ok"] is True
    before = path.read_bytes()
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(path),
                "--format",
                "json",
                "resolve-agent-thread",
                "--host-surface",
                "deepseek-harness-native",
                "--thread-id",
                "dsh-session-1",
            ]
        )

    assert exit_code == 0
    payload = json.loads(output.getvalue())
    assert payload["status"] == "bound"
    assert payload["goal_id"] == "goal"
    assert payload["agent_id"] == "agent-a"
    assert "registry" not in payload
    assert str(tmp_path) not in output.getvalue()
    assert path.read_bytes() == before

    link_output = io.StringIO()
    with contextlib.redirect_stdout(link_output):
        link_exit = cli_main(
            [
                "--registry",
                str(path),
                "--format",
                "json",
                "resolve-agent-thread",
                "--thread-link",
                "codex://threads/dsh-session-1",
            ]
        )
    assert link_exit == 0
    linked = json.loads(link_output.getvalue())
    assert linked["status"] == "missing"
    assert linked["thread_id"] == "dsh-session-1"
    assert linked["host_surface"] is None
    assert linked["host_family"] == "codex"
    assert linked["session_locator"]["authority"] == "locator_only"
    assert path.read_bytes() == before

    markdown = io.StringIO()
    with contextlib.redirect_stdout(markdown):
        markdown_exit = cli_main(
            [
                "--registry",
                str(path),
                "resolve-agent-thread",
                "--host-surface",
                "deepseek-harness-native",
                "--thread-id",
                "dsh-session-1",
            ]
        )
    assert markdown_exit == 0
    assert markdown.getvalue().startswith("# LoopX Host Thread Binding\n")
    assert "Agent Registration" not in markdown.getvalue()


def test_resolve_codex_deep_link_confirms_exact_bound_goal_and_agent(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a"])
    assert _bind_native_dsh_thread(
        registry_path=path,
        host_surface="codex-app",
        thread_id="thread-a",
        agent_id="agent-a",
    )["ok"] is True

    resolved = resolve_registry_thread_agent_binding(
        registry_path=path,
        host_surface="codex-app",
        thread_link="codex://threads/thread-a",
    )

    assert resolved["status"] == "bound"
    assert resolved["goal_id"] == "goal"
    assert resolved["agent_id"] == "agent-a"
    assert resolved["session_locator"] == {
        "schema_version": "loopx_host_session_locator_v0",
        "kind": "codex_deep_link",
        "status": "parsed",
        "host_family": "codex",
        "thread_id": "thread-a",
        "deep_link": "codex://threads/thread-a",
        "context_scope_ref": "host-session:codex:thread-a",
        "authority": "locator_only",
    }

    markdown = io.StringIO()
    with contextlib.redirect_stdout(markdown):
        markdown_exit = cli_main(
            [
                "--registry",
                str(path),
                "resolve-agent-thread",
                "--thread-link",
                "codex://threads/thread-a",
            ]
        )
    assert markdown_exit == 0
    assert "- locator_authority: `locator_only`" in markdown.getvalue()


def test_resolve_codex_deep_link_searches_codex_host_family(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a"])
    assert _bind_native_dsh_thread(
        registry_path=path,
        host_surface="codex-app-ssh",
        thread_id="thread-a",
        agent_id="agent-a",
    )["ok"] is True

    resolved = resolve_registry_thread_agent_binding(
        registry_path=path,
        thread_link="codex://threads/thread-a",
    )

    assert resolved["status"] == "bound"
    assert resolved["host_surface"] is None
    assert resolved["host_family"] == "codex"
    assert resolved["matched_host_surfaces"] == ["codex-app-ssh"]
    assert resolved["matches"] == [
        {
            "goal_id": "goal",
            "agent_id": "agent-a",
            "host_surface": "codex-app-ssh",
        }
    ]


def test_resolve_codex_deep_link_fails_closed_for_other_host_surfaces(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a"])
    with pytest.raises(ThreadBindingRequestError):
        resolve_registry_thread_agent_binding(
            registry_path=path,
            host_surface="deepseek-harness-native",
            thread_link="codex://threads/thread-a",
        )


def test_resolve_codex_deep_link_cli_rejects_invalid_link_without_echoing_it(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a"])
    invalid_link = "codex://threads/thread-a?private=value"
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(path),
                "--format",
                "json",
                "resolve-agent-thread",
                "--thread-link",
                invalid_link,
            ]
        )

    assert exit_code == 1
    payload = json.loads(output.getvalue())
    assert payload["error_kind"] == "thread_agent_binding_invalid_request"
    assert payload["session_locator"] is None
    assert invalid_link not in output.getvalue()
    assert "private=value" not in output.getvalue()


def test_resolve_agent_thread_cli_failure_is_bounded_and_path_free(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.cli_commands import registry_admin_thread_resolution

    def fail_resolution(**_kwargs: object) -> dict[str, object]:
        raise OSError(f"private registry failure at {tmp_path}")

    monkeypatch.setattr(
        registry_admin_thread_resolution,
        "resolve_registry_thread_agent_binding",
        fail_resolution,
    )
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(tmp_path / "registry.json"),
                "--format",
                "json",
                "resolve-agent-thread",
                "--host-surface",
                "deepseek-harness-native",
                "--thread-id",
                "dsh-session-1",
            ]
        )

    assert exit_code == 1
    payload = json.loads(output.getvalue())
    assert payload["error_kind"] == "thread_agent_binding_resolution_failed"
    assert payload["error"] == "thread binding authority could not be read"
    assert str(tmp_path) not in output.getvalue()


def test_resolve_agent_thread_reports_corrupt_authority_as_read_failure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "registry.json"
    path.write_text("{not-json\n", encoding="utf-8")
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(path),
                "--format",
                "json",
                "resolve-agent-thread",
                "--host-surface",
                "deepseek-harness-native",
                "--thread-id",
                "dsh-session-1",
            ]
        )

    assert exit_code == 1
    payload = json.loads(output.getvalue())
    assert payload["error_kind"] == "thread_agent_binding_resolution_failed"
    assert payload["host_surface"] == "deepseek-harness-native"
    assert payload["thread_id"] == "dsh-session-1"


def test_resolve_agent_thread_cli_rejects_invalid_identity_without_echoing_it(
    tmp_path: Path,
) -> None:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(tmp_path / "registry.json"),
                "--format",
                "json",
                "resolve-agent-thread",
                "--host-surface",
                "deepseek-harness-native",
                "--thread-id",
                "invalid session id",
            ]
        )

    assert exit_code == 1
    payload = json.loads(output.getvalue())
    assert payload["error_kind"] == "thread_agent_binding_invalid_request"
    assert payload["error"] == "thread binding request is invalid"
    assert "invalid session id" not in output.getvalue()


def test_resolve_agent_thread_never_falls_back_to_the_global_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime_root = tmp_path / "runtime"
    global_path = global_registry_path(runtime_root)
    global_path.parent.mkdir(parents=True)
    global_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        "id": "global-goal",
                        "coordination": {
                            "registered_agents": ["global-agent"],
                            "thread_agent_bindings": [
                                {
                                    "host_surface": "deepseek-harness-native",
                                    "thread_id": "same-session",
                                    "agent_id": "global-agent",
                                }
                            ],
                        },
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "resolve-agent-thread",
                "--host-surface",
                "deepseek-harness-native",
                "--thread-id",
                "same-session",
            ]
        )

    assert exit_code == 0
    payload = json.loads(output.getvalue())
    assert payload["status"] == "missing"
    assert payload["matches"] == []


def test_resolve_agent_thread_uses_canonical_project_registry_from_linked_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Git checkout overrides take precedence over cwd, even for git init.
    for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    primary = tmp_path / "primary"
    primary.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=primary, check=True)
    subprocess.run(
        ["git", "config", "user.email", "loopx-test@example.com"],
        cwd=primary,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "LoopX Test"], cwd=primary, check=True
    )
    (primary / "README.md").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=primary, check=True)
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "Create fixture"],
        cwd=primary,
        check=True,
    )
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(linked)],
        cwd=primary,
        check=True,
    )

    source_path = _registry(primary, ["agent-a"])
    assert _bind_native_dsh_thread(
        registry_path=source_path,
        host_surface="codex-app",
        thread_id="thread-a",
        agent_id="agent-a",
    )["ok"] is True
    runtime_root = tmp_path / "runtime"
    global_path = global_registry_path(runtime_root)
    global_path.parent.mkdir(parents=True)
    global_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        "id": "goal",
                        "repo": str(primary),
                        "source_registry": str(source_path),
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(linked)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "resolve-agent-thread",
                "--host-surface",
                "codex-app",
                "--thread-id",
                "thread-a",
            ]
        )

    assert exit_code == 0
    payload = json.loads(output.getvalue())
    assert payload["status"] == "bound"
    assert payload["goal_id"] == "goal"
    assert payload["agent_id"] == "agent-a"
    assert "registry" not in payload
    assert str(tmp_path) not in output.getvalue()


def test_project_binding_resolution_fails_closed_across_goals(tmp_path: Path) -> None:
    path = _registry(tmp_path, ["agent-a"])
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["goals"] = [
        {
            "id": "goal-a",
            "coordination": {
                "registered_agents": ["agent-a"],
                "thread_agent_bindings": [
                    {
                        "host_surface": "deepseek-harness-native",
                        "thread_id": "same-session",
                        "agent_id": "agent-a",
                    }
                ],
            },
        },
        {
            "id": "goal-b",
            "coordination": {
                "registered_agents": ["agent-b"],
                "thread_agent_bindings": [
                    {
                        "host_surface": "deepseek-harness-native",
                        "thread_id": "same-session",
                        "agent_id": "agent-b",
                    }
                ],
            },
        },
    ]
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    resolved = resolve_registry_thread_agent_binding(
        registry_path=path,
        host_surface="deepseek-harness-native",
        thread_id="same-session",
    )
    assert resolved["ok"] is False
    assert resolved["status"] == "ambiguous"
    assert resolved["error_kind"] == "thread_agent_binding_ambiguous"
    assert resolved["goal_id"] is None
    assert resolved["agent_id"] is None


@pytest.fixture
def binding_registries(tmp_path: Path) -> tuple[Path, Path]:
    source = _registry(tmp_path, ["agent-a"])
    data = json.loads(source.read_text())
    data["goals"][0]["repo"] = str(tmp_path)
    source.write_text(json.dumps(data))
    runtime = tmp_path / "runtime"
    assert sync_project_registry_to_global(
        registry_path=source, runtime_root_override=str(runtime), goal_id="goal"
    )["ok"]
    return source, global_registry_path(runtime)


def _binding_cli(global_path: Path, command: str, surface: str, thread: str, agent: str):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main([
            "--runtime-root", str(global_path.parent), "--registry", str(global_path),
            "--format", "json", command, "--goal-id", "goal", "--thread-id", thread,
            "--host-surface", surface, "--agent-id", agent, "--execute",
        ])
    return code, json.loads(output.getvalue())


def test_workbench_threads_preserve_native_binding_in_both_registries(binding_registries):
    source, global_path = binding_registries
    expected = []
    for surface, thread in [
        ("codex-app", "native"), ("workbench", "thread-1"),
        ("workbench", "thread-2"), ("workbench", "thread-3"),
    ]:
        code, result = _binding_cli(global_path, "bind-agent-thread", surface, thread, "agent-a")
        assert code == 0, result
        assert result["registration_readback"]["verified"] is True
        expected.append({"host_surface": surface, "thread_id": thread, "agent_id": "agent-a"})
        for path in (source, global_path):
            rows = json.loads(path.read_text())["goals"][0]["coordination"]["thread_agent_bindings"]
            assert sorted(rows, key=lambda row: row["thread_id"]) == expected


@pytest.mark.parametrize("command", ["bind-agent-thread", "unbind-agent-thread"])
def test_unregistered_agent_has_a_typed_cli_error(binding_registries, command):
    source, global_path = binding_registries
    with pytest.raises(ValueError) as exc:
        bind_thread_agent_in_registry(
            registry_path=source, goal_id="goal", host_surface="workbench",
            thread_id="thread-1", agent_id="agent-b", execute=True,
        )
    code, result = _binding_cli(global_path, command, "workbench", "thread-1", "agent-b")
    assert code != 0 and result["ok"] is False
    assert result["error_kind"] == "agent_not_registered"
    assert result["error"] == str(exc.value)


def test_binding_is_idempotent_and_conflicts_fail_closed(tmp_path: Path) -> None:
    path = _registry(tmp_path, ["agent-a", "agent-b"])
    first = _bind_native_dsh_thread(
        registry_path=path,
        host_surface="codex-app",
        thread_id="thread-a",
        agent_id="agent-a",
    )
    assert first["ok"] is True
    assert first["written"] is True
    second = _bind_native_dsh_thread(
        registry_path=path,
        host_surface="codex-app",
        thread_id="thread-a",
        agent_id="agent-a",
    )
    assert second["ok"] is True
    assert second["changed"] is False
    conflict = _bind_native_dsh_thread(
        registry_path=path,
        host_surface="codex-app",
        thread_id="thread-a",
        agent_id="agent-b",
    )
    assert conflict["ok"] is False
    assert conflict["error_kind"] == "thread_agent_binding_conflict"
    payload = json.loads(path.read_text(encoding="utf-8"))
    bindings = payload["goals"][0]["coordination"]["thread_agent_bindings"]
    assert bindings == [
        {"thread_id": "thread-a", "host_surface": "codex-app", "agent_id": "agent-a"}
    ]


def test_unbind_removes_only_the_exact_thread_and_preserves_agent_registration(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a", "agent-b"])
    for thread_id in ("thread-current", "thread-other"):
        bound = _bind_native_dsh_thread(
            registry_path=path,
            host_surface="codex-app",
            thread_id=thread_id,
            agent_id="agent-b",
        )
        assert bound["ok"] is True

    before_preview = path.read_bytes()
    preview = unbind_thread_agent_in_registry(
        registry_path=path,
        goal_id="goal",
        host_surface="codex-app",
        thread_id="thread-current",
        agent_id="agent-b",
        execute=False,
    )
    assert preview["ok"] is True
    assert preview["changed"] is True
    assert preview["written"] is False
    assert path.read_bytes() == before_preview

    unbound = unbind_thread_agent_in_registry(
        registry_path=path,
        goal_id="goal",
        host_surface="codex-app",
        thread_id="thread-current",
        agent_id="agent-b",
        execute=True,
    )

    assert unbound["ok"] is True
    assert unbound["changed"] is True
    assert unbound["written"] is True
    payload = json.loads(path.read_text(encoding="utf-8"))
    goal = payload["goals"][0]
    assert goal["coordination"]["registered_agents"] == ["agent-a", "agent-b"]
    assert goal["coordination"]["thread_agent_bindings"] == [
        {
            "thread_id": "thread-other",
            "host_surface": "codex-app",
            "agent_id": "agent-b",
        }
    ]
    assert resolve_thread_agent_binding(
        goal,
        host_surface="codex-app",
        thread_id="thread-current",
    )["status"] == "missing"
    assert resolve_thread_agent_binding(
        goal,
        host_surface="codex-app",
        thread_id="thread-other",
    )["agent_id"] == "agent-b"

    rebound = _bind_native_dsh_thread(
        registry_path=path,
        host_surface="codex-app",
        thread_id="thread-current",
        agent_id="agent-a",
    )
    assert rebound["ok"] is True


def test_unbind_is_idempotent_and_expected_agent_mismatch_fails_closed(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a", "agent-b"])
    assert _bind_native_dsh_thread(
        registry_path=path,
        host_surface="codex-app",
        thread_id="thread-current",
        agent_id="agent-b",
    )["ok"] is True
    before = path.read_bytes()

    mismatch = unbind_thread_agent_in_registry(
        registry_path=path,
        goal_id="goal",
        host_surface="codex-app",
        thread_id="thread-current",
        agent_id="agent-a",
        execute=True,
    )
    assert mismatch["ok"] is False
    assert mismatch["error_kind"] == "thread_agent_binding_agent_mismatch"
    assert path.read_bytes() == before

    missing = unbind_thread_agent_in_registry(
        registry_path=path,
        goal_id="goal",
        host_surface="codex-app",
        thread_id="thread-missing",
        agent_id="agent-b",
        execute=True,
    )
    assert missing["ok"] is True
    assert missing["changed"] is False
    assert path.read_bytes() == before


def _binding(
    agent_id: str,
    thread_id: str,
    host_surface: str = "codex-app",
) -> dict[str, str]:
    return {
        "agent_id": agent_id,
        "thread_id": thread_id,
        "host_surface": host_surface,
    }


def _goal(*bindings: dict[str, str]) -> dict[str, object]:
    return {"coordination": {"thread_agent_bindings": [dict(b) for b in bindings]}}


def _routes(bindings: list[dict[str, str]], agent_id: str) -> dict[str, object]:
    return summarize_agent_binding_routes([_goal(*bindings)], agent_id=agent_id)


def test_route_summary_reports_a_single_candidate_and_keeps_full_identity() -> None:
    summary = _routes([_binding("peer", "thread-one")], "peer")

    assert summary["outcome"] == ROUTE_SINGLE_CANDIDATE
    assert summary["candidate_count"] == 1
    assert summary["candidates"] == [
        {"thread_id": "thread-one", "host_surface": "codex-app"}
    ]
    assert summary["address_shared"] is False
    assert summary["scope"] == "goals_supplied"


def test_route_summary_reports_several_candidates_rather_than_choosing_one() -> None:
    summary = _routes(
        [
            _binding("peer", "thread-old"),
            _binding("peer", "thread-new", host_surface="codex-cli"),
        ],
        "peer",
    )

    assert summary["outcome"] == ROUTE_MULTIPLE_CANDIDATES
    assert summary["candidate_count"] == 2
    assert [item["thread_id"] for item in summary["candidates"]] == [
        "thread-old",
        "thread-new",
    ]


def test_route_summary_counts_a_republished_binding_once() -> None:
    summary = summarize_agent_binding_routes(
        [
            _goal(_binding("peer", "thread-shared")),
            _goal(_binding("peer", "thread-shared"), _binding("peer", "thread-extra")),
        ],
        agent_id="peer",
    )

    assert summary["candidate_count"] == 2
    assert summary["outcome"] == ROUTE_MULTIPLE_CANDIDATES
    assert [item["thread_id"] for item in summary["candidates"]] == [
        "thread-shared",
        "thread-extra",
    ]


def test_route_summary_never_caps_the_internal_view() -> None:
    """Size is a publication budget, so the owner keeps every candidate."""

    bindings = [_binding("peer", f"thread-{index}") for index in range(5)]

    summary = _routes(bindings, "peer")

    assert summary["candidate_count"] == 5
    assert len(summary["candidates"]) == 5


def test_route_summary_keeps_other_agents_out_of_the_candidates() -> None:
    summary = _routes(
        [_binding("peer", "thread-peer"), _binding("reviewer", "thread-reviewer")],
        "peer",
    )

    assert summary["candidate_count"] == 1
    assert summary["outcome"] == ROUTE_SINGLE_CANDIDATE


@pytest.mark.parametrize("agent_id", ["agent-absent", "", None, 42, "x" * 400])
def test_route_summary_reports_no_candidate_for_any_unaddressable_agent(
    agent_id: object,
) -> None:
    summary = summarize_agent_binding_routes(
        [_goal(_binding("peer", "thread-peer"))], agent_id=agent_id
    )

    assert summary["outcome"] == ROUTE_NO_CANDIDATE
    assert summary["candidate_count"] == 0
    assert summary["candidates"] == []


def test_one_candidate_shared_by_two_agents_is_not_called_unique() -> None:
    """The reverse view must not contradict the forward resolver on the same data.

    One host thread bound to two Agents is exactly the registry conflict
    `resolve_thread_agent_binding` answers `conflict` for. Per-agent counts here
    stay at one, so the label has to be `single_candidate` plus an explicit
    shared-address fact rather than a resolved route.
    """

    bindings = [
        _binding("peer", "thread-shared"),
        _binding("reviewer", "thread-shared"),
    ]
    forward = resolve_thread_agent_binding(
        _goal(*bindings), host_surface="codex-app", thread_id="thread-shared"
    )

    for agent_id in ("peer", "reviewer"):
        summary = _routes(bindings, agent_id)
        assert summary["outcome"] == ROUTE_SINGLE_CANDIDATE
        assert summary["candidate_count"] == 1
        assert summary["address_shared"] is True

    assert forward["status"] == "conflict"
    assert sorted(item["agent_id"] for item in forward["matches"]) == [
        "peer",
        "reviewer",
    ]


def test_agent_directory_withholds_a_credential_shaped_thread_from_the_packet(
    tmp_path,
) -> None:
    """A binding the registry accepts can still be unfit to publish.

    Registered through the real write entry point, then read back through the
    real CLI. The published packet must not carry the value, must not pretend
    the binding is gone, and must announce the withholding.
    """

    registry = _registry(tmp_path, ["agent-a"])
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture
    runtime = tmp_path / "runtime"
    state = tmp_path / "ACTIVE_GOAL_STATE.md"
    state.write_text("# Goal\n\n## Agent Todo\n", encoding="utf-8")
    config = json.loads(registry.read_text())
    config["common_runtime_root"] = str(runtime)
    config["goals"][0].update(repo=str(tmp_path), state_file=str(state))
    registry.write_text(json.dumps(config), encoding="utf-8")
    initialize_canonical_source_fixture(runtime, "goal", state_path=state)
    secret_thread = "ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz1234"
    assert (
        _bind_native_dsh_thread(
            registry_path=registry,
            host_surface="codex-app",
            thread_id=secret_thread,
            agent_id="agent-a",
        )["ok"]
        is True
    )

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--format",
                "json",
                "agent-directory",
                "--goal-id",
                "goal",
                "--agent-id",
                "agent-a",
            ]
        )

    published = output.getvalue()
    assert exit_code == 0
    assert secret_thread not in published
    packet = json.loads(published)
    row = next(row for row in packet["rows"] if row["agent_id"] == "agent-a")
    assert row["peer_route"]["candidates"] == []
    assert row["peer_route"]["candidate_count"] == 1
    assert row["peer_route"]["withheld_candidate_count"] == 1
    assert "route_candidate_withheld" in packet["limitations"]
    validate_public_safe_value(packet, path="peer_agent_directory")


def test_list_attached_session_bindings_is_a_read_only_row_per_binding():
    from loopx.thread_agent_binding import list_attached_session_bindings

    goals = [
        {
            "id": "g1",
            "display_name": "First",
            "coordination": {
                "thread_agent_bindings": [
                    {"thread_id": "t1", "host_surface": "codex-app", "agent_id": "codex"},
                    {"thread_id": "bad id", "host_surface": "codex-app", "agent_id": "codex"},
                ]
            },
        },
        {"id": "g2"},
        "not-a-goal",
    ]
    assert list_attached_session_bindings(goals) == [
        {
            "host_surface": "codex-app",
            "session_id": "t1",
            "goal_id": "g1",
            "goal_title": "First",
            "agent_id": "codex",
        }
    ]


def test_antigravity_thread_bindings_bridge_agy_and_antigravity_app_with_conflict_fence(
    tmp_path: Path,
) -> None:
    path = _registry(tmp_path, ["agent-a", "agent-b"])
    assert (
        _bind_native_dsh_thread(registry_path=path, host_surface="agy", thread_id="conv-1", agent_id="agent-a")["ok"]
        is True
    )
    resolved = resolve_registry_thread_agent_binding(
        registry_path=path,
        host_surface="antigravity-app",
        thread_id="conv-1",
    )
    assert resolved["status"] == "bound"
    assert resolved["agent_id"] == "agent-a"
    assert resolved["matches"] == [{"goal_id": "goal", "agent_id": "agent-a"}]

    conflict = _bind_native_dsh_thread(
        registry_path=path,
        host_surface="antigravity-app",
        thread_id="conv-1",
        agent_id="agent-b",
    )
    assert conflict["ok"] is False
    assert conflict["error_kind"] == "thread_agent_binding_conflict"

    same_agent = _bind_native_dsh_thread(
        registry_path=path,
        host_surface="antigravity-app",
        thread_id="conv-1",
        agent_id="agent-a",
    )
    assert same_agent["ok"] is True

    # Unbinding stays exact-surface so removing antigravity-app preserves agy unless removed too
    unb = unbind_thread_agent_in_registry(
        registry_path=path,
        goal_id="goal",
        host_surface="antigravity-app",
        thread_id="conv-1",
        agent_id="agent-a",
        execute=True,
    )
    assert unb["ok"] is True and unb["written"] is True
    assert (
        resolve_registry_thread_agent_binding(
            registry_path=path,
            host_surface="antigravity-app",
            thread_id="conv-1",
        )["agent_id"]
        == "agent-a"
    )


def test_bind_and_unbind_global_authority_goal_without_project_source_registry(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True)
    global_path = global_registry_path(runtime)
    global_path.write_text(
        json.dumps(
            {
                "schema_version": "global_registry_v0",
                "registry_role": "global-local",
                "goals": [
                    {
                        "id": "goal",
                        "repo": str(tmp_path / "repo"),
                        "status": "active",
                        "coordination": {
                            "registered_agents": ["agent-a"],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    code, bound = _binding_cli(global_path, "bind-agent-thread", "workbench", "thread-global-1", "agent-a")
    assert code == 0, bound
    assert bound["ok"] is True
    assert bound["registration_readback"] == {"verified": True}
    assert bound["global_sync"]["ok"] is True
    assert bound["global_sync"]["enabled"] is False
    stored = json.loads(global_path.read_text(encoding="utf-8"))["goals"][0]["coordination"]["thread_agent_bindings"]
    assert stored == [{"host_surface": "workbench", "thread_id": "thread-global-1", "agent_id": "agent-a"}]

    code_unb, unbound = _binding_cli(global_path, "unbind-agent-thread", "workbench", "thread-global-1", "agent-a")
    assert code_unb == 0, unbound
    assert unbound["ok"] is True
    assert unbound["registration_readback"] == {"verified": True}
    assert json.loads(global_path.read_text(encoding="utf-8"))["goals"][0]["coordination"]["thread_agent_bindings"] == []


def test_bind_agent_thread_respects_explicit_standalone_registry_without_runtime_root(
    tmp_path: Path,
) -> None:
    standalone = _registry(tmp_path, ["agent-a"])
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main([
            "--registry", str(standalone),
            "--format", "json",
            "bind-agent-thread",
            "--goal-id", "goal",
            "--thread-id", "thread-standalone",
            "--host-surface", "workbench",
            "--agent-id", "agent-a",
            "--execute",
        ])
    result = json.loads(output.getvalue())
    assert code == 0, result
    assert result["ok"] is True
    assert result["registration_readback"] == {"verified": True}
    assert result["global_sync"] == {"enabled": False, "ok": True, "wrote": False}
    rows = json.loads(standalone.read_text(encoding="utf-8"))["goals"][0]["coordination"]["thread_agent_bindings"]
    assert rows == [{"host_surface": "workbench", "thread_id": "thread-standalone", "agent_id": "agent-a"}]


def test_bind_agent_thread_fails_closed_with_typed_error_kinds_for_broken_routes(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True)
    global_path = global_registry_path(runtime)
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside" / ".loopx" / "registry.json"
    outside.parent.mkdir(parents=True)
    outside.write_text(json.dumps({"goals": []}), encoding="utf-8")
    empty_project_reg = repo / ".loopx" / "registry.json"
    empty_project_reg.parent.mkdir(parents=True)
    empty_project_reg.write_text(json.dumps({"goals": []}), encoding="utf-8")

    global_path.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "goal-outside",
                        "repo": str(repo),
                        "source_registry": str(outside),
                        "coordination": {"registered_agents": ["agent-a"]},
                    },
                    {
                        "id": "goal-missing-file",
                        "repo": str(repo),
                        "source_registry": str(repo / ".loopx" / "missing-sub" / "registry.json"),
                        "coordination": {"registered_agents": ["agent-a"]},
                    },
                    {
                        "id": "goal-absent-in-source",
                        "repo": str(repo),
                        "source_registry": str(empty_project_reg),
                        "coordination": {"registered_agents": ["agent-a"]},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    def run_for(goal_id: str):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([
                "--runtime-root", str(runtime), "--registry", str(global_path),
                "--format", "json", "bind-agent-thread",
                "--goal-id", goal_id, "--thread-id", "t1",
                "--host-surface", "workbench", "--agent-id", "agent-a", "--execute",
            ])
        return code, json.loads(output.getvalue())

    c1, r1 = run_for("goal-outside")
    assert c1 != 0 and r1["error_kind"] == "source_registry_invalid"
    c2, r2 = run_for("goal-missing-file")
    assert c2 != 0 and r2["error_kind"] == "source_registry_invalid"
    c3, r3 = run_for("goal-absent-in-source")
    assert c3 != 0 and r3["error_kind"] == "source_registry_goal_missing"
    c4, r4 = run_for("goal-nonexistent")
    assert c4 != 0 and r4["error_kind"] == "goal_not_found"
    # None of the failed routes mutated global_path
    for g in json.loads(global_path.read_text(encoding="utf-8"))["goals"]:
        assert "thread_agent_bindings" not in g["coordination"]


def _default_runtime_project_and_global_registries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    from loopx import paths

    fake_home = tmp_path / "isolated-home"
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", fake_home / ".loopx")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", fake_home / ".codex" / "loopx")
    repo = tmp_path / "repo"
    source = _registry(repo, ["agent-a"])
    data = json.loads(source.read_text(encoding="utf-8"))
    data["goals"][0]["repo"] = str(repo)
    assert "common_runtime_root" not in data
    source.write_text(json.dumps(data) + "\n", encoding="utf-8")
    runtime = paths.DEFAULT_RUNTIME_ROOT
    assert sync_project_registry_to_global(
        registry_path=source, runtime_root_override=str(runtime), goal_id="goal"
    )["ok"]
    return source, global_registry_path(runtime)


def _run_cli_json(argv: list[str]) -> tuple[int, dict[str, object]]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main(["--format", "json", *argv])
    return code, json.loads(output.getvalue())


def test_bind_agent_thread_explicit_project_registry_syncs_when_global_registers_goal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, global_path = _default_runtime_project_and_global_registries(tmp_path, monkeypatch)

    code, bound = _run_cli_json([
        "--registry", str(source),
        "bind-agent-thread",
        "--goal-id", "goal",
        "--thread-id", "thread-s8",
        "--host-surface", "workbench",
        "--agent-id", "agent-a",
        "--execute",
    ])
    assert code == 0, bound
    assert bound["ok"] is True
    assert bound["global_sync"]["ok"] is True
    assert bound["global_sync"]["wrote"] is True
    assert bound["registration_readback"] == {"verified": True}

    expected = [{"host_surface": "workbench", "thread_id": "thread-s8", "agent_id": "agent-a"}]
    for path in (source, global_path):
        rows = json.loads(path.read_text(encoding="utf-8"))["goals"][0]["coordination"]["thread_agent_bindings"]
        assert rows == expected

    res_code, resolved = _run_cli_json([
        "--registry", str(global_path),
        "resolve-agent-thread",
        "--host-surface", "workbench",
        "--thread-id", "thread-s8",
    ])
    assert res_code == 0, resolved
    assert resolved["status"] == "bound"
    assert resolved["goal_id"] == "goal"
    assert resolved["agent_id"] == "agent-a"


def test_unbind_agent_thread_explicit_project_registry_without_runtime_root_clears_global(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, global_path = _default_runtime_project_and_global_registries(tmp_path, monkeypatch)

    bind_code, bound = _run_cli_json([
        "--runtime-root", str(global_path.parent),
        "--registry", str(source),
        "bind-agent-thread",
        "--goal-id", "goal",
        "--thread-id", "thread-unbind",
        "--host-surface", "workbench",
        "--agent-id", "agent-a",
        "--execute",
    ])
    assert bind_code == 0, bound
    assert bound["global_sync"]["wrote"] is True

    unbind_code, unbound = _run_cli_json([
        "--registry", str(source),
        "unbind-agent-thread",
        "--goal-id", "goal",
        "--thread-id", "thread-unbind",
        "--host-surface", "workbench",
        "--agent-id", "agent-a",
        "--execute",
    ])
    assert unbind_code == 0, unbound
    assert unbound["ok"] is True
    assert unbound["global_sync"]["ok"] is True
    assert unbound["global_sync"]["wrote"] is True
    assert unbound["registration_readback"] == {"verified": True}

    for path in (source, global_path):
        rows = json.loads(path.read_text(encoding="utf-8"))["goals"][0]["coordination"]["thread_agent_bindings"]
        assert rows == []

    res_code, resolved = _run_cli_json([
        "--registry", str(global_path),
        "resolve-agent-thread",
        "--host-surface", "workbench",
        "--thread-id", "thread-unbind",
    ])
    assert res_code == 0, resolved
    assert resolved["status"] == "missing"


def test_bind_agent_thread_explicit_project_registry_ignores_colliding_global_goal_from_other_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _source_a, global_path = _default_runtime_project_and_global_registries(tmp_path, monkeypatch)
    global_before = global_path.read_bytes()

    repo_b = tmp_path / "repo-b"
    source_b = _registry(repo_b, ["agent-b"])
    data_b = json.loads(source_b.read_text(encoding="utf-8"))
    data_b["goals"][0]["repo"] = str(repo_b)
    assert "common_runtime_root" not in data_b
    source_b.write_text(json.dumps(data_b) + "\n", encoding="utf-8")

    code, bound = _run_cli_json([
        "--registry", str(source_b),
        "bind-agent-thread",
        "--goal-id", "goal",
        "--thread-id", "thread-b",
        "--host-surface", "workbench",
        "--agent-id", "agent-b",
        "--execute",
    ])
    assert code == 0, bound
    assert bound["ok"] is True
    assert bound["global_sync"] == {"enabled": False, "ok": True, "wrote": False}
    assert bound["registration_readback"] == {"verified": True}

    rows_b = json.loads(source_b.read_text(encoding="utf-8"))["goals"][0]["coordination"]["thread_agent_bindings"]
    assert rows_b == [{"host_surface": "workbench", "thread_id": "thread-b", "agent_id": "agent-b"}]
    assert global_path.read_bytes() == global_before


def test_bind_agent_thread_standalone_registry_succeeds_when_default_global_is_corrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx import paths

    fake_home = tmp_path / "isolated-home"
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", fake_home / ".loopx")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", fake_home / ".codex" / "loopx")
    global_path = global_registry_path(paths.DEFAULT_RUNTIME_ROOT)
    global_path.parent.mkdir(parents=True, exist_ok=True)
    global_path.write_text("{not-valid-json\n", encoding="utf-8")

    standalone = _registry(tmp_path / "standalone", ["agent-a"])
    code, bound = _run_cli_json([
        "--registry", str(standalone),
        "bind-agent-thread",
        "--goal-id", "goal",
        "--thread-id", "thread-standalone-corrupt-global",
        "--host-surface", "workbench",
        "--agent-id", "agent-a",
        "--execute",
    ])
    assert code == 0, bound
    assert bound["ok"] is True
    assert bound["global_sync"] == {"enabled": False, "ok": True, "wrote": False}
    assert bound["registration_readback"] == {"verified": True}

    rows = json.loads(standalone.read_text(encoding="utf-8"))["goals"][0]["coordination"]["thread_agent_bindings"]
    assert rows == [{
        "host_surface": "workbench",
        "thread_id": "thread-standalone-corrupt-global",
        "agent_id": "agent-a",
    }]
