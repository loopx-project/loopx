# What Counts As A Good Smoke / 什么是好的 Smoke

Start with the failure a contributor should be able to reproduce. A smoke
earns its place when crossing a shipped boundary catches a failure that the
existing checks miss. First try the nearest suite with a known regression or
a deliberate change to the rule. If it catches the fault, cite that case.

先说清贡献者应该能复现哪个故障。用历史回归或故意改错的规则试跑最近的测试。
已有用例能检出就引用它。只有经过实际交付入口才能发现新的故障时，才补一条 smoke。

## Start With The Contract / 从合同开始

Choose where to keep each piece of evidence before adding files. These are
[VerifyTree distribution tiers](../../tests/verify_tree/README.md).
They describe who can reproduce a check. Select its CI cadence separately.

动手前先确定证据放在哪里。[VerifyTree 分发层级](../../tests/verify_tree/README.md)
决定谁能复现检查。运行频率取决于风险和成本。

| Evidence / 证据 | Home / 归属 | Decision / 取舍 |
| --- | --- | --- |
| Public L0/L1 / 公开验证 | Existing unit or integration suite, [public tree](../../tests/verify_tree/) or shipped example / 现有测试、公开验证树或交付示例 | Keep the smallest independent check of the contract and its material counterexample. A clean checkout must suffice. / 公开检出即可验证关键行为和反例，优先复用现有入口。 |
| Private L2 / 深度验证 | External pack / 外部验证包 | Extend the same invariant across actors, fault orders, long histories or backend combinations. Keep public coverage of each distinct public guarantee. / 在私仓扩展多席、故障顺序、长历史和后端组合。每项独有的公开保证都要保留公开验证。 |
| Held-out L3 / 留出评测 | Private evaluator / 私有评测 | Return only the approved opaque attestation. Keep cases, names, expected answers and traces private. / 只返回允许公开的摘要回执，保留用例、名称、答案和轨迹在私仓。 |
| One-off comparison / 一次性对照 | PR evidence / PR 证据 | Report a safe command, revision, observation and limits. Discard temporary instrumentation. / 记录可公开的命令、版本、观测与局限，移除临时探针。 |

Use a unit test for a pure rule. A smoke adds value when the CLI, process,
storage, permission check or serialization can change the answer. Never copy
a private matrix into public CI. When a private case exposes a public bug,
derive a small synthetic reproduction with an independent expected result.

纯规则用单测。CLI、进程、存储、权限或序列化边界可能改变结果时才值得加 smoke。
私仓发现公开缺陷时，用合成数据提炼最小复现，依据公开契约独立推导预期。私仓矩阵留在原处。

### Example / 示例

Suppose retrying after a lost reply can charge twice. Start with the public
[settlement replay case](../../tests/verify_tree/test_nextgen_quota_settlement_tree.py).
It checks the original operation, the number of recorded debits and the
replay result. If the amount can also change, add an independent check of
the amount. Counting rows alone misses a single debit for twice the amount.
Keep that distinct counterexample public. Put combinations of worker restarts, competing
writers and injected faults in L2 if they exercise the same guarantee.

例如，回执丢失后重试可能重复扣额。公开的结算重放用例会核对原操作、扣额记录数
和重放结果。如果扣额数量也可能改变，就要独立核对数量。只数记录会漏掉一次扣了双倍的情况。
这个独立反例也应留在公仓。同一保证下的进程
重启、并发写入和故障注入组合放入 L2。

## Review Checklist / 审阅清单

| Question / 问题 | Good evidence / 好的证据 | Warning sign / 风险信号 |
| --- | --- | --- |
| What is the oracle? / 语义 oracle 是什么？ | Expected outcomes come from an independently reviewed rule or protocol. / 期望结果来自独立审阅的规则或协议。 | The script copies current output into its expected value or refreshes a golden after every change. / 脚本把当前输出复制成期望值，或每次变更都刷新 golden。 |
| What boundary is exercised? / 验证了什么边界？ | The test invokes the shipped entry point and asserts a small semantic result. / 测试调用已交付入口并断言少量语义结果。 | It calls only an internal helper while claiming CLI or end-to-end coverage. / 只调用内部 helper，却声称覆盖 CLI 或端到端行为。 |
| Is the result deterministic? / 结果是否确定？ | Synthetic fixtures, fake clocks, explicit state, and bounded retries make the result repeatable. / 合成 fixture、fake clock、显式状态和有界重试保证可重复。 | Wall-clock speed, network luck, provider text, or process ordering decides semantic success. / 墙钟速度、网络运气、provider 文本或进程顺序决定语义成败。 |
| Is the assertion durable? / 断言是否稳定？ | It names the transition, authority rule, boundary decision, or terminal condition. / 断言状态转换、权限规则、边界决策或终止条件。 | It freezes incidental field order, dated prose, a temporary builder shape, or an output tail. / 固化偶然字段顺序、过期文案、临时 builder 形状或输出 tail。 |
| Is the fixture public-safe? / fixture 是否公开安全？ | Stable synthetic ids, reason codes, digests, and redacted projections are sufficient. / 稳定合成 id、reason code、digest 和脱敏 projection 已足够。 | Raw task text, trajectories, logs, verifier output, credentials, private links, or host-local paths are required. / 依赖原始任务、trajectory、日志、verifier 输出、凭证、私有链接或宿主路径。 |
| Does it have an owner and cadence? / 是否有 owner 和运行频率？ | The smoke is focused locally and assigned to an appropriate PR, canary, daily, or release lane. / 本地聚焦运行，并归入合适的 PR、canary、daily 或 release 通道。 | Every smoke becomes PR-fast, or a high-risk surface is daily-only with no targeted profile. / 所有 smoke 都进入 PR-fast，或高风险表面只有 daily 覆盖且没有定向 profile。 |

