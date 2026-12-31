#!/usr/bin/env bash
set -euo pipefail
export PYTHONHASHSEED=0
release_dir="$PWD/dist/split-release-candidate"
staging_dir="$RUNNER_TEMP/split-release-sources"
meta_source="$staging_dir/loopx"
SOURCE_DATE_EPOCH="$(git show -s --format=%ct HEAD)"
export SOURCE_DATE_EPOCH
python packages/loopx-core/prepare.py --distribution loopx --output "$meta_source"
uv build --no-create-gitignore --sdist --wheel --out-dir "$release_dir/packages" "$meta_source"
while IFS= read -r requirement; do
  distribution=${requirement%%==*}
  source_dir="$staging_dir/$distribution"
  python packages/loopx-core/prepare.py --distribution "$distribution" --output "$source_dir"
  uv build --no-create-gitignore --sdist --wheel --out-dir "$release_dir/packages" "$source_dir"
done < "$meta_source/requires-release.txt"
runtime_source="$staging_dir/loopx-node-runtime"
python packages/loopx-core/prepare.py --distribution loopx-node-runtime --output "$runtime_source"
uv build --no-create-gitignore --sdist --out-dir "$release_dir/packages" "$runtime_source"
runtime_version="$(cat "$runtime_source/VERSION")"
export LOOPX_DESKTOP_NODE_CACHE_DIR="$RUNNER_TEMP/split-node-archives"
python -c 'import runpy; print(*runpy.run_path("scripts/desktop_node_sidecar.py")["NODE_SIDECAR_TARGETS"], sep="\n")' > "$staging_dir/node-targets.txt"
while IFS= read -r target; do
  LOOPX_NODE_RUNTIME_TARGET="$target" uv build --no-create-gitignore --wheel \
    --out-dir "$release_dir/packages" "$release_dir/packages/loopx_node_runtime-$runtime_version.tar.gz"
done < "$staging_dir/node-targets.txt"
python scripts/release_artifacts.py normalize-sdist --split --dist-dir "$release_dir/packages" \
  --source-date-epoch "$SOURCE_DATE_EPOCH"
python scripts/release_artifacts.py write-checksums --split --dist-dir "$release_dir/packages" \
  --output "$release_dir/SHA256SUMS"
python scripts/release_artifacts.py verify-checksums --split --dist-dir "$release_dir/packages" \
  --checksum-file "$release_dir/SHA256SUMS"
git rev-parse HEAD > "$release_dir/SOURCE_COMMIT"
echo "source_commit=$(git rev-parse HEAD)" >> "$GITHUB_OUTPUT"
