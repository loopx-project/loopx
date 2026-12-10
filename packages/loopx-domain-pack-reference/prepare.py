"""Stage a reference wheel source tree with the canonical public sample."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
REPOSITORY = PACKAGE.parents[1]
SAMPLE = Path("examples/control_plane/domain-pack-local-worktree-smoke.py")
PROVIDER = Path("src/loopx_domain_pack_reference")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sample-ref", default="HEAD")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output must name a new directory")

    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{args.sample_ref}^{{commit}}"],
        cwd=REPOSITORY,
        text=True,
    ).strip()
    sample = subprocess.check_output(["git", "show", f"{commit}:{SAMPLE}"], cwd=REPOSITORY)
    provider = args.output / PROVIDER
    provider.mkdir(parents=True)
    for name in ("pyproject.toml", "README.md"):
        shutil.copyfile(PACKAGE / name, args.output / name)
    shutil.copyfile(REPOSITORY / "LICENSE", args.output / "LICENSE")
    for name in ("__init__.py", "cli.py", "extension.toml", "run.mjs", "cases.json"):
        shutil.copyfile(PACKAGE / PROVIDER / name, provider / name)
    sample_file = provider / SAMPLE
    sample_file.parent.mkdir(parents=True)
    sample_file.write_bytes(sample)
    (provider / "sample-source.json").write_text(
        json.dumps({"commit": commit, "sha256": hashlib.sha256(sample).hexdigest()}) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
