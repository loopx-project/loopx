---
title: "DeepSeek Harness integration with LoopX"
description: "Run bounded DeepSeek Harness agent sessions under LoopX goals, quota and validation. Configure the dsh executable and verify its control-plane boundary."
---

# DeepSeek Harness Connector

Status: public-safe v0 connector for using DeepSeek Harness (`dsh`) as a
bounded agent execution host behind LoopX.

DeepSeek Harness is an open-source agent harness by DeepSeek AI. LoopX does not
replace dsh's model loop, tools, sandbox, or session log. Instead, the connector
lets LoopX govern one dsh-backed work segment at a time through the existing
LoopX Turn protocol:

```text
LoopX quota should-run
    -> loopx turn run-once
    -> loopx.hosts.dsh adapter (python -m loopx.hosts.dsh)
    -> OAR / dsh executable
    -> typed loopx_turn_result_v0
    -> independent validator
    -> LoopX writeback + quota spend
```

## What This Connector Adds

- A thin adapter, now a host-adapter subpackage at
  `loopx/hosts/dsh/` (run with `python -m loopx.hosts.dsh`; the
  historical `scripts/dsh_turn_host_adapter.py` launcher still works),
  that translates
  `loopx_turn_host_request_v0` into one bounded dsh session prompt and parses
  the model's final JSON result back into `loopx_turn_result_v0`.
- A `deepseek-harness` agent type in LoopX onboarding so users can request the
  exact host instead of the generic `other-agent`.
- Ordinary DSH Turns use OAR to open the native session.

## Install

