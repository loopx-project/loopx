"""Rebuild and test a fixed split-wheel archive from its public source."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import zlib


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


def qualify(layout: dict, wheelhouse: Path, receipt: Path) -> None:
    hashes = confirm_wheelhouse(layout, wheelhouse)
    version = layout["version"]
    companions = set(layout["product"]) - {"loopx", "loopx-core"}
    research = layout["product"]["loopx-capability-research"]["file"]
    results = {}

    with tempfile.TemporaryDirectory(prefix="lx-peer-wheel-") as temp_path:
        root = Path(temp_path)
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

            def doctor(expected=0):
                response = cli("console", ["--format", "json", "doctor", "--installation-only", "--deep"], expected)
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
                    assert not any(row["installed"] for row in initial.get("companion_distributions", []))
                    version_out = cli("console", ["--format", "json", "version"]).stdout
                    assert version in version_out
                    rejected = cli("console", ["--format", "json", "preset", "list"], 2)
                    assert "standalone" in rejected.stderr.lower() or "split" in rejected.stderr.lower()
                    results[name] = {"deep_doctor": True, "legacy_route_exit": 2, "version_available": True}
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
                invoke([python, "-I", "-c",
                        "from loopx.control_plane.effect_runtime import restart_effect_runtime; "
                        "restart_effect_runtime(wait_for_exit=True)"])

    payload = {"ok": True, "source": layout["source"], "tree": layout["tree"], "windows_admin_context": "not_qualified",
               "platform": platform.platform(), "system": sys.platform, "machine": platform.machine(),
               "python": platform.python_version(), "node": subprocess.check_output(["node", "--version"], text=True).strip(),
               "wheel_sha256": hashes, "results": results}
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build", "replay", "qualify"])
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
    else:
        qualify(layout, input_dir, output)


if __name__ == "__main__":
    main()
