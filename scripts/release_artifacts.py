#!/usr/bin/env python3
"""Validate LoopX release identity and produce canonical SHA-256 manifests."""

from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import io
import itertools
import json
import re
import runpy
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from email.message import Message
from email.parser import BytesHeaderParser
from email.policy import default as email_policy
from pathlib import Path
from zipfile import BadZipFile, ZipFile


class ReleaseArtifactError(ValueError):
    """Raised when release inputs do not satisfy the public release contract."""


@dataclass(frozen=True)
class ReleaseIdentity:
    name: str
    version: str

    @property
    def tag(self) -> str:
        return f"v{self.version}"

    @property
    def distribution_prefix(self) -> str:
        return self.name.replace("-", "_")


def load_identity(project_root: Path) -> ReleaseIdentity:
    try:
        # The tool can inspect its own checkout: loading its package would run
        # the very initializer whose version must remain inert.
        reader = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "loopx/control_plane/testing/release_metadata.py")
        )
        return ReleaseIdentity(**reader["checkout_release_metadata"](project_root))
    except (OSError, SyntaxError, ValueError) as exc:
        raise ReleaseArtifactError(str(exc)) from exc


_WHEEL_TAG = r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*"
_WHEEL_TAGS = re.compile(rf"(?:[0-9][A-Za-z0-9_.]*-)?({_WHEEL_TAG})-({_WHEEL_TAG})-({_WHEEL_TAG})")


def _check_distinct_wheel_tags(wheels: list[Path], prefix: str) -> None:
    seen: set[tuple[str, str, str]] = set()
    for wheel in wheels:
        tags = _WHEEL_TAGS.fullmatch(wheel.stem.removeprefix(f"{prefix}-"))
        if tags is None:
            raise ReleaseArtifactError(f"invalid wheel tags: {wheel.name}")
        # A compressed tag can describe several Python, ABI and platform triples.
        wheel_tags = set(itertools.product(*(tag.lower().split(".") for tag in tags.groups())))
        if seen & wheel_tags:
            raise ReleaseArtifactError(f"overlapping wheel tags: {wheel.name}")
        seen.update(wheel_tags)


def _distribution_artifacts(
    dist_dir: Path, identity: ReleaseIdentity, *, allow_wheel_variants: bool = False,
) -> tuple[Path, ...]:
    prefix = f"{identity.distribution_prefix}-{identity.version}"
    wheels = sorted(dist_dir.glob(f"{prefix}-*.whl"))
    sdists = list(dist_dir.glob(f"{prefix}.tar.gz"))
    if not wheels or len(sdists) != 1 or (len(wheels) > 1 and not allow_wheel_variants):
        wheel_count = "at least one wheel" if allow_wheel_variants else "exactly one wheel"
        raise ReleaseArtifactError(
            f"expected {wheel_count} and one sdist for "
            f"{identity.name} {identity.version}; found wheels={len(wheels)}, sdists={len(sdists)}"
        )
    if len(wheels) > 1:
        _check_distinct_wheel_tags(wheels, prefix)
    return (*wheels, sdists[0])


def _canonical_distribution_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


_DISTRIBUTION_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_NODE_RUNTIME = "loopx-node-runtime"


def _read_split_metadata(artifact: Path, identity: ReleaseIdentity) -> Message:
    if artifact.is_symlink() or not artifact.is_file():
        raise ReleaseArtifactError(f"split artifact must be a regular file: {artifact.name}")
    prefix = f"{identity.distribution_prefix}-{identity.version}"
    parser = BytesHeaderParser(policy=email_policy)
    try:
        if artifact.suffix == ".whl":
            directory = f"{prefix}.dist-info/"
            with ZipFile(artifact) as archive:
                paths = archive.namelist()
                metadata_paths = [
                    name for name in paths if name.count("/") == 1 and name.endswith(".dist-info/METADATA")
                ]
                if metadata_paths != [directory + "METADATA"]:
                    raise ReleaseArtifactError(f"expected one matching wheel METADATA in {artifact.name}")
                if identity.name == "loopx" and (
                    any(not name.startswith(directory) for name in paths) or directory + "entry_points.txt" in paths
                ):
                    raise ReleaseArtifactError(f"split loopx wheel must contain distribution metadata only: {artifact.name}")
                with archive.open(metadata_paths[0]) as stream:
                    metadata = parser.parse(stream)
        else:
            with tarfile.open(artifact, "r:gz") as archive:
                members = [
                    item for item in archive.getmembers() if item.name.count("/") == 1 and item.name.endswith("/PKG-INFO")
                ]
                if len(members) != 1 or members[0].name != f"{prefix}/PKG-INFO" or not members[0].isfile():
                    raise ReleaseArtifactError(f"expected one matching sdist PKG-INFO in {artifact.name}")
                stream = archive.extractfile(members[0])
                if stream is None:
                    raise ReleaseArtifactError(f"cannot read sdist PKG-INFO in {artifact.name}")
                with stream:
                    metadata = parser.parse(stream)
            versions = metadata.get_all("Metadata-Version", [])
            # Before Metadata 2.2, an sdist's dependencies have no static guarantee.
            static_version = len(versions) == 1 and re.fullmatch(r"2\.(?:[2-9]|[1-9][0-9]+)", versions[0].strip())
            if not static_version or any(
                field.strip().lower() in {"requires-dist", "requires-python"}
                for field in metadata.get_all("Dynamic", [])
            ):
                raise ReleaseArtifactError(
                    f"split sdist must declare static dependencies (Metadata-Version 2.2+, "
                    f"Requires-Dist and Requires-Python cannot be Dynamic): {artifact.name}"
                )
    except (BadZipFile, EOFError, OSError, RuntimeError, tarfile.TarError) as exc:
        raise ReleaseArtifactError(f"cannot read split artifact metadata from {artifact.name}: {exc}") from exc
    names = [_canonical_distribution_name(name) for name in metadata.get_all("Name", [])]
    if names != [identity.name] or metadata.get_all("Version", []) != [identity.version]:
        raise ReleaseArtifactError(
            f"split artifact metadata identity does not match {identity.name} {identity.version}: {artifact.name}"
        )
    if len(metadata.get_all("Requires-Python", [])) > 1:
        raise ReleaseArtifactError(f"split artifact must declare at most one Requires-Python: {artifact.name}")
    return metadata


