"""Workbench source-release staging, including independent copies across upgrades."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import workbench_bundle

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/workbench_bundle.py"


def test_output_digest_preserves_serial_order_across_batches(tmp_path, monkeypatch):
    app = tmp_path / "workbench"
    modules = app / "node_modules"
    nested = modules / "package"
    nested.mkdir(parents=True)
    (app / "packages").mkdir()
    for index in range(75):
        (nested / f"{index:03}.txt").write_text(f"file {index}\n")

    expected = workbench_bundle.digest(app, workbench_bundle.outputs(app))
    monkeypatch.setattr(workbench_bundle.platform, "system", lambda: "Darwin")
    assert workbench_bundle.output_digest(app) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symbolic links")
@pytest.mark.parametrize("failure", [None, "exit", "oserror"])
def test_parallel_module_copy_completes_or_removes_partial_staging(tmp_path, monkeypatch, failure):
    src = tmp_path / "previous" / "node_modules"
    dst = tmp_path / "staged" / "node_modules"
    src.mkdir(parents=True)
    dst.parent.mkdir()
    for index in range(5):
        package = src / f"package-{index}"
        package.mkdir()
        (package / "index.js").write_text(f"package {index}\n")
    (src / "linked-package").symlink_to("package-0", target_is_directory=True)

    def clone(command, *, capture_output):
        assert command[:2] == ["cp", "-cRP"] and capture_output
        destination = Path(command[-1])
        assert destination == dst
        group = [Path(entry) for entry in command[2:-1]]
        for path in group:
            target = destination / path.name
            if path.is_symlink():
                target.symlink_to(path.readlink(), target_is_directory=True)
            else:
                shutil.copytree(path, target)
        if src / "package-0" in group:
            if failure == "oserror":
                raise OSError("clone failed after writing")
            if failure == "exit":
                return subprocess.CompletedProcess(command, 1)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(workbench_bundle.subprocess, "run", clone)
    copied = workbench_bundle.clone_workbench_modules(src, dst)
    if failure:
        assert not copied and not dst.exists()
    else:
        assert copied
        assert workbench_bundle.digest(dst, [dst]) == workbench_bundle.digest(src, [src])
        (dst / "linked-package/index.js").write_text("independent output")
    assert (src / "package-0/index.js").read_text() == "package 0\n"


def test_release_omits_only_unused_oar_optional_edges_and_cleans_up_on_failure(tmp_path):
    lock = tmp_path / "package-lock.json"
    shrinkwrap = tmp_path / "npm-shrinkwrap.json"
    packages = {
        "node_modules/@botiverse/oar": {
            "integrity": "sha512-locked",
            "dependencies": {"required": "1"},
            "optionalDependencies": {
                "@botiverse/bottega": "1",
                "@earendil-works/pi-ai": "1",
                "@earendil-works/pi-coding-agent": "1",
                "future-runtime": "1",
            },
        },
        "node_modules/@cursor/sdk": {"optionalDependencies": {"platform-sdk": "1"}},
        "packages/other": {"dependencies": {"@earendil-works/pi-ai": "1"}},
    }
    original = json.dumps({"packages": packages}, indent=2)
    lock.write_text(original)
    with pytest.raises(RuntimeError, match="build failed"):
        with workbench_bundle.release_dependencies(tmp_path):
            packages["node_modules/@botiverse/oar"]["optionalDependencies"] = {"future-runtime": "1"}
            assert json.loads(shrinkwrap.read_text()) == {"packages": packages}
            assert lock.read_text() == original
            raise RuntimeError("build failed")
    assert not shrinkwrap.exists()
    assert lock.read_text() == original

    shrinkwrap.write_text("existing")
    with pytest.raises(FileExistsError), workbench_bundle.release_dependencies(tmp_path):
        pytest.fail("must not replace an existing shrinkwrap")
    assert shrinkwrap.read_text() == "existing"


@pytest.mark.skipif(not shutil.which("npm"), reason="requires npm workspaces")
def test_upgrade_reuses_verified_workspaces_and_rebuilds_changed_input_or_output(tmp_path):
    source = tmp_path / "source"
    daemon = source / "packages/daemon"
    daemon.mkdir(parents=True)
    (source / "package.json").write_text(json.dumps({
        "name": "fixture", "private": True, "workspaces": ["packages/*"],
        "scripts": {"build": "node build.mjs"},
    }))
    web = source / "packages/web"
    web.mkdir()
    (web / "package.json").write_text('{"name":"fixture-web","version":"1.0.0"}')
    (daemon / "package.json").write_text('{"name":"fixture-daemon","version":"1.0.0"}')
    extension = source / "packages/ext-fixture"
    extension.mkdir()
    (extension / "package.json").write_text('{"name":"fixture-extension","version":"1.0.0"}')
    (source / "build.mjs").write_text("""
