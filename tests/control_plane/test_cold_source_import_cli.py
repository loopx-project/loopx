"""Real cold import CLI with native backup, source adapter and File/SQLite.

Synthetic disposable Goals; the cold-import command runs with the old normal
producers physically absent. This does not qualify attached-Host stop, removal
of their remaining callers, or full Goal history recovery.
"""
from __future__ import annotations

from contextlib import contextmanager
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

from canonical_authority_fixture import isolate_sqlite_runtime
from loopx.control_plane.coordination.cold_source_backup import read_cold_source_backup
from loopx.state_backup import build_state_backup_plan, execute_state_backup_plan
from managed_effect_runtime_fixture import (
    capture_disposable_effect_runtimes,
    stop_disposable_effect_runtimes,
)
from test_canonical_todo_writer_isolation import (
    isolated_todo_distribution, retirement_wheel,  # noqa: F401 -- distribution fixtures
)

REPO = Path(__file__).resolve().parents[2]
_READONLY_RECEIVERS: dict[Path, Path] = {}
_READONLY_RECEIVERS_ROOT: list[Path | None] = [None]


@pytest.fixture(scope="module", autouse=True)
def _isolated_cold_import_environment(tmp_path_factory: pytest.TempPathFactory):
    """Share one isolated SQLite runtime & read-only receiver cache across module tests."""
    sqlite_runtime_tmp = tmp_path_factory.mktemp("cold-import-sqlite-runtime")
    receiver_cache_root = tmp_path_factory.mktemp("cold-import-receivers")
    monkeypatch = pytest.MonkeyPatch()
    isolate_sqlite_runtime(sqlite_runtime_tmp, monkeypatch)
    _READONLY_RECEIVERS.clear()
    _READONLY_RECEIVERS_ROOT[0] = receiver_cache_root
    try:
        yield
    finally:
        captured = capture_disposable_effect_runtimes(sqlite_runtime_tmp)
        _READONLY_RECEIVERS.clear()
        _READONLY_RECEIVERS_ROOT[0] = None
        monkeypatch.undo()
        stop_disposable_effect_runtimes(sqlite_runtime_tmp, captured)


def canonical_todos(runtime, receiver, env, cwd):
    child = subprocess.run([sys.executable, "-c",
        "import loopx,json,sys; print(loopx.__file__,file=sys.stderr); "
        "from loopx.control_plane.effect_runtime import effect_runtime_result; "
        "print(json.dumps(effect_runtime_result('coordination.local_authority.todo_list',json.load(sys.stdin))))"],
        input=json.dumps({"schema_version": "loopx_local_coordination_todo_list_request_v0",
            "runtime_root": str(runtime), "goal_id": "cold", "role": None, "status": None,
            "todo_id": None, "agent_id": None, "limit": None, "include_leases": True}),
        cwd=cwd, env=env, capture_output=True, text=True, check=True, timeout=60)
    assert str(receiver / "loopx/__init__.py") in child.stderr
    result = json.loads(child.stdout)
    assert result["status"] == "loaded", result
    return result


