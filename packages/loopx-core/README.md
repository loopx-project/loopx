# Standalone core distribution candidate

This opt-in source build installs the existing CLI and TypeScript task runtime
without the Chat package, web assets or canary fleet. It uses the same state,
authority, validation and recovery owners as the ordinary distribution. It does
not start a workspace, install a model host or change existing defaults.

Build from a source checkout, then install into a **new** virtual environment:

```sh
uv run --extra test python packages/loopx-core/prepare.py --output /tmp/loopx-core-source
uv build /tmp/loopx-core-source --out-dir /tmp/loopx-core-dist
uv venv /tmp/loopx-core-env
uv pip install --python /tmp/loopx-core-env/bin/python /tmp/loopx-core-dist/loopx_core-*.whl
/tmp/loopx-core-env/bin/loopx --help
/tmp/loopx-core-env/bin/loopx doctor --installation-only --deep --format json
```

For a fresh project with Codex CLI on PATH and an approved independent check,
start a read-only task from the goal text. The existing Codex installation
supplies the model and login.

```sh
loopx start-goal --execute --host codex-cli --project . \
  --goal-text "Read the inventory and check the total." \
  --validation-command-json '["./check-inventory"]'
```

Use an existing project check that independently verifies the result. A
Codex CLI installation with permission-profile support can also write a first
artifact in a selected directory.

```sh
loopx start-goal --execute --host codex-cli --project . --write-dir reports \
  --goal-text "Write a checked inventory total to reports/total.txt." \
  --validation-command-json '["./check-inventory-report"]'
```

Keep the checker and its verification rules outside the writable directory.
The Codex filesystem sandbox allows writes in that directory. Core keeps the
registration, task state and settlement outside the write grant. Repeat the
same directory and check when recovering the original task.

A configured generic CLI caller can still supply its approved v1 adapter.

```sh
loopx start-goal --execute --project . --goal-text "Create and check an inventory report." \
  --host-adapter-command-json "$adapter_argv" --validation-command-json "$validator_argv"
```

Core registers the local Goal and worker, creates one task, then runs the
existing checked Turn. It checks for the selected Codex binary and checks the
configured command paths before the first registration on POSIX. For generic
adapter and check commands on Windows it checks absolute paths. Correct an
unavailable program in the launch configuration and repeat the same goal.
Repeat the original invocation after an interruption, including during
registration. It continues the saved attempt or returns the checked result.
If the worker finished but the independent check did not pass, the command
retains the worker's result and reports the original Turn key. Once the checker
is ready, repeat the same command with `--retry-failed-turn`. This continues
checking and settling the original Turn without rerunning the worker or
registering new work. Repeating a completed retry returns the existing receipt.
The `--guided` route remains available for an existing project or an interactive
host.

Python 3.11+ is required. Import and help work before Node is installed.
Without Node or a running Effect daemon, `loopx status --format json` in a
fresh project or with a valid empty registry reports zero Goals and
`node_unavailable`. Registered Goal status, projection-cache operations and
governed tasks require the TypeScript runtime. The first
task checks the caller's Node before creating Goal state, including when the
Effect daemon is already running. If it reports `node_unavailable`, install or
activate Node.js 24.21.0+ on PATH, run `loopx doctor --deep`, and repeat the
same start command.
Execution also requires the existing SQLite reliability checks and the selected
host's prerequisites.
Use the existing `turn run-once --host generic-cli` entry, a separate validation
command, `turn inspect-journal` and `--resume-turn-key` for execution and recovery.

When recovering a generic CLI Turn with a saved result, use the original
`--resume-turn-key`, Goal, Agent, and approved project path. Omit
`--host-adapter-command-json` and `--host-adapter-request-schema`. If the result
still needs validation, supply its independent `--validation-command-json`.
An already settled result can be read back without either command. The recovery
decision asks for the adapter if the original Turn needs another Host attempt.

Start with one natural-language goal in your existing model host:

```sh
loopx start-goal --guided --project . --goal-text "Create and check an inventory report."
```

