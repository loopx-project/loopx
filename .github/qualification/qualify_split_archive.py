"""Rebuild and test a fixed split-wheel archive from its public source."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import zlib


RETIRE_RUNTIMES = """
import json
from pathlib import Path
import sys
from loopx.control_plane.effect_runtime import _read_info, _runtime_dir, _stop_effect_runtime

namespace = _runtime_dir().resolve()
fixture_temp = Path(sys.argv[1]).resolve()
assert namespace.parent == fixture_temp, 'refusing to retire a runtime outside this fixture'
statuses = []
for locator in sorted(namespace.glob('runtime-*.json')):
    if locator.is_symlink():
        raise RuntimeError('unexpected runtime locator symlink')
    info = _read_info(locator, fingerprint=None)
    if info is None:
        continue
    assert locator.name == f"runtime-{info['fingerprint'][:16]}.json"
    result = _stop_effect_runtime(locator, info, timeout=20, wait_for_process_exit=True)
    status = {'fingerprint': info['fingerprint'][:16], 'status': result['status']}
    statuses.append(status)
    if result['status'] != 'stopped':
        raise RuntimeError(f'Fixture runtime retirement incomplete: {status}')
print(json.dumps(statuses))
"""


@contextmanager
def disposable_fixture(parent: Path):
    root = Path(tempfile.mkdtemp(prefix="lx-peer-wheel-", dir=parent)).resolve()
    try:
        yield root
    finally:
        deadline = time.monotonic() + 15
        while True:
            try:
                shutil.rmtree(root)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in {5, 32} or time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def emit(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=True), flush=True)


def checked(argv: list[str], directory: Path) -> None:
    subprocess.run(argv, cwd=directory, check=True, timeout=150)


def build(layout: dict, source: Path, output: Path) -> None:
    commit = subprocess.check_output(["git", "rev-parse", "HEAD", "HEAD^{tree}"], cwd=source, text=True)
    if commit.splitlines() != [layout["source"], layout["tree"]]:
        raise ValueError("The checked out product source does not match the archive")
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="lx-package-source-", dir=output.parent) as staging:
        staging_path = Path(staging)
        for name in layout["product"]:
            temporary = staging_path / name
            checked(
                [sys.executable, "packages/loopx-core/prepare.py", "--distribution", name, "--output", str(temporary)],
                source,
            )
            checked(["uv", "build", "--wheel", "--no-sources", "--out-dir", str(output), str(temporary)], source)
            shutil.rmtree(temporary)

    dependency_specs = [
        f"{name}=={entry['file'].split('-')[1]}" for name, entry in layout["dependencies"].items()
    ]
    checked(
        [sys.executable, "-m", "pip", "--disable-pip-version-check", "download",
         "--index-url", "https://pypi.org/simple", "--no-deps", "--only-binary=:all:",
         "--dest", str(output), *dependency_specs],
        source,
    )


def replay(layout: dict, input_dir: Path, wheelhouse: Path) -> None:
    wheelhouse.mkdir(parents=True, exist_ok=False)
    emit({"stage": "archive_replay", "zlib": zlib.ZLIB_RUNTIME_VERSION})
    for distribution, record in layout["product"].items():
        source = input_dir / record["file"]
        target = wheelhouse / record["file"]
        with ZipFile(source) as raw, ZipFile(target, "w") as rebuilt:
            expected_paths = {entry[0] for entry in record["entries"]}
            observed_paths = set(raw.namelist())
            if expected_paths != observed_paths or len(observed_paths) != len(raw.infolist()):
                raise ValueError(
                    f"{distribution} entries differ. Missing {sorted(expected_paths - observed_paths)[:15]}, "
                    f"added {sorted(observed_paths - expected_paths)[:15]}"
                )
            for path, timestamp, mode, payload_sha256 in record["entries"]:
                payload = raw.read(path)
                if digest(payload) != payload_sha256:
                    raise ValueError(f"{distribution} payload digest changed for {path}")
                member = ZipInfo(path, tuple(record["timestamps"][timestamp]))
                member.create_system = 3
                member.external_attr = mode
                member.compress_type = ZIP_DEFLATED
                rebuilt.writestr(member, payload)
        observed = digest(target.read_bytes())
        if observed != record["sha256"]:
            raise ValueError(f"{distribution} ZIP codec digest changed: {observed}")
        emit({"stage": "rebuilt_exact", "name": distribution, "sha256": observed})

    for record in layout["dependencies"].values():
        source = input_dir / record["file"]
        if digest(source.read_bytes()) != record["sha256"]:
            raise ValueError(f"Provider dependency bytes changed for {source.name}")
        shutil.copyfile(source, wheelhouse / source.name)


def confirm_wheelhouse(layout: dict, wheelhouse: Path) -> dict[str, str]:
    records = list(layout["product"].values()) + list(layout["dependencies"].values())
    expected = {r["file"]: r["sha256"] for r in records}
    actual = {p.name: digest(p.read_bytes()) for p in wheelhouse.glob("*.whl")}
    if expected != actual:
        raise ValueError("Installed inputs must match every archived SHA-256")
    return actual


def rebuild_core(layout: dict, source: Path, wheelhouse: Path) -> None:
    confirm_wheelhouse(layout, wheelhouse)
    commit, tree, parent = subprocess.check_output(
        ["git", "rev-parse", "HEAD", "HEAD^{tree}", "HEAD^"], cwd=source, text=True,
    ).splitlines()
    baseline = {key: layout[key] for key in ("source", "tree")}
    changed_sources = subprocess.check_output(["git", "diff", "--name-only", "HEAD^", "HEAD"],
                                              cwd=source, text=True).splitlines()
    if parent != baseline["source"] or set(changed_sources) != {
        "loopx/doctor.py", "tests/test_doctor_install_freshness.py",
    }:
        raise ValueError("The candidate must contain only the launcher fix on the archived source")
    core = layout["product"]["loopx-core"]
    installed_wheel = wheelhouse / core["file"]
    with tempfile.TemporaryDirectory(prefix="lx-core-candidate-", dir=wheelhouse.parent) as staging:
        staging_path = Path(staging)
        checked([sys.executable, "packages/loopx-core/prepare.py", "--output", str(staging_path / "source")], source)
        checked(["uv", "build", "--wheel", "--no-sources", "--out-dir", str(staging_path / "dist"),
                 str(staging_path / "source")], source)
        candidate = staging_path / "dist" / core["file"]
        with ZipFile(installed_wheel) as original, ZipFile(candidate) as rebuilt:
            names = original.namelist()
            if sorted(names) != sorted(rebuilt.namelist()):
                raise ValueError("The candidate Core and original Core contain different files")
            changed = sorted(name for name in names if original.read(name) != rebuilt.read(name))
            expected = ["loopx/doctor.py", f"loopx_core-{layout['version']}.dist-info/RECORD"]
            if changed != expected or rebuilt.read(changed[0]) != (source / changed[0]).read_bytes():
                raise ValueError(f"Unexpected changes in the candidate Core: {changed}")
        candidate.replace(installed_wheel)

    new_hash = digest(installed_wheel.read_bytes())
    layout["product"]["loopx-core"] = {"file": core["file"], "sha256": new_hash,
                                      "bytes": installed_wheel.stat().st_size}
    layout.update(source=commit, tree=tree, replacement={
        **baseline, "original_core_sha256": core["sha256"],
        "candidate_core_sha256": new_hash, "changed_core_members": changed,
    })
    emit({"stage": "candidate_core", "source": commit, "tree": tree,
          "replacement": layout["replacement"], "wheel_sha256": confirm_wheelhouse(layout, wheelhouse)})
    (wheelhouse / "layout.json").write_text(json.dumps(layout, separators=(",", ":")) + "\n", encoding="utf-8")


def qualify(layout: dict, wheelhouse: Path, receipt: Path) -> None:
    hashes = confirm_wheelhouse(layout, wheelhouse)
    version = layout["version"]
    companions = set(layout["product"]) - {"loopx", "loopx-core"}
    research = layout["product"]["loopx-capability-research"]["file"]
    results = {}
    retired = {}

    with disposable_fixture(receipt.parent) as root:
        for name in ("bare", "complete"):
            case = root / name
            case.mkdir()
            temp = case / "tmp"
            temp.mkdir()
            runtime = case / "runtime"
            runtime.mkdir()
            registry = case / "registry.json"
            registry.write_text(json.dumps({
                "schema_version": "0.1", "common_runtime_root": str(runtime), "goals": [],
            }) + "\n", encoding="utf-8")
            registry_bytes = registry.read_bytes()
            environment = {k: v for k, v in os.environ.items() if k not in (
                "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT",
            )}
            environment.update({"TMPDIR": str(temp), "TEMP": str(temp), "TMP": str(temp), "LOOPX_USAGE_PING": "0"})
            checked([sys.executable, "-I", "-m", "venv", str(case / "venv")], case)
            binaries = case / "venv" / ("Scripts" if os.name == "nt" else "bin")
            python = str(binaries / ("python.exe" if os.name == "nt" else "python"))
            launcher = str(binaries / ("loopx.exe" if os.name == "nt" else "loopx"))
            pip = [python, "-m", "pip", "--disable-pip-version-check"]
            offline = ["--no-index", "--only-binary=:all:", "--find-links", str(wheelhouse)]
            invocations = {"console": [launcher], "module": [python, "-I", "-m", "loopx.cli"]}

            def invoke(argv, expected=0):
                result = subprocess.run(argv, cwd=case, env=environment, capture_output=True, timeout=100,
                                        text=True, encoding="utf-8", errors="replace")
                if result.returncode != expected:
                    print(result.stdout[-2200:], flush=True)
                    print(result.stderr[-2200:], file=sys.stderr, flush=True)
                    raise RuntimeError(f"{name} {Path(argv[0]).name} exited {result.returncode}, expected {expected}")
                return result

            def cli(route, args, expected=0):
                return invoke([*invocations[route], "--registry", str(registry), *args], expected)

            def doctor(expected=0, route="console"):
                response = cli(route, ["--format", "json", "doctor", "--installation-only", "--deep"], expected)
                payload = json.loads(response.stdout)
                assert payload["ok"] == (expected == 0)
                return payload

            def complete_state():
                response = doctor()
                identity = response["service_runtime_identity"]
                assert identity["package_version"] == version and identity["package_fingerprint"].startswith("sha256:")
                ready = {
                    row["distribution"] for row in response["companion_distributions"]
                    if row["installed"] and row["ready"] and row["version"] == version
                }
                assert ready == companions
                preset_digests = set()
                for route in invocations:
                    result = cli(route, ["--format", "json", "preset", "list"])
                    assert result.stdout
                    presets = json.loads(result.stdout)
                    assert presets["ok"] and presets["schema_version"] == "loopx_beginner_preset_picker_v0"
                    assert len(presets["presets"]) == 5
                    preset_digests.add(digest(result.stdout.encode()))
                    assert "canary" in cli(route, ["canary", "--help"]).stdout
                assert len(preset_digests) == 1
                return {"fingerprint": identity["package_fingerprint"], "companions": sorted(ready),
                        "preset_sha256": preset_digests.pop(), "preset_count": 5}

            package_name = "loopx-core" if name == "bare" else "loopx"
            invoke([*pip, "install", *offline, f"{package_name}=={version}"])
            invoke([*pip, "check"])
            try:
                if name == "bare":
                    initial = doctor()
                    assert Path(initial["path"]["loopx"]).resolve() == Path(launcher).resolve()
                    assert not any(row["installed"] for row in initial.get("companion_distributions", []))
                    version_out = cli("console", ["--format", "json", "version"]).stdout
                    assert version in version_out
                    rejected = cli("console", ["--format", "json", "preset", "list"], 2)
                    assert "standalone" in rejected.stderr.lower() or "split" in rejected.stderr.lower()
                    copied = case / Path(launcher).name
                    shutil.copy2(launcher, copied)
                    invocations["copied"] = [str(copied)]
                    distribution = doctor(expected=1, route="copied")["release_candidate"]["distribution_command"]
                    assert distribution["ok"] is False and Path(distribution["command"]).resolve() == copied.resolve()
                    assert Path(launcher).resolve() in {Path(path).resolve() for path in distribution["recorded_commands"]}
                    results[name] = {"deep_doctor": True, "legacy_route_exit": 2, "version_available": True,
                                     "copied_launcher_refused": True}
                else:
                    initial = complete_state()
                    invoke([*pip, "uninstall", "-y", "loopx-capability-research"])
                    missing = doctor(expected=1)
                    [compat] = [row for row in missing["companion_distributions"] if row["distribution"] == "loopx-cli-compat"]
                    assert compat["ready"] is False and "loopx-capability-research" in json.dumps(compat)
                    for route in invocations:
                        cli(route, ["canary", "--help"], 2)
                        assert version in cli(route, ["--format", "json", "version"]).stdout
                    invoke([*pip, "install", *offline, str(wheelhouse / research)])
                    invoke([*pip, "check"])
                    restored = complete_state()
                    assert restored == initial
                    results[name] = {"installed": initial, "restored": restored,
                                     "missing_research_refusal_both_entrypoints": 2}
                assert registry.read_bytes() == registry_bytes
                results[name]["registry_unchanged"] = True
                emit({"stage": "installed", "name": name, "results": results[name]})
            finally:
                retired[name] = json.loads(invoke([python, "-I", "-c", RETIRE_RUNTIMES, str(temp)]).stdout)
                emit({"stage": "runtime_shutdown", "name": name, "retired": retired[name]})

    payload = {"ok": True, "source": layout["source"], "tree": layout["tree"], "windows_admin_context": "not_qualified",
               "platform": platform.platform(), "system": sys.platform, "machine": platform.machine(),
               "python": platform.python_version(), "node": subprocess.check_output(["node", "--version"], text=True).strip(),
               "wheel_sha256": hashes, "results": results, "replacement": layout.get("replacement"),
               "isolated_fixture_cleanup": {"removed": not root.exists(), "retired": retired}}
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build", "replay", "rebuild-core", "qualify"])
    parser.add_argument("layout", type=Path)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    layout_path = args.layout.resolve()
    layout = json.loads(layout_path.read_text(encoding="utf-8"))
    input_dir = args.input.resolve()
    output = args.output.resolve()
    if args.command == "build":
        build(layout, input_dir, output)
    elif args.command == "replay":
        replay(layout, input_dir, output)
        shutil.copyfile(layout_path, output / "layout.json")
    elif args.command == "rebuild-core":
        rebuild_core(layout, input_dir, output)
    else:
        qualify(layout, input_dir, output)


if __name__ == "__main__":
    main()