def _split_dependency_names(metadata: Message, artifact: Path, identity: ReleaseIdentity) -> set[str]:
    # The split preparer emits unconditional, exact pins for packages on this release train.
    pin = re.compile(rf"({_DISTRIBUTION_NAME})\s*==\s*{re.escape(identity.version)}")
    names: set[str] = set()
    for requirement in metadata.get_all("Requires-Dist", []):
        match = pin.fullmatch(requirement.strip())
        if match is None:
            raise ReleaseArtifactError(
                f"split metapackage dependencies must be exact pins to {identity.version}: {artifact.name}"
            )
        name = _canonical_distribution_name(match[1])
        if name == _NODE_RUNTIME:
            raise ReleaseArtifactError(f"split metapackage must omit {_NODE_RUNTIME}: {artifact.name}")
        if not name.startswith("loopx-") or name in names:
            raise ReleaseArtifactError(f"split metapackage requires distinct LoopX packages: {artifact.name}")
        names.add(name)
    missing = {"loopx-core", "loopx-workspace"} - names
    if missing:
        raise ReleaseArtifactError(f"split metapackage is missing required pins for {', '.join(sorted(missing))}")
    return names


def _split_artifact_release_pins(
    metadata: Message, artifact: Path, identity: ReleaseIdentity, release_names: set[str],
) -> set[str]:
    pins: set[str] = set()
    version = re.escape(identity.version)
    exact_version = re.compile(
        rf"(?:\[(?P<extras>\s*{_DISTRIBUTION_NAME}(?:\s*,\s*{_DISTRIBUTION_NAME})*\s*)\]\s*)?"
        rf"(?:==\s*{version}|\(\s*==\s*{version}\s*\))"
    )
    for requirement in metadata.get_all("Requires-Dist", []):
        specifier, separator, marker = requirement.partition(";")
        specifier = specifier.strip()
        match = re.match(_DISTRIBUTION_NAME, specifier)
        if match is None:
            continue
        name = _canonical_distribution_name(match[0])
        # A Core extra may pin a companion outside Meta's mandatory inventory.
        # Preserve selection across builds; inventory inclusion does not make it a Meta dependency.
        if name not in release_names and not name.startswith("loopx-"):
            continue
        pin = exact_version.fullmatch(specifier[match.end():].strip())
        # Only the producer's explicit extra may select Node, even before
        # discovery has added the optional companion to the release inventory.
        if name == _NODE_RUNTIME and (
            identity.name != "loopx-core" or pin is None
            or not re.fullmatch(r"""extra\s*==\s*(?:"runtime"|'runtime')""", marker.strip())
        ):
            raise ReleaseArtifactError(
                f"only loopx-core[runtime] may pin {_NODE_RUNTIME}=={identity.version}: {artifact.name}"
            )
        if pin:
            extras = sorted({
                _canonical_distribution_name(extra.strip())
                for extra in (pin["extras"] or "").split(",") if extra.strip()
            })
            selection = name + (f"[{','.join(extras)}]" if extras else "")
            # Static dependency metadata must retain its marker, including on a
            # platform-specific wheel. Do not evaluate it on the release runner:
            # that would hide differences affecting other platforms or extras.
            # Compare marker text conservatively; this stdlib-only verifier is
            # not a PEP 508 parser or semantic-equivalence solver.
            pins.add(selection + (f"; {marker.strip()}" if separator else ""))
        elif name in release_names:
            raise ReleaseArtifactError(
                f"split dependency must pin {name}=={identity.version} in {artifact.name}: {requirement}"
            )
    return pins


