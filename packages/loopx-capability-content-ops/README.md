# Optional Content Operations & Value Connectors for LoopX Core

Install `loopx-capability-content-ops` into a matching standalone `loopx-core`
environment to enable `loopx content-ops` (media compositions, image/generation
intents, reference catalogs, layout templates, item lifecycle, and queue
projections) and `loopx value-connectors` (install checks, source maps, public
GitHub probes, and gated connector plans).

Core (`loopx-core`) retains only the catalog metadata, package entries, and
`loopx.capabilities.content_ops.surface` (shared with `loopx-capability-issue-fix`).
Installing `loopx-capability-content-ops` adds no separate Goal write authority
and keeps all external/paid operations behind explicit approval gates. The
ordinary `loopx` distribution already includes these modules.

Build from the same checkout as the Core wheel and install it into that
environment:

```sh
uv run --extra test python packages/loopx-core/prepare.py \
  --distribution loopx-capability-content-ops --output /tmp/loopx-content-ops-source
uv build --wheel /tmp/loopx-content-ops-source --out-dir /tmp/loopx-content-ops-dist
uv pip install --python /tmp/loopx-core-env/bin/python \
  /tmp/loopx-content-ops-dist/loopx_capability_content_ops-*.whl
```

Check readiness with `loopx doctor --installation-only` and inspect
`loopx capability show content-ops` and `loopx capability show value-connectors`.

Primary commands:

- `loopx content-ops template-list --format json`
- `loopx content-ops aggregate-packets --format json`
- `loopx value-connectors install-check --format json`
- `loopx value-connectors source-map --format json`

To roll back to Core-only operation, run:

```sh
uv pip uninstall --python /tmp/loopx-core-env/bin/python loopx-capability-content-ops
```

Existing project media intents and reference catalogs remain intact on disk and
resume cleanly once the matching wheel is reinstalled.