Install the [DSH CLI](https://www.npmjs.com/package/@deepseek-ai/dsh) and
check `dsh --version` in the account that runs LoopX. Use a compatible Node
version for the selected CLI. The ordinary route uses the executable on PATH
or an explicit `--dsh-runtime-bin` (`--runtime-bin` on the adapter). Installing
the Python SDK alone does not provide this route.

Configure the operator credential and optional endpoint as described below.
LoopX resolves the home from `--dsh-home`, then `DSH_HOME`, then
`<workspace>/.local/.dsh-sessions`. Ordinary OAR launches reject custom
Cordis patches. Use the separate native operation module for custom compositions.

## Onboard

```bash
loopx doctor --agent-type deepseek-harness

loopx agent-onboard \
  --agent-type deepseek-harness \
  --project . \
  --goal-id <goal-id> \
  --agent-id deepseek-worker \
  --available-capability shell
```

`deepseek-harness` maps to the generic CLI agent loop and uses
`--runtime-profile generic_cli` in quota/heartbeat commands.

## Run One Governed Turn

```bash
loopx turn run-once \
  --goal-id <goal-id> \
  --agent-id deepseek-worker \
  --host generic-cli \
  --execution-mode isolated-headless \
  --project "$PWD" \
  --host-adapter-request-schema loopx_turn_host_request_v1 \
  --host-adapter-command-json '["python3", "-m", "loopx.hosts.dsh", "--dsh-home", "/path/to/dsh-home", "--model", "deepseek-flash"]' \
  --validation-command-json '["python3", "/path/to/verify-postcondition.py"]' \
  --execute
```

The adapter uses `<workspace>/.local/.dsh-sessions/` as its workspace-local
DSH home by default. Override it with `--dsh-home <path>`; the historical
`--session-root` spelling remains an adapter-command compatibility alias.
Session persistence itself is owned by the selected dsh composition and is not
implied by the home-directory name.

An adapter can derive a local lineage identifier for the request. Only a
confirmed native session and its saved binding establish ordinary managed
continuity. Do not use a matching directory or derived identifier as evidence
that an earlier session belongs to this Turn.

### Task identity and context lifetime / 任务身份与上下文生命周期

`--iteration-context fresh` selects a session scoped to the current Turn key;
retrying that same transaction keeps its identity. The default
`resume` retains the Goal/Agent/Todo lineage behavior described
above. A durable Agent identity is not a reason to reuse another Todo's task
packet or chat context. Independent questions should select fresh context;
continuations must keep the exact task lineage and refresh explicit inputs.

The built-in DSH adapter forwards `LOOPX_TURN_GOAL_ID`,
`LOOPX_TURN_AGENT_ID`, `LOOPX_TURN_TODO_ID`, and `LOOPX_TURN_WORKSPACE`
from the verified invocation to runtime tools. Those values override stale
caller environment identities; an absent Todo becomes an empty value.
These overrides do not isolate inherited credentials. Launch DSH from an
appropriately scoped environment. These variables identify
the request and grant no additional permissions. Domain task packages and
artifact validators must still verify their own task identity and revision.

`fresh` 按本次 Turn 选择新上下文，同一事务重试保持身份；默认
`resume` 按 Goal/Agent/Todo 延续。Agent 可以长期存在，但独立
问题应使用新上下文，不能把另一个 Todo 的旧任务包当成交接。宿主将上述四个
本次调用身份变量传给运行时工具，覆盖陈旧值；无 Todo 时为空。应从权限适当的环境启动 DSH。身份变量不扩大权限；
领域任务包和产物仍须校验身份与版本。

## Run One Governed Turn In Process (`--host dsh`)

The built-in host runs the adapter inside the CLI process. Replace the
example paths with the selected DSH home and your independent validator.

```bash
loopx turn run-once \
  --goal-id <goal-id> \
  --agent-id deepseek-worker \
  --host dsh \
  --execution-mode isolated-headless \
  --project "$PWD" \
  --dsh-home /path/to/dsh-home \
  --dsh-model deepseek-flash \
  --validation-command-json '["python3", "/path/to/verify-postcondition.py"]' \
  --execute
```

Unlike the subprocess mode, provider failures reach the Turn journal as typed
`loopx_turn_host_failure_v0` kinds (including the SDK's exception-free
`RunResult.finish_reason == "error"` terminal report), so bounded same-Turn
retry stays available. See the adapter README for the home and
classification precedence, plus the hermetic verification smoke
(`examples/loopx-turn-dsh-builtin-host-e2e-smoke.py`).

For managed continuation, LoopX stores the confirmed native session ID and
a digest of the OAR launch profile. Resume checks the Goal, Agent, applicable
Todo and profile before sending input. The profile includes the engine,
workspace, DSH home, configured executable, provider, endpoint, model, effort
and output limit. A changed binding or missing native history refuses the
resume. A legacy SDK digest cannot authorize an OAR resume. `fresh` opens a
separate session. Operation tools keep a separate binding for the same Todo.

When a Todo has no saved binding, the built-in host checks the legacy SDK
location for that workspace and lineage before starting a new session in
`resume` mode. A v3 or v4 log (plain JSONL or Zstandard) or an inaccessible
location stops dispatch with `dsh_session_binding_missing`. No prompt is sent.
The directory name can collide and cannot establish ownership. Keep the old history for
recovery. Use `--iteration-context fresh` only when the task can proceed
without the previous conversation. The DSH CLI can reject a session root
that contains plain JSONL when it expects Zstandard, even for a fresh
session. In that case select a separate empty `--dsh-home` for fresh work
and leave the original directory intact.

托管续接保存已确认的原生会话 ID 和 OAR 启动配置摘要。发送输入前核对 Goal、Agent、适用的
Todo 和启动配置。绑定变化或历史缺失时拒绝续接，旧 SDK 摘要不能授权 OAR 续接。
`fresh` 使用独立会话，同一 Todo 的操作工具另存绑定。

当 Todo 没有保存绑定时，内置宿主在 `resume` 模式下新建会话前会检查当前工作区和任务
对应的旧 SDK 目录。发现 v3 或 v4 日志（普通 JSONL 或 Zstandard 压缩格式）或无法检查
该位置时，返回 `dsh_session_binding_missing`，不发送提示。目录名可能碰撞，不能用来
确认会话归属。保留原历史供恢复。只有任务不依赖旧对话时，才使用 `--iteration-context fresh`。
如果 DSH CLI 要求 Zstandard 格式，旧目录中的普通 JSONL 可能使新会话也无法启动。
此时用 `--dsh-home` 为新任务指定独立的空目录，保持原目录不变。

For an ordinary built-in Turn, opt in with `--dsh-context-pages`. The prompt
includes line-sized native `read` ranges for the original observation. When
the task needs specific fields, pass each known pointer as a separate
`--select '<pointer>'` in the same `detail_ref.full_decision` command. Follow
`next_command` for the needed pages. If a pointer is rejected, use the returned
`recovery_command` to locate the field in the same capture and correct the
selection. The reader verifies the original file against the admitted digest.
It remains the recovery route if the temporary native
pages are unavailable. Missing or changed originals require restoring the
same capture before dependent work. Omit `--dsh-context-pages` to use the
standard delivery.

普通内置 Turn 可通过 `--dsh-context-pages` 启用原生分页。任务只需要特定字段时，在
`detail_ref.full_decision` 提供的同一条命令上，为每个已知字段追加一个
`--select '<pointer>'`，再按 `next_command` 读完所需页面。字段定位失败时，按返回的
`recovery_command` 在同一份捕获中查找字段并修正选择。读取器按准入时绑定的摘要校验原始
文件，临时分页不可用时也可执行。原始文件丢失或变更时，恢复同一份捕获再继续依赖该信息的
工作。省略此参数使用常规交付方式。

## Host Selection And Managed Executor Readback

The Turn host is **selected, never inferred from an incidental environment**. An
explicit `--host` (or `--host-adapter-command-json`) or `LOOPX_TURN_HOST` always
wins. With neither configured, the shipped default is resolved from the
operator's own credential facts: `dsh` is the default when `DEEPSEEK_API_KEY` is
configured, because it is the managed execution unit the steward drives and that
credential authenticates it, and `codex-cli` is the default when no credential is
configured, because an unauthenticated managed host would refuse to run.

What runs on that host is a separate resolution. The managed execution profile
defaults to `deepseek-official` / `deepseek-flash` / `high`, the canonical
DeepSeek-V4.1-Flash id, overridden by
`LOOPX_TURN_PROVIDER` / `LOOPX_TURN_MODEL` / `LOOPX_TURN_REASONING_EFFORT` and, at
lower precedence, by the legacy `DSH_PROVIDER` / `DSH_MODEL`; an explicit
`--dsh-provider` / `--dsh-model` / `--dsh-reasoning-effort` wins over both. The
steward channel resolves the same profile when it selects the managed host, so
the channel and the bounded Turns it drives cannot land on two different managed
models.

The credential those two surfaces authenticate with is a machine setting rather
than a launch-file variable: `loopx machine-config credential set`, the
Dashboard's machine capability settings, or the service environment, resolving
in that order. The key is write-only and never enters the machine-configuration
document, so an operator changes it from a product surface instead of editing a
launch file and restarting the service. See
[Operator Model Credential](../reference/operator-model-credential.md).

Both `loopx turn plan` and `loopx turn run-once` report a `managed_executor`
block, so a caller reads the planned executor instead of inferring it from a
host id:

```json
{
  "schema_version": "managed_executor_binding_v0",
  "executor": "dsh",
  "executor_kind": "managed",
  "credential_env": "DEEPSEEK_API_KEY",
  "endpoint_env": "DEEPSEEK_BASE_URL",
  "operator_credential_bound": true,
  "execution_profile": "deepseek-flash@high",
  "output_token_budget": {
    "schema_version": "dsh_output_token_budget_v0",
    "scope": "per_model_request",
    "max_tokens": 16384,
    "valid": true,
    "source": "product_default",
    "final_response_reserve_supported": false,
    "hard_tool_budget_supported": false
  },
  "available": true,
  "unavailable_reason": null
}
```

`executor_kind` names where the Turn's model work is billed and bounded:
`managed` for a host bound to an operator credential, `individual` for a host
that runs on one person's own CLI login, and `generic` for a caller-supplied
adapter command. `operator_credential_bound` is the narrower claim: it is `true`
only when the operator credential or an explicit injected runner hook is
configured. `available` is `false` only when LoopX can prove the planned host
cannot launch here, and `null` for executors this projection does not probe
rather than an unproven claim. Only the credential variable *name* is reported;
the value is never read back. `execution_profile` is the resolved profile as one
line, `deepseek-flash@high` in the shipped shape, with the provider prepended
only when it is not the shipped one -- it is one line because every plan carries
it, and the agent-facing output budget is a contract.

`output_token_budget` is deliberately explicit about scope. With the validated
DeepSeek Harness 0.1.5rc1 runtime, `maxTokens` caps each conversation-model
request, not the sum of a tool-using Turn, and reasoning tokens are part of the
reported output-token count. LoopX uses a product default of `16384` for both managed Turns and Chat
segments, replacing the `256000` default observed on this SDK route. Explicit
positive `--dsh-max-tokens` values retain their meaning; the cap reduces the
maximum output allowance and is not a promise that a request will fit.
The SDK exposes neither a hard tool-call budget nor a final-response reserve,
so both are reported as unsupported instead of inferred. A `max-tokens` stop is
`output_budget_exhausted`, never ordinary success or an automatic same-request
retry; `no_final` and `partial` are distinguished in the public-safe failure
reason while the raw session remains local.

`output_token_budget` 会明确说明预算作用域。经验证的 DeepSeek Harness
0.1.5rc1 中，`maxTokens` 限制每次模型请求，而不是整个含工具调用的 Turn；推理
token 也计入输出 token。LoopX 使用 `16384` 的有界产品默认值，不静默继承适配器
更大的精确路由默认值。SDK 没有提供硬工具调用预算或最终答复预留，因此控制面会
明确标记为不支持。托管 Turn 与 Chat segment 使用同一默认上限，替换该 SDK
路由原有的 `256000`；显式正整数上限仍有效，有界默认值不保证请求必定完成。
`max-tokens` 必须归类为 `output_budget_exhausted`，不能当作
普通成功或自动重试；公开安全的 reason 区分 `no_final` 与 `partial`，原始 Session
仍只保留在本地。

Ordinary OAR planning does not import the Python SDK to decide whether
the native executable is available. OAR verifies it when opening a session.
An injected runner and an explicit native operation module have separate
availability checks. For an SDK import probe, `runtime_probe` describes only
the probing interpreter. An injected runner reports `configured_runner`
without importing the SDK. Keep interpreter paths in local diagnostics.

If admission already reports a missing credential, unavailable runtime,
invalid effort or invalid output limit, execution refuses before a Host call,
journal write or quota spend. The plan remains readable.

## Boundaries

- LoopX keeps the durable goal, todo, claim, gate, quota, evidence, and
  scheduler authority.
- dsh owns model calls, tools, sandboxing, and the raw session log.
- The adapter must not publish raw transcripts, dsh JSONL sessions, credentials,
  local absolute paths, or unbounded tool output into LoopX state.
- An independent validator checks the candidate before LoopX writeback.
- Turn admission and settlement remain independent of the DSH Host Session
  record. The runtime owns native session retention and recovery.

## Hermetic Validation

The repository includes four validation paths. The first three do not require the
DeepSeek Harness SDK or a real dsh runtime:

```bash
uv run --extra test python -m pytest tests/test_dsh_goal_mode.py
python3 examples/loopx-turn-dsh-e2e-smoke.py
python3 examples/loopx-turn-dsh-builtin-host-e2e-smoke.py
```

The first guards adapter translation, result shaping, and acceptance by the real
host-result validator. The second drives the
full `loopx turn run-once -> adapter -> fake dsh -> validator -> writeback ->
quota spend -> idempotent replay` chain. The third proves the built-in host's
success path plus three bounded provider-capacity attempts, retry-budget
exhaustion without a fourth Host invocation, zero failure spend/writeback, and
provider-prose non-persistence.

The fourth runs the DSH executable through OAR with a local Messages
provider. Put `dsh` on PATH first. An absent executable produces a skip.

```bash
python3 examples/loopx-turn-dsh-real-e2e-smoke.py --host generic-cli
python3 examples/loopx-turn-dsh-real-e2e-smoke.py --host dsh
```

The provider checks the requested marker path and writes the marker.
Each invocation verifies one request, independent validation, one debit and
replay without another Host call. Model and tool quality remain untested.

## Related Contracts

- [DeepSeek Harness control-plane adapter](deepseek-harness-control-plane-adapter.md)
- [Runtime connector catalog](runtime-connector-catalog.md)
- [LoopX Turn v0](../reference/protocols/loopx-turn-v0.md)
- [Host integration surface v0](../reference/protocols/host-integration-surface-v0.md)
- [Embed LoopX In Your Agent Runner](../guides/custom-agent-runner-integration.md)
