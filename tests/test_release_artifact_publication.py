"""Publication may resume, but must never replace already published bytes."""

import hashlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from loopx.cli_commands.update_artifact import (
    PUBLIC_DEFAULT_CONTRACT,
    QUALIFIED_DEFAULT_CONTRACT_FIELD,
    RUNTIME_ARTIFACT_SCHEMA_VERSION,
)

SPEC = importlib.util.spec_from_file_location(
    "publication_artifacts", Path(__file__).parents[1] / "scripts/release_artifacts.py"
)
assert SPEC and SPEC.loader
owner = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = owner
SPEC.loader.exec_module(owner)


@pytest.mark.parametrize("isolated", [False, True])
@pytest.mark.parametrize("metadata", ["valid", "mismatch", "malformed"])
def test_colocated_artifact_cli_never_initializes_the_candidate(tmp_path, isolated, metadata):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "loopx/control_plane/testing").mkdir(parents=True)
    shutil.copyfile(
        root / "loopx/control_plane/testing/release_metadata.py",
        tmp_path / "loopx/control_plane/testing/release_metadata.py",
    )
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts/release_artifacts.py"
    shutil.copyfile(root / "scripts/release_artifacts.py", script)
    sentinel = tmp_path / "loopx/initialized"
    (tmp_path / "loopx/__init__.py").write_text(
        '__version__: str = "1.2.3"\nfrom pathlib import Path\n'
        'Path(__file__).with_name("initialized").write_text("executed")\n'
        'raise RuntimeError("candidate package executed")\n', encoding="utf-8")
    version = "9.9.9" if metadata == "mismatch" else "1.2.3"
    project = f'[project]\nname = "loopx"\nversion = "{version}"\n'
    if metadata == "malformed":
        project = "[project\n"
    (tmp_path / "pyproject.toml").write_text(project, encoding="utf-8")
    result = subprocess.run([sys.executable, *(["-I", "-S"] if isolated else []),
                             str(script), "expected-tag"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=30)
    assert not sentinel.exists(), (result.stdout, result.stderr)
    assert result.returncode == (0 if metadata == "valid" else 2), result.stderr
    if metadata == "valid":
        assert result.stdout.strip() == "v1.2.3"
    else:
        assert result.stderr and "Traceback" not in result.stderr
        if metadata == "mismatch":
            assert "version mismatch" in result.stderr


SPLIT_VERSION = "1.2.3rc1"
SPLIT_PACKAGES = (
    "loopx", "loopx-core", "loopx-workspace",
    "loopx-capability-agent-turn-recall", "loopx-capability-benchmark-toolkit",
    "loopx-capability-content-ops", "loopx-capability-issue-fix", "loopx-capability-material-lifecycle",
    "loopx-capability-pull-request-review", "loopx-capability-research",
)
SPLIT_PINS = tuple(f"{name}=={SPLIT_VERSION}" for name in SPLIT_PACKAGES[1:])


def _write_split_artifact(
    path, name, *, pins=(), version=SPLIT_VERSION, archive_version=SPLIT_VERSION, dynamic=(), metadata_version="2.4",
    requires_python=(),
):
    prefix = f"{name.replace('-', '_')}-{archive_version}"
    headers = [
        f"Metadata-Version: {metadata_version}", f"Name: {name}", f"Version: {version}",
        *(f"Requires-Dist: {pin}" for pin in pins), *(f"Dynamic: {field}" for field in dynamic),
        *(f"Requires-Python: {value}" for value in requires_python),
    ]
    payload = ("\n".join(headers) + "\n\n").encode()
    if path.suffix == ".whl":
        with ZipFile(path, "w") as archive:
            archive.writestr(f"{prefix}.dist-info/METADATA", payload)
    else:
        with tarfile.open(path, "w:gz") as archive:
            member = tarfile.TarInfo(f"{prefix}/PKG-INFO")
            member.size = len(payload)
            member.mtime = 1_700_000_090
            archive.addfile(member, io.BytesIO(payload))


@pytest.fixture
def split_artifacts(tmp_path):
    project = tmp_path / "project"
    (project / "loopx").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        '[project]\nname = "loopx"\nversion = "1.2.3rc1"\n', encoding="utf-8",
    )
    (project / "loopx/__init__.py").write_text('__version__ = "1.2.3rc1"\n', encoding="utf-8")
    packages = tmp_path / "packages"
    packages.mkdir()
    for name in SPLIT_PACKAGES:
        prefix = f"{name.replace('-', '_')}-{SPLIT_VERSION}"
        for filename in (f"{prefix}-py3-none-any.whl", f"{prefix}.tar.gz"):
            _write_split_artifact(packages / filename, name, pins=SPLIT_PINS if name == "loopx" else ())

    def command(operation, *args, split=True):
        return subprocess.run(
            [sys.executable, "-I", "-S", str(SPEC.origin), "--project-root", str(project), operation,
             *(["--split"] if split else []), "--dist-dir", str(packages), *map(str, args)],
            capture_output=True, text=True, timeout=30, check=False,
        )

    return packages, tmp_path / "SHA256SUMS", command


@pytest.mark.parametrize("with_capabilities", [True, False])
def test_split_artifacts_normalize_and_verify_the_declared_inventory(split_artifacts, with_capabilities):
    packages, checksums, command = split_artifacts
    if not with_capabilities:
        for artifact in packages.glob("loopx_capability_*"):
            artifact.unlink()
        for artifact in packages.glob(f"loopx-{SPLIT_VERSION}*"):
            _write_split_artifact(artifact, "loopx", pins=SPLIT_PINS[:2])
    source_metadata = {}
    for sdist in packages.glob("*.tar.gz"):
        with tarfile.open(sdist, "r:gz") as archive:
            source_metadata[sdist] = archive.extractfile(archive.getmembers()[0]).read()
    default = command("write-checksums", "--output", checksums, split=False)
    assert default.returncode == 2 and "unexpected files" in default.stderr
    normalize = command("normalize-sdist", "--source-date-epoch", 1_700_000_000)
    assert normalize.returncode == 0, normalize.stderr
    for sdist in packages.glob("*.tar.gz"):
        with tarfile.open(sdist, "r:gz") as archive:
            (member,) = archive.getmembers()
            assert member.mtime == 1_700_000_000
            assert archive.extractfile(member).read() == source_metadata[sdist]

    written = command("write-checksums", "--output", checksums)
    assert written.returncode == 0, written.stderr
    paths = sorted(packages.iterdir())
    assert len(paths) == (len(SPLIT_PACKAGES) * 2 if with_capabilities else 6)
    assert checksums.read_text(encoding="ascii").splitlines() == [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}" for path in paths
    ]
    verify = command("verify-checksums", "--checksum-file", checksums)
    assert verify.returncode == 0, verify.stderr

    with ZipFile(packages / "loopx_workspace-1.2.3rc1-py3-none-any.whl", "a") as archive:
        archive.writestr("loopx/workspace_fixture.txt", b"changed")
    changed = command("verify-checksums", "--checksum-file", checksums)
    assert changed.returncode == 2 and "does not match release distributions" in changed.stderr