def _copy_receiver_package(package: Path, receiver: Path) -> None:
    # Mirror setup.py's installed layout, even when the editable source has no built wheel.
    dest = receiver / "loopx"
    shutil.copytree(package, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    modules = Path("packages/loopx-lark/src")
    if (dest / "extensions/lark/extension.toml").is_file() and not (dest / modules).exists():
        (dest / modules).mkdir(parents=True)
        for module in (package.parent / modules).glob("*.ts"):
            shutil.copyfile(module, dest / modules / module.name)
        assert (dest / modules / "cli-runner.ts").is_file()


def _receiver_package(tmp_path: Path, package: Path, *, mutable_receiver: bool) -> Path:
    resolved_package = package.resolve()
    cache_root = _READONLY_RECEIVERS_ROOT[0]
    if mutable_receiver or cache_root is None:
        receiver = tmp_path / "receiver"
        _copy_receiver_package(resolved_package, receiver)
        return receiver
    cached = _READONLY_RECEIVERS.get(resolved_package)
    if cached is None:
        cached = cache_root / f"receiver-{len(_READONLY_RECEIVERS)}"
        _copy_receiver_package(resolved_package, cached)
        _READONLY_RECEIVERS[resolved_package] = cached
    return cached


def workspace(tmp_path, monkeypatch, *, storage_target=None, retained_lease=None, mutable_receiver: bool = False):
    del monkeypatch
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    registry = project / ".loopx/registry.json"
    state = project / ".local/goals/cold/ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True)
    registry.parent.mkdir(parents=True)
    body = " ".join(["Complete cold source requirement"] * 25)
    state.write_text("---\ngoal_id: cold\nhandoff_mode: legacy\n---\n\n## Agent Todo\n\n"
        f"- [ ] {body}\n  <!-- loopx:todo todo_id=todo_current role=agent task_class=advancement_task claimed_by=agent-a note=retained -->\n\n"
        "## Completed Work Archive\n\n- [x] Independently retained archived requirement\n"
        "  <!-- loopx:todo todo_id=todo_archived role=agent task_class=advancement_task evidence=original -->\n")
    (state.parent / "GOAL.md").write_text("Original human objective, never a new execution grant.\n")
    goal = {"id": "cold", "repo": str(project), "state_file": str(state.relative_to(project)),
        "coordination": {"registered_agents": ["agent-a"]}}
    if storage_target is not None:
        goal["coordination"]["storage_target"] = storage_target
    registry.write_text(json.dumps({"schema_version": 1, "common_runtime_root": str(runtime), "goals": [goal]}))
    runtime.mkdir()
    if retained_lease is not None:
        # A completed Task may remain in the current graph. Archived Tasks are
        # separate historical records and do not retain live lease edges.
        state.write_text(state.read_text().replace("## Completed Work Archive",
            f'- [x] Retained completed work\n  <!-- loopx:todo todo_id={retained_lease["todo_id"]} '
            'role=agent status=done task_class=advancement_task -->\n\n## Completed Work Archive'))
        lease_path = runtime / "goals/cold/task-leases" / f"{retained_lease['todo_id']}.json"
        lease_path.parent.mkdir(parents=True)
        lease_path.write_text(json.dumps(retained_lease, indent=2))
    backup = execute_state_backup_plan(build_state_backup_plan(project=project, runtime_root=runtime,
        output_dir=tmp_path / "backups", backup_id="cold-original", include_automations=False,
        include_skills=False, include_registry_projects=False, registry_path=registry))
    assert backup["ok"]
    package = Path(os.environ.get("LOOPX_COLD_IMPORT_PACKAGE", str(REPO / "loopx")))
    receiver = _receiver_package(tmp_path, package, mutable_receiver=mutable_receiver)
    env = {**os.environ, "PYTHONPATH": str(receiver)}

    def cli(action, *args, success=True, output_format="json", runtime_override=None):
        child = subprocess.run([sys.executable, "-c",
            "import loopx,runpy,sys; print(loopx.__file__,file=sys.stderr); runpy.run_module('loopx.cli',run_name='__main__')",
            "--registry", str(registry), "--runtime-root", str(runtime_override or runtime), "--format", output_format,
            "coordination-shadow", action, "--goal-id", "cold", "--operation-id", "cold-original", *map(str, args)],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert str(receiver / "loopx/__init__.py") in child.stderr
        assert "Traceback" not in child.stderr, child.stderr
        assert (child.returncode == 0) is success, child.stdout + child.stderr
        return json.loads(child.stdout) if output_format == "json" else child.stdout

    return cli, state, backup, body, runtime, receiver, env


def test_prepare_rejects_archive_swap_and_restore_during_member_scan(tmp_path, monkeypatch, capsys):
    from loopx.cli import main
    from loopx.control_plane.coordination import cold_source_backup

    _, state, backup, _, runtime, _, _ = workspace(tmp_path, monkeypatch)
    manifest_path = Path(backup["manifest_path"])
    manifest = json.loads(manifest_path.read_text())
    archive = Path(manifest["execution"]["archive_path"])
    original = archive.read_bytes()
    source_a = state.read_bytes()
    source_b = source_a.replace(b"Complete cold source requirement", b"Tampered cold source requirement")
    assert source_a != source_b and len(source_a) == len(source_b)
    expanded = gzip.decompress(original)
    assert source_a in expanded
    variant = gzip.compress(expanded.replace(source_a, source_b), mtime=0)
    size = max(len(original), len(variant))
    original, variant = original.ljust(size, b"\0"), variant.ljust(size, b"\0")
    archive.write_bytes(original)
    manifest["execution"].update(archive_sha256=hashlib.sha256(original).hexdigest(), archive_size_bytes=size)
    manifest_path.write_text(json.dumps(manifest))
    state.write_bytes(source_b)
    os.utime(archive, (1_700_000_000, 1_700_000_000))
    before = archive.stat()
    original_open, original_fstat = tarfile.open, os.fstat
    scans = 0

    def overwrite(data):
        with archive.open("r+b") as handle:
            handle.write(data)
        os.utime(archive, ns=(before.st_atime_ns, before.st_mtime_ns))
        observed = archive.stat()
        assert (observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns) == (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)

    @contextmanager
    def swap_during_scan(*args, **kwargs):
        nonlocal scans
        scans += 1
        overwrite(variant)
        try:
            with original_open(*args, **kwargs) as tar:
                yield tar
        finally:
            overwrite(original)

    def descriptor_stat(fd):
        observed = original_fstat(fd)
        if (observed.st_dev, observed.st_ino) != (before.st_dev, before.st_ino):
            return observed
        fields = {name: getattr(observed, name) for name in dir(observed) if name.startswith("st_")}
        fields["st_ctime_ns"] = before.st_ctime_ns + scans
        return SimpleNamespace(**fields)

    monkeypatch.setattr(tarfile, "open", swap_during_scan)
    monkeypatch.setattr(cold_source_backup, "os", SimpleNamespace(**{
        **vars(os), "name": "nt", "fstat": descriptor_stat,
    }))
    code = main(["--registry", str(tmp_path / "project/.loopx/registry.json"),
        "--runtime-root", str(runtime), "--format", "json", "coordination-shadow", "prepare-import",
        "--goal-id", "cold", "--operation-id", "cold-original", "--backup-manifest", str(manifest_path),
        "--provider", "file", "--target-handoff-mode", "hard_lease"])
    result = json.loads(capsys.readouterr().out)["cold_import"]
    assert scans == 1 and archive.read_bytes() == original
    assert code == 1, result
    assert result["reason_code"] == "cold_import_backup_source_missing_or_changed"
    assert result.get("coordination_source_backup_verified") is not True
    assert not list((runtime / "authority-transition").rglob("writer-fence.json"))


def test_coordination_command_help_and_rejections_match_full_cli(tmp_path):
    # Independently compare the existing compatibility parser/handler with the
    # selected dispatcher, including diagnostics that deliberately fall back.
    arguments = [["coordination-shadow", "--help"],
        ["coordination-shadow", "prepare-import", "--help"],
        ["coordination-shadow", "apply-import", "--help"],
        ["coordination-shadow", "recover-import", "--help"],
        ["coordination-shadow", "promote", "--help"],
        ["coordination-shadow", "unknown-action"],
        ["coordination-shadow", "prepare-import"],
        ["coordination-shadow", "prepare-import", "--goal-id", "cold", "--operation-id", "original",
         "--backup-manifest", "backup.json", "--provider", "sqlite", "--target-handoff-mode", "legacy"],
        ["coordination-shadow", "recover-import", "--goal-id", "cold", "--operation-id", "original",
         "--plan-sha256", "abc", "--exec"]]
    observations = []
    package = Path(os.environ.get("LOOPX_COLD_IMPORT_PACKAGE", str(REPO / "loopx")))
    for module in ("loopx.entrypoint", "loopx.cli"):
        script = f"""
import contextlib,io,json,sys,loopx
from {module} import main
sys.argv[0] = 'loopx'
observations = []
for argv in {arguments!r}:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main(argv)
        except SystemExit as exc:
            code = exc.code
    observations.append([code, out.getvalue(), err.getvalue()])
print(json.dumps({{'package': loopx.__file__, 'observations': observations}}))
"""
        child = subprocess.run([sys.executable, "-c", script], cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(package.parent)}, capture_output=True, text=True, check=True, timeout=60)
        result = json.loads(child.stdout)
        assert Path(result["package"]).parent == package
        observations.append(result["observations"])
    assert observations[0] == observations[1]
    assert all(row[0] == 0 for row in observations[0][:5])
    assert all(row[0] == 2 for row in observations[0][5:])


def test_prepare_without_manifest_copies_only_selected_authority_state(tmp_path, monkeypatch):
    cli, _, _, _, runtime, _, _ = workspace(tmp_path, monkeypatch)
    project = tmp_path / "project"
    research = project / ".loopx/research"
    research.mkdir(parents=True)
    retained = research / "benchmark-output.bin"
    retained.write_bytes(b"unrelated experiment artifact")
    cache = runtime / "benchmark-cache/model-output.bin"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"unrelated runtime cache")

    prepared = cli("prepare-import", "--provider", "file",
        "--target-handoff-mode", "hard_lease")["cold_import"]
    assert prepared["status"] == "prepared"
    assert prepared["target_capacity_preflight"]["status"] == "sufficient"
    assert prepared["target_capacity_preflight"]["available_bytes"] >= (
        prepared["target_capacity_preflight"]["required_bytes"])
    carrier = json.loads(Path(prepared["plan_path"]).read_text())
    witness = carrier["plan"]["source_backup"]
    assert witness["backup_profile"] == "local_authority_migration_v1"
    manifest = json.loads(Path(witness["manifest_path"]).read_text())
    assert manifest["configuration_goal_ids"] == ["cold"]
    selected = {Path(row["source_path"]) for row in manifest["included"]}
    assert project / ".loopx/registry.json" in selected
    assert project / ".loopx" not in selected
    assert runtime not in selected
    with tarfile.open(witness["archive_path"]) as archive:
        names = {member.name for member in archive}
    assert not any("research" in name or "benchmark-cache" in name for name in names)
    assert retained.read_bytes() == b"unrelated experiment artifact"
    assert cache.read_bytes() == b"unrelated runtime cache"

    replay = cli("prepare-import", "--provider", "file",
        "--target-handoff-mode", "hard_lease")["cold_import"]
    assert replay["plan_sha256"] == prepared["plan_sha256"]
    assert replay["plan_path"] == prepared["plan_path"]


