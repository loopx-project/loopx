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
        for name in ("package.json", "package-lock.json"):
            assert (dest / name).read_bytes() == (source / name).read_bytes()
        return dest, message

    first, output = stage("first")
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