def _require_matching_python(source: Message, wheel: Message, source_path: Path, wheel_path: Path) -> None:
    # Compare static metadata, not compatibility with the verifier's interpreter.
    # Keep absent fields distinct from a declared range; do not solve specifier equivalence.
    if source.get("Requires-Python") != wheel.get("Requires-Python"):
        raise ReleaseArtifactError(
            f"split Requires-Python differs between {wheel_path.name} and {source_path.name}"
        )


def distribution_files(
    dist_dir: Path, identity: ReleaseIdentity, *, split: bool = False,
) -> tuple[Path, ...]:
    if not dist_dir.is_dir():
        raise ReleaseArtifactError(f"distribution directory does not exist: {dist_dir}")
    if split and identity.name != "loopx":
        raise ReleaseArtifactError("split candidates require the loopx release identity")

    wheel, sdist = _distribution_artifacts(dist_dir, identity)
    expected = [wheel, sdist]
    if split:
        wheel_metadata = _read_split_metadata(wheel, identity)
        source_metadata = _read_split_metadata(sdist, identity)
        names = _split_dependency_names(wheel_metadata, wheel, identity)
        if names != _split_dependency_names(source_metadata, sdist, identity):
            raise ReleaseArtifactError("split metapackage wheel and sdist declare different dependencies")
        _require_matching_python(source_metadata, wheel_metadata, sdist, wheel)
        release_names = names | {identity.name}
        checked_metadata: list[tuple[Message, Path, ReleaseIdentity]] = []
        pending = set(names)
        visited = {identity.name}
        while pending:
            name = min(pending)
            pending.remove(name)
            if name in visited:
                continue
            visited.add(name)
            dependency = ReleaseIdentity(name, identity.version)
            *wheels, source = _distribution_artifacts(dist_dir, dependency, allow_wheel_variants=True)
            source_metadata = _read_split_metadata(source, dependency)
            checked_metadata.append((source_metadata, source, dependency))
            source_pins = _split_artifact_release_pins(source_metadata, source, dependency, release_names)
            for variant in wheels:
                metadata = _read_split_metadata(variant, dependency)
                checked_metadata.append((metadata, variant, dependency))
                _require_matching_python(source_metadata, metadata, source, variant)
                pins = _split_artifact_release_pins(metadata, variant, dependency, release_names)
                if pins != source_pins:
                    differing = ", ".join(sorted(pins ^ source_pins))
                    raise ReleaseArtifactError(
                        f"split release pins differ between {variant.name} and {source.name}: {differing}"
                    )
            # Include same-release extras and platform dependencies in the verified
            # artifact inventory without evaluating markers on this build host or
            # adding them to the metapackage's default installation requirements.
            # Follow transitive pins once; valid dependency cycles are harmless.
            for pin in source_pins:
                companion = re.split(r"[\[;]", pin, maxsplit=1)[0]
                if companion not in visited:
                    pending.add(companion)
            expected.extend((*wheels, source))
        # Discovery may find a companion after an earlier package referenced a
        # conflicting version. Validate against the complete inventory so the
        # answer never depends on package traversal order.
        for metadata, artifact, dependency in checked_metadata:
            _split_artifact_release_pins(metadata, artifact, dependency, visited)
    unexpected = sorted(
        path.name
        for path in dist_dir.iterdir()
        if path.is_file() and path not in expected
    )
    if unexpected:
        raise ReleaseArtifactError(f"unexpected files in distribution directory: {unexpected}")
    return tuple(sorted(expected, key=lambda path: path.name))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render_manifest(files: tuple[Path, ...]) -> str:
    return "".join(f"{sha256(path)}  {path.name}\n" for path in files)


def _safe_archive_name(name: str) -> bool:
    path = Path(name)
    return bool(name) and not path.is_absolute() and ".." not in path.parts


def _normalize_sdist_archive(sdist: Path, target_path: Path, source_date_epoch: int) -> None:
    try:
        with tarfile.open(sdist, mode="r:gz") as source:
            members = sorted(source.getmembers(), key=lambda member: member.name)
            if any(not _safe_archive_name(member.name) for member in members):
                raise ReleaseArtifactError(f"sdist contains an unsafe archive path: {sdist}")
            payloads = {
                member.name: source.extractfile(member).read()
                for member in members
                if member.isfile()
            }
        with target_path.open("wb") as raw_stream:
            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=raw_stream,
                mtime=source_date_epoch,
            ) as gzip_stream:
                with tarfile.open(
                    fileobj=gzip_stream,
                    mode="w",
                    format=tarfile.PAX_FORMAT,
                ) as target:
                    for member in members:
                        normalized = copy.copy(member)
                        normalized.mtime = source_date_epoch
                        normalized.uid = 0
                        normalized.gid = 0
                        normalized.uname = ""
                        normalized.gname = ""
                        normalized.pax_headers = {
                            key: value
                            for key, value in member.pax_headers.items()
                            if key not in {"atime", "ctime", "gid", "gname", "mtime", "uid", "uname"}
                        }
                        data = io.BytesIO(payloads[member.name]) if member.isfile() else None
                        target.addfile(normalized, data)
    except (EOFError, OSError, tarfile.TarError) as exc:
        raise ReleaseArtifactError(f"cannot normalize sdist {sdist}: {exc}") from exc


