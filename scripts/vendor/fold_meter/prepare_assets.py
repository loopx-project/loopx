"""Copy the verified upstream tokenizer subset into a clean checkout before building."""
import argparse
import base64
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import tarfile
from verify_vendor import PINNED_SHA512, verify

def prepare(archive_path: Path, checkout: Path) -> None:
    dest = checkout / "loopx" / "control_plane" / "meter_assets"
    if dest.exists():
        verify(archive_path, dest)
        return
    expected = Path(__file__).with_name("assets.txt").read_text().splitlines()
    with archive_path.open("rb") as infile:
        if base64.b64encode(hashlib.file_digest(infile, "sha512").digest()).decode() != PINNED_SHA512:
            raise ValueError("archive integrity mismatch")
        infile.seek(0)
        with TemporaryDirectory(dir=dest.parent) as tmp, tarfile.open(fileobj=infile) as archive:
            staging = Path(tmp) / "meter_assets"
            for key in expected:
                rel = Path(key)
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"invalid relative path: {key}")
                entry = archive.getmember("package/" + key)
                if not entry.isfile():
                    raise ValueError(f"unexpected archive member: {key}")
                output = staging / rel
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(archive.extractfile(entry).read())
            verify(archive_path, staging)
            staging.rename(dest)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("checkout", type=Path)
    args = parser.parse_args()
    prepare(args.archive, args.checkout)