Follow its returned host choice and ordered transaction. The preview preserves
the exact goal text and writes no state. Its project bootstrap, fresh identity
registration, session binding and subsequent Todo/guard commands execute in
this standalone distribution through their existing owners. Generated commands
use this environment's Python with `-I -m loopx.entrypoint`, so continuation and
installation diagnosis keep using the same core even when PATH or PYTHONPATH
points to another installation. An explicit global `--cli-bin` retains the
caller's selected executable. Deep diagnosis still requires recorded module and
console entrypoints; redirected or missing records fail. The host supplies
the model, tools and scheduler; the wheel does not provide them or activate an
optional capability from goal wording. `connect` and `configure-goal` remain
available for explicit setup. Create work through `todo add`. With an explicitly
selected `generic-cli` v1 adapter and an independent validator, `turn run-once
--execute` prepares a missing lease for the eligible Todo before dispatch.
Completion and recovery use the original captured lease generation. Recovery
refuses a renewed, released or replaced lease. The ordinary `todo claim`
command is available for explicit preparation.
The installed-only qualification in
[`tests/test_core_distribution.py`](../../tests/test_core_distribution.py)
exercises setup, independent result validation, process loss, replay and refusal.
No model service, credentials or paid task execution is supplied by this wheel.

To view the same work in your browser, install the matching
[`loopx-workspace` wheel](../loopx-workspace/README.md) in this environment and
start `loopx dashboard` with the original registry.

Core keeps the benchmark catalog and the four-arm contract it references.
Install the matching [Benchmark Toolkit wheel](../loopx-capability-benchmark-toolkit/README.md)
to run `loopx benchmark` or use registered analysis packs in Workspace.
`loopx capability show benchmark-toolkit` reports availability and installation
guidance. Normal discovery leaves benchmark execution unloaded.

Ordinary Core goal previews omit Issue Fix command templates. Install the
[matching workflow wheel](../loopx-capability-issue-fix/README.md) to select
`--capability-route issue-fix` or run `loopx issue-fix`. Core retains existing
PR-wait observations, confirmed review reconciliation, and their state.
The installed context qualification
in [`test_installed_core_context.py`](../../tests/control_plane/test_installed_core_context.py)
executes the existing `quota context-project`, `context-read` and `context-hook`
commands: incomplete delivery cannot establish a baseline, revisions preserve
complete constraints, compaction requires recovery, and changed capture bytes
are refused. Its native events are protocol fixtures; they do not establish
model retention or installed-host adoption.

`capability show agent-turn-recall` reports the optional recall implementation
as unavailable in Core alone. Install the [matching recall wheel](../loopx-capability-agent-turn-recall/README.md)
in the Core environment to make its existing command available. Recall starts
only with the existing explicit Goal/Agent configuration. When the implementation
is unavailable, an enabled Goal records that fact and continues the task.
Outcome ingest uses its own configuration and recovery path.

`capability show pull-request-review` reports whether the [matching PR review
wheel](../loopx-capability-pull-request-review/README.md) is installed. Core
retains its catalog and settings. The add-on provides the existing `pr-review`
command on explicit use. Removing it preserves review settings and checkpoints.

### Standard CLI composition

Install `loopx-core[standard]` to select Agent Turn Recall, Pull Request Review
and Issue Fix together. Build the three companion wheels into the same
directory as the Core wheel, using the same checkout. Set `LOOPX_CORE_WHEEL`
to the absolute path of the Core wheel you built. Run the preparation commands
with pip on a networked machine that matches the offline target platform and
Python version.

```sh
wheelhouse=$(dirname "$LOOPX_CORE_WHEEL")
for capability in agent-turn-recall pull-request-review issue-fix; do
  distribution="loopx-capability-$capability"
  python packages/loopx-core/prepare.py --distribution "$distribution" --output "/tmp/$distribution-source"
  uv build --wheel "/tmp/$distribution-source" --out-dir "$wheelhouse"
done
python -m pip download --only-binary=:all: --find-links "$wheelhouse" \
  --dest "$wheelhouse" "${LOOPX_CORE_WHEEL}[standard]"
```

Copy the wheel directory to the offline machine. Set `LOOPX_CORE_WHEEL` to the
copied Core wheel's absolute path and `LOOPX_CORE_PYTHON` to the interpreter of
a new environment or the matching Core environment.

```sh
wheelhouse=$(dirname "$LOOPX_CORE_WHEEL")
uv pip install --offline --no-index --find-links "$wheelhouse" \
  --reinstall-package loopx-core --python "$LOOPX_CORE_PYTHON" \
  "${LOOPX_CORE_WHEEL}[standard]"
"$LOOPX_CORE_PYTHON" -I -m loopx.entrypoint capability list --format json
```

The reinstall option reads the selected wheel's metadata when an earlier
source build of the same version is already installed.