def normalize_sdist(
    dist_dir: Path, identity: ReleaseIdentity, source_date_epoch: int, *, split: bool = False,
) -> None:
    if source_date_epoch < 0:
        raise ReleaseArtifactError("source date epoch must be non-negative")
    files = distribution_files(dist_dir, identity, split=split)
    archives = [path for path in files if path.name.endswith(".tar.gz")]
    try:
        with tempfile.TemporaryDirectory(prefix=".normalize-sdists-", dir=dist_dir) as temporary:
            staging = Path(temporary)
            # Parse every archive before replacing any original artifact.
            for archive in archives:
                _normalize_sdist_archive(archive, staging / archive.name, source_date_epoch)
            for archive in archives:
                (staging / archive.name).replace(archive)
                print(f"normalized {archive} with SOURCE_DATE_EPOCH={source_date_epoch}")
    except OSError as exc:
        raise ReleaseArtifactError(f"cannot stage normalized source distributions: {exc}") from exc


def write_manifest(
    dist_dir: Path, output: Path, identity: ReleaseIdentity, *, split: bool = False,
) -> None:
    files = distribution_files(dist_dir, identity, split=split)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.tmp")
    temporary.write_text(render_manifest(files), encoding="ascii")
    temporary.replace(output)
    print(f"wrote {output} for {len(files)} distributions")


def verify_manifest(
    dist_dir: Path, checksum_file: Path, identity: ReleaseIdentity, *, split: bool = False,
) -> str:
    files = distribution_files(dist_dir, identity, split=split)
    expected = render_manifest(files)
    try:
        observed = checksum_file.read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise ReleaseArtifactError(f"cannot read checksum manifest {checksum_file}: {exc}") from exc
    if observed != expected:
        raise ReleaseArtifactError(
            f"checksum manifest does not match release distributions: {checksum_file}"
        )
    print(f"verified {checksum_file} for {len(files)} distributions")
    return expected


def verify_split_install(
    dist_dir: Path, checksum_file: Path, report_path: Path, identity: ReleaseIdentity, *, core_runtime: bool = False,
) -> None:
    """Bind a clean Meta or Core runtime installation to verified release artifacts."""
    manifest = verify_manifest(dist_dir, checksum_file, identity, split=True)
    meta_wheel, _ = _distribution_artifacts(dist_dir, identity)
    required = _split_dependency_names(_read_split_metadata(meta_wheel, identity), meta_wheel, identity) | {"loopx"}
    requested_root = "loopx-core" if core_runtime else "loopx"
    if core_runtime:
        required = {"loopx-core", _NODE_RUNTIME}
    verified_wheels: dict[str, set[str]] = {}
    for line in manifest.splitlines():
        digest, filename = line.split("  ", 1)
        if filename.endswith(".whl"):
            name = _canonical_distribution_name(filename.split("-", 1)[0])
            verified_wheels.setdefault(name, set()).add(digest)
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report["version"] != "1" or not isinstance(report["install"], list):
            raise ReleaseArtifactError("unsupported pip installation report")
        installed: set[str] = set()
        requested = []
        requested_extras = []
        for entry in report["install"]:
            metadata = entry["metadata"]
            name = _canonical_distribution_name(metadata["name"])
            if not isinstance(entry["requested"], bool) or not isinstance(metadata["version"], str):
                raise ReleaseArtifactError("invalid pip installation report entry")
            if entry["requested"]:
                requested.append((name, metadata["version"]))
                if core_runtime:
                    extras = entry.get("requested_extras", [])
                    if not isinstance(extras, list) or not all(isinstance(extra, str) for extra in extras):
                        raise ReleaseArtifactError("invalid pip installation report requested_extras")
                    requested_extras.append(tuple(sorted(extras)))
            if name not in verified_wheels:
                if name == "loopx" or name.startswith("loopx-"):
                    raise ReleaseArtifactError(f"unverified LoopX distribution in installation report: {name}")
                continue
            digest = entry["download_info"].get("archive_info", {}).get("hashes", {}).get("sha256")
            if metadata["version"] != identity.version or digest not in verified_wheels[name] or name in installed:
                raise ReleaseArtifactError(f"offline install did not use a verified wheel for {name}")
            installed.add(name)
        if requested != [(requested_root, identity.version)]:
            raise ReleaseArtifactError(f"expected verified {requested_root} as the only requested distribution")
        if core_runtime and requested_extras != [("runtime",)]:
            raise ReleaseArtifactError(
                "expected loopx-core[runtime] as the requested Core distribution; "
                "the installation report cannot prove the runtime extra was selected"
            )
        if core_runtime and installed - required:
            raise ReleaseArtifactError("Core runtime installation contains unrelated LoopX distributions")
        if not core_runtime and _NODE_RUNTIME in installed:
            raise ReleaseArtifactError(f"default Meta installation must omit {_NODE_RUNTIME}")
        missing = sorted(required - installed)
        if missing:
            raise ReleaseArtifactError("offline install omitted required distributions: " + ", ".join(missing))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ReleaseArtifactError(f"invalid split installation report: {exc}") from exc
    print(f"verified split installation with {len(installed)} release distributions")