import { mkdirSync, writeFileSync } from 'node:fs';
writeFileSync(new URL('./node_modules/.loopx-web-inputs.json', import.meta.url), JSON.stringify(['shared.ts']));
for (const path of ['daemon/dist/index.js', 'daemon/dist/daemon-main.js', 'daemon/dist/workbench-lifecycle.js', 'web/dist/index.html']) {
  const file = new URL('./packages/' + path, import.meta.url);
  mkdirSync(new URL('.', file), { recursive: true });
  writeFileSync(file, 'built');
}
""")
    subprocess.run(["npm", "install", "--package-lock-only", "--offline", "--no-audit", "--no-fund"], cwd=source, check=True)

    shared_text = "first"

    def stage(name, previous=None):
        dest = tmp_path / name / "apps/workbench"
        dest.parent.mkdir(parents=True)
        (dest.parent.parent / "shared.ts").write_text(shared_text)
        shutil.copytree(source, dest)
        args = [sys.executable, str(SCRIPT), str(dest)]
        if previous:
            args.extend(["--previous", str(previous)])
        message = subprocess.check_output(args, text=True)
        assert (dest / "node_modules/fixture-daemon").resolve() == dest / "packages/daemon"
        assert not (dest / "node_modules/fixture-web").exists()
        assert (dest / "node_modules/fixture-extension").resolve() == dest / "packages/ext-fixture"
        for name in ("package.json", "package-lock.json"):
            assert (dest / name).read_bytes() == (source / name).read_bytes()
        return dest, message

    # An upgrade must accept the serial source fingerprint from earlier releases.
    for index in range(75):
        (daemon / f"input-{index}.ts").write_text(f"// {index}\n")
    expected = workbench_bundle.digest(source, [source], source=True)
    first, output = stage("first")
    assert json.loads((first / workbench_bundle.RECEIPT).read_text())["inputs"]["source"] == expected
    assert "built and verified" in output
    second, output = stage("second", first)
    assert "reused and verified" in output
    shared_text = "second"
    _, output = stage("shared-source-change", first)
    assert "built and verified" in output
    shared_text = "first"
    (second / "packages/web/dist/index.html").write_text("damaged")
    assert (first / "packages/web/dist/index.html").read_text() == "built"
    _, output = stage("repair", second)
    assert "built and verified" in output
    external = tmp_path / "external"
    external.mkdir()
    marker = external / "index.html"
    marker.write_text("external")
    web = second / "packages/web/dist"
    shutil.rmtree(web)
    web.symlink_to(external, target_is_directory=True)
    repaired, output = stage("linked-output", second)
    assert "built and verified" in output
    assert (repaired / "packages/web/dist/index.html").read_text() == "built"
    assert marker.read_text() == "external"
    assert web.is_symlink()
    with (source / "build.mjs").open("a") as handle:
        handle.write("// changed build input\n")
    _, output = stage("changed", first)
    assert "built and verified" in output


def test_linked_apps_directory_keeps_external_checkout_untouched(tmp_path):
    checkout = tmp_path / "checkout/workbench"
    checkout.mkdir(parents=True)
    receipt = checkout / ".loopx-workbench-build.json"
    receipt.write_text("original checkout receipt")
    linked = tmp_path / "apps"
    linked.symlink_to(checkout.parent, target_is_directory=True)
    result = subprocess.run([sys.executable, str(SCRIPT), str(linked / "workbench")],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "local staging directory" in result.stderr
    assert receipt.read_text() == "original checkout receipt"


@pytest.mark.skipif(not shutil.which("npm"), reason="requires npm workspaces")
@pytest.mark.parametrize("existing_ui", [False, True])
def test_failed_daemon_build_joins_staging_and_preserves_published_ui(tmp_path, monkeypatch, existing_ui):
    source = SCRIPT.parents[1] / "apps/workbench"
    manifest = json.loads((source / "package.json").read_text())
    (tmp_path / "package.json").write_text(json.dumps({
        "name": "fixture", "private": True, "workspaces": ["packages/*"],
        "scripts": {"build": manifest["scripts"]["build"]},
    }))
    (tmp_path / "scripts").mkdir()
    shutil.copy(source / "scripts/build-workspaces.mjs", tmp_path / "scripts")
    for name, package, script in (
        ("daemon", "@loopx/workbench-daemon", """
import { writeFileSync } from 'node:fs';
writeFileSync('attempted', 'yes');
process.exitCode = 7;
"""),
        ("web", "@loopx/workbench-web", """
import { writeFileSync } from 'node:fs';
setTimeout(() => writeFileSync('finished', 'yes'), 250);
"""),
        ("ext-loopx", "@calli/ext-loopx", "import { writeFileSync } from 'node:fs'; writeFileSync('ran', 'yes')"),
    ):
        directory = tmp_path / "packages" / name
        directory.mkdir(parents=True)
        (directory / "package.json").write_text(json.dumps({
            "name": package, "version": "1.0.0", "scripts": {"build": "node build.mjs"},
        }))
        (directory / "build.mjs").write_text(script)
    web = tmp_path / "packages/web"
    if existing_ui:
        (web / "dist").mkdir()
    monkeypatch.setenv("LOOPX_WORKBENCH_RELEASE_BUILD", "1")
    result = subprocess.run(["npm", "run", "build"], cwd=tmp_path, timeout=30)
    assert result.returncode != 0
    assert (tmp_path / "packages/daemon/attempted").is_file()
    assert (web / "finished").exists() == (sys.platform == "darwin" and not existing_ui)
    assert not (tmp_path / "packages/ext-loopx/ran").exists()
