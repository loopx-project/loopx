# CI job exemptions and two-tier cadence / CI 按职责分层与双层门禁

## Policy, not a hand-maintained test selection

Every PR receives the same stable merge gate. The classifier reads the complete
NUL-delimited Git diff at immutable base/head revisions; a PR title, label or
author description cannot claim that runtime changes are “just UI” or exempt
build manifests.

For a pull-request run, the tested merge must be the current checkout, with the
exact PR head as its second parent and the target branch as its first parent.
The classifier compares that first parent with the tested tree. It verifies the
first parent descends from the event base before adopting newer target history.
This keeps changes already on the target branch out of the PR's qualification
scope. A change to CI policy in the tested diff still requires full qualification.

拉取请求按 GitHub 实际测试的合并提交分类。合并提交必须与当前 checkout 一致，第二父
提交必须是该 PR 的精确 head，第一父提交必须继承事件记录的 base。分类比较第一父提交与
实际受测树，目标分支已包含的变更不会扩大该 PR 的验收范围。受测差异修改 CI 策略时
仍需全量验收。

Under the repository's **zero CI waiting + two-tier CI** rule, agents and
subagents never wait for, poll, or block on remote GitHub Actions CI when local
deterministic gates and Goal-bound exact-head `loopx pr-review` (`wait_for_ci=false`)
pass; see [local-first premerge gate](testing-and-quality.md#local-first-premerge-gate-vs-asynchronous-ci--本地优先门禁与异步-ci).
Remote CI provides fast per-PR feedback (`backend`, `mixed`, `presentation`, `docs`)
and runs heavyweight cross-OS, full 6-shard Python/coverage, Node compatibility,
Stage 2C, and release/package dry-run matrices on Nightly `schedule`, `push` to
`main`, `merge_group`, `workflow_dispatch`, CI-policy/manifest changes, and `ci:full`.

| Whole PR / Event (`change_kind`) | Backend static/TS/contracts (`backend_tests`) | Browser / UI (`frontend_tests`, `presentation_tests`) | Node compat (`compat_tests`) | 6-shard Python / Windows (`python_tests`) | Stage 2C (`stage2c_tests`) |
| --- | --- | --- | --- | --- | --- |
| Allowlisted root Markdown or `docs/**/*.md` (`docs`) | Skip | Skip | Skip | Skip | Skip |
| Client Dashboard/chat assets only, optionally with docs (`presentation`) | Skip | Run (`chat-bundle-browser`, `dashboard-browser`, `dashboard-acceptance`, `presentation`) | Skip | Skip | Skip |
| Backend/control-plane/tests/prompts without UI or manifest edits (`backend`) | Run (`kernel-static-checks`, `kernel-contracts`, `typescript-core`, `typescript-coverage`) | Skip | Skip | Skip | Skip |
| Backend + frontend/UI changes without CI policy or manifest edits (`mixed`) | Run | Run | Skip | Skip | Skip |
| CI policy, packaging/dependency manifests, unknown/symlinks, `ci:full`, `main` push, Nightly `schedule`, `merge_group`, `workflow_dispatch` (`full`) | Run | Run | Run (`node-minimum-compatibility`, plus `node-forward-compatibility` on `schedule`/`workflow_dispatch`) | Run (`test-shard` x6, `pytest`, `windows-powershell`) | Run (`stage2c-suite` x4, `stage2c-correctness-e2e`) |

The presentation boundary is deliberately small: Dashboard `src/`, `public/`
and packaged `loopx/web/chat/`, with explicit client-code/image/font extensions.
Package manifests (`pyproject.toml`, `setup.py`, `MANIFEST.in`, `package.json`,
`package-lock.json`, `pnpm-lock.yaml`, `pnpm-workspace.yaml`,
`tsconfig.control-plane.json`, `uv.lock`, `Cargo.toml`, `Cargo.lock`,
subpackage/app/example manifests under `packages/`, `apps/`, and `examples/`,
and Dashboard `vite.config.ts`), `scripts/ci/**`, `.github/**`,
`packages/loopx-core/**`, `examples/shared-goal-authority-e2e/**`,
`tests/requirements-*`, and unknown root files force `full` qualification on PRs. Both sides of renames are classified;
moving runtime code into a UI directory runs backend + browser checks (`mixed`),
and moving files into `docs/` runs backend checks rather than `docs`. Symlinks
and nonregular Git objects always stay `full`.

Exemption kinds (`presentation`, `backend`, `mixed`) activate only when the
selector, gate and workflow blobs in `POLICY_PATHS` already match the reviewed
target branch (`trusted_policy`). Changing CI policy cannot exempt its own PR.
Missing policy or uncertain ownership runs `full`; missing Git revisions fail
classification. The pre-existing documentation exemption remains supported.

Frontstage Pages qualifies its own public artifact: homepage and projection-demo
builds, bilingual Blog catalog, public-safe bundle, docs, analytics, search and
browser checks. It does not build or upload the private `/chat/` workspace.
Python Tests retains the source-verified packaged workspace and browser checks;
their failures remain product qualification failures, rather than blocking an
unrelated Blog publication. An active production publication completes while
new pushes replace its pending successor; superseded validation for the same PR
still cancels. No runtime capability or permission default changes.

The exporter retains its conservative organization-name probe, with an exact
allowlist for verified public source `href` citations. The exception applies
only to that probe: adjacent prose, unlisted repositories, URL suffixes and
queries still fail, and path, internal-host and credential checks always inspect
the original content. This local publisher policy is not a general classification
of whether an organization or arbitrary GitHub repository is public. The bundle
smoke exercises the exporter guard directly instead of maintaining a second
copy of its policy.

Frontstage Pages 只验收并发布公共网站和 projection demo，保留构建、双语博客、
文档、公开安全边界、分析、搜索及浏览器检查。私有 `/chat/` 的打包与浏览器验收
仍由 Python Tests 承担。新合并不会中断正在运行的正式发布，只替换等待中的下一次
发布；同一 PR 的旧验证仍会取消。

本方案落实**轻量 PR / 夜间全量（Two-Tier CI）与本地优先零等待 CI**：
- 在本地确定性测试、`loopx canary premerge` 与受管 Goal（`wait_for_ci=false`）精确头评审通过后，Agent 与子 Agent 不再等待或轮询远端 GitHub Actions CI。
- 普通后端 PR（`backend`）只跑轻量静态、内核契约与 TypeScript 核心／覆盖率检查；涉及 UI／前端的混合 PR（`mixed`）额外运行三个浏览器验收通道；纯前端（`presentation`）与纯文档（`docs`）保留原有精确豁免；而 6 分片 Python 全量、Windows PowerShell、Node 兼容矩阵、Stage 2C E2E/mutation/wheel-sdist 安装验收仅在夜间 `schedule`、`main` push、`merge_group`、手动调度、`ci:full` 标签及 CI 策略／依赖清单／未知路径 PR 中运行。
- 所有豁免类型均受目标分支 `trusted_policy` 约束，更改 CI 策略自身的 PR 必须全量运行。
本方案继续按改动面清晰分工，而非逐条手工挑选单测文件。

## Six complete Python shards

Full Python qualification uses six shard jobs with three xdist workers each:
`--splits 6 --group N --splitting-algorithm least_duration`. It still partitions
the whole collection, excluding only the separately executed Stage2c marker.
No tests are removed. Without timing history the splitter uses equal weights;
six shards do not establish perfect duration balancing. Each numbered shard
shares its queue across workflow runs without replacing another current head.

The existing `kernel-static-checks` lane now follows classification directly:
the dependency lock, top-level module budget and existing Ruff scope run before
the Chat build or any heavy matrix. Full PR, main-push and merge-queue candidates
must pass that lane before the source bundle admits downstream work. A client-only
exemption requires its static lane to be explicitly skipped. Scheduled and manual
full runs may continue after a static failure to collect complete diagnostics;
cancelled, missing or unexpectedly skipped prerequisites never grant admission.
The downstream jobs retain explicit cancellation predicates so GitHub's implicit
`success()` does not discard requested diagnostics after a failed ancestor.

Python shards start after the admitted bundle, alongside TypeScript and browser
qualification, with six repository-wide slots and three workers per shard.
File-authority tests, mypy and CLI output budgets move to `kernel-contracts` and
remain required by `checks`, as does the static lane. The existing `pytest` and
`merge-gate` still reject any required failure, skip or missing coverage. This
removes the full browser/TypeScript wait from Python's critical path, but allows
up to six already-bounded Python jobs to overlap those lanes; a later browser
failure may now coexist with running Python tests. `ci:full` selects all qualification,
without overriding failed admission; use a manual run for complete diagnostics
of a failing revision. Older queued workflow versions keep their own policy.

既有 `kernel-static-checks` 现在直接等待分类：依赖锁、顶层模块预算和原有 Ruff
范围在 Chat 构建及全部重型矩阵之前检查。全量 PR、main push 和 merge queue
必须先通过此通道，源码 bundle 才准入下游；纯前端豁免要求静态通道明确 skipped。
定时与手动全量运行可在静态 failure 后继续收集完整诊断；取消、缺失或意外 skipped
均不放行。下游显式保留取消条件，避免 GitHub 隐含的 `success()` 因祖先失败丢弃
本次请求的诊断。

Python 分片在已准入的 bundle 完成后即可与 TypeScript／浏览器并行，使用六个
仓库级槽位，每片三个 worker。File authority、mypy 与 CLI 输出预算移到
`kernel-contracts`，与静态通道一起继续作为 `checks` 必过项。既有 `pytest` 和
`merge-gate` 仍拒绝必需项失败、跳过或 coverage 缺失。这样缩短 Python 等待全套
前端／TS 的关键路径，但最多六个已有上限的 Python job 会与这些通道重叠；稍后
发生浏览器失败时，Python 可能已经运行。这不预留 hosted 容量，也不直接证明吞吐
改善。`ci:full` 选择全部资格检查，不绕过准入失败；失败版本的完整诊断仍使用手动
运行。旧版 workflow 已排队的任务保留其原有规则。

The shard command explicitly loads `scripts.ci.pytest_timing`. Its controller
streams pytest's setup/call/teardown durations to Actions logs as each report
arrives, before final JUnit or duration summaries exist. To inspect a downloaded
job log, run `node scripts/ci/pytest_timing.ts JOB_LOG`. The reader reports the
selected and finished cases, observed elapsed time, measured worker-seconds,
phase totals and longest observed cases.
Only collected-item reports supply phase durations. Nested pytest/unittest
subtests remain in pytest's result output; their cost is already included in
the parent call, so they do not duplicate timing phases. Logs produced by the
earlier observer that mixed subtest reports into ordinary phases remain rejected
as contradictory evidence; the reader does not guess which duplicate to discard.
The phase record identifies the full pytest node id by SHA-256 and displays the
parent name without parameter payloads, bounded to 256 characters. Distinct
parameter cases keep distinct hashes; huge values and hosted secret masking of
parameter strings cannot expand or corrupt these JSON records. The existing
verbose pytest result output remains available.
Observation rows occupy their own lines with either quiet (`-q`) or verbose
(`-v`) progress, including serial and xdist runs. The reader still requires
line-framed records rather than guessing how to recover old progress-prefixed logs.
Missing observations, malformed records or contradictory collections fail
readback; an interrupted or incomplete run stays
incomplete. A completed traversal with pytest exit code 1 still has test failures.
Measured worker-seconds sum concurrent test phases and are not runner-minutes,
queue delay, CPU time or the job's complete elapsed time. A partial log supplies
only a lower bound; use job/step timestamps for setup and runner occupancy.
These observations do not become a timing cache, change selection or establish
qualification. Missing durations still use the existing equal-weight fallback.

The same observer flushes failed reports as separate `LOOPX_PYTEST_FAILURE`
JSON lines, including nested failures without counting their duration again.
They retain the same hashed identity, phase, a known exception class and up to
eight repository-relative source positions with literal-redacted assertion
expressions. Messages, parameters, locals and captured IO are omitted from the
new JSON; pytest's existing output is unchanged. Unknown classes or unavailable
source context remain null, and an observer error may omit a diagnostic record.
Only reports received by the controller are covered; collection failures,
worker death before sending and unseen reports at interruption are excluded.
These locations are diagnostic context, not complete cause attribution or
authenticated evidence. JUnit, exit status, full collection and gates remain
required. The timing reader ignores this separate prefix.

分片在 controller 中随 pytest 的 setup/call/teardown 报告写入 Actions 日志，
无需等待最终 JUnit 或耗时汇总。下载单个 job 日志后运行
`node scripts/ci/pytest_timing.ts JOB_LOG`，可回读选中／完成数量、已观察耗时、
worker 秒数、各阶段总和与最慢用例。缺失、损坏或矛盾记录拒绝回读；中断与不完整
运行保持不完整。遍历完成且 exit code 为 1 仍代表测试失败。
仅收集项的报告提供 phase 耗时；pytest/unittest 子测试仍由 pytest 输出结果，
其成本已包含在父项 call 中，不重复记入 phase。旧 observer 把子测试混入普通 phase
的日志仍作为矛盾证据拒绝，reader 不猜测应丢弃哪条重复记录。
同一 observer 收到失败报告后立即输出 `LOOPX_PYTEST_FAILURE` 脱敏源码位置、异常类和
断言结构；子测试单独保留失败位置，不重复计时。新增 JSON 不含消息、参数、locals 或
捕获的 IO，原 pytest 输出不变。未知类、缺失源码或诊断异常仍是证据缺口；未送达的
报告与收集失败不在覆盖范围，不能据此完成原因归因、证明真实性或豁免完整门禁。
不完整记录仅给出下界，环境准备与占用须结合
job/step 时间戳。记录不进入 timing cache、不改变测试选择、不替代门禁；没有耗时
历史时仍按原等权规则分片。
完整 pytest node id 用 SHA-256 标识；显示名去除参数内容并限制为 256 字符。
不同参数仍有不同 hash；超长参数及宿主对参数字符串的脱敏不会扩大或破坏这些
JSON 记录。原有 pytest 详细结果输出仍保留。
无论使用 quiet（`-q`）还是 verbose（`-v`）进度，串行和 xdist 运行中的观察记录
都独占一行。reader 仍要求完整行记录，不猜测如何修复旧的进度字符前缀日志。
The reader accepts a line-leading BOM from concatenated GitHub log chunks before
timestamp/ANSI framing; phase identity, ordering and completion checks remain strict.
reader 接受 GitHub 日志分块拼接产生的行首 BOM，再读取时间戳和 ANSI 包装；
phase 身份、顺序与完整性检查保持严格。

The aggregate requires every shard to succeed and all six coverage files to
exist before combining them. The existing full-suite coverage floor remains.
No Python or backend TypeScript coverage artifact or Sonar run is manufactured
when those lanes are exempt. Dashboard coverage remains scoped to the frontend.

全量 Python 使用 6 个分片，每片 3 个 xdist worker。
各分片号在 workflow 之间共享队列，不替换其他当前 head 的待执行资格。
真实 pytest-split/xdist/coverage 回归覆盖分片集合互斥、并集完整、六份报告合并以及
缺失任意报告时拒绝通过。分片增加会增加安装开销与同时占用的 runner；应看实际
critical path 和 runner-minutes，而不是根据分片数宣称必然加速。

## Override and evidence

Add the **`ci:full`** PR label to force full qualification. Label addition/removal
reruns the workflow. Manually dispatching Python Tests also runs full. The label
can only add checks, never waive them. Main, scheduled and merge-queue runs retain
full qualification. A PR is classified from its merge base through its complete
head, including changes from earlier commits, not just its latest commit.

The `ci-impact-plan` artifact and job summary report exact revisions, change kind,
per-job execution flags, reason and coverage scope. `python_shards` reads the
static `test-shard.strategy.matrix.shard` axis from the immutable workflow at
`checkout_sha`, currently six, rather than retaining a separate historical count.
Unsupported or noncontiguous topology fails classification instead of publishing
a fallback count. Docs/presentation exemptions still report zero. The number
describes the workflow topology, not how many jobs actually ran.

`python_shards` 从 `checkout_sha` 对应的不可变 workflow 读取静态分片轴，当前为六片，
不另存历史计数；不支持或不连续的拓扑直接报错，不输出猜测值。文档／前端豁免仍为零。
它描述 workflow 拓扑。

The merge gate requires
success for required jobs and an explicit skip for exempt ones; failure,
cancellation, missing outputs, contradictory flags or unexpected skips fail.

The merge gate also writes a **Qualification evidence** summary: source head,
workflow checkout, event base, attempt, dependency results and links to failed
jobs and steps. It separates execution failures, aggregate failures and incomplete
jobs without attributing a cause from status alone. The read-only job lookup uses
the current run attempt; an unavailable API or missing evidence is reported as
such. Advisory checks can appear in the report, but only the existing gate policy
decides qualification. Summary errors cannot override that verdict. There is no
inherited-main failure waiver or automatic flaky-test exemption.

merge-gate 的摘要记录源码 head、实际 checkout、事件 base 与本次 attempt，
分别列出失败作业、聚合失败和未完成作业，并链接到失败步骤所在 job。
摘要不根据状态猜根因；API 不可用时明确标记证据缺口。它也会列出 advisory
检查，但是否通过仍由原门禁规则决定，不因摘要失败而放行，不自动豁免历史失败。

Specialized workflows also follow strict PR path filters plus nightly schedules:
`release-artifacts.yml` triggers on PRs only for release, installer, packaging
metadata, and browser recovery harness files (removing broad `loopx/**`,
`README.md`, and `apps/presentation/dashboard/**` triggers) and runs a
read-only nightly verification at `21:41 UTC` (`upload-release`, `publish-pypi`,
and attestation stay gated to `release` and `workflow_dispatch`); `package-smoke.yml`
triggers on PRs only for `packages/**`, standalone `loopx-core`/extension distribution
tests, extension entrypoints, and `pyproject.toml`, plus `main` pushes and a
nightly `20:47 UTC` sweep; `postgresql-integration.yml` runs on control-plane/authority
changes plus a nightly `21:11 UTC` sweep; `desktop-release-artifacts.yml` follows
Desktop and Dashboard inputs; `ark-turn.yml` follows its adapter and turn
boundaries; and `frontstage-pages.yml` follows published site/docs inputs.

专用 workflow 同样遵循严格 PR 路径过滤与夜间全量日程：
`release-artifacts.yml` 在 PR 上仅响应发布、打包与浏览器恢复脚本路径（不再因普通 `loopx/**`、`README.md` 或前端改动触发），并于每日 `21:41 UTC` 在主干执行只读干跑校验（`upload-release`、`publish-pypi` 与 provenance attestation 严格仅允许 `release` / `workflow_dispatch`）；
`package-smoke.yml` 在 PR 上仅响应 `packages/**`、核心包分发测试、扩展入口与 `pyproject.toml`，并保留 `main` 与每日 `20:47 UTC` 夜间检查；
`postgresql-integration.yml` 除控制面改动外每日 `21:11 UTC` 执行夜间真库校验；
桌面、Ark 与 Frontstage 继续沿用各自专用触发规则。

Stage2c retains all correctness cases: its E2E lane uses two runners with two
workers each, while mutants and installed-package lanes remain separate. The
small pytest plugin assigns whole modules using deterministic largest-first
test-count balancing and retains collection order within each module. It does
not split a stateful module across machines or workers. This is not timing-based
optimal scheduling: one very large module can still dominate a shard.

Stage2c E2E 从单 runner 的 4 个 worker 改为两个 runner 各 2 个 worker；总 worker
数不增加，但不再挤在同一台机器。按完整模块分片，并保留 loadfile 与模块内顺序。
真实回归以共享状态、顺序敏感的模块验证两路并集完整且互斥，避免盲目按单测试分片。

The supported minimum-Node contract runs for `full` candidates (`compat_tests=true`).
The non-blocking next-Node probe runs only with daily or manual Python Tests when
`compat_tests=true`, outside the PR/main critical path. There is no hand-maintained
per-test selection list.

## Resource cadence and supersession

Full Public Smokes runs daily at `18:37 UTC` and by manual dispatch on the
selected ref; ordinary main pushes no longer launch it. Its five complete
shards share one built and source-verified Chat artifact, with at most two
shard jobs running at once. Each consumer rejects missing, stale or corrupt
assets before running smokes and installs its own locked Dashboard test
dependencies; a shared build artifact does not provide a runner's test runtime.
This reduces repeated frontend builds from five
to one and background shard occupancy from five runners to two; the complete
sweep may take longer. The existing fleet-health readback still checks receipts.

Python Tests also runs daily at `20:17 UTC`. Its event-scoped concurrency keeps
that full run separate from main pushes and PRs. New PR heads cancel their
superseded runs. Active main qualification finishes; `queue: single` replaces
only the pending main successor with the latest push instead of interrupting
the running candidate or accumulating every intermediate commit. Scheduled,
manual and merge-queue qualification is not cancelled by that policy.
Release-artifact, desktop-artifact, signed-desktop,
DCO and optional Ark PR checks cancel only superseded validation for the same PR.
Signed-desktop PRs use separate groups from each other and from channel publication.
Release publication remains serialized and is never cancelled by a PR update.

Python Tests 每日 `20:17 UTC` 的完整运行与 main push、PR 保持不同并发组。
PR 新 head 仍取消本 PR 的旧运行；正在执行的 main 资格验证会完成，`queue: single`
仅用最新 push 替换等待中的主干后继，不中断运行中的候选，也不积压每个中间提交。
该策略不取消定时、手动和 merge queue 的资格验证；发布仍保持原有串行规则。

Obsolete-PR cleanup and read-only diff-base inspection run in the separate
**CI Maintenance** workflow on `pull_request` events (`opened`, `reopened`,
`edited`, `synchronize`, `closed`) so public-repository default event policies
allow both same-repository and external fork PRs without `pull_request_target`
startup rejection. It never checks out PR content; read-only diff inspection
runs for both same-repository and fork PRs, while `actions: write` cleanup runs
for same-repository close/synchronize events (external fork PR lanes retire via
`Python Tests` per-PR concurrency plus a read-only current PR state and head
freshness check at the start of `changes`, which skips checkout, expensive
qualification jobs and `merge-gate` when a delayed `synchronize` run enters
after the PR has closed or moved to a newer head) and retains the same PR/repository/head
checks before cancellation. A green maintenance run means maintenance completed,
not that Python tests passed. Its concurrency group is separate from current-head
qualification; `Python Tests` still receives PR close events to cancel the old
qualification lane.
Delayed PR events can create runs after the close timestamp. Cleanup also retires
those runs when their source repository, branch and exact head match the still
closed PR and no open PR shares that branch. Later runs at a different head stay
untouched, even with an association to the closed PR; reopening or source changes
stop cancellation. This extends the earlier close-time cutoff for exact-head
residue only. Cleanup can still wait for a runner or miss a run created after its
snapshot; it is not a continuous admission service.
For synchronize events, an omitted run-to-PR association may use the webhook's
exact `before` head only when `after`, source repository and branch match the
current PR. Other unassociated old heads remain protected; the same lifecycle
and sibling-PR checks still run before both cancellation stages.

Dashboard browser qualification retains all three shards. The unchanged unit
coverage command runs only in shard 1, whose `lcov.info` the existing merger
already consumes; browser coverage and acceptance receipts remain required from
all three shards. The merger rejects missing unit coverage or incomplete browser
acceptance. This removes two duplicate unit-coverage invocations per full or
presentation run.

旧 PR 清理与只读基线比对独立为基于 `pull_request` 触发的 CI Maintenance，兼容公共仓库默认事件策略，使本仓 PR 与外部 Fork PR 均可触发只读基线检查而不出现 `pull_request_target` 启动拒绝；需要 `actions: write` 的旧运行清理仅对本仓 PR 执行（外部 Fork PR 由 `Python Tests` 的同 PR 并发组与 `changes` 作业首步的只读 PR 状态/head 新鲜度校验共同退场：即使 `close` 先入并发组、旧 `synchronize` 随后才入组，也会在检出与分类前识别已关闭或已过时 head 并跳过后续昂贵测试及 `merge-gate`），保留原有来源与 head 校验，也不执行 PR 代码。
清理成功不再显示为一次 Python Tests 成功。Dashboard 的单元覆盖率只在第 1 片
执行一次，三个浏览器分片与验收凭证仍全部必需；缺少单元覆盖率仍拒绝聚合。
这减少了两次重复命令，实际等待时间与端到端耗时仍需上线后测量。
延迟处理的 PR 事件可能在关闭后才创建运行。清理现在也覆盖与仍关闭 PR 的仓库、
分支和 head 完全一致的残留；其他 head 的晚到运行仍保留，重开或来源变化会中止
取消，同分支其他开放 PR 的保护不变。清理本身仍可能等待 runner，也可能遗漏其
快照之后才创建的运行，不能代替持续的准入控制。
同步事件若缺少运行到 PR 的关联，仅在 webhook 的 `after`、源仓库和分支与当前
PR 一致时，允许用其确切 `before` head 识别被替换运行；其他无关联旧 head 仍保留，
普通及强制取消前的状态和同分支 PR 检查不变。

全量 smoke 改为每天一次与指定 ref 的手动运行，不再随普通主干提交启动。五个完整
分片共享一次源码绑定的前端构建，同一时刻最多运行两个分片；全量用例仍保留，
代价是后台 sweep 可能更久。每日完整 Python 验证与 PR／主干提交使用不同并发组，
避免新提交取消夜间基线。过时 PR 检查可取消，发布通道仍保留串行发布保护。

To force a complete smoke sweep before release, open Actions → Full Public
Smokes → Run workflow and select the candidate ref. `ci:full` forces full Python
Tests but does not dispatch the separate smoke workflow. Read back both runs on
the intended source before claiming release qualification. Revert this policy
change to restore per-main smoke triggers and backend checks on client-only PRs.

Track queue time, executed job duration, total runner-minutes and cancellation
rate separately. The workflow structure bounds repeated work and peak demand;
only hosted before/after observations can establish latency or capacity gains.

## Qualification

```bash
uv run --extra test python -m unittest discover -s scripts/ci -p 'test_*.py'
node --test scripts/ci/qualification_summary.test.ts scripts/ci/merge-dashboard-coverage.test.mjs
uv run --extra test python -m pytest tests/test_python_ci_workflow.py tests/test_sonarcloud_workflow.py tests/test_ci_resource_policy.py -q
uv run --extra test python examples/full-public-smokes-workflow-smoke.py
uv run --extra test python scripts/ci/review_gate.py classify --base origin/main --head HEAD --plan impact-plan.json
uv run --extra test python scripts/ci/review_gate.py classify --base origin/main --head HEAD --force-full --plan impact-plan.json
```

Use repository-supported Python/test dependencies. Keep generated plans and
JUnit/coverage artifacts outside tracked source. Hosted CI must qualify the real
workflow after policy changes; unit checks do not prove runner scheduling or
latency. Paid model tests remain release/manual only. No Goal, automation,
authority provider, runtime permission or live state is changed by this policy.
