# Optional Node runtime

This separately installed package carries the pinned official Node executable in
`loopx_node_runtime/`, its complete upstream `LICENSE.node`, and archive/payload
hashes in `runtime.json`. `LicenseRef-Node-js` refers to that full upstream
license, including third-party notices; the packaging code is Apache-2.0. It supplies no shared `node` command, npm, lifecycle
manager or automatic runtime selection. Bare Core and Meta do not depend on it.
The Python distribution version follows the LoopX release; Node's version comes
from `scripts/desktop_node_sidecar.py`, the existing artifact owner.

Prepare and build from a LoopX checkout:

```sh
python packages/loopx-core/prepare.py --distribution loopx-node-runtime --output /tmp/node-source
uv build /tmp/node-source --sdist --out-dir /tmp/node-dist
uv build /tmp/node-dist/loopx_node_runtime-*.tar.gz --wheel --out-dir /tmp/node-dist
uv pip install --python /path/to/environment/python /tmp/node-dist/loopx_node_runtime-*.whl
```

The sdist carries build sources, not a binary or Core import dependency. Wheel
builds download and verify the official archive. Set `LOOPX_DESKTOP_NODE_CACHE_DIR`
to a preseeded directory named with the official archive filenames for offline
builds. Invalid cached archives are re-fetched and verified before use. `LOOPX_NODE_RUNTIME_TARGET` accepts
the Desktop owner's six target triples for cross-building. Only native builds
execute Node; a cross-built wheel does not prove platform execution.

Select the private executable using the same Python environment as Core:

```sh
export LOOPX_NODE_BIN="$(python -m loopx_node_runtime)"
loopx doctor --deep
```

An existing service keeps its executable until an explicit restart. Uninstalling
this package preserves Core and existing commands; clear `LOOPX_NODE_BIN` or
select another supported Node before restarting. Upgrade and rollback use the
same private path and do not restart a running service automatically.

Targets are macOS 14+ arm64/x64 (conservative for Node's 13.5 minimum), Linux
glibc 2.28+ arm64/x64 and Windows arm64/x64. Node's OS/kernel prerequisites still
apply. These are build targets, not a completed execution matrix. The split
candidate workflow builds all six targets and qualifies its native Linux x64
wheel. Install `loopx-core[runtime]` from the matching candidate wheelhouse to
select this package; bare Core and Meta omit it. Candidate upload is not public
publication or proof that cross-built targets execute correctly.