@pytest.mark.parametrize("names", [("A.txt", "a.txt"), ("caf\u00e9.txt", "cafe\u0301.txt")])
def test_prepare_accepts_complete_backup_with_distinct_unrelated_names(tmp_path, monkeypatch, names):
    cli, _, backup, _, _, _, _ = workspace(tmp_path, monkeypatch)
    archive_path, manifest_path = Path(backup["archive_path"]), Path(backup["manifest_path"])
    manifest = json.loads(manifest_path.read_text())
    extras = [(f"runtime-root/unrelated/{name}", name.encode()) for name in names]
    manifest["execution"]["file_members"].extend({
        "archive_path": path, "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    } for path, data in extras)
    embedded = json.loads(json.dumps(manifest))
    embedded["execution"].update(archive_sha256=None, archive_size_bytes=None)
    replacement = archive_path.with_suffix(".staged")
    with tarfile.open(archive_path, "r:gz") as source, tarfile.open(replacement, "w:gz") as destination:
        for member in source:
            if member.name == "manifest.json":
                data = json.dumps(embedded).encode()
                member.size = len(data)
                destination.addfile(member, io.BytesIO(data))
            elif member.isfile():
                with source.extractfile(member) as content:
                    destination.addfile(member, content)
            else:
                destination.addfile(member)
        for path, data in extras:
            member = tarfile.TarInfo(path)
            member.size = len(data)
            destination.addfile(member, io.BytesIO(data))
    replacement.replace(archive_path)
    manifest["execution"].update(
        archive_sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        archive_size_bytes=archive_path.stat().st_size)
    manifest_path.write_text(json.dumps(manifest))
    prepared = cli("prepare-import", "--backup-manifest", manifest_path,
        "--provider", "file", "--target-handoff-mode", "hard_lease")["cold_import"]
    assert prepared["status"] == "prepared"
    assert prepared["execution_authority_granted"] is False


@pytest.mark.parametrize("readback_present", [True, False])
def test_unconfigured_shadow_inspection_matches_full_cli_without_import(
    tmp_path, monkeypatch, readback_present, isolated_todo_distribution,  # noqa: F811 -- shared fixture
):
    monkeypatch.setenv("LOOPX_COLD_IMPORT_PACKAGE", str(isolated_todo_distribution[0]))
    _, state, _, _, runtime, receiver, env = workspace(tmp_path, monkeypatch, mutable_receiver=not readback_present)
    if not readback_present:
        (receiver / "loopx/control_plane/coordination/local_authority_shadow_readback.py").unlink()
    registry = tmp_path / "project/.loopx/registry.json"
    original = state.read_bytes()
    observations = []
    env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], os.environ["PYTHONPATH"]])
    for module in ("loopx.entrypoint", "loopx.cli"):
        child = subprocess.run([sys.executable, "-S", "-c",
            f"import loopx,sys; print(loopx.__file__,file=sys.stderr); from {module} import main; raise SystemExit(main())",
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "coordination-shadow", "inspect", "--goal-id", "cold"],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert str(receiver / "loopx/__init__.py") in child.stderr
        assert "Traceback" not in child.stderr
        assert child.returncode == 1
        observations.append(child.stdout)
    assert observations[0] == observations[1]
    result = json.loads(observations[0])
    assert result["error_code"] == "coordination_shadow_not_enabled"
    assert result["executed"] is False
    assert state.read_bytes() == original
    assert not (runtime / "authority-transition").exists()


@pytest.mark.parametrize("command,action,missing,expected_ok", [
    ("coordination-shadow", "inspect", "runtime_shadow", True),
    ("coordination-shadow", "inspect", "local_authority_shadow_readback", False),
    ("coordination-shadow", "inspect-source", "local_authority_shadow_readback", True),
    ("authority-shadow", "status", "local_authority_shadow_adapter", True),
    ("authority-shadow", "status", "local_authority_shadow_readback", False),
    ("authority-shadow", "drain", "local_authority_shadow_adapter", False),
    ("todo", "list", "local_authority_shadow_readback", False),
])
def test_explicit_shadow_action_uses_only_its_required_modules_without_writing(
    tmp_path, monkeypatch, command, action, missing, expected_ok, isolated_todo_distribution,  # noqa: F811 -- shared fixture
):
    monkeypatch.setenv("LOOPX_COLD_IMPORT_PACKAGE", str(isolated_todo_distribution[0]))
    _, state, _, _, runtime, receiver, env = workspace(tmp_path, monkeypatch, mutable_receiver=True)
    registry = tmp_path / "project/.loopx/registry.json"
    data = json.loads(registry.read_text())
    data["goals"][0]["coordination"]["runtime_shadow"] = {
        "schema_version": "loopx_coordination_runtime_shadow_config_v0",
        "enabled": True, "provider": "file_v0",
    }
    registry.write_text(json.dumps(data))
    (receiver / "loopx/control_plane/coordination" / f"{missing}.py").unlink()
    before = {str(path.relative_to(tmp_path)): path.read_bytes()
              for root in (registry.parent, state.parent, runtime)
              for path in root.rglob("*") if path.is_file()}
    env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], os.environ["PYTHONPATH"]])
    child = subprocess.run([sys.executable, "-S", "-c",
        "import loopx,sys; print(loopx.__file__,file=sys.stderr); "
        "from loopx.entrypoint import main; raise SystemExit(main())",
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        command, action, "--goal-id", "cold"], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=60)
    assert str(receiver / "loopx/__init__.py") in child.stderr
    assert "Traceback" not in child.stderr, child.stderr
    assert child.returncode == (0 if expected_ok else 1)
    result = json.loads(child.stdout)
    assert result["ok"] is expected_ok
    if command == "todo":
        assert result["error_code"] == "canonical_authority_required"
    elif not expected_ok:
        assert missing in result["error"]
    after = {str(path.relative_to(tmp_path)): path.read_bytes()
             for root in (registry.parent, state.parent, runtime)
             for path in root.rglob("*") if path.is_file()}
    assert after == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("source_modules_present", [True, False])