def _write_core_runtime_extra(packages, optional):
    for artifact in packages.glob("loopx_core-*"):
        _write_split_artifact(artifact, "loopx-core", pins=(f'{optional}=={SPLIT_VERSION}; extra == "runtime"',))
    for suffix in ("-py3-none-any.whl", ".tar.gz"):
        _write_split_artifact(packages / f"{optional.replace('-', '_')}-{SPLIT_VERSION}{suffix}", optional)


def _meta_install_report(packages):
    entries = []
    for wheel in sorted(packages.glob("*.whl")):
        name = wheel.name.split("-", 1)[0].replace("_", "-")
        entries.append({"metadata": {"name": name, "version": SPLIT_VERSION},
                        "requested": name == "loopx",
                        "download_info": {"archive_info": {"hashes": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}}}})
    return {"version": "1", "install": entries}


@pytest.fixture
def split_install_report(split_artifacts):
    return _verified_meta_install(split_artifacts, "loopx-optional-helper")


def _verified_meta_install(split_artifacts, optional):
    packages, checksums, command = split_artifacts
    _write_core_runtime_extra(packages, optional)
    assert command("write-checksums", "--output", checksums).returncode == 0
    report = _meta_install_report(packages)
    report_path = packages.parent / "install.json"

    def check():
        report_path.write_text(json.dumps(report))
        return command("verify-split-install", "--checksum-file", checksums, "--report", report_path, split=False)

    return packages, report, check


@pytest.mark.parametrize("selected_optional", [False, True])
def test_split_install_requires_meta_dependencies_not_every_artifact(split_install_report, selected_optional):
    _, report, check = split_install_report
    if not selected_optional:
        report["install"] = [e for e in report["install"] if e["metadata"]["name"] != "loopx-optional-helper"]
    report["install"].append({"metadata": {"name": "packaging", "version": "26.0"}, "requested": False})
    result = check()
    assert result.returncode == 0, result.stderr


def test_meta_install_must_omit_even_a_verified_node_runtime(split_artifacts):
    _, checksums, command = split_artifacts
    _, report, check = _verified_meta_install(split_artifacts, "loopx-node-runtime")
    assert command("verify-checksums", "--checksum-file", checksums).returncode == 0
    rejected = check()
    assert rejected.returncode == 2 and "loopx-node-runtime" in rejected.stderr
    report["install"] = [e for e in report["install"] if e["metadata"]["name"] != "loopx-node-runtime"]
    accepted = check()
    assert accepted.returncode == 0, accepted.stderr


@pytest.mark.parametrize("extension", ["*.whl", "*.tar.gz", "*"])
def test_meta_node_runtime_pin_fails_before_any_writes(split_artifacts, extension):
    packages, checksums, command = split_artifacts
    _write_core_runtime_extra(packages, "loopx-node-runtime")
    for artifact in packages.glob(f"loopx-{extension}"):
        _write_split_artifact(artifact, "loopx", pins=(*SPLIT_PINS, f"LoopX_Node.Runtime=={SPLIT_VERSION}"))
    checksums.write_text(owner.render_manifest(tuple(sorted(packages.iterdir()))), encoding="ascii")
    report = packages.parent / "install.json"
    report.write_text(json.dumps(_meta_install_report(packages)))
    output = packages.parent / "new-checksums"
    before = {p: p.read_bytes() for p in (*packages.iterdir(), checksums, report)}
    for operation, args in (
        ("normalize-sdist", ("--source-date-epoch", 1_700_000_000)),
        ("write-checksums", ("--output", output)),
        ("verify-checksums", ("--checksum-file", checksums)),
        ("verify-split-install", ("--checksum-file", checksums, "--report", report)),
    ):
        result = command(operation, *args, split=operation != "verify-split-install")
        assert result.returncode == 2 and "metapackage must omit loopx-node-runtime" in result.stderr, result.stderr
        assert not output.exists()
        assert {p: p.read_bytes() for p in (*packages.iterdir(), checksums, report)} == before


@pytest.mark.parametrize(("name", "requirement"), [
    ("loopx-core", f"loopx-node-runtime=={SPLIT_VERSION}"),
    ("loopx-core", f'loopx-node-runtime=={SPLIT_VERSION}; extra == "standard"'),
    ("loopx-core", f'loopx-node-runtime=={SPLIT_VERSION}; extra == "runtime" or sys_platform == "win32"'),
    ("loopx-core", 'loopx-node-runtime==1.2.2; extra == "runtime"'),
    ("loopx-workspace", f"loopx-node-runtime=={SPLIT_VERSION}"),
    ("loopx-workspace", f'loopx-node-runtime=={SPLIT_VERSION}; extra == "runtime"'),
])
def test_only_core_runtime_extra_can_pin_node_runtime(split_artifacts, name, requirement):
    packages, checksums, command = split_artifacts
    _write_core_runtime_extra(packages, "loopx-node-runtime")
    for artifact in packages.glob(name.replace("-", "_") + "-*"):
        _write_split_artifact(artifact, name, pins=(requirement,))
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2 and "loopx-core[runtime]" in result.stderr, result.stderr
    assert not checksums.exists()


@pytest.mark.parametrize("corruption", ["missing_required", "wrong_hash", "wrong_version", "unverified_loopx",
                                           "duplicate", "extra_requested", "no_root_request", "old_report",
                                           "bad_entry", "damaged_artifact", "forged_meta_dependencies"])
def test_split_install_report_refuses_invalid_origin_or_missing_required(split_install_report, corruption):
    packages, report, check = split_install_report
    target = next(e for e in report["install"] if e["metadata"]["name"] == "loopx-core")
    if corruption == "missing_required":
        report["install"].remove(target)
    elif corruption == "wrong_hash":
        target["download_info"]["archive_info"]["hashes"]["sha256"] = "0" * 64
    elif corruption == "wrong_version":
        target["metadata"]["version"] = "1.2.2"
    elif corruption == "unverified_loopx":
        report["install"].append({"metadata": {"name": "LoopX_Unverified", "version": SPLIT_VERSION}, "requested": False})
    elif corruption == "duplicate":
        report["install"].append(target)
    elif corruption == "extra_requested":
        target["requested"] = True
    elif corruption == "no_root_request":
        for entry in report["install"]:
            entry["requested"] = False
    elif corruption == "old_report":
        report["version"] = "0"
    elif corruption == "bad_entry":
        report["install"].append(None)
    elif corruption == "damaged_artifact":
        with ZipFile(packages / f"loopx_core-{SPLIT_VERSION}-py3-none-any.whl", "a") as archive:
            archive.writestr("changed.txt", "changed")
    elif corruption == "forged_meta_dependencies":
        report["install"].remove(target)
        next(e for e in report["install"] if e["metadata"]["name"] == "loopx")["metadata"]["requires_dist"] = []
    before = {p.name: p.read_bytes() for p in packages.iterdir()}
    result = check()
    assert result.returncode == 2, result.stderr
    assert "release artifact error:" in result.stderr and "Traceback" not in result.stderr
    assert {p.name: p.read_bytes() for p in packages.iterdir()} == before


