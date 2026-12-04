# LoopX split metapackage

The split `loopx` metapackage installs matching versions of Core, Workspace,
and the companion distributions staged by the Core preparer. Core owns the
`loopx` command. The metapackage wheel contains distribution metadata.

Stage the metapackage from the same checkout as its dependencies.

```sh
uv run --extra test python packages/loopx-core/prepare.py --distribution loopx --output /tmp/loopx-meta-source
uv build /tmp/loopx-meta-source --out-dir /tmp/loopx-split-dist
```

Put the matching Core, Workspace, and companion wheels in the same directory.
Qualify installation in an empty environment by requesting `loopx` and
checking the resolved distribution versions and the installation Doctor.
See the [distribution RFC](../../docs/architecture/rfcs/monorepo-distribution-split-v0.md)
for release and upgrade acceptance.

## Switch from a monolithic installation

Install the complete matching set from the verified wheelhouse in a separate
Python environment. Keep the original environment available for rollback. An
in-place pip upgrade can remove files the split packages still need. The
`loopx` command can be missing after a successful `pip check`.

Quiesce the existing execution owner and reconcile outstanding effects before
switching. Run `loopx --format json doctor --installation-only --deep` in the
new environment and read back an accepted result with the original registry
and runtime root. Select the original environment to roll back.

If an in-place upgrade has removed the command, reinstall the complete matching
set from the verified wheelhouse, then repeat Doctor and the result readback.
