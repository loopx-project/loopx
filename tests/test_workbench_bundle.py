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


@pytest.mark.skipif(not shutil.which("npm"), reason="requires npm workspaces")
def test_daemon_vendors_repo_shared_ts_without_external_symlinks_and_tracks_digest(tmp_path):
    repo_source = SCRIPT.parents[1]
    ts_pkg = repo_source / "apps/workbench/node_modules/typescript"
    if not ts_pkg.is_dir():
        ts_pkg = repo_source / "node_modules/typescript"
    if not ts_pkg.is_dir():
        pytest.skip("typescript package is not installed in local node_modules")

    repo = tmp_path / "repo"
    lark_src = repo / "packages/loopx-lark/src"
    lark_src.mkdir(parents=True)
    (lark_src / "identities.ts").write_text("export const LARK_TAG = 'v1';\n", encoding="utf-8")
    (lark_src / "card-kit.ts").write_text(
        "import { LARK_TAG } from './identities.ts';\n"
        "export function cardTitle(name: string): string {\n"
        "  return `${LARK_TAG}:${name}`;\n"
        "}\n",
        encoding="utf-8",
    )
    vendor_src = lark_src / "vendor/agent-lark-ui"
    vendor_src.mkdir(parents=True)
    vendor_files = {
        "hitl-card.mjs": "export const buttonLayout = () => 'vertical';\n",
        "index.d.mts": "export declare const buttonLayout: () => string;\n",
        "index.mjs": "export const buttonLayout = () => 'vertical';\n",
        "package.json": '{"name":"agent-lark-ui","type":"module"}\n',
        "table-card.mjs": "export const renderTable = () => [];\n",
    }
    for name, content in vendor_files.items():
        (vendor_src / name).write_text(content, encoding="utf-8")

    app = repo / "apps/workbench"
    daemon = app / "packages/daemon"
    web = app / "packages/web"
    (daemon / "scripts").mkdir(parents=True)
    (daemon / "src").mkdir(parents=True)
    (app / "scripts").mkdir(parents=True)
    web.mkdir(parents=True)

    shutil.copy2(repo_source / "apps/workbench/scripts/build-workspaces.mjs", app / "scripts/build-workspaces.mjs")
    shutil.copy2(
        repo_source / "apps/workbench/packages/daemon/scripts/build-daemon.mjs",
        daemon / "scripts/build-daemon.mjs",
    )
    tsconfig = json.loads((repo_source / "apps/workbench/packages/daemon/tsconfig.json").read_text(encoding="utf-8"))
    tsconfig["compilerOptions"]["types"] = []
    (daemon / "tsconfig.json").write_text(json.dumps(tsconfig, indent=2), encoding="utf-8")
    (app / "package.json").write_text(json.dumps({
        "name": "fixture-workbench",
        "private": True,
        "workspaces": ["packages/*"],
        "scripts": {"build": "node scripts/build-workspaces.mjs"},
    }), encoding="utf-8")
    (daemon / "package.json").write_text(json.dumps({
        "name": "@loopx/workbench-daemon",
        "version": "1.0.0",
        "type": "module",
        "scripts": {"build": "node scripts/build-daemon.mjs"},
    }), encoding="utf-8")
    (daemon / "src/index.ts").write_text(
        "import { cardTitle } from '@loopx/lark/card-kit';\n"
        "console.log(cardTitle('ready'));\n",
        encoding="utf-8",
    )
    (web / "package.json").write_text(json.dumps({
        "name": "@loopx/workbench-web",
        "version": "1.0.0",
        "type": "module",
        "scripts": {"build": "node build.mjs"},
    }), encoding="utf-8")
    (repo / "loopx_shared.ts").write_text("export const WEB_SHARED = 1;\n", encoding="utf-8")
    (web / "build.mjs").write_text(
        "import { mkdirSync, writeFileSync } from 'node:fs';\n"
        "mkdirSync('dist', { recursive: true });\n"
        "writeFileSync('dist/index.html', 'ok');\n"
        "writeFileSync('../../node_modules/.loopx-web-only-inputs.json', JSON.stringify(['loopx_shared.ts']));\n"
        "writeFileSync('../../node_modules/.loopx-web-inputs.json', JSON.stringify(['loopx_shared.ts']));\n",
        encoding="utf-8",
    )
    shutil.copytree(ts_pkg, app / "node_modules/typescript")

    env = {**subprocess.os.environ, "LOOPX_WORKBENCH_RELEASE_BUILD": "1"}
    subprocess.run(["npm", "run", "build"], cwd=app, env=env, check=True, timeout=30)

    assert not (app / "node_modules/.loopx-daemon-inputs.json").exists()
    assert not (app / "node_modules/.loopx-web-only-inputs.json").exists()
    recorded = json.loads((app / "node_modules/.loopx-web-inputs.json").read_text(encoding="utf-8"))
    assert recorded == sorted([
        "loopx_shared.ts",
        "packages/loopx-lark/src/card-kit.ts",
        "packages/loopx-lark/src/identities.ts",
        *(f"packages/loopx-lark/src/vendor/agent-lark-ui/{name}" for name in vendor_files),
    ])
    for destination in (
        daemon / "dist/_repo_shared/packages/loopx-lark/src/vendor/agent-lark-ui",
        daemon / "dist/vendor/agent-lark-ui",
    ):
        for name in vendor_files:
            assert (destination / name).read_bytes() == (vendor_src / name).read_bytes()
    # Verify no external symlink escaped apps/workbench and shared_source_digest covers daemon + web inputs.
    assert workbench_bundle.output_digest(app)
    digest_v1 = workbench_bundle.shared_source_digest(app, app)
    (lark_src / "identities.ts").write_text("export const LARK_TAG = 'v2';\n", encoding="utf-8")
    digest_v2 = workbench_bundle.shared_source_digest(app, app)
    assert digest_v1 != digest_v2
    (vendor_src / "index.mjs").write_text("export const buttonLayout = () => 'horizontal';\n", encoding="utf-8")
    digest_vendor = workbench_bundle.shared_source_digest(app, app)
    assert digest_vendor != digest_v2

    # Remove packages/loopx-lark completely to prove compiled daemon dist/ is self-contained at runtime.
    shutil.rmtree(repo / "packages/loopx-lark")
    run_out = subprocess.check_output(["node", str(daemon / "dist/index.js")], cwd=daemon, text=True, timeout=15)
    assert run_out.strip() == "v1:ready"