@pytest.mark.parametrize(
    "corruption",
    [None, "missing_runtime", "wrong_hash", "wrong_root", "extra_root", "workspace", "missing_extras", "wrong_extras"],
)
def test_core_runtime_install_binds_the_selected_companion(split_artifacts, corruption):
    packages, checksums, command = split_artifacts
    _write_core_runtime_extra(packages, "loopx-node-runtime")
    assert command("write-checksums", "--output", checksums).returncode == 0
    entries = []
    for name in ("loopx-core", "loopx-node-runtime", *(["loopx-workspace"] if corruption == "workspace" else [])):
        wheel = packages / f"{name.replace('-', '_')}-{SPLIT_VERSION}-py3-none-any.whl"
        entry = {"metadata": {"name": name, "version": SPLIT_VERSION},
                 "requested": name == "loopx-core",
                 "download_info": {"archive_info": {"hashes": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}}}}
        if name == "loopx-core":
            entry["requested_extras"] = ["runtime"]
        entries.append(entry)
    if corruption == "missing_runtime":
        entries.pop()
    elif corruption == "wrong_hash":
        entries[1]["download_info"]["archive_info"]["hashes"]["sha256"] = "0" * 64
    elif corruption == "wrong_root":
        entries[0]["requested"], entries[1]["requested"] = False, True
    elif corruption == "extra_root":
        entries[1]["requested"] = True
    elif corruption == "missing_extras":
        entries[0].pop("requested_extras")
    elif corruption == "wrong_extras":
        entries[0]["requested_extras"] = ["standard"]
    report = packages.parent / "runtime-install.json"
    report.write_text(json.dumps({"version": "1", "install": entries}))
    result = command("verify-split-install", "--core-runtime", "--checksum-file", checksums, "--report", report, split=False)
    assert result.returncode == (2 if corruption else 0), result.stderr
    if corruption in {"missing_extras", "wrong_extras"}:
        assert "loopx-core[runtime]" in result.stderr


@pytest.mark.parametrize("extension", ["*.whl", "*.tar.gz"])
@pytest.mark.parametrize("requirement", ["loopx-core==1.2.2", 'loopx_core==1.2.2; extra == "standard"'])
def test_split_artifacts_refuse_conflicting_companion_pins(split_artifacts, extension, requirement):
    packages, checksums, command = split_artifacts
    artifact, = packages.glob(f"loopx_workspace-{extension}")
    _write_split_artifact(artifact, "loopx-workspace", pins=(requirement,))

    result = command("write-checksums", "--output", checksums)

    assert result.returncode == 2, result.stderr
    assert f"split dependency must pin loopx-core=={SPLIT_VERSION} in {artifact.name}" in result.stderr
    assert not checksums.exists()


@pytest.mark.parametrize(
    ("metadata_version", "dynamic", "pins"),
    [
        ("2.4", ("Requires-Dist",), ()),
        ("2.4", ("Description", "requires-dist"), (f"loopx-core=={SPLIT_VERSION}",)),
        ("2.4", ("Description", "requires-python"), ()),
        ("2.1", (), (f"loopx-core=={SPLIT_VERSION}",)),
    ],
)
def test_split_companion_sdists_must_declare_static_dependencies(split_artifacts, metadata_version, dynamic, pins):
    packages, checksums, command = split_artifacts
    artifact = packages / f"loopx_workspace-{SPLIT_VERSION}.tar.gz"
    _write_split_artifact(artifact, "loopx-workspace", pins=pins, dynamic=dynamic, metadata_version=metadata_version)

    result = command("normalize-sdist", "--source-date-epoch", 1_700_000_000)
    assert result.returncode == 2, result.stderr
    assert "split sdist must declare static dependencies" in result.stderr
    assert artifact.name in result.stderr
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2, result.stderr
    assert "split sdist must declare static dependencies" in result.stderr
    assert not checksums.exists()


def test_split_artifacts_allow_same_release_pins_with_extras_and_markers(split_artifacts):
    packages, checksums, command = split_artifacts
    pins = (
        f'loopx_core[standard] (== {SPLIT_VERSION}); python_version >= "3.11"',
        'tzdata; sys_platform == "win32"',
    )
    for artifact in packages.glob("loopx_workspace-*"):
        dynamic = ("Description",) if artifact.suffix != ".whl" else ()
        _write_split_artifact(artifact, "loopx-workspace", pins=pins, dynamic=dynamic)

    result = command("write-checksums", "--output", checksums)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", ["loopx", "loopx-core"])
@pytest.mark.parametrize("operation", ["normalize-sdist", "write-checksums", "verify-checksums"])
@pytest.mark.parametrize("requires_python", [(), (">=99",), (">=3.11", ">=99")])
def test_split_python_support_cannot_change_between_builds(split_artifacts, name, operation, requires_python):
    packages, checksums, command = split_artifacts
    prefix = f"{name.replace('-', '_')}-{SPLIT_VERSION}"
    pins = SPLIT_PINS if name == "loopx" else ()
    source = packages / f"{prefix}.tar.gz"
    wheel = packages / f"{prefix}-py3-none-any.whl"
    _write_split_artifact(source, name, pins=pins, requires_python=(">=3.11",))
    _write_split_artifact(wheel, name, pins=pins, requires_python=requires_python)
    # Even a freshly recomputed hash manifest cannot qualify different interpreter requirements.
    checksums.write_text(owner.render_manifest(tuple(packages.iterdir())), encoding="ascii")
    before = {path: path.read_bytes() for path in [*packages.iterdir(), checksums]}
    args = {
        "normalize-sdist": ["--source-date-epoch", "1700000000"],
        "write-checksums": ["--output", checksums],
        "verify-checksums": ["--checksum-file", checksums],
    }
    result = command(operation, *args[operation])
    assert result.returncode == 2, result.stderr
    assert "Requires-Python" in result.stderr and wheel.name in result.stderr
    assert {path: path.read_bytes() for path in before} == before