Wall-clock limits can enforce an explicit performance budget, but elapsed time
should not decide whether a state transition or safety rule is correct. Use a
fake clock or semantics-derived fixture for that decision, and keep any live
provider check explicit and low-frequency.

墙钟限制可以保护明确的性能预算，但耗时不应决定状态转换或安全规则是否正确。此类
判断应使用 fake clock 或从语义推导的 fixture；真实 provider 检查应保持显式且低频。

## Prefer Semantic Pressure / 优先验证语义压力

A single happy path is rarely enough for a rule with precedence or authority.
Add the smallest negative, mutation, or metamorphic case that would fail if the
important rule were inverted. Examples include proving that an unrelated gate
does not change the selected agent, a lower-level compatibility field cannot
override final scheduler authority, or a repeated receipt does not duplicate an
effect.

对于具有优先级或权限语义的规则，单一 happy path 通常不够。应增加最小的反例、
mutation 或 metamorphic case，使关键规则一旦被反转就会失败。例如：无关 gate 不应
改变选中的 agent，底层兼容字段不能覆盖最终 scheduler 权限，重复 receipt 不能重复
产生 effect。

Assert only the fields needed to prove that invariant. Shape and redaction
checks are useful, but they are separate from the semantic oracle.

只断言证明该不变量所需的字段。形状与脱敏检查仍有价值，但不能替代语义 oracle。

## Consolidate Without Losing Coverage / 合并时不丢失覆盖

Similar names or shared setup do not prove that two smokes protect the same
contract. Before removing or combining a smoke:

1. write one sentence naming the invariant owned by each candidate;
2. identify its public entry point, negative cases, cadence, and targeted
   profile;
3. treat exact-content duplicates and direct nested execution as review
   candidates, not automatic deletion instructions;
4. extract shared fixture or subprocess setup into the existing canary harness
   when that reduces duplication without merging semantic assertions;
5. remove wrapper-to-smoke subprocess calls so each tracked contract runs once
   and remains independently selectable; and
6. rerun the focused entries plus fleet or catalog checks to prove that the
   inventory has no coverage gap.

名称相似或 setup 相同，并不能证明两个 smoke 保护同一合同。删除或合并前，应分别写明
不变量、公开入口、反例、运行频率和定向 profile；把完全相同内容和直接嵌套执行当作
审阅候选。可以复用 canary harness 中的 fixture 或 subprocess
setup，但不要因此合并不同的语义断言。去掉 smoke 调用另一个 smoke 的 wrapper，让每
个合同只运行一次且仍可独立选择，最后重跑聚焦入口以及 fleet/catalog 检查，确认清单
没有覆盖缺口。

Before moving deep coverage, demonstrate the replacement on the same revision
with a passing case and a fault it detects. Rerun the public contract without
the pack. Keep the old check until its unique assertions, callers and cadence
are accounted for. Preserve independent positive and negative coverage of
authorization, privacy, spend, persistence, concurrency and irreversible effects.
A slow test or large file is a reason to measure, never a deletion criterion.

迁移深度验证前，在同一版本上验证替代用例能通过正常行为并检出故障，再卸下私仓依赖
复验公开契约。原检查独有的断言、调用方和运行频率都有着落后才删除。保留权限、隐私、
扣额、持久化、并发和不可逆操作的独立正反例。耗时和文件大小只用于定位成本。

## Review evidence / 评审证据

For test or example changes, set `durable_smoke_value.repository_local_case_ids`
to the distinct IDs of the decisive checks in `validation_matrix.items`.
For example, use `["changed_invariant_positive"]` if that row proves the
boundary. Each ID must resolve once to a required, passed check with a command.
Reviewers check that the command works from this repository and that the
oracle distinguishes the bad behavior. The checker verifies the references.
Reuse the thinning recommendation to explain what stays here and what can move.

