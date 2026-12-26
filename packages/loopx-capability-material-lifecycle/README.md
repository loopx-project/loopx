# Optional Material Lifecycle workflow for LoopX Core

Install `loopx-capability-material-lifecycle` into a matching standalone
`loopx-core` environment to enable the backup-safe `loopx material-lifecycle`
commands (architecture contract, deterministic wave rerank previews, and
project-local `loopx-material` skill management), plus the inventory,
migration, lifecycle, rebuild, ranked-state repair, and settlement modules.

Core (`loopx-core`) retains only the lazy capability package entry, catalog
metadata, and documentation. Installing `loopx-capability-material-lifecycle`
adds no separate Goal write authority and never mutates source stores or Core
state by default. The ordinary `loopx` distribution already includes these
modules.

Build from the same checkout as the Core wheel and install it into that
environment:

```sh
uv run --extra test python packages/loopx-core/prepare.py \
  --distribution loopx-capability-material-lifecycle --output /tmp/loopx-material-lifecycle-source
uv build --wheel /tmp/loopx-material-lifecycle-source --out-dir /tmp/loopx-material-lifecycle-dist
uv pip install --python /tmp/loopx-core-env/bin/python \
  /tmp/loopx-material-lifecycle-dist/loopx_capability_material_lifecycle-*.whl
```

Check readiness with `loopx doctor --installation-only` and inspect
`loopx capability show material-lifecycle`.

Primary commands:

- `loopx material-lifecycle architecture --format json`
- `loopx material-lifecycle plan-wave-rerank --input - --format json`
- `loopx material-lifecycle skill-status --project .`

To roll back to Core-only operation, run:

```sh
uv pip uninstall --python /tmp/loopx-core-env/bin/python loopx-capability-material-lifecycle
```

Existing project material stores and Goal records remain intact on disk and
resume cleanly once the matching wheel is reinstalled.