def test_split_python_support_checks_every_platform_without_using_host_version(split_artifacts):
    packages, checksums, command = split_artifacts
    prefix = f"loopx_core-{SPLIT_VERSION}"
    source = packages / f"{prefix}.tar.gz"
    wheel = packages / f"{prefix}-py3-none-any.whl"
    # A consistent future requirement is valid metadata even on this older verifier host.
    for artifact in (source, wheel):
        _write_split_artifact(artifact, "loopx-core", requires_python=(">=99",), dynamic=("Description",))
    windows = packages / f"{prefix}-py3-none-win_amd64.whl"
    _write_split_artifact(windows, "loopx-core", requires_python=(">=99",))
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 0, result.stderr
    _write_split_artifact(windows, "loopx-core", requires_python=(">=3.11",))
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2, result.stderr
    assert "Requires-Python differs" in result.stderr and windows.name in result.stderr


@pytest.mark.parametrize(
    ("companion", "changed"),
    [
        ("loopx-capability-issue-fix", ()),
        ("loopx-optional-helper", ('loopx_optional_helper==1.2.2; extra == "standard"',)),
    ],
)
def test_split_platform_wheels_match_static_release_pins(split_artifacts, companion, changed):
    packages, checksums, command = split_artifacts
    prefix = f"loopx_core-{SPLIT_VERSION}"
    source = packages / f"{prefix}.tar.gz"
    wheel = packages / f"{prefix}-py3-none-any.whl"
    wheel.unlink()
    pin = f'{companion}=={SPLIT_VERSION}; extra == "standard"'
    _write_split_artifact(source, "loopx-core", pins=(pin,))
    for platform in ("macosx_11_0_arm64", "win_amd64"):
        variant = packages / f"{prefix}-py3-none-{platform}.whl"
        _write_split_artifact(variant, "loopx-core", pins=(pin.replace("-", "_"),))

    if companion == "loopx-optional-helper":
        for suffix in ("-py3-none-any.whl", ".tar.gz"):
            _write_split_artifact(packages / f"loopx_optional_helper-{SPLIT_VERSION}{suffix}", companion)

    matching = command("write-checksums", "--output", checksums)
    assert matching.returncode == 0, matching.stderr
    original = checksums.read_bytes()
    _write_split_artifact(variant, "loopx-core", pins=changed)
    mismatch = command("write-checksums", "--output", checksums)
    assert mismatch.returncode == 2, mismatch.stderr
    assert variant.name in mismatch.stderr and companion in mismatch.stderr
    assert checksums.read_bytes() == original


@pytest.mark.parametrize("operation", ["normalize-sdist", "write-checksums", "verify-checksums"])
def test_split_optional_release_pin_requires_its_artifacts_before_writes(split_artifacts, operation):
    packages, checksums, command = split_artifacts
    pin = f'loopx_optional_helper=={SPLIT_VERSION}; extra == "runtime" and sys_platform == "win32"'
    for artifact in packages.glob("loopx_core-*"):
        _write_split_artifact(artifact, "loopx-core", pins=(pin,))
    original = {path.name: path.read_bytes() for path in packages.iterdir()}
    checksums.write_text("prior manifest\n")
    arguments = {
        "normalize-sdist": ["--source-date-epoch", "1700000000"],
        "write-checksums": ["--output", checksums],
        "verify-checksums": ["--checksum-file", checksums],
    }
    result = command(operation, *arguments[operation])
    assert result.returncode == 2, result.stderr
    assert "expected at least one wheel and one sdist for loopx-optional-helper" in result.stderr
    assert {path.name: path.read_bytes() for path in packages.iterdir()} == original
    assert checksums.read_text() == "prior manifest\n"


@pytest.mark.parametrize("referrer", ["loopx-capability-research", "loopx-workspace"])
def test_split_optional_pin_conflict_is_independent_of_inventory_order(split_artifacts, referrer):
    packages, checksums, command = split_artifacts
    for artifact in packages.glob("loopx_core-*"):
        _write_split_artifact(artifact, "loopx-core", pins=(
            f'loopx-optional-helper=={SPLIT_VERSION}; extra == "runtime"',))
    for artifact in packages.glob(referrer.replace("-", "_") + "-*"):
        _write_split_artifact(artifact, referrer, pins=('loopx-optional-helper==1.2.2',))
    for suffix in ("-py3-none-any.whl", ".tar.gz"):
        _write_split_artifact(packages / f"loopx_optional_helper-{SPLIT_VERSION}{suffix}", "loopx-optional-helper")
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2, result.stderr
    assert f"split dependency must pin loopx-optional-helper=={SPLIT_VERSION}" in result.stderr
    assert not checksums.exists()


def test_split_optional_inventory_follows_transitive_pins_and_cycles(split_artifacts):
    packages, checksums, command = split_artifacts
    pin = f'loopx-optional-helper=={SPLIT_VERSION}; extra == "runtime"'
    for artifact in packages.glob("loopx_core-*"):
        _write_split_artifact(artifact, "loopx-core", pins=(pin,))
    for name, pins in (
        ("loopx-optional-helper", (f'loopx-runtime-data=={SPLIT_VERSION}; sys_platform == "win32"',)),
        ("loopx-runtime-data", (f"loopx-core=={SPLIT_VERSION}",)),
    ):
        prefix = f"{name.replace('-', '_')}-{SPLIT_VERSION}"
        for suffix in ("-py3-none-any.whl", ".tar.gz"):
            _write_split_artifact(packages / f"{prefix}{suffix}", name, pins=pins)
    # Inventory includes all static release pins without evaluating runner markers
    # or rewriting the metapackage's mandatory dependencies.
    meta = {p.name: p.read_bytes() for p in packages.glob(f"loopx-{SPLIT_VERSION}*")}
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 0, result.stderr
    assert len(checksums.read_text().splitlines()) == len(SPLIT_PACKAGES) * 2 + 4
    assert {p.name: p.read_bytes() for p in packages.glob(f"loopx-{SPLIT_VERSION}*")} == meta
    assert command("verify-checksums", "--checksum-file", checksums).returncode == 0
    # Optional members retain the ordinary wheel/sdist static-metadata checks.
    helper = packages / f"loopx_optional_helper-{SPLIT_VERSION}-py3-none-any.whl"
    _write_split_artifact(helper, "loopx-optional-helper", pins=())
    rejected = command("write-checksums", "--output", checksums)
    assert rejected.returncode == 2
    assert "split release pins differ" in rejected.stderr
    assert "loopx-runtime-data" in rejected.stderr


