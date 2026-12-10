# LoopX Domain Pack reference extension

Run the public pipeline and revision-approval samples through `loopx extension
run`. The extension returns the actual operator output, the public sample
source revision and digest, and the disposable checkout commit. It accepts a
sample name. Each sample uses its bundled input and independently specified
expected trace.

This package is optional and has no LoopX permissions. It requires Python
3.11+, the Node.js version required by LoopX Core, Git, and a Core build with
the Domain Pack worktree runner. It reuses the installed Core's manifest
validator and live BYOC guard.

## Build from public source

For the initial proposal, the two prerequisites are the public sample commit
[`112a944074c8`](https://github.com/loopx-project/loopx/pull/10709) and the
Core runner commit
[`4f8d80d63cbb`](https://github.com/loopx-project/loopx/pull/10711).
Use a local wheelhouse that contains a Core wheel built from that runner
revision, together with its dependencies. The preparation command uses a
sample commit already present in the local repository and records the
source hash in the wheel. After the sample files land in the default branch,
omit `--sample-ref` to use the checked-out commit.

```sh
python packages/loopx-domain-pack-reference/prepare.py \
  --sample-ref 112a944074c8fea32167ab169a1e87e16bacd95b \
  --output "$reference_source"
uv build --wheel "$reference_source" --out-dir "$wheelhouse"
```

## Install, run and disable

Create a dedicated Python environment from the wheelhouse. Run the installed
environment with its package files and expected traces on a read-only mount,
a writable temporary directory, and the existing unprivileged Linux
loopback-only profile. The ordinary worktree smoke in the examples directory
continues to run with local permissions and reports its M3 write-boundary
refusal.

```sh
uv venv "$reference_env"
uv pip install --offline --no-index --find-links "$wheelhouse" \
  --python "$reference_env/bin/python" loopx-domain-pack-reference
```

After entering the isolated profile, activate that environment, enable the
BYOC guard, and choose a writable activation file. The LoopX command reads the
manifest from the installed reference package.

```sh
. "$reference_env/bin/activate"
export LOOPX_BYOC_ZERO_EGRESS=1
manifest=$(python -c 'from pathlib import Path; import loopx_domain_pack_reference as p; print(Path(p.__file__).with_name("extension.toml"))')
loopx extension install --manifest "$manifest" --state-file "$reference_state" --execute

printf '%s\n' '{"schema_version":"loopx_domain_pack_reference_request_v0","sample":"pipeline"}' |
  loopx extension run loopx-domain-pack-reference --input-json - --state-file "$reference_state" --format json --execute

printf '%s\n' '{"schema_version":"loopx_domain_pack_reference_request_v0","sample":"interaction"}' |
  loopx extension run loopx-domain-pack-reference --input-json - --state-file "$reference_state" --format json --execute
```

The expected output traces are `[3, 4, 6]` and `[0, 0, 0, 0, 0, 1]`.
Omit `--execute` on `run` to preview the invocation. If the Core runner is
absent, the provider doctor refuses activation. A missing BYOC profile,
a non-loopback interface, or a writable oracle mount prevents execution.

```sh
loopx extension disable loopx-domain-pack-reference --state-file "$reference_state" --execute
loopx extension list --state-file "$reference_state" --format json
```

The disabled state prevents another run. The results cover these two public
L0/L1 reference samples. Formal Tier-2 adjudication, performance acceptance,
and a public package release are separate.
