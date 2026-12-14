from __future__ import annotations

from pathlib import Path
import os
import runpy
import shutil
import stat
import sys
from typing import Any

import pytest

from loopx.canary import runner
from loopx.extensions.process_runtime import remove_owned_tree


def _read_only_fixture_argv() -> list[str]:
    """argv for a check that leaves a read-only git-shaped object behind.

    The runner points every temp variable at its own per-check root, so the child
    writes the object exactly where the runner later has to remove it. ``0o444``
    sets the Windows read-only attribute, as git does for every loose object.
    """
    return [
        sys.executable,
        "-c",
        "import os, pathlib\n"
        "root = pathlib.Path(os.environ['TMPDIR'])\n"
        "fixture = root / 'loopx-catalog-canary-smoke-fixture' / 'selector-repo'\n"
        "(fixture / '.git' / 'objects' / '39').mkdir(parents=True)\n"
        "object_file = fixture / '.git' / 'objects' / '39' / '6a2d80dac5ee96f7f8e1b120f2358ae0fcda'\n"
        "object_file.write_bytes(b'blob')\n"
        "os.chmod(object_file, 0o444)\n"
        "print(root)\n",
    ]


def _read_only_fixture_check(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    argv = _read_only_fixture_argv()
    normalized: dict[str, Any] = {
        "ok": True,
        "command": "python3 examples/read-only-fixture-smoke.py",
        "argv": argv,
        "display_argv": ["python3", "examples/read-only-fixture-smoke.py"],
        "injected_args": [],
        "script": "examples/read-only-fixture-smoke.py",
    }
    monkeypatch.setattr(
        runner,
        "normalize_canary_command",
        lambda command, repo_root=None: dict(normalized),
    )
    return {"command": normalized["command"], "reason": "read-only fixture check"}


def _fixture_root(result: dict[str, Any]) -> Path:
    root = Path(str(result["stdout_tail"]).strip().splitlines()[-1])
    assert root.name.startswith("loopx-smoke-")
    return root


def test_a_passing_check_survives_a_read_only_fixture_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A check whose command exited 0 stays passed, and its fixture is removed.

    A plain ``shutil.rmtree`` of the fixture root failed on native Windows with
    ``PermissionError`` [WinError 5], so the runner recorded ``returncode: 0``
    together with ``status: failed`` and retained the tree.
    """
    check = _read_only_fixture_check(monkeypatch)

    result = runner.run_canary_smoke_check(check, timeout_seconds=60)

    assert result["returncode"] == 0
    assert "fixture cleanup failed" not in str(result.get("reason") or "")
    assert result["status"] == "passed"
    assert result["ok"] is True
    assert not _fixture_root(result).exists()


def test_the_runner_still_reports_cleanup_that_cannot_be_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The teardown seam stays fail-closed: an unconfirmed removal retains the tree.

    This pins the contract the fix must not loosen — if the owned tree cannot be
    removed, the check is reported failed rather than passed and its fixture is
    kept for diagnosis.
    """
    check = _read_only_fixture_check(monkeypatch)

    def unconfirmed(_root: Path) -> None:
        raise RuntimeError("managed runtime still exiting")

    monkeypatch.setattr(runner, "remove_owned_tree", unconfirmed)

    result = runner.run_canary_smoke_check(check, timeout_seconds=60)

    assert result["returncode"] == 0
    assert result["ok"] is False
    assert str(result.get("reason") or "").startswith("fixture cleanup failed; retained")
    retained = _fixture_root(result)
    assert retained.exists()
    remove_owned_tree(retained)


def _hard_link_fixture_check(
    monkeypatch: pytest.MonkeyPatch,
    external_object: Path,
) -> dict[str, Any]:
    """A check that hard-links an owned fixture entry to an external object.

    ``git clone --local`` does the same for loose objects, so removing the fixture
    must not clear the read-only attribute of the shared file.
    """
    monkeypatch.setenv("LOOPX_TEST_EXTERNAL_OBJECT", str(external_object))
    argv = [
        sys.executable,
        "-c",
        "import os, pathlib\n"
        "root = pathlib.Path(os.environ['TMPDIR'])\n"
        "os.link(os.environ['LOOPX_TEST_EXTERNAL_OBJECT'], root / 'object')\n"
        "print(root)\n",
    ]
    normalized: dict[str, Any] = {
        "ok": True,
        "command": "python3 examples/hard-link-fixture-smoke.py",
        "argv": argv,
        "display_argv": ["python3", "examples/hard-link-fixture-smoke.py"],
        "injected_args": [],
        "script": "examples/hard-link-fixture-smoke.py",
    }
    monkeypatch.setattr(
        runner,
        "normalize_canary_command",
        lambda command, repo_root=None: dict(normalized),
    )
    return {"command": normalized["command"], "reason": "hard link fixture check"}


def test_a_shared_hard_link_is_not_rewritten_outside_the_fixture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A cleanup that cannot avoid touching a shared object fails closed.

    Windows cannot remove a read-only hard link without clearing the attribute of
    the shared inode, so the only safe outcome is a reported cleanup failure with
    the tree retained; the external object keeps its bytes and read-only bit.
    """
    source = tmp_path / "source-object"
    source.write_bytes(b"blob")
    os.chmod(source, stat.S_IREAD)
    check = _hard_link_fixture_check(monkeypatch, source)

    result = runner.run_canary_smoke_check(check, timeout_seconds=60)

    try:
        assert result["returncode"] == 0
        if os.name == "nt":
            assert result["ok"] is False
            assert str(result.get("reason") or "").startswith(
                "fixture cleanup failed; retained"
            )
        else:
            assert result["status"] == "passed"
            assert not _fixture_root(result).exists()
        assert source.read_bytes() == b"blob"
        assert os.stat(source).st_mode & stat.S_IWRITE == 0
    finally:
        if os.name == "nt":
            retained = _fixture_root(result)
            if retained.exists():
                # Release the shared attribute only for test cleanup, after the
                # assertions above proved teardown did not do it.
                os.chmod(source, stat.S_IWRITE)
                remove_owned_tree(retained)


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_missing_interpreter_preserves_launch_and_cleanup_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cleanup_fails: bool,
) -> None:
    examples = tmp_path / "examples"
    examples.mkdir()
    (examples / "optional.mjs").write_text("console.log('fixture');\n")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(runner.tempfile, "tempdir", str(tmp_path))
    removed = runner._remove_fixture_root
    roots = []

    def cleanup(root: Path) -> None:
        roots.append(root)
        if cleanup_fails:
            raise OSError("fixture is busy")
        removed(root)

    monkeypatch.setattr(runner, "_remove_fixture_root", cleanup)
    result = runner.run_canary_smoke_check(
        {"command": "node examples/optional.mjs"}, repo_root=tmp_path, timeout_seconds=5,
    )
    assert result["status"] == "failed" and result["ok"] is False
    assert result["returncode"] is None and result["stdout_tail"] == result["stderr_tail"] == ""
    assert result["normalized"]["display_argv"] == ["node", "examples/optional.mjs"]
    assert "could not start smoke check" in result["reason"]
    assert len(roots) == 1 and roots[0].exists() is cleanup_fails
    assert ("fixture is busy" in result["reason"]) is cleanup_fails
    markdown = runner.render_canary_smoke_suite_run_markdown({"selected_checks": [result]})
    assert result["reason"] in markdown


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS installation fixture teardown")
def test_install_fixture_cleanup_stays_within_owned_dependencies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    script = Path(__file__).resolve().parents[2] / "examples" / "install-local-smoke.py"
    remove_install_fixture = runpy.run_path(str(script))["_remove_install_fixture"]
    root = tmp_path / "fixture"
    releases = root / "home/.local/share/loopx/releases"
    modules = releases / "installed/apps/workbench/node_modules"
    for package in ("tool", "@scope/package"):
        directory = modules / package
        directory.mkdir(parents=True)
        (directory / "package.json").write_text("{}", encoding="utf-8")

    for sibling in ("docs", "apps/site", "apps/workbench/dist", "loopx/chat",
                    "loopx/control_plane/oar/node_modules/@vendor/runtime"):
        (releases / "installed" / sibling).mkdir(parents=True)

    external = tmp_path / "external"
    external_modules = external / "apps/workbench/node_modules"
    external_modules.mkdir(parents=True)
    external_package = external_modules / "protected"
    external_package.mkdir()
    marker = external_package / "marker"
    marker.write_text("external", encoding="utf-8")
    marker.chmod(0o444)
    (releases / "linked-release").symlink_to(external, target_is_directory=True)
    (modules / "@linked-scope").symlink_to(external_modules, target_is_directory=True)
    (modules / "@scope/linked-package").symlink_to(external_package, target_is_directory=True)
    (releases / "installed/loopx/chat/link").symlink_to(external, target_is_directory=True)
    os.link(marker, releases / "installed/docs/marker")
    os.link(marker, modules / "tool/marker")

    rmtree = shutil.rmtree
    deleted = []

    def observe(path, *args, **kwargs):
        if kwargs.get("dir_fd") is not None:
            deleted.append(path)
        return rmtree(path, *args, **kwargs)

    observe.avoids_symlink_attacks = rmtree.avoids_symlink_attacks
    monkeypatch.setattr(shutil, "rmtree", observe)
    remove_install_fixture(root)

    assert sorted(deleted) == ["chat", "dist", "docs", "package", "runtime", "site", "tool"]
    assert not root.exists()
    assert marker.read_text(encoding="utf-8") == "external"
    assert stat.S_IMODE(marker.stat().st_mode) == 0o444


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS installation fixture teardown")
def test_install_fixture_reports_failed_subtree_before_final_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    script = Path(__file__).resolve().parents[2] / "examples" / "install-local-smoke.py"
    remove = runpy.run_path(str(script))["_remove_install_fixture"]
    root = tmp_path / "fixture"
    release = root / "home/.local/share/loopx/releases/installed"
    (release / "docs").mkdir(parents=True)
    (release / "skills").mkdir()
    rmtree = shutil.rmtree

    def fail_docs(path, *args, **kwargs):
        if path == "docs" and kwargs.get("dir_fd") is not None:
            raise OSError("busy docs")
        return rmtree(path, *args, **kwargs)

    fail_docs.avoids_symlink_attacks = rmtree.avoids_symlink_attacks
    monkeypatch.setattr(shutil, "rmtree", fail_docs)
    with pytest.raises(OSError, match="busy docs"):
        remove(root)
    assert (release / "docs").is_dir()
    assert not (release / "skills").exists()