@pytest.mark.parametrize("operation", ["normalize-sdist", "write-checksums", "verify-checksums"])
@pytest.mark.parametrize(("source", "changed"), [
    ('loopx-workspace=={version}; extra == "standard"', ('loopx-workspace=={version}',)),
    ('loopx-workspace=={version}; sys_platform == "win32"',
     ('loopx-workspace=={version}; sys_platform == "darwin"',)),
    ('loopx-workspace[alpha]=={version}', ('loopx-workspace[beta]=={version}',)),
    ('loopx-workspace=={version}; extra == "standard"',
     ('loopx-workspace=={version}; extra == "standard"', 'loopx-workspace=={version}')),
])
def test_split_artifacts_refuse_changed_dependency_selection(split_artifacts, operation, source, changed):
    packages, checksums, command = split_artifacts
    prefix = f"loopx_core-{SPLIT_VERSION}"
    wheel = packages / f"{prefix}-py3-none-any.whl"
    pin = source.format(version=SPLIT_VERSION)
    for artifact in (wheel, packages / f"{prefix}.tar.gz"):
        _write_split_artifact(artifact, "loopx-core", pins=(pin,))
    assert command("write-checksums", "--output", checksums).returncode == 0
    _write_split_artifact(wheel, "loopx-core", pins=tuple(p.format(version=SPLIT_VERSION) for p in changed))
    before = {p: p.read_bytes() for p in (*packages.iterdir(), checksums)}
    arguments = {
        "normalize-sdist": ("--source-date-epoch", 1_700_000_000),
        "write-checksums": ("--output", checksums),
        "verify-checksums": ("--checksum-file", checksums),
    }

    rejected = command(operation, *arguments[operation])

    assert rejected.returncode == 2, rejected.stderr
    assert "split release pins differ" in rejected.stderr and "loopx-workspace" in rejected.stderr
    assert {p: p.read_bytes() for p in before} == before


def test_split_static_selection_preserves_normalized_names_and_extras(split_artifacts):
    packages, checksums, command = split_artifacts
    prefix = f"loopx_core-{SPLIT_VERSION}"
    _write_split_artifact(packages / f"{prefix}.tar.gz", "loopx-core", pins=(
        f'loopx-workspace[Second_Feature, first] (== {SPLIT_VERSION}); extra == "standard"',
    ))
    _write_split_artifact(packages / f"{prefix}-py3-none-any.whl", "loopx-core", pins=(
        f'LoopX_Workspace[first,second-feature]=={SPLIT_VERSION}; extra == "standard"',
    ))

    accepted = command("write-checksums", "--output", checksums)

    assert accepted.returncode == 0, accepted.stderr


def test_split_manifest_validates_every_platform_wheel(split_artifacts):
    packages, checksums, command = split_artifacts
    core = f"loopx_core-{SPLIT_VERSION}"
    (packages / f"{core}-py3-none-any.whl").unlink()
    platforms = ("macosx_11_0_arm64", "manylinux_2_17_x86_64.manylinux2014_x86_64", "win_amd64")
    variants = [packages / f"{core}-py3-none-{platform}.whl" for platform in platforms]
    for wheel in variants:
        _write_split_artifact(wheel, "loopx-core")

    normalized = command("normalize-sdist", "--source-date-epoch", 1_700_000_000)
    assert normalized.returncode == 0, normalized.stderr
    written = command("write-checksums", "--output", checksums)
    assert written.returncode == 0, written.stderr
    assert checksums.read_text(encoding="ascii").splitlines() == [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}" for path in sorted(packages.iterdir())
    ]
    verified = command("verify-checksums", "--checksum-file", checksums)
    assert verified.returncode == 0, verified.stderr

    with ZipFile(variants[-1], "a") as archive:
        archive.writestr("loopx/platform_payload.txt", b"changed")
    changed = command("verify-checksums", "--checksum-file", checksums)
    assert changed.returncode == 2 and "does not match release distributions" in changed.stderr

    _write_split_artifact(variants[-1], "loopx-core", version="1.2.2")
    invalid = command("write-checksums", "--output", checksums)
    assert invalid.returncode == 2 and variants[-1].name in invalid.stderr
    assert "metadata identity does not match loopx-core" in invalid.stderr


@pytest.mark.parametrize(
    ("case", "diagnostic"),
    [
        ("missing", "expected at least one wheel and one sdist for loopx-workspace"),
        ("missing_companion", "expected at least one wheel and one sdist for loopx-capability-research"),
        ("mixed", "expected at least one wheel and one sdist for loopx-core"),
        ("extra", "unexpected files"),
        ("duplicate", "overlapping wheel tags"),
        ("duplicate_meta", "expected exactly one wheel and one sdist for loopx"),
    ],
)
def test_split_artifacts_require_the_exact_inventory(split_artifacts, case, diagnostic):
    packages, checksums, command = split_artifacts
    if case == "missing":
        (packages / "loopx_workspace-1.2.3rc1.tar.gz").unlink()
    elif case == "missing_companion":
        for path in packages.glob("loopx_capability_research-*"):
            path.unlink()
    elif case == "mixed":
        (packages / "loopx_core-1.2.3rc1.tar.gz").rename(packages / "loopx_core-1.2.2.tar.gz")
    elif case == "extra":
        (packages / "unlisted-1.2.3rc1.tar.gz").write_bytes(b"unexpected")
    elif case == "duplicate":
        _write_split_artifact(packages / "loopx_core-1.2.3rc1-1-py2.py3-none-any.whl", "loopx-core")
    else:
        _write_split_artifact(packages / "loopx-1.2.3rc1-py3-none-win_amd64.whl", "loopx", pins=SPLIT_PINS)
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2 and diagnostic in result.stderr
    assert not checksums.exists()


@pytest.mark.parametrize(
    ("pins", "diagnostic"),
    [
        (SPLIT_PINS[1:], "missing required pins for loopx-core"),
        ((*SPLIT_PINS, "LoopX_Core==1.2.3rc1"), "requires distinct LoopX packages"),
        ((*SPLIT_PINS[:-1], "loopx-capability-research==1.2.2"), "must be exact pins"),
        ((*SPLIT_PINS[:-1], 'loopx-capability-research==1.2.3rc1; python_version >= "3.11"'), "must be exact pins"),
    ],
)
def test_split_metapackage_requires_exact_same_train_pins(split_artifacts, pins, diagnostic):
    packages, checksums, command = split_artifacts
    _write_split_artifact(packages / "loopx-1.2.3rc1-py3-none-any.whl", "loopx", pins=pins)
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2 and diagnostic in result.stderr
    assert not checksums.exists()


@pytest.mark.parametrize("dynamic", [False, True])
def test_split_metapackage_sdist_must_declare_the_same_static_pins(split_artifacts, dynamic):
    packages, checksums, command = split_artifacts
    _write_split_artifact(
        packages / "loopx-1.2.3rc1.tar.gz", "loopx",
        pins=SPLIT_PINS if dynamic else SPLIT_PINS[:-1], dynamic=["requires-dist"] if dynamic else [],
    )
    result = command("write-checksums", "--output", checksums)
    diagnostic = "must declare static dependencies" if dynamic else "declare different dependencies"
    assert result.returncode == 2 and diagnostic in result.stderr
    assert not checksums.exists()


