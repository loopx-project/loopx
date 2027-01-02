# Self-hosted Domain Operator example

Run a standalone LoopX extension from a directory outside the Core checkout.
The operator checks three independent conditions on an allocation snapshot.
The state must satisfy the domain schema, match the configured PostgreSQL
store binding, and request at most the reserved quantity. The result carries
the check verdicts and a digest of the submitted state.

The paired clean-room CRD manifest `domain-pack.manifest.json` declares the
same operator under `loopx_domain_pack_manifest_v0`, composes offline built-in
LoopX capabilities (`change-quality-qualification`, `public-safe-outbound`)
verified against `CapabilityRegistry`, binds an isolated `self_hosted_postgres`
`domain_state_projection` (`core_schema_coupling: false`,
`zero_egress_required: true`), and registers a read-only `cli_tools` entry
(`allocation-check`).

## Runtime boundary

Set `LOOPX_BYOC_ZERO_EGRESS=1` when launching a Linux LoopX process in a
loopback-only network namespace. For example, start a prepared LoopX image
with Docker's [none network](https://docs.docker.com/engine/network/drivers/none/),
all capabilities dropped, and privilege elevation disabled.

```sh
docker run --rm --network none --cap-drop ALL \
  --security-opt no-new-privileges \
  -e LOOPX_BYOC_ZERO_EGRESS=1 your-loopx-image loopx doctor --format json
```

Check `byoc_zero_egress.ready` in Doctor's result. LoopX refuses ordinary
commands when the requested isolation is unavailable. Use the reason field to
correct the launch. Use one isolated namespace for the workload and its
approved local services, with separate data volumes and no host service
sockets or relays. Keep that isolation in place for the lifetime of the
workload and its children. PostgreSQL or its HTTPS authority gateway can
listen on loopback inside that namespace. Continue to use the existing
[RemoteAuthority client](../coordination/remote-authority-client.ts) and its
TLS, credential, and store identity checks when using the remote authority
protocol. Store configuration and credentials belong to that deployment.

Usage reporting is suspended for the BYOC process and its children, including
an installation with saved consent. Restart with the mode unset or set to
`0` to use ordinary networking and the saved telemetry preference.

## Mount the example

Run these commands inside the chosen LoopX environment. The hard-coded
identity and JSON packet below are synthetic. In a real deployment, use a
snapshot obtained from your own store and the configured store identity
established by the authority owner. The extension checks the binding against
the supplied configuration and carries no credentials.

```sh
operator_dir=$(mktemp -d)
cp examples/byoc-domain-operator-template/{extension.toml,loopx-byoc-operator,request.example.json} "$operator_dir"/
export PATH="$operator_dir:$PATH"
export LOOPX_BYOC_EXAMPLE_STORE_ID=postgresql:0123456789abcdef0123456789abcdef

loopx extension install --manifest "$operator_dir/extension.toml" --execute
loopx extension enable loopx-byoc-operator-example --execute
loopx extension doctor loopx-byoc-operator-example --execute --format json
loopx extension run loopx-byoc-operator-example \
  --input-json "$operator_dir/request.example.json" --execute --format json
```

Look for a ready provider and `provider_result.accepted: true`. Change the
requested quantity to exceed the reservation to see an allocation rejection.
Set a different canonical store identity to see a binding rejection. Doctor
checks the external executable and the shape of its deployment binding. The
store owner verifies the database connection and selects the authority.
The extension's result remains a local verifier judgment. Core owns Goal
acceptance, leases, and settlement.

Run `loopx extension disable loopx-byoc-operator-example --execute` to
disable the operator. Keep the external executable path available while the
revision is in use. Re-run Extension Doctor after changing deployment inputs.

## Qualify the offline verifier and context fold

From a LoopX Git checkout with pytest, the test dependencies, Node.js with
native TypeScript support and a local Docker engine, run:

```sh
LOOPX_BYOC_TEST_IMAGE=python:3.12-slim ./scripts/qualify-byoc-verifier-fold.sh
```

The qualification requires a cached image and fails if the image is missing.
Docker uses `--pull never`. The test installs and runs the committed example in
two isolated containers, checks both store-binding verdicts, and renders the
resulting next request with the Codex CLI and generic CLI serializers. For
each generic CLI verdict, a local process reads stdin and returns its byte
count and SHA-256 digest for comparison with the checked request. The snapshot
provider and VerifiedClose reader are reference implementations.