def test_cold_cli_import_and_source_free_original_recovery(
    tmp_path, monkeypatch, provider, source_modules_present,
):
    cli, state, backup, body, runtime, receiver, env = workspace(
        tmp_path, monkeypatch, mutable_receiver=not source_modules_present,
    )
    assert not (
        receiver / "loopx/control_plane/coordination/local_authority_shadow_outbox.py"
    ).exists()
    if not source_modules_present:
        for path in ("todos.py", "bootstrap.py",
                     "control_plane/coordination/runtime_shadow.py",
                     "control_plane/coordination/local_authority_shadow_adapter.py"):
            (receiver / "loopx" / path).unlink()
    original = state.read_bytes()
    prepared = cli("prepare-import", "--backup-manifest", backup["manifest_path"],
        "--provider", provider, "--target-handoff-mode", "hard_lease")["cold_import"]
    assert prepared["status"] == "prepared", prepared
    assert prepared["coordination_source_backup_verified"] is True
    assert prepared["complete_goal_backup_verified"] is False
    digest = prepared["plan_sha256"]
    rendered = cli("prepare-import", "--backup-manifest", backup["manifest_path"],
        "--provider", provider, "--target-handoff-mode", "hard_lease", output_format="markdown")
    assert digest in rendered and prepared["plan_path"] in rendered
    assert Path(prepared["plan_path"]).is_file()
    applied = cli("apply-import", "--plan-sha256", digest, "--writers-stopped", "--execute")["cold_import"]
    assert applied["status"] == "applied", applied
    assert applied["target_provider"] == provider
    assert applied["execution_authority_granted"] is False
    assert state.read_bytes() == original
    # Read the real native owner independently through the receiver package.
    result = canonical_todos(runtime, receiver, env, tmp_path)
    assert result["source_authority"] == f"{provider}_v0"
    assert {row["todo_id"] for row in result["todos"]} == {"todo_current", "todo_archived"}
    assert next(row for row in result["todos"] if row["todo_id"] == "todo_current")["text"] == body
    assert next(row for row in result["todos"] if row["todo_id"] == "todo_archived")["evidence"] == "original"
    state.unlink()
    recovered = cli("recover-import", "--plan-sha256", digest, "--execute")["cold_import"]
    assert recovered["status"] == "replayed", recovered
    assert recovered["cursor"] == "1"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("bridge_modules_present", [True, False])