def gh(*args: str) -> bytes:
    return subprocess.check_output(["gh", *args])


def _release_tip(repo: str, branch: str) -> str | None:
    try:
        rows = json.loads(gh("api", f"repos/{repo}/git/matching-refs/{branch}"))
    except ValueError as exc:
        raise ReleaseArtifactError("invalid release branch response") from exc
    if not isinstance(rows, list):
        raise ReleaseArtifactError("invalid release branch response")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("ref"), str):
            raise ReleaseArtifactError("invalid release branch reference")
        if row["ref"] == f"refs/{branch}":
            obj = row.get("object")
            sha = obj.get("sha") if isinstance(obj, dict) else None
            if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha):
                raise ReleaseArtifactError("invalid release branch commit")
            return sha
    return None


def release_branch(root: Path, identity: ReleaseIdentity, repo: str, *,
                   freeze: str | None = None, tagged: bool = False,
                   fix_head: str | None = None) -> dict[str, object]:
    """Pin once, then check the selected source without advancing any existing ref."""
    branch = f"heads/codex/release-{identity.tag}"
    ref = f"refs/{branch}"

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    def tip() -> str | None:
        return _release_tip(repo, branch)

    def remote_commit(name: str) -> str:
        sha = gh("api", f"repos/{repo}/git/ref/heads/{name}", "--jq", ".object.sha").decode().strip()
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise ReleaseArtifactError(f"missing {name} commit")
        return sha

    head = git("rev-parse", "HEAD")
    if fix_head is not None and (freeze is not None or tagged):
        raise ReleaseArtifactError("a fix preview cannot freeze or qualify a release")
    if freeze is not None and freeze != head:
        raise ReleaseArtifactError("freeze requires the full checked-out commit")
    main = remote_commit("main")
    # Main can advance after checkout. Fetch only its observed object, never pull it.
    if subprocess.run(["git", "cat-file", "-e", main + "^{commit}"], cwd=root,
                      stderr=subprocess.DEVNULL).returncode:
        git("fetch", "--no-tags", "--no-write-fetch-head", "origin", main)
    selected = tip()
    if selected is None and freeze is not None:
        if git("merge-base", head, main) != head or git("status", "--porcelain"):
            raise ReleaseArtifactError("freeze requires a clean commit already on main")
        stable = remote_commit("stable")
        if subprocess.run(["git", "merge-base", "--is-ancestor", stable, head], cwd=root).returncode:
            raise ReleaseArtifactError(f"freeze requires stable {stable} in the history of {head}")
        # Create only. A concurrent creator wins. Read back before retrying a failed push.
        gh("api", "--method", "POST", f"repos/{repo}/git/refs", "-f", f"ref={ref}", "-f", f"sha={head}")
        selected = tip()
    if fix_head is not None:
        parents = git("show", "-s", "--format=%P", head).split()
        if not selected or parents != [selected, fix_head] or git("status", "--porcelain"):
            raise ReleaseArtifactError("expected clean merge preview of current release tip and exact PR head")
        if git("merge-tree", "--write-tree", selected, fix_head) != git("rev-parse", "HEAD^{tree}"):
            raise ReleaseArtifactError("fix preview differs from the proposed merge")
    elif selected != head:
        if selected is None:
            raise ReleaseArtifactError(f"{ref} must point to a frozen commit. Check access and initial freeze.")
        raise ReleaseArtifactError(
            f"Checkout must point to {ref} at {selected}, observed HEAD {head}. "
            "Use select-branch and qualify the reviewed tip in a clean checkout. Do not reset the branch."
        )
    if tagged:
        commit = gh("api", f"repos/{repo}/commits/refs/tags/{identity.tag}", "--jq", ".sha").decode().strip()
        if commit != head:
            raise ReleaseArtifactError("release tag and frozen branch differ")
    # Ancestors are already integrated. Check each remaining fix, including merge
    # resolutions, against the observed main tree without modifying either branch.
    git("merge-base", head, main)
    tree = git("rev-parse", main + "^{tree}")
    equivalents = git("rev-list", "--reverse", f"{main}..{head}").splitlines()
    for fix in equivalents:
        result = subprocess.run(["git", "merge-tree", "--write-tree", main, fix],
                                cwd=root, capture_output=True, text=True)
        if result.returncode or result.stdout.strip() != tree:
            raise ReleaseArtifactError(f"missing or conflicting release fix {fix} on main {main}")
    return {"ref": ref, "candidate": head, "main": main, "equivalent_fixes": equivalents,
            **({"release_base": selected, "fix_head": fix_head} if fix_head is not None else {})}