def test_split_artifact_names_must_match_metadata(split_artifacts):
    packages, checksums, command = split_artifacts
    _write_split_artifact(
        packages / "loopx_capability_research-1.2.3rc1-py3-none-any.whl",
        "loopx-capability-research", version="1.2.2",
    )
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2 and "metadata identity does not match loopx-capability-research" in result.stderr
    assert not checksums.exists()


def test_split_metapackage_wheel_has_no_owned_runtime_files(split_artifacts):
    packages, checksums, command = split_artifacts
    with ZipFile(packages / "loopx-1.2.3rc1-py3-none-any.whl", "a") as archive:
        archive.writestr("loopx/runtime_fixture.txt", b"runtime files belong to a companion")
    result = command("write-checksums", "--output", checksums)
    assert result.returncode == 2 and "must contain distribution metadata only" in result.stderr
    assert not checksums.exists()


def test_split_normalization_preserves_inputs_when_one_sdist_is_malformed(split_artifacts):
    packages, _, command = split_artifacts
    (packages / "loopx_workspace-1.2.3rc1.tar.gz").write_bytes(b"unreadable archive")
    before = {path.name: path.read_bytes() for path in packages.iterdir()}
    result = command("normalize-sdist", "--source-date-epoch", 1_700_000_000)
    assert result.returncode == 2 and "cannot read split artifact metadata" in result.stderr
    assert {path.name: path.read_bytes() for path in packages.iterdir()} == before


def stable_runtime(root, identity, *, current, revision="a" * 40):
    profile = PUBLIC_DEFAULT_CONTRACT if current else {
        "surface": "quota_packet", "schema_version": None,
        "interaction_schema_version": "loopx_interaction_contract_v0",
    }
    archive = root / "runtime" / f"loopx-runtime-{revision}.tar.gz"
    archive.write_bytes(b"qualified runtime bytes")
    manifest = {
        "schema_version": RUNTIME_ARTIFACT_SCHEMA_VERSION,
        "source_revision": revision,
        "package_version": identity.version,
        "channel": "stable",
        "size": archive.stat().st_size,
        "sha256": owner.sha256(archive),
        "urls": [f"https://github.com/owner/repo/releases/download/{identity.tag}/{archive.name}"],
        (QUALIFIED_DEFAULT_CONTRACT_FIELD if current else "default_contract"): profile,
    }
    (archive.parent / "loopx-runtime.json").write_text(json.dumps(manifest))
    qualification = dict.fromkeys((
        "ok", "clean_install", "upgrade", "doctor", "skills", "frontend_bundle_contract",
        "frontend_http", "no_frontend_build_tools", "license_notices", "activation_failure_restored",
    ), True)
    qualification.update(
        source_revision=revision, bytes=manifest["size"], sha256=manifest["sha256"],
        channel="stable", default_contract=profile,
    )
    (archive.parent / "qualification.json").write_text(json.dumps(qualification))


@pytest.fixture
def bundle(tmp_path):
    return write_bundle(tmp_path, "a" * 40)


def write_bundle(tmp_path, revision):
    identity = owner.ReleaseIdentity("loopx", "1.2.3")
    packages = tmp_path / "packages"
    packages.mkdir()
    (tmp_path / "runtime").mkdir()
    with ZipFile(packages / "loopx-1.2.3-py3-none-any.whl", "w") as archive:
        archive.writestr("loopx/cli.py", "pass\n")
    with tarfile.open(packages / "loopx-1.2.3.tar.gz", "w:gz") as archive:
        archive.addfile(tarfile.TarInfo("loopx-1.2.3/loopx/cli.py"))
    stable_runtime(tmp_path, identity, current=True, revision=revision)
    (tmp_path / "RELEASE-SOURCES.json").write_text(json.dumps({
        "product_tag": identity.tag, "product_commit": revision,
    }))
    owner.write_manifest(tmp_path / "packages", tmp_path / "SHA256SUMS", identity)
    return tmp_path, identity


def transport(files, *, mismatch=False, wrong_case=False, attestation_failure=False, tag_commit="a" * 40):
    """Fake only the external boundary; inspect actual downloaded bytes."""
    calls = []
    assets = [{"id": i, "name": path.name, "size": path.stat().st_size}
              for i, path in enumerate(files)]
    if wrong_case:
        assets[-1]["name"] = assets[-1]["name"].upper()

    def gh(*args):
        calls.append(args)
        if args[0] == "attestation" and attestation_failure:
            raise subprocess.CalledProcessError(1, "attestation")
        if args[0:2] == ("release", "upload") or args[0] == "attestation":
            return b""
        if args[1] == "repos/owner/repo/commits/refs/tags/v1.2.3":
            return tag_commit.encode()
        if "/commits/" in args[1]:
            # A short ref could identify a branch with the same name.
            return ("a" * 40).encode()
        return json.dumps([assets] if "--paginate" in args else {"id": 42}).encode()

    def download(argv, *, stdout, check):
        index = int(argv[2].rsplit("/", 1)[1])
        stdout.write(b"changed" if mismatch else files[index].read_bytes())
        return subprocess.CompletedProcess(argv, 0)

    return calls, gh, download


def test_quota_packet_runtime_cannot_reach_stable_release(bundle):
    root, identity = bundle
    stable_runtime(root, identity, current=False)
    calls, gh, download = transport([])
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        with pytest.raises(owner.ReleaseArtifactError, match="requires a qualified default contract"):
            owner.upload_immutable(root, identity, "owner/repo")
    assert not calls


def test_qualified_complete_turn_can_publish_stable_runtime(bundle):
    root, identity = bundle
    calls, gh, download = transport([])
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        owner.upload_immutable(root, identity, "owner/repo")
    uploads = [call for call in calls if call[:2] == ("release", "upload")]
    assert len(uploads) == 1 and uploads[0][2] == identity.tag
    assert str(root / "runtime/loopx-runtime.json") in uploads[0]


@pytest.mark.parametrize("filename", ["loopx-1.2.3-py3-none-any.whl", "loopx-1.2.3.tar.gz"])
def test_stable_publication_requires_legacy_update_module_in_both_distributions(bundle, filename):
    root, identity = bundle
    packages = root / "packages"
    _write_split_artifact(
        packages / filename, "loopx", version=identity.version, archive_version=identity.version,
        pins=("loopx-core==1.2.3", "loopx-workspace==1.2.3"),
    )
    owner.write_manifest(packages, root / "SHA256SUMS", identity)

    with patch.object(owner, "gh") as github:
        with pytest.raises(owner.ReleaseArtifactError, match=r"stable Python updates require loopx/cli\.py"):
            owner.upload_immutable(root, identity, "owner/repo")
        github.assert_not_called()