@pytest.mark.parametrize("old_target", [False, True], ids=["no-creation-target", "v0-opposite-target"])
def test_cold_import_recovery_preserves_later_canonical_writes(
    tmp_path, monkeypatch, provider, bridge_modules_present, old_target,
):
    target = ({"schema_version": "loopx_new_goal_storage_target_v0",
        "provider": "sqlite" if provider == "file" else "file"} if old_target else None)
    cli, state, backup, body, runtime, receiver, env = workspace(
        tmp_path, monkeypatch, storage_target=target, mutable_receiver=not bridge_modules_present,
    )
    assert not (
        receiver / "loopx/control_plane/coordination/local_authority_shadow_outbox.py"
    ).exists()
    if not bridge_modules_present:
        for path in ("control_plane/coordination/runtime_shadow.py",
                     "control_plane/coordination/local_authority_shadow_adapter.py"):
            (receiver / "loopx" / path).unlink()
    prepared = cli("prepare-import", "--backup-manifest", backup["manifest_path"],
        "--provider", provider, "--target-handoff-mode", "hard_lease")["cold_import"]
    digest = prepared["plan_sha256"]
    imported = cli("apply-import", "--plan-sha256", digest,
        "--writers-stopped", "--execute")["cold_import"]
    assert imported["status"] == "applied"
    registry = tmp_path / "project/.loopx/registry.json"

    def run(*args, succeeds=True):
        child = subprocess.run([sys.executable, "-c",
            "import loopx,runpy,sys; print(loopx.__file__,file=sys.stderr); runpy.run_module('loopx.cli',run_name='__main__')",
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", *args],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert str(receiver / "loopx/__init__.py") in child.stderr
        assert "Traceback" not in child.stderr, child.stderr
        assert (child.returncode == 0) is succeeds, child.stdout + child.stderr
        return json.loads(child.stdout)

    def listing():
        return run("todo", "list", "--goal-id", "cold")

    before = listing()
    update = ["todo", "update", "--goal-id", "cold", "--todo-id", "todo_current",
        "--agent-id", "agent-a", "--note", "Work retained after migration",
        "--update-operation-id", "later-update",
        "--update-expected-provider-revision", before["authority_read"]["provider_revision"]]
    # Administrative copy is proof-free; import does not qualify explicit proof.
    denied = run(*update, "--task-lease-idempotency-key", "not-acquired",
        "--task-lease-expected-version", "1", succeeds=False)
    assert denied["error_code"] == "handoff_mode_requires_lease"
    assert listing()["todos"] == before["todos"]
    acquired = run("task-lease", "acquire", "--goal-id", "cold", "--todo-id", "todo_current",
        "--owner", "agent-a", "--idempotency-key", "later-delivery", "--expected-version", "0",
        "--ttl-seconds", "3600", "--write-scope", "tests/**")
    assert acquired["acquired"] is True
    # Lease acquisition advances authority; keep the update CAS current.
    update[-1] = listing()["authority_read"]["provider_revision"]
    proof = ["--task-lease-idempotency-key", "later-delivery",
        "--task-lease-expected-version", str(acquired["lease"]["version"])]
    assert run(*update, *proof)["ok"] is True
    add = ["todo", "add", "--goal-id", "cold", "--role", "agent",
        "--text", "New work after migration", "--operation-id", "later-create"]
    created = run(*add)
    assert created["ok"] is True
    after = listing()
    complete_after = canonical_todos(runtime, receiver, env, tmp_path)
    records = {row["todo_id"]: row for row in complete_after["todos"]}
    assert set(records) == {"todo_current", "todo_archived", created["todo_id"]}
    assert records["todo_current"]["text"] == body
    assert records["todo_current"]["note"] == "Work retained after migration"
    assert records["todo_archived"]["evidence"] == "original"
    later = records[created["todo_id"]]
    assert (later["text"], later["priority"]) == ("[P1] New work after migration", "P1")
    assert len(complete_after["leases"]) == 1
    assert complete_after["leases"][0]["todo_id"] == "todo_current"
    assert complete_after["leases"][0]["owner"] == "agent-a"
    reconnect = ["bootstrap", "--project", str(tmp_path / "project"), "--goal-id", "cold",
        "--objective", "Reconnect without replacing imported work", "--no-global-sync"]
    source_bytes = state.read_bytes()
    connected = run(*reconnect)
    assert connected["state_action"] == "kept-existing"
    assert connected["storage_selection"] is None
    assert connected["authority_read"]["provider_revision"] == complete_after["provider_revision"]
    assert connected["authority_read"]["source_authority"] == f"{provider}_v0"
    assert connected["authority_read"]["legacy_fallback_used"] is False
    assert state.read_bytes() == source_bytes
    assert canonical_todos(runtime, receiver, env, tmp_path) == complete_after
    registered = registry.read_bytes()
    registered_goal = json.loads(registered)["goals"][0]
    assert registered_goal["coordination"].get("storage_target") == target
    assert "creation_operation_id" not in registered_goal
    preview = run(*reconnect, "--dry-run")
    assert preview["authority_read"] == connected["authority_read"]
    assert registry.read_bytes() == registered and state.read_bytes() == source_bytes
    for extra in (["--force"], ["--force", "--preserve-todos"],
                  ["--state-file", str(tmp_path / "other-state.md")]):
        refused = run(*reconnect, *extra, succeeds=False)
        assert refused["ok"] is False
        assert registry.read_bytes() == registered and state.read_bytes() == source_bytes
        assert not (tmp_path / "other-state.md").exists()
        assert canonical_todos(runtime, receiver, env, tmp_path) == complete_after
    state.unlink()
    assert run(*reconnect)["authority_read"] == connected["authority_read"]
    assert not state.exists()
    recovered = cli("recover-import", "--plan-sha256", digest, "--execute")["cold_import"]
    # This is the original import receipt, not the current provider revision.
    assert recovered["status"] == "replayed" and recovered["cursor"] == imported["cursor"]
    current = listing()
    assert current["todos"] == after["todos"]
    assert canonical_todos(runtime, receiver, env, tmp_path) == complete_after
    assert current["authority_read"]["provider_revision"] == after["authority_read"]["provider_revision"]
    assert run(*add)["todo_id"] == created["todo_id"]
    assert run(*update, *proof)["ok"] is True
    assert listing()["todos"] == after["todos"]
    assert canonical_todos(runtime, receiver, env, tmp_path) == complete_after

    # Replaying the committed Todo update may repair its display projection.
    # Lose that projection again before testing provider unavailability.
    state.unlink(missing_ok=True)
    backend = runtime / "authority" / f"{provider}-v0"
    offline = backend.with_name(backend.name + "-offline")
    backend.rename(offline)
    try:
        refused = run(*reconnect, succeeds=False)
        assert refused["ok"] is False
        assert registry.read_bytes() == registered
        assert not backend.exists() and not state.exists()
        state.write_bytes(source_bytes)
        refused = run(*reconnect, "--dry-run", succeeds=False)
        assert refused["ok"] is False
        assert state.read_bytes() == source_bytes and registry.read_bytes() == registered
        assert not backend.exists()
        state.unlink()
        refused = cli("recover-import", "--plan-sha256", digest, "--execute", success=False)["cold_import"]
        assert refused["ok"] is False and refused["status"] == "failed"
        assert refused["executed"] is False and refused["legacy_fallback_used"] is False
        assert not backend.exists() and not state.exists()
    finally:
        offline.rename(backend)
    assert cli("recover-import", "--plan-sha256", digest, "--execute")["cold_import"]["status"] == "replayed"
    current = listing()
    assert current["todos"] == after["todos"]
    assert canonical_todos(runtime, receiver, env, tmp_path) == complete_after
    assert current["authority_read"]["provider_revision"] == after["authority_read"]["provider_revision"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cold_import_preserves_terminal_lease_and_later_work_on_original_recovery(
    tmp_path, monkeypatch, provider, isolated_todo_distribution,  # noqa: F811 -- shared fixture
):
    # Released history is inert input. Never revive an ordinary source writer
    # to generate the migration fixture in the canonical-only distribution.
    monkeypatch.setenv("LOOPX_COLD_IMPORT_PACKAGE", str(isolated_todo_distribution[0]))
    expected = {
        "schema_version": "task_lease_v0", "goal_id": "cold", "todo_id": "todo_terminal",
        "owner": "agent-a", "version": 2, "lease_epoch": 1, "status": "released",
        "released_at": "2026-09-01T00:00:00Z", "idempotency_key": "retained-identity",
        "future_extension": {"missing_value": None, "flag": False},
    }
    cli, state, backup, _, runtime, receiver, env = workspace(
        tmp_path, monkeypatch, retained_lease=expected)
    lease_path = runtime / "goals/cold/task-leases/todo_terminal.json"
    original = lease_path.read_bytes()
    plan = cli("prepare-import", "--backup-manifest", backup["manifest_path"],
        "--provider", provider, "--target-handoff-mode", "hard_lease")["cold_import"]
    imported = cli("apply-import", "--plan-sha256", plan["plan_sha256"],
        "--writers-stopped", "--execute")["cold_import"]
    assert imported["status"] == "applied" and imported["execution_authority_granted"] is False
    assert canonical_todos(runtime, receiver, env, tmp_path)["leases"] == [expected]
    added = subprocess.run([sys.executable, "-S", "-m", "loopx.cli", "--format", "json",
        "--registry", str(tmp_path / "project/.loopx/registry.json"), "--runtime-root", str(runtime),
        "todo", "add", "--goal-id", "cold", "--role", "agent",
        "--text", "Later canonical work must survive recovery", "--operation-id", "later-terminal-import"],
        cwd=tmp_path, env={**env, "PYTHONPATH": os.pathsep.join([str(receiver), os.environ["PYTHONPATH"]])},
        capture_output=True, text=True, timeout=60)
    assert added.returncode == 0, added.stdout + added.stderr
    later_id = json.loads(added.stdout)["todo_id"]
    before = canonical_todos(runtime, receiver, env, tmp_path)
    later = next(row for row in before["todos"] if row["todo_id"] == later_id)
    assert (later["text"], later["priority"]) == ("[P1] Later canonical work must survive recovery", "P1")
    state.unlink()
    for _ in range(2):
        recovered = cli("recover-import", "--plan-sha256", plan["plan_sha256"], "--execute")["cold_import"]
        assert recovered["status"] == "replayed"
        assert canonical_todos(runtime, receiver, env, tmp_path) == before
        assert lease_path.read_bytes() == original
        assert not state.exists()


@pytest.mark.parametrize("artifact", ["archive_path", "manifest_path"])
def test_changed_reviewed_backup_cannot_fence_or_import(tmp_path, monkeypatch, artifact):
    cli, _, backup, _, runtime, _, _ = workspace(tmp_path, monkeypatch)
    prepared = cli("prepare-import", "--backup-manifest", backup["manifest_path"],
        "--provider", "sqlite", "--target-handoff-mode", "soft_claim")["cold_import"]
    Path(backup[artifact]).write_bytes(b"Changed saved bytes after review")
    refused = cli("apply-import", "--plan-sha256", prepared["plan_sha256"],
        "--writers-stopped", "--execute", success=False)["cold_import"]
    assert refused["reason_code"] == "cold_import_backup_changed"
    assert refused["legacy_writer_fenced"] is False
    assert not list((runtime / "authority-transition").rglob("writer-fence.json"))


def test_archive_source_map_cannot_be_forged_in_external_manifest(tmp_path, monkeypatch):
    _, _, backup, _, _, _, _ = workspace(tmp_path, monkeypatch)
    path = Path(backup["manifest_path"])
    manifest = json.loads(path.read_text())
    manifest["included"][0]["source_path"] = str(tmp_path / "wrong-source")
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="cold_import_backup_source_map_changed"):
        read_cold_source_backup(path)


def test_runtime_path_alias_uses_the_same_backed_up_source(tmp_path, monkeypatch):
    cli, state, backup, _, runtime, _, _ = workspace(tmp_path, monkeypatch)
    alias = tmp_path / "runtime-alias"
    alias.symlink_to(runtime, target_is_directory=True)
    prepared = cli("prepare-import", "--backup-manifest", backup["manifest_path"],
        "--provider", "sqlite", "--target-handoff-mode", "soft_claim",
        runtime_override=alias)["cold_import"]
    assert prepared["status"] == "prepared", prepared
    applied = cli("apply-import", "--plan-sha256", prepared["plan_sha256"],
        "--writers-stopped", "--execute", runtime_override=alias)["cold_import"]
    assert applied["status"] == "applied", applied
    state.unlink()
    recovered = cli("recover-import", "--plan-sha256", prepared["plan_sha256"],
        "--execute", runtime_override=alias)["cold_import"]
    assert recovered["status"] == "replayed", recovered
