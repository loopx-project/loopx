"""Verify installed or vendored LoopX meter assets against the pinned upstream npm archive."""
import argparse
import base64
import hashlib
from pathlib import Path
import tarfile

PINNED_SHA512 = "5GwcLcZd6IqCdrGTTPcoKqbJk8cCWHHsoTHR/uQGZKT29CFcnJEg69qisGbKesQpzxRq9yQO4lBgsaZ8SawcGQ=="

def verify(archive_path: Path, assets_dir: Path) -> None:
    actual = base64.b64encode(hashlib.sha512(archive_path.read_bytes()).digest()).decode()
    if actual != PINNED_SHA512:
        raise ValueError("archive integrity mismatch")
    files = sorted(p for p in assets_dir.rglob("*") if p.is_file())
    expected = (Path(__file__).with_name("assets.txt")).read_text().splitlines()
    if [p.relative_to(assets_dir).as_posix() for p in files] != expected:
        raise ValueError("asset inventory mismatch")
    with tarfile.open(archive_path) as archive:
        for path, key in zip(files, expected, strict=True):
            entry = archive.getmember(f"package/{key}")
            if not entry.isfile() or path.is_symlink() or path.read_bytes() != archive.extractfile(entry).read():
                raise ValueError(f"vendored asset mismatch: {key}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("assets", type=Path)
    args = parser.parse_args()
    verify(args.archive, args.assets)
    print("Verified pinned archive and all vendored files")