def test_stable_runtime_refuses_changed_bytes_before_github(bundle):
    root, identity = bundle
    (root / "runtime" / ("loopx-runtime-" + "a" * 40 + ".tar.gz")).write_bytes(b"changed")
    calls, gh, download = transport([])
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        with pytest.raises(owner.ReleaseArtifactError, match="bytes differ"):
            owner.upload_immutable(root, identity, "owner/repo")
    assert not calls


@pytest.mark.parametrize("dry_run", [True, False])
def test_resume_only_uploads_missing_files(bundle, dry_run):
    root, identity = bundle
    files = owner.publication_files(root, identity)
    existing = list(files[:-1])
    calls, gh, download = transport(existing)
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        owner.upload_immutable(root, identity, "owner/repo", dry_run=dry_run)
    uploads = [c for c in calls if c[:2] == ("release", "upload")]
    assert len(uploads) == (0 if dry_run else 1)
    if uploads:
        assert uploads[0] == ("release", "upload", identity.tag, str(files[-1]), "--repo", "owner/repo")


@pytest.mark.parametrize("wrong_case,mismatch", [(True, False), (False, True)])
def test_collision_or_changed_bytes_prevents_every_upload(bundle, wrong_case, mismatch):
    root, identity = bundle
    files = list(owner.publication_files(root, identity))
    calls, gh, download = transport(files[1:], mismatch=mismatch, wrong_case=wrong_case)
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        with pytest.raises(owner.ReleaseArtifactError):
            owner.upload_immutable(root, identity, "owner/repo")
    assert not any(c[:2] == ("release", "upload") for c in calls)



@pytest.mark.parametrize("failure", ["quota-packet", "missing", "changed", "draft", None])
def test_named_release_preserves_old_latest_until_qualified_bundle_readback(bundle, failure):
    root, identity = bundle
    if failure == "quota-packet":
        stable_runtime(root, identity, current=False)
    files = owner.publication_files(root, identity)
    asset_files = files[:-1] if failure == "missing" else files
    old = {"id": 41, "tag_name": "v1.2.2"}
    release = {"id": 42, "tag_name": identity.tag, "draft": failure == "draft", "prerelease": False}
    latest = old
    notes_file = root / "NOTES.md"
    notes_file.write_text("Release notes", encoding="utf-8")
    calls, read_remote, download = transport(asset_files, mismatch=failure == "changed")

    def github(*args):
        nonlocal latest
        if args[:2] == ("release", "create"):
            assert args[2] == identity.tag and "--verify-tag" in args
            if "--latest=false" not in args:
                latest = release
            return b""
        if args == ("api", f"repos/owner/repo/releases/tags/{identity.tag}"):
            return json.dumps(release).encode()
        if args == ("api", "repos/owner/repo/releases/latest"):
            return json.dumps(latest).encode()
        if args == ("api", "--method", "PATCH", "repos/owner/repo/releases/42", "-f", "make_latest=true"):
            latest = release
            return b""
        return read_remote(*args)

    with patch.object(owner, "gh", github), patch.object(owner.subprocess, "run", download):
        owner.create_named_release(identity, "owner/repo", notes_file, "LoopX 1.2.3")
        assert latest == old
        if failure is not None:
            with pytest.raises(owner.ReleaseArtifactError):
                owner.promote_latest(root, identity, "owner/repo", execute=True)
            assert latest == old
        else:
            owner.promote_latest(root, identity, "owner/repo", execute=False)
            assert latest == old
            owner.promote_latest(root, identity, "owner/repo", execute=True)
            assert latest == release

def test_recovery_attestation_failure_cannot_publish(bundle):
    root, identity = bundle
    calls, gh, download = transport([], attestation_failure=True)
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        with pytest.raises(subprocess.CalledProcessError):
            owner.upload_immutable(root, identity, "owner/repo", recover=True)
    assert not any(c[:2] == ("release", "upload") for c in calls)


@pytest.mark.parametrize("recover", [False, True])
def test_upload_checks_the_tag_even_when_bundle_and_runtime_agree(bundle, recover):
    root, identity = bundle
    calls, gh, download = transport([], tag_commit="b" * 40)
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        with pytest.raises(owner.ReleaseArtifactError, match="differs from the release tag"):
            owner.upload_immutable(root, identity, "owner/repo", recover=recover)
    assert not any(call[0] in ("release", "attestation") for call in calls)


def test_recovery_bundle_cannot_substitute_another_product(bundle):
    root, identity = bundle
    (root / "RELEASE-SOURCES.json").write_text(json.dumps({
        "product_tag": identity.tag, "product_commit": "b" * 40,
    }))
    calls, gh, download = transport([])
    with patch.object(owner, "gh", gh), patch.object(owner.subprocess, "run", download):
        with pytest.raises(owner.ReleaseArtifactError, match="identity"):
            owner.upload_immutable(root, identity, "owner/repo", recover=True)
    assert not any(c[:2] == ("release", "upload") for c in calls)


@pytest.mark.parametrize("field,value", [
    ("head_sha", "b" * 40), ("head_branch", "main"), ("event", "pull_request"),
    ("path", ".github/workflows/unrelated.yml"), ("repository", {"full_name": "other/repo"}),
    ("build_conclusion", "failure"),
])
def test_recovery_requires_matching_successful_tagged_build(field, value):
    run = {"repository": {"full_name": "owner/repo"}, "event": "release",
           "path": ".github/workflows/release-artifacts.yml", "head_sha": "a" * 40,
           "head_branch": "v1.2.3"}
    if field != "build_conclusion":
        run[field] = value
    jobs = {"jobs": [{"name": "build", "conclusion": value if field == "build_conclusion" else "success"}]}
    with patch.object(owner, "gh", side_effect=[json.dumps(run).encode(), json.dumps(jobs).encode()]):
        with pytest.raises(owner.ReleaseArtifactError):
            owner.verify_publication_run("owner/repo", "123", "v1.2.3", "a" * 40)


def test_matching_successful_tagged_build_is_recoverable():
    run = {"repository": {"full_name": "owner/repo"}, "event": "release",
           "path": ".github/workflows/release-artifacts.yml", "head_sha": "a" * 40,
           "head_branch": "v1.2.3"}
    jobs = {"jobs": [{"name": "build", "conclusion": "success"}]}
    with patch.object(owner, "gh", side_effect=[json.dumps(run).encode(), json.dumps(jobs).encode()]):
        owner.verify_publication_run("owner/repo", "123", "v1.2.3", "a" * 40)


def test_symlink_cannot_add_publication_input(bundle, tmp_path):
    root, identity = bundle
    (root / "runtime/link").symlink_to(root / "SHA256SUMS")
    with pytest.raises(owner.ReleaseArtifactError, match="regular files"):
        owner.publication_files(root, identity)