测试或示例改动沿用评审验证矩阵。在上述字段引用至少一项可在本仓复现的关键检查。
每个 ID 只能对应一条必需、已通过且有命令的记录。检查器核对引用关系，评审者核对命令
的可复现性和检错能力。在已有的精简建议中说明哪些验证保留，哪些适合迁移。

A contributor without a mount can run the public checks. Record
`skipped_unmounted_public_contributor` for the private path. A missing,
mismatched or preflight-only pack supplies no passing evidence. Follow the
[release gates](testing-and-quality.md) for required private qualification.

未挂载私仓的贡献者照常跑公开检查。私仓路径记录为未挂载跳过。缺失、版本不符或
只做预检的验证包都不能计作通过。正式发布仍须满足[发布门禁](testing-and-quality.md)。

### Benchmark Boundaries

Keep focused public/private boundary smokes such as
`examples/benchmark-candidate-source-boundary-smoke.py`, and toolkit permission
and integrity smokes while they validate the shipped provider-neutral contract.
Add active benchmark smokes only for stable toolkit behavior; experiment-specific
validation belongs with the research workspace. Benchmark-native runners,
adapters, ledgers, scoring reducers and dated packets stay outside the active
product surface. Follow [archive placement](../../benchmark/README.md#archive-placement):
retired implementations and dated packets stay in Git history, outside the working tree;
only the explicitly qualified immutable snapshots may remain under `benchmark/`.
Neither archive category enters active CI benchmark execution.

保留公开/私有边界，以及已交付 provider-neutral toolkit 权限和完整性 smoke。
新增 active benchmark smoke 只保护稳定 toolkit 行为，实验专属验证归研究工作区。
Benchmark-native runner、adapter、ledger、scoring reducer 和过期 packet 不进入活跃
产品面；退役实现和过期 packet 留在 Git 历史中，不保留在工作树；满足规范条件的不可变
快照才可留在 `benchmark/`。两类归档都不参与 active CI benchmark 执行。

## Public-Safe Fixtures / 公开安全 Fixture

Use temporary repositories, fake transports, synthetic records, and compact
receipts. Clean up processes and temporary state deterministically, and keep
stdout/stderr tails out of committed fixtures. A fake provider can validate
serialization, sanitization, and fail-closed handling; it cannot qualify real
provider behavior.

使用临时仓库、fake transport、合成记录和紧凑 receipt。确定性地清理进程与临时状态，
不要把 stdout/stderr tail 提交进 fixture。Fake provider 可以验证序列化、脱敏和
fail-closed，但不能证明真实 provider 行为合格。

Standalone smoke subprocesses must force `LOOPX_USAGE_PING=0` after merging
caller overrides, including environments rebuilt from an allowlist. Temporary
HOME/state paths are also fenced by the [shared telemetry owner](../reference/usage-ping.md#disclosure-and-precedence).
For custom scratch roots, retain the declared temp root or persist an explicit
disabled setting before removing environment markers. Telemetry-specific tests
opt in only to numeric loopback collectors and qualify every channel with a
zero-request negative case and a sending positive control.

独立 smoke 在合并调用方环境后必须强制关闭遥测，重建最小环境也不例外。
共用 owner 额外防护临时 HOME/状态路径；自定义 scratch 应保留声明的临时根，
或先持久关闭再移除环境标记。遥测专项测试只向数字回环地址显式开启，
用全通道零请求反例和实际发送正例共同验收。

Follow [Public/private boundaries](../public-private-boundary.md) whenever a
smoke touches benchmark, host, agent, or external-system data.

当 smoke 接触 benchmark、host、agent 或外部系统数据时，遵循
[公开/私有边界](../public-private-boundary.md)。

Benchmark smokes must never require raw task text, trajectories, logs, verifier
output tails, credentials, uploads, leaderboard submissions, or local private
artifact paths.

Benchmark smoke 不得依赖原始任务文本、trajectory、日志、verifier 输出 tail、凭证、
上传、leaderboard 提交或本地私有 artifact 路径。

## Validate The Change / 验证变更

Run the narrowest meaningful checks first, then add risk-based coverage:

```bash
# Example for the settlement boundary / 结算边界示例
uv run --extra test python -m pytest -q tests/verify_tree/test_nextgen_quota_settlement_tree.py -k vt_quota_settle_02
uv run --extra test loopx canary premerge --from-git-diff --git-diff-base origin/main
git diff --check
```

先运行最小且有意义的检查，再根据风险扩大覆盖。报告实际运行的命令、失败或跳过项、
manual hold，以及为什么这些证据足以覆盖变更面。完整 smoke 分层与发布门禁见
[Testing and quality](testing-and-quality.md)。