def verify_publication_run(repo: str, run_id: str, tag: str, commit: str) -> None:
    """Only reuse a successful tagged build from this repository's release workflow."""
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ReleaseArtifactError("validated run id must be a positive integer")
    run = json.loads(gh("api", f"repos/{repo}/actions/runs/{run_id}"))
    if (
        run["repository"]["full_name"] != repo
        or run["event"] != "release"
        or run["path"] != ".github/workflows/release-artifacts.yml"
        or run["head_sha"] != commit
        or run["head_branch"] != tag
    ):
        raise ReleaseArtifactError("recovery run does not match the tagged product build")
    jobs = json.loads(gh("api", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"))
    builds = [job for job in jobs["jobs"] if job["name"] == "build"]
    if len(builds) != 1 or builds[0]["conclusion"] != "success":
        raise ReleaseArtifactError("recovery requires the original successful build job")
    print(f"verified successful build {run_id} for {tag}@{commit}")


def require_stable_python_update_entrypoint(
    packages: tuple[Path, ...], identity: ReleaseIdentity,
) -> None:
    # Released Python updaters invoke this module from the updated environment.
    entrypoint = "loopx/cli.py"
    source_entrypoint = f"{identity.distribution_prefix}-{identity.version}/{entrypoint}"
    for package in packages:
        try:
            if package.suffix == ".whl":
                with ZipFile(package) as archive:
                    present = entrypoint in archive.namelist()
            else:
                with tarfile.open(package, "r:gz") as archive:
                    present = any(
                        member.name == source_entrypoint and member.isfile() for member in archive
                    )
        except (BadZipFile, OSError, EOFError, tarfile.TarError) as exc:
            raise ReleaseArtifactError(f"cannot read stable Python artifact {package.name}: {exc}") from exc
        if not present:
            raise ReleaseArtifactError(
                f"stable Python updates require {entrypoint} in {package.name}"
            )


def publication_files(dist_dir: Path, identity: ReleaseIdentity) -> tuple[Path, ...]:
    packages = distribution_files(dist_dir / "packages", identity)
    files = (*packages,
             dist_dir / "SHA256SUMS", dist_dir / "RELEASE-SOURCES.json",
             *sorted((dist_dir / "runtime").iterdir()))
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise ReleaseArtifactError("publication inputs must be regular files")
    if len({path.name.casefold() for path in files}) != len(files):
        raise ReleaseArtifactError("publication names collide ignoring case")
    verify_manifest(dist_dir / "packages", dist_dir / "SHA256SUMS", identity)
    if identity.name == "loopx":
        require_stable_python_update_entrypoint(packages, identity)
    return tuple(files)


def require_stable_runtime_publication(dist_dir: Path, identity: ReleaseIdentity) -> None:
    # Resolve the policy from the reviewed publication tooling. The selected tag
    # supplies data and attested bytes, while package identity stays a static read.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from loopx.cli_commands.update_artifact import (
            validate_published_manifest,
            verify_runtime_installation_qualification,
        )
    finally:
        sys.path.pop(0)

    runtime = dist_dir / "runtime"
    try:
        manifest = validate_published_manifest(
            json.loads((runtime / "loopx-runtime.json").read_text(encoding="utf-8"))
        )
        sources = json.loads((dist_dir / "RELEASE-SOURCES.json").read_text(encoding="utf-8"))
        revision = manifest["source_revision"]
        if (
            not isinstance(sources, dict)
            or sources.get("product_tag") != identity.tag
            or sources.get("product_commit") != revision
            or manifest["package_version"] != identity.version
        ):
            raise ValueError("Bundle product identity differs from the stable runtime")
        qualification = json.loads((runtime / "qualification.json").read_text(encoding="utf-8"))
        archive = runtime / f"loopx-runtime-{revision}.tar.gz"
        verify_runtime_installation_qualification(manifest, qualification, archive, channel="stable")
    except (OSError, ValueError) as exc:
        raise ReleaseArtifactError(str(exc)) from exc


def require_release_commit(dist_dir: Path, identity: ReleaseIdentity, repo: str) -> str:
    commit = gh("api", f"repos/{repo}/commits/refs/tags/{identity.tag}", "--jq", ".sha").decode().strip()
    sources = json.loads((dist_dir / "RELEASE-SOURCES.json").read_text(encoding="utf-8"))
    if sources["product_tag"] != identity.tag or sources["product_commit"] != commit:
        raise ReleaseArtifactError("bundle product identity differs from the release tag")
    return commit


def missing_release_assets(repo: str, release_id: int, files: tuple[Path, ...]) -> list[Path]:
    assets = json.loads(gh("api", "--paginate", "--slurp",
                          f"repos/{repo}/releases/{release_id}/assets?per_page=100"))
    remote = {}
    for asset in (asset for page in assets for asset in page):
        key = asset["name"].casefold()
        if key in remote:
            raise ReleaseArtifactError("remote release names collide ignoring case")
        remote[key] = asset
    missing = []
    # Check every existing asset before the first upload; never delete or clobber.
    for path in files:
        asset = remote.get(path.name.casefold())
        if asset is None:
            missing.append(path)
            continue
        if asset["name"] != path.name:
            raise ReleaseArtifactError(f"release name collision: {asset['name']} / {path.name}")
        with tempfile.TemporaryFile() as downloaded:
            subprocess.run(["gh", "api", f"repos/{repo}/releases/assets/{asset['id']}",
                            "-H", "Accept: application/octet-stream"],
                           stdout=downloaded, check=True)
            downloaded.seek(0)
            actual = hashlib.file_digest(downloaded, "sha256").hexdigest()
        if asset["size"] != path.stat().st_size or actual != sha256(path):
            raise ReleaseArtifactError(f"immutable release asset differs: {path.name}")
    return missing


def upload_immutable(dist_dir: Path, identity: ReleaseIdentity, repo: str,
                     *, recover: bool = False, dry_run: bool = False) -> None:
    files = publication_files(dist_dir, identity)
    require_stable_runtime_publication(dist_dir, identity)
    commit = require_release_commit(dist_dir, identity, repo)
    if recover:
        for path in files:
            gh("attestation", "verify", str(path), "--repo", repo,
               "--signer-workflow", f"{repo}/.github/workflows/release-artifacts.yml",
               "--source-digest", commit, "--source-ref", f"refs/tags/{identity.tag}",
               "--deny-self-hosted-runners")
    release = json.loads(gh("api", f"repos/{repo}/releases/tags/{identity.tag}"))
    missing = missing_release_assets(repo, release["id"], files)
    if missing and not dry_run:
        gh("release", "upload", identity.tag, *(str(path) for path in missing), "--repo", repo)
    print(f"verified {len(files) - len(missing)} existing assets; "
          f"{'would upload' if dry_run else 'uploaded'} {len(missing)} missing assets")


def create_named_release(identity: ReleaseIdentity, repo: str, notes_file: Path, title: str) -> None:
    # release:published starts artifact production. Keep the old stable
    # endpoint serving a complete release while the new bundle is being built.
    gh("release", "create", identity.tag, "--repo", repo, "--verify-tag",
       "--latest=false", "--notes-file", str(notes_file), "--title", title)


def promote_latest(dist_dir: Path, identity: ReleaseIdentity, repo: str, *, execute: bool) -> None:
    files = publication_files(dist_dir, identity)
    require_stable_runtime_publication(dist_dir, identity)
    require_release_commit(dist_dir, identity, repo)
    release = json.loads(gh("api", f"repos/{repo}/releases/tags/{identity.tag}"))
    if (release.get("tag_name") != identity.tag
            or release.get("draft") is not False or release.get("prerelease") is not False):
        raise ReleaseArtifactError("Latest requires the exact published named release")
    if missing := missing_release_assets(repo, release["id"], files):
        names = ", ".join(path.name for path in missing)
        raise ReleaseArtifactError(f"cannot promote Latest with missing assets: {names}")
    if not execute:
        print(f"verified {len(files)} published assets for {identity.tag}; ready for Latest")
        return
    gh("api", "--method", "PATCH", f"repos/{repo}/releases/{release['id']}", "-f", "make_latest=true")
    latest = json.loads(gh("api", f"repos/{repo}/releases/latest"))
    if latest.get("id") != release["id"] or latest.get("tag_name") != identity.tag:
        raise ReleaseArtifactError("Latest readback differs from the verified release")
    print(f"verified GitHub Latest points to {identity.tag}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("expected-tag", help="print the tag required by package metadata")
    freeze = subparsers.add_parser("freeze-branch", help="create the version branch once at an approved main commit")
    freeze.add_argument("--repo", required=True)
    freeze.add_argument("--commit", required=True)
    select = subparsers.add_parser("select-branch", help="print the existing release tip for a clean checkout")
    select.add_argument("--repo", required=True)
    verify = subparsers.add_parser("verify-branch", help="verify candidate and main synchronization without a push")
    verify.add_argument("--repo", required=True)
    verify.add_argument("--tagged", action="store_true")
    fix = subparsers.add_parser("verify-fix", help="check a release PR merge preview against main before merging")
    fix.add_argument("--repo", required=True)
    fix.add_argument("--head", dest="fix_head", required=True, help="full reviewed PR head commit")
    validate = subparsers.add_parser("validate-tag", help="validate a release tag")
    validate.add_argument("tag")

    normalize = subparsers.add_parser("normalize-sdist", help="normalize sdist metadata")
    normalize.add_argument("--dist-dir", type=Path, required=True)
    normalize.add_argument("--source-date-epoch", type=int, required=True)

    write = subparsers.add_parser("write-checksums", help="write a canonical SHA256SUMS file")
    write.add_argument("--dist-dir", type=Path, required=True)
    write.add_argument("--output", type=Path, required=True)

    verify = subparsers.add_parser("verify-checksums", help="verify a canonical SHA256SUMS file")
    verify.add_argument("--dist-dir", type=Path, required=True)
    verify.add_argument("--checksum-file", type=Path, required=True)

    for command in (normalize, write, verify):
        command.add_argument(
            "--split", action="store_true",
            help="require the split loopx metapackage and all of its exact same-version dependencies",
        )

    install = subparsers.add_parser("verify-split-install", help="verify a clean Meta or Core runtime install against split artifacts")
    install.add_argument("--dist-dir", type=Path, required=True)
    install.add_argument("--checksum-file", type=Path, required=True)
    install.add_argument("--report", type=Path, required=True)
    install.add_argument("--core-runtime", action="store_true", help="require a clean loopx-core[runtime] install")

    recovery = subparsers.add_parser("verify-publication-run", help="verify a tagged build for publication recovery")
    recovery.add_argument("--repo", required=True)
    recovery.add_argument("--run-id", required=True)
    recovery.add_argument("--commit", required=True)
    stable = subparsers.add_parser("check-stable-runtime", help="check the tagged bundle before making it the stable default")
    stable.add_argument("--dist-dir", type=Path, required=True)

    upload = subparsers.add_parser("upload-immutable", help="resume publication without replacing existing bytes")
    upload.add_argument("--repo", required=True)
    upload.add_argument("--dist-dir", type=Path, required=True)
    upload.add_argument("--recover", action="store_true")
    upload.add_argument("--dry-run", action="store_true")

    create = subparsers.add_parser("create-named-release", help="publish the existing tag without changing Latest")
    create.add_argument("--repo", required=True)
    create.add_argument("--notes-file", type=Path, required=True)
    create.add_argument("--title", required=True)

    promote = subparsers.add_parser("promote-latest", help="verify the published bundle before moving GitHub Latest")
    promote.add_argument("--repo", required=True)
    promote.add_argument("--dist-dir", type=Path, required=True)
    promote.add_argument("--execute", action="store_true", help="move Latest after successful asset readback")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        identity = load_identity(args.project_root.resolve())
        # A workflow preflight can go stale while the bundle is downloading.
        if args.command in ("create-named-release", "upload-immutable", "promote-latest"):
            release_branch(args.project_root, identity, args.repo, tagged=True)
        if args.command == "expected-tag":
            print(identity.tag)
        elif args.command == "select-branch":
            branch = f"heads/codex/release-{identity.tag}"
            selected = _release_tip(args.repo, branch)
            if selected is None:
                raise ReleaseArtifactError(f"Missing refs/{branch}. Check access and initial freeze.")
            print(selected)
        elif args.command in ("freeze-branch", "verify-branch", "verify-fix"):
            print(json.dumps(release_branch(args.project_root, identity, args.repo,
                                            freeze=getattr(args, "commit", None),
                                            fix_head=getattr(args, "fix_head", None),
                                            tagged=getattr(args, "tagged", False))))
        elif args.command == "validate-tag":
            if args.tag != identity.tag:
                raise ReleaseArtifactError(
                    f"release tag {args.tag!r} does not match package tag {identity.tag!r}"
                )
            print(f"validated release tag {args.tag}")
        elif args.command == "normalize-sdist":
            normalize_sdist(args.dist_dir, identity, args.source_date_epoch, split=args.split)
        elif args.command == "write-checksums":
            write_manifest(args.dist_dir, args.output, identity, split=args.split)
        elif args.command == "verify-checksums":
            verify_manifest(args.dist_dir, args.checksum_file, identity, split=args.split)
        elif args.command == "verify-split-install":
            verify_split_install(args.dist_dir, args.checksum_file, args.report, identity, core_runtime=args.core_runtime)
        elif args.command == "verify-publication-run":
            verify_publication_run(args.repo, args.run_id, identity.tag, args.commit)
        elif args.command == "check-stable-runtime":
            publication_files(args.dist_dir, identity)
            require_stable_runtime_publication(args.dist_dir, identity)
            print(f"verified stable runtime publication policy for {identity.tag}")
        elif args.command == "upload-immutable":
            upload_immutable(args.dist_dir, identity, args.repo,
                             recover=args.recover, dry_run=args.dry_run)
        elif args.command == "create-named-release":
            create_named_release(identity, args.repo, args.notes_file, args.title)
        elif args.command == "promote-latest":
            promote_latest(args.dist_dir, identity, args.repo, execute=args.execute)
        else:
            parser.error(f"unsupported command: {args.command}")
    except (ReleaseArtifactError, subprocess.CalledProcessError) as exc:
        print(f"release artifact error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