def test_release_branch_freezes_once_and_checks_each_backport(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    def commit(name, content):
        (tmp_path / name).write_text(content)
        git("add", name)
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", name)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    common = commit("source", "original")
    git("switch", "-qc", "stable")
    commit("source", "intermediate")
    stable = commit("source", "base")
    git("switch", "-q", "main")
    base = commit("source", "base")
    # Matching files and a stale tracking ref cannot prove fast-forward ancestry.
    assert git("rev-parse", "stable^{tree}") == git("rev-parse", "main^{tree}")
    git("update-ref", "refs/remotes/origin/stable", common)
    stable_reads = []
    ref = "refs/heads/codex/release-v1.2.3"
    remote = {}
    writes = []
    identity = owner.ReleaseIdentity("loopx", "1.2.3")

    def gh(*args):
        if args[:3] == ("api", "--method", "POST"):
            assert args[3:] == ("repos/owner/repo/git/refs", "-f", f"ref={ref}", "-f", f"sha={base}")
            assert ref not in remote
            writes.append(base)
            remote[ref] = base
            return b"{}"
        if args[1] == "repos/owner/repo/git/ref/heads/stable":
            stable_reads.append(stable)
            return stable.encode()
        if args[1] == "repos/owner/repo/git/ref/heads/main":
            return git("rev-parse", "main").encode()
        if args[1] == "repos/owner/repo/git/matching-refs/heads/codex/release-v1.2.3":
            return json.dumps([{"ref": key, "object": {"sha": sha}} for key, sha in remote.items()]).encode()
        if args[1] == "repos/owner/repo/commits/refs/tags/v1.2.3":
            return base.encode()
        raise AssertionError(args)

    def check(**kwargs):
        return owner.release_branch(tmp_path, identity, "owner/repo", **kwargs)

    with patch.object(owner, "gh", gh):
        remote[ref + "-other"] = base
        with pytest.raises(owner.ReleaseArtifactError, match="must point"):
            check()
        with pytest.raises(owner.ReleaseArtifactError, match="stable"):
            check(freeze=base)
        assert not writes and ref not in remote
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "merge", "--no-ff", "-qm", "retain stable history", "stable")
        base = git("rev-parse", "HEAD")
        assert check(freeze=base)["candidate"] == base
        git("switch", "-qc", "release")
        git("switch", "-q", "main")
        commit("other", "independent change")
        git("switch", "-q", "release")
        assert check(freeze=base)["candidate"] == base
        assert not (tmp_path / "other").exists()
        fix = commit("source", "fixed")
        with pytest.raises(owner.ReleaseArtifactError, match="must point"):
            check(freeze=fix)
        # The release tip still points at base. Test the exact merge preview
        # while the two PRs are open, without mutating either remote branch.
        git("switch", "-qc", "preview", base)
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "merge", "--no-ff", "-qm", "test merge", fix)
        preview = git("rev-parse", "HEAD")
        with pytest.raises(owner.ReleaseArtifactError, match="missing or conflicting"):
            check(fix_head=fix)
        with pytest.raises(owner.ReleaseArtifactError, match="must point"):
            check()
        git("switch", "-q", "release")
        remote[ref] = fix
        with pytest.raises(owner.ReleaseArtifactError, match="missing or conflicting"):
            check()
        git("switch", "-q", "main")
        commit("source", "divergent change")
        git("switch", "-q", "release")
        with pytest.raises(owner.ReleaseArtifactError, match="missing or conflicting"):
            check()
        git("switch", "-q", "main")
        main = commit("source", "fixed")
        git("switch", "-q", "release")
        git("switch", "-q", "preview")
        with pytest.raises(owner.ReleaseArtifactError, match="preview"):
            check(fix_head=fix)  # remote release tip advanced
        remote[ref] = base
        with pytest.raises(owner.ReleaseArtifactError, match="preview"):
            check(fix_head=main)
        assert check(fix_head=fix) == {
            "ref": ref, "candidate": preview, "main": main, "equivalent_fixes": [fix, preview],
            "release_base": base, "fix_head": fix,
        }
        assert remote[ref] == base
        remote[ref] = fix
        git("switch", "-q", "release")
        assert check() == {"ref": ref, "candidate": fix, "main": main, "equivalent_fixes": [fix]}
        with pytest.raises(owner.ReleaseArtifactError, match="branch differ"):
            check(tagged=True)
        assert git("rev-parse", "HEAD") == fix and git("rev-parse", "main") == main
        assert writes == [base]
        assert stable_reads == [stable, stable]


def test_branch_permission_failure_blocks_release_creation(tmp_path):
    with patch.object(owner, "load_identity", return_value=owner.ReleaseIdentity("loopx", "1.2.3")), \
            patch.object(owner, "gh", side_effect=subprocess.CalledProcessError(1, "gh")), \
            patch.object(owner, "create_named_release") as create:
        assert owner.main(["create-named-release", "--repo", "owner/repo",
                           "--notes-file", str(tmp_path / "body.md"), "--title", "LoopX 1.2.3"]) == 2
        create.assert_not_called()


@pytest.mark.parametrize("recovery", [False, True])
def test_upload_rechecks_frozen_branch_after_download(tmp_path, recovery):
    product = tmp_path / "product"
    product.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=product, text=True).strip()

    git("init", "-q", "-b", "main")
    (product / "loopx").mkdir()
    (product / "loopx/__init__.py").write_text('__version__ = "1.2.3"\n')
    (product / "pyproject.toml").write_text('[project]\nname = "loopx"\nversion = "1.2.3"\n')
    git("add", "pyproject.toml", "loopx")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "product")
    head = git("rev-parse", "HEAD")
    root, identity = write_bundle(tmp_path, head)
    calls, transport_gh, _ = transport([])
    branch = "heads/codex/release-v1.2.3"
    tip = head

    def gh(*args):
        if args[1] == f"repos/owner/repo/git/matching-refs/{branch}":
            return json.dumps([{"ref": f"refs/{branch}", "object": {"sha": tip}}]).encode()
        if args[1] == "repos/owner/repo/git/ref/heads/main" or "/commits/" in args[1]:
            return head.encode()
        return transport_gh(*args)

    args = ["--project-root", str(product), "upload-immutable", "--repo", "owner/repo", "--dist-dir", str(root)]
    if recovery:
        args.append("--recover")
    with patch.object(owner, "gh", gh):
        owner.release_branch(product, identity, "owner/repo", tagged=True)
        tip = "b" * 40
        assert owner.main(args) == 2
        assert not calls
        tip = head
        assert owner.main(args) == 0
        assert sum(call[:2] == ("release", "upload") for call in calls) == 1