Each ability can also be installed on its own. Use the existing commands and
Goal settings to select a workflow. To return to Core-only installation,
uninstall the three companion wheels in the same environment:

```sh
uv pip uninstall --python "$LOOPX_CORE_PYTHON" \
  loopx-capability-agent-turn-recall loopx-capability-pull-request-review loopx-capability-issue-fix
```

To add optional Material Lifecycle workflows (inventory, migration,
ranked-entry rebuild, and bounded rerank previews), build and install the
matching [material-lifecycle wheel](../loopx-capability-material-lifecycle/README.md).
Core retains only the lazy package entry and catalog metadata; existing
material stores remain intact on rollback.

To add optional Content Operations and Value Connectors workflows (media
compositions, reference catalogs, layout templates, and connector probes), build
and install the matching [content-ops wheel](../loopx-capability-content-ops/README.md).
Core retains `loopx.capabilities.content_ops.surface` (shared with
`loopx-capability-issue-fix`) and catalog metadata; existing media intents and
reference catalogs remain intact on rollback.

To add optional Explore orchestration (frontier/multi-branch planning, replay,
external-evidence observation, and read-only citation export) alongside the
standalone `deepresearch` evidence ledger and `external-evidence` commands, build
and install the matching [research workflow wheel](../loopx-capability-research/README.md).
Core retains Explore's result-event schema, lightweight projection, and Goal
permission/settlement validation; existing project ledgers remain readable and
unmodified on rollback.

### Optional private Node runtime

Install `loopx-core[runtime]` to select the matching `loopx-node-runtime`
platform wheel. Its private package directory contains the pinned official Node
executable, its complete upstream license and payload hashes. It installs no
shared `node` command; bare Core and the split `loopx` metapackage do not depend
on it. Node and LoopX package versions remain separate.

Build the companion sdist and host wheel from the same checkout into the Core
wheelhouse, then install the extra and select the private executable explicitly:

```sh
python packages/loopx-core/prepare.py --distribution loopx-node-runtime --output /tmp/loopx-node-runtime-source
uv build /tmp/loopx-node-runtime-source --sdist --out-dir "$wheelhouse"
uv build "$wheelhouse/loopx_node_runtime-"*.tar.gz --wheel --out-dir "$wheelhouse"

uv pip install --offline --no-index --find-links "$wheelhouse" \
  --python "$LOOPX_CORE_PYTHON" "${LOOPX_CORE_WHEEL}[runtime]"
export LOOPX_NODE_BIN="$("$LOOPX_CORE_PYTHON" -I -m loopx_node_runtime)"
"$LOOPX_CORE_PYTHON" -I -m loopx.entrypoint doctor --deep
```

An existing service keeps its current executable until an explicit restart.
Uninstalling `loopx-node-runtime` preserves Core and existing commands; clear
or replace `LOOPX_NODE_BIN` before the next launch. macOS wheels require 14+
(conservative for Node's 13.5 minimum), Linux wheels require glibc 2.28+, and
Windows arm64/x64 wheels are build targets whose native execution still needs
per-platform qualification. Cross-building another target uses
`LOOPX_NODE_RUNTIME_TARGET`; see the
[companion README](../loopx-node-runtime/README.md).

The candidate owns the same `loopx` import namespace and console command as the
ordinary distribution. Do not co-install or overlay them. Return to the ordinary
installation by switching back to its environment; preserve task state and
reconcile the original attempt before changing an execution owner. There is no
new default, migration, automatic upgrade, PyPI publication or platform release.
Doctor rejects ordinary/Core installations that claim the same runtime files,
even when both packages have the same version. Recover in a clean environment;
uninstalling one overlapping package can remove files owned by the other.

Use `loopx update check` and `loopx update plan` to read the active Python
installation owner. To try a newer split release, install its matching package
set in a separate environment and run `loopx doctor --installation-only --deep`
from that environment before switching the executable. Doctor checks every
companion pinned by the installed split `loopx` metapackage. It reports missing
pins and the matching versions to install. Standalone Core checks companions
when they are installed.

Core, Workspace, the capability wheels and the split metapackage can be built
from the same checkout. Core still carries built-in capability, host and CLI
dependencies. The [small-kernel RFC](../../docs/architecture/rfcs/monorepo-distribution-split-v0.md)
tracks the remaining dependency reductions, public release qualification,
native and IM adoption, and measured complexity and coverage.
