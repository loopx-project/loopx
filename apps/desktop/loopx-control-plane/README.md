# LoopX Desktop

This directory contains the experimental Tauri shell for the LoopX personal
Agent workspace. It reuses the existing React dashboard and LoopX HTTP
services; it does not introduce another Goal, Todo, Gate, or Chat state owner.

This is currently a preview desktop shell. It is not installed by the LoopX
Python package; use `loopx dashboard` for the supported browser/PWA launch
path. Published LoopX releases attach desktop preview artifacts when the
desktop release workflow succeeds:

- macOS: `.dmg` plus a zipped `.app` bundle;
- Windows: `.msi` plus an NSIS `.exe` installer.

On Apple Silicon macOS, the App opens its qualified local runtime first, then
checks its current official channel and downloads a newer App in the background.
It verifies the updater signature and prepares the archive locally. Ordinary
opening never installs a cached App or restarts the workspace. Use the existing
update panel or `loopx upgrade` to install and restart; those explicit operations
verify the archive again before replacement. Background preparation cannot
replace or restart an active workspace. This replaces the earlier next-open
automatic installation policy on macOS so ordinary launches stay local and fast.
Windows NSIS installs follow the signed-update journey on the main channel: the
App checks on launch, verifies the minisign signature, runs the installer
passively and restarts automatically. On Windows the stable channel, MSI
installs and App rollback/repair remain manual or unavailable for now, and the
installer carries no Authenticode certificate, so Windows may show a SmartScreen
prompt.
An offline or failed check keeps the installed App usable; it does not certify
that the App is current. Main points to the latest complete signed build,
not arbitrary Git HEAD. Builds without the updater need a one-time replacement.
Windows preview retains manual CLI installation; browser/PWA users continue
with `loopx update`.

Background network requests do not hold service supervision. A slow or failed
check/download cannot prevent local startup or recovery of an owned child.
Manual **Check for updates** also leaves service supervision available while
reading the feed. Its result remains in the existing update panel after the
local workspace opens; an available update does not require installation to
finish startup. A newer check or an explicit maintenance action supersedes a
late response before it can admit a candidate. Apply, repair, rollback and
restart retain their exclusive native transaction and recovery boundaries.
Startup failures and feed results remain separate: an unusable local runtime
keeps its recovery message while a successful check still offers Install.
The existing update panel reports background progress or a prepared update;
manual actions cancel/supersede background work and retain their original
installation, restart, backup and rollback controls. A CLI-requested App upgrade
remains an explicit transaction with its original channel and service-ready
readback. A permission-restricted prepared installation stays on the verified
current App; use the existing explicit update action for native authorization.
The disposable cache is not an update authority: its signed bytes, channel,
version order and sealed bundle version are checked again before replacement.
Rejected signatures and replacement failures remain visible on the explicit
update transaction. An incomplete target, failed journal retirement or unknown
installation failure still requires recovery. Ordinary opening does not enter
that installation transaction.

## Updates And Recovery

From a terminal, `loopx upgrade` coordinates the owning CLI installer and this
App's signed updater. On writable macOS installations that advertise native
preparation support, the CLI first runs the installed App's windowless updater.
The existing workspace stays open while the native owner checks, downloads and
verifies the signed archive. A matching verified background cache is reused.
Preparation failure leaves the current window running. Only after preparation
succeeds does the CLI quit/reopen the App and wait for qualified services.

The handoff pins that prepared version in a request-scoped disposable cache.
Restart verifies its bytes again and binds the version to the sealed App bundle;
it never downloads or chases a moving channel feed. Missing, mismatched or corrupt
bytes fail explicitly. The replacement process acknowledges the frozen target,
then reports both service identities. A failed check cannot become success just
because the workspace is healthy. Older Apps and administrator-protected install
locations retain the existing interactive native update/authorization path until
an App with preparation support is installed or the installation is writable.

Archive users can select Main with `loopx upgrade --ref main`; `--dry-run` is
read-only. The terminal passes a bounded request id, official channel and prepared
version, never an arbitrary download URL or installation path. Receipts contain
versions, source revisions, phase and qualified runtime identity, without Goal
content or credentials. Normal launch/background behavior is unchanged.

macOS 可写安装目录下，`loopx upgrade` 先通过已安装 App 的无窗口原生更新器检查、
下载并验签，保持原工作区可用；已有匹配的验签缓存会复用。准备成功后才退出、重开
App，并核验服务身份。准备失败不关闭窗口。切换阶段固定本次版本、重新验签并核对
密封包版本，不在启动时追逐更新源；缓存丢失、损坏或版本不符明确失败。旧 App 及
需要管理员授权的目录保留原交互式升级路径。普通启动与后台更新行为不变。

This separates usable-workspace time from transfer time, following the same
preparation-before-restart principle visible in
[VS Code's Downloaded/Ready and quit-and-install transitions](https://github.com/microsoft/vscode/blob/4ebcba98631cbacfbf469338653b5d98f9c392b1/src/vs/platform/update/electron-main/updateService.darwin.ts#L177)
and [Zed's asynchronous download/install and restart-path preparation](https://github.com/zed-industries/zed/blob/48741fd17d0dec28be6ad664b0a06dc7202086be/crates/auto_update/src/auto_update.rs#L785).
Their packaging differs from LoopX's independently owned CLI runtime; this does
not combine package owners, remove integrity checks, or claim faster networks.

The existing update panel shows the same native maintenance phases and recovery
actions. Main is the latest complete signed build, which can lag Git HEAD.

Release archive downloads share one native transfer policy for manual updates
and background preparation: a ten-second connection deadline, thirty seconds
without a response read, and a thirty-minute total ceiling. Steady progress may
continue beyond thirty seconds; stalled headers or body reads remain bounded.
The archive client limits apply only after feed discovery; the feed keeps its
existing check deadline (45 seconds manually, 30 seconds in the background).
Signature verification still precedes cache publication or installation.
The existing recovery and workspace update panels distinguish a download timeout,
an interrupted network request, an unavailable package and a rejected signature.
They keep the coarse cause and retry action without exposing transport URLs or
signature diagnostics. Unclassified failures retain the general download/verification
message; a failure never certifies that an update was installed.
Progress and failures use the
existing update panel; background IO does not hold the service supervisor or
restart a running workspace.

手动「检查更新」的网络等待也不占用本地服务启动或恢复锁。已有合格组件时，
工作区照常打开，检查结果与重试入口保留在原更新面板；发现更新不要求先安装
才能进入。较新的检查或明确维护操作使迟到响应失效，不能覆盖当前候选。
安装、修复、回滚与重启仍遵守原生独占事务及恢复边界。

手动与后台下载复用原生更新器：连接上限十秒、单次读取无响应上限三十秒、完整下载
上限三十分钟。持续有进展的下载可超过三十秒；下载的连接和读取期限仅在清单检查后
启用，清单仍保留手动四十五秒、后台三十秒的原期限。签名通过后
才写入准备缓存或安装。现有更新面板显示进度与失败，后台下载不阻塞服务监督或重启
正在使用的工作区。

启动恢复页与工作区更新面板分别提示下载超时、网络请求失败、安装包不可用和签名
校验失败，只展示可操作的原因与重试入口，不暴露传输地址或签名内部错误。
无法分类的失败仍保留通用提示，失败不会被显示为已安装。

Ordinary startup first reuses its last successful runtime when both existing
local services are healthy and expose that exact qualified identity. Opening a
workspace then requires no source-ancestry network check or service migration.
A newer terminal CLI alone cannot force an account/provider handoff on launch.
Explicit terminal upgrades still require their frozen target; developer pins
and isolated endpoints keep their existing route. Failed starts do not overwrite
the remembered successful runtime, and ephemeral developer pins are not saved.

If that runtime is unavailable, startup discovers the newest qualified local
runtime it can establish. It compares package versions; equal versions with source revisions use ancestry
from the fixed official GitHub repository. Installation time and lexical SHA
order never determine freshness. If the bounded check is offline, rate limited
or revisions diverge, a saved discovery path follows the current default CLI
when both are snapshots of the same installation and share a release base.
This follows the installer's completed promotion, without claiming unknown
source ancestry is newer. A provably older default is not adopted; other
installations remain independent. Neither case requires a version selection
screen. An App-owned snapshot with the same
release base can follow the current App's bundled snapshot when ancestry is
unknown; this is maintenance of the App's own installation, not proof that one
source revision is newer. A provably newer runtime remains selected. Both local HTTP services must expose the selected
artifact's identity before the workspace opens.

Chat readiness uses `/api/chat/readiness`: the loaded service's frozen runtime
identity and HTTP readiness only. It does not enumerate models, credentials,
Sessions or Goal state, and grants no work authority. Both native and browser
launchers retain the original capabilities fallback for older services. The
native probe gives the entire request and any legacy fallback one 500 ms
deadline. A listener sending fragments slowly cannot delay startup recovery
past this probe's deadline. Capability availability and original-conversation
authorization are still checked by their normal owners.

Chat 就绪探针仅读取已加载服务的固定版本身份，不枚举模型、凭据、会话或 Goal，
也不授予执行权限。原生与浏览器启动器保留旧服务的完整能力接口兼容路径；原生探针
的完整请求与兼容回退共用 500 毫秒期限。缓慢分段的响应不会拖住单次探测后的启动恢复。
能力是否可用、原会话是否获授权，仍由
原入口单独实时核验。

Opening the selected original conversation is a read-only discovery. It uses a
fresh provider identity and Core's grant check, then re-reads the exact atomic
configuration to reject a concurrent selection or revocation. It does not wait
behind background mutation fences, cache authorization, resume a thread or
submit work. Sending still uses the existing effect-time admission fences.

打开原管家会话仅做只读发现：实时核验身份及 Core 授权后，再读原子配置，拒绝期间
发生的选择或撤权变化；不再排队等待后台修改锁，也不缓存授权、恢复线程或提交任务。
发送消息仍走原有执行时准入与保护锁。

On macOS, adopting a different Chat runtime reuses Core's existing managed
listener replacement. The loaded original manager supplies its explicit store
route; the same accepted-work fence protects its queued and active Turns through
restart. A private bootstrap does not need to match a desktop Python template.
When Core defers activation with `chat_work_pending` and the existing Chat
listener still passes its readiness probe, the shared Workbench opens with
its own validated launch URL. The supervisor retries only Chat in the
background with backoff. It records runtime adoption only after Chat connects.
Private windows, the legacy dashboard and unverified services keep their
normal startup checks.
Native-account pending work and missing/incompatible provider bindings retain
Core's specific reason in the recovery view and diagnostics. A deferred handoff
does not claim that services were changed or rolled back. Missing components
remain an installation-owner repair; repeatedly reopening the App is not a fix.
Unknown manager/store state grants no raw-kill fallback or second consumer.
`loopx update activate --service chat --port 8767` retries this adoption without
installing anything; its receipt is a restart request, not readiness proof.
`loopx update activate` retries the existing managed status/Chat batch.

macOS 切换 Chat 运行时时复用 Core 已有的受管替换入口，由正在运行的原管理器提供
明确存储路由，并在重启期间保留排队及在途任务保护。私有启动包装无需匹配桌面的
Python 模板。若 Core 因已有请求暂缓切换，且当前 Chat 服务仍通过就绪检查，
共享 Workbench 先打开，后台自动重试切换。连接目标服务后才记录运行时采用结果。
隔离窗口和旧版面板仍按原流程启动。来源或任务状态未知时，
不退回直接杀进程，也不启动第二消费者。上述 activate 命令只重试已安装服务的采用，
不重新安装；返回重启请求后仍需独立核验服务身份与就绪状态。

For the legacy dashboard, startup distinguishes accepted work from unverified state.
These before/after images use a synthetic native snapshot to show the copy only;
they do not establish service readiness or request completion. The managed
restart fence and independent readiness readback qualify those separately.

| Before: a generic connection failure | After: pending work and automatic continuation |
| --- | --- |
| ![Generic startup connection failure](docs/assets/native-chat-wait-before.png) | ![Startup waits for the original request without asking for a restart](docs/assets/native-chat-wait-after.png) |

If anonymous GitHub ancestry lookup is unavailable, the App can reuse an
existing GitHub CLI login for the same fixed public-repository GET. It never
starts login or requests account permissions. Each tool has a three-second
process deadline; missing, failed or unauthenticated `gh` leaves ancestry
unknown. A successful non-ordering answer is not retried under another account.
Core still owns wheel qualification; this read neither changes its identity
rules nor grants Goal or account authority.

The bundled runtime carries its Core package version from the archived wheel
metadata. Native validation and ordering use Python's [PEP 440 version format](https://packaging.python.org/en/latest/specifications/version-specifiers/),
including alpha, beta, release candidate, development, post-release and local
versions. The original version string remains in the identity; parsing does not
rewrite receipts or installation metadata. A stable package is newer than its
same-base prerelease, so even an App-owned or installer-default fallback cannot
downgrade it. Equal package versions still need source ancestry or the existing
same-installation ownership rule. Invalid versions remain unavailable.

Main App build numbers (`0.0.0-main.…`) identify the native shell; they are not
compared with CLI package versions. Older bundle metadata retains its previous
shell-version fallback. Only those historical Main shell versions use their
release base for comparison; real Core prereleases keep their order. This
correction requires an App update; updating the CLI alone cannot patch it.

If the bundle is newer, or no selected CLI qualifies, the App prepares its
bundled snapshot in its own data directory through the existing installer.
This updates the CLI used by the App without replacing uv/pip/pipx's command or
editing the user's shell profile. An optional failed upgrade retains a qualified
previous runtime. Every discovered CLI must answer Core's installation-only
doctor successfully, including managed releases: a surviving `release.json`
cannot qualify a broken executable. Core also qualifies non-editable wheel
fingerprints: a local reuse fence, not publisher or source attestation. Older
CLIs without that readback can use the automatic App-owned fallback.

When the App selects a different runtime, the standard macOS Core Chat
LaunchAgent must load that executable too. Restarting an unchanged LaunchAgent
only starts its previous runtime again. During startup, the App
uses Core's existing `update activate --service chat --runtime-executable` owner
to align Core without requiring or restarting an optional standalone Status
LaunchAgent, preserving its registry, runtime root, accounts, tool arguments
and log configuration. The user's CLI command and installation remain
unchanged. Already matching services are reused without another activation
command or restart. Full-service CLI upgrades continue to use `--service all`
for both status and Chat.

The transition holds the existing Chat ingress fence and waits for accepted
work before changing either service. It verifies the loaded manager arguments,
qualifies the selected executable, reloads the pair and checks both HTTP runtime
identities. A failed start restores the original configuration; a private,
locked handoff journal recovers interrupted transitions. Custom shell effects,
changed manager configurations and unrelated service labels are not rewritten.
Archive CLI updates recognize the runtime binding and move the same pair to the
new CLI runtime; other managed services retain their existing restart behavior.

版本选择与系统服务启动使用同一个运行时。已有请求会继续执行；只有请求完成且原服务
来源可验证时才切换。切换保留原数据、账号和启动参数，并确认两个 HTTP 服务都使用
目标版本；失败恢复原配置，中断由本地记录恢复。已匹配的服务直接复用，不反复重启。

If alignment cannot complete, the native supervisor automatically retries with
increasing delays (2, 4, 8, 16, 32, then at most 60 seconds between attempts).
The cooldown starts after an attempt finishes; it does not expire while a slow
attempt is still running. Each attempt rediscovers the runtime and reuses the
same manager/Chat fences and interrupted-handoff recovery. There is no permanent
retry-count latch. Once the services qualify, the workspace opens without a
click or reload. The startup screen shows the next automatic retry; waiting is
visually idle, with details available in **Recovery & updates**. **Retry now**
is optional and resets the delay through the native supervisor, preserving the
selected runtime. A busy but responsive Chat service allows the shared Workbench to open during retries.
Before any stop or write, alignment verifies the original literal launcher,
the actual `serve-status`/`chat` command position and its loopback endpoint;
a standard label alone never qualifies a custom service. Interrupted handoffs
apply the same role and unchanged-data-route checks before restoring services.

恢复是默认流程：暂时切换失败会自动退避重试，中断的切换会先恢复原服务。服务就绪后
自动进入工作区，无需点击按钮；「立即重试」只是跳过等待的可选入口。自定义来源仍需
可验证，已有请求仍受保护；检查更新、安装重启和显式运行时选择保留原有边界。旧 Core
尚不支持对齐时会继续检测可用运行时，不回退到反复终止旧服务。

开发诊断可使用 `loopx --format json update activate --service chat
--runtime-executable /absolute/path/to/loopx`（或 `--service all` 对齐全部托管服务）：这是会切换服务的操作，保留原工作区和
请求保护，不安装软件或更改终端 CLI。结果中的 `runtime_identity` 与
`readiness_verified` 分别表示目标身份与真实 HTTP 验证；安装检查成功不等于工作区
资源齐全。`service_runtime_route_unverified` 表示配置来源无法验证，
`service_runtime_alignment_failed` 表示切换失败并尝试恢复，
`service_runtime_rollback_failed` 表示仍需恢复服务。不要删除工作区数据来处理这些错误。

Wheel qualification has a separate ten-second subprocess deadline because it
starts Core, checks the TypeScript runtime and hashes package contents. The
one-second environment/version probes remain unchanged. A slow valid wheel can
therefore qualify without asking the user to repair it; invalid or timed-out
qualification still fails closed, and timed-out process groups are terminated
and reaped. This does not speed up doctor or certify every cold-start workload.

A launch-time `LOOPX_BIN` remains the developer's explicit pin. Development mode
also accepts a source runtime without promoting an installation. A previously
saved path is a discovery candidate, not a permanent version pin. Corrupt
preferences fall back to discovery. Runtime selection does not grant Goal,
Todo, capability or account authority.

Terminal failures stop the wait counter and expose recovery immediately.
**Repair this version** prepares the App-owned runtime, saves the qualified
promoted executable and reconnects the same window. Restart uses that completed
promotion rather than an older cached release path; separately managed or
explicitly pinned CLIs remain with their owner.
**Forget runtime choice** removes the saved discovery candidate, not a current
`LOOPX_BIN` value. Channels, rollback and copyable diagnostics remain in Recovery
& updates and the workspace's existing update panel. Browser callers supply only
fixed native actions, never commands, paths or download URLs.

The App binary owns windowing, startup, IPC and update/recovery. Its runtime owns
the CLI, HTTP APIs and workspace assets. A CLI update cannot patch the native
shell, and a shell update does not certify Goal acceptance or provider readiness.
The release workflow packages both layers from one Git revision.

The installer and App-owned services use the same bounded tool search,
including standard Homebrew locations on macOS and nvm-managed Node
directories on Unix, without loading interactive shell profiles. Finder
launches therefore do not depend on terminal PATH setup. nvm resolution is
read-only and never runs nvm or sources a startup file. An `NVM_BIN` the
launching shell exported keeps the first position only while the inherited PATH
resolves the same Node; a PATH that resolves no Node is not evidence the shell
still selects that version, so a residual variable — left by a launchd plist or
an earlier shell — drops to the last resort, behind Homebrew, the inherited
PATH and every discovered nvm location. nvm
locations this App discovers on disk — the recorded `default` alias, then the
installed versions newest-first — are appended behind Homebrew and the
inherited PATH, so an inferred stale default cannot displace a Node the host
already provides, while a host whose only Node is nvm-managed still gets one.
Within those inferred locations the recorded `default` leads only while it
meets the supported Node floor; otherwise the newest installed version that
does is promoted ahead of it, so an old default never hides a newer supported
Node from Core's qualification. Each directory appears once in the search.
When preparing the first App-owned snapshot, an already selected managed CLI's
recorded Python is reused if the App has no interpreter record of its own.
This leaves that CLI's launcher and installation owner unchanged.
Installation uses `loopx doctor --deep --installation-only`: package ownership,
representative imports/commands/files and the TypeScript runtime semantic probe
remain required, but existing Goal projects are not traversed. Native runtime
preparation also leaves host skills/slash commands and provider doctors alone;
it cannot depend on a macOS Documents-folder consent prompt. Ordinary
`loopx doctor` retains its full operator/integration diagnostics. Terminal
installation still revalidates enabled extensions by default; the App sets
`LOOPX_INSTALL_REVALIDATE_EXTENSIONS=0` for its bounded bootstrap.
Runtime preparation isolates Git discovery to its verified export, so a
developer's Git environment or a checkout enclosing `TMPDIR` cannot supply
unrelated branch or dirty-state metadata. The bundled revision and digest
remain the source of the installed snapshot's identity.
Failed runtime preparation remains supervised, with at most three automatic
install attempts per App process and at least 30 seconds between attempts.
Existing recovery controls remain available after that budget is exhausted,
and externally corrected installations are still detected. Legacy journals
are cleared only after the actual App installation verifies; they do not pin
the runtime to an older source revision.

A listener that accepts TCP but does not answer HTTP is given a 15-second
startup grace period. The supervisor can then replace it only after verifying
its LoopX command, service kind and port, including a second PID readback before
termination. Unknown listeners are retained and reported as startup errors.

Chat begins serving its workspace and readiness endpoints independently of Lark
binding discovery. Slow or permission-blocked project reads remain in one
background initialization worker; discovery failures retry every five seconds.
Closing the server fences late discovery results before any queue resumption
or event consumer starts. Existing enabled bindings retain their routing and
authorization rules.

If startup cannot proceed, the embedded **Recovery & updates** screen stays
available without a working HTTP service. **Repair this version** reinstalls
the bundled runtime and then reconnects the same window automatically; it no
longer requires a second App restart. Reloading the WebView cannot terminate
the native startup supervisor.

On macOS, loss of the workspace's WebContent process re-arms that same native
navigation owner. It retains the current same-origin page, including SPA
history, and retries every two seconds until WebKit commits the document.
Recovery does not restart services or submit a task. Slow committed documents
are allowed to finish; boot pages retain the framework's reload behavior.
This changes post-crash navigation only; other platforms keep their existing
handoff policy.

The macOS App's two private Core services also follow the native process's
lifetime after an abrupt App crash. Each runs with a helper from the same
native executable. Losing the App's private pipe stops only that helper's own
process group; reopening does not leave an additional pair of services behind.
A service exit still reaches the existing supervisor for recovery. Shared
development services and other platforms keep their existing process policy.
This process cleanup does not establish the cause or visual recovery of a
WebContent blank screen, and it does not replay a failed task.

The opt-in macOS regression uses a hidden incognito window, a synthetic local
server and a separate App identifier. It terminates only that window's own
WebContent process, simulates a temporary backend failure and a slow response,
and requires automatic return to the original route without write requests:

```sh
uv run --extra test python scripts/desktop_runtime_bundle.py
uv run --extra test python scripts/desktop_node_sidecar.py
cd apps/desktop/loopx-control-plane/src-tauri
cargo run --example webcontent_recovery
# Negative control: framework-only reload is expected to exit 1.
cargo run --example webcontent_recovery -- --baseline
```

It reads no Goals or accounts and never targets an installed LoopX process.

The fault injector uses a private WebKit process-id getter only in this example;
production recovery uses the public Tauri termination hook.
This controlled regression does not establish long-duration reliability or
identify the cause of a past uninstrumented incident.

Legacy update/rollback journals are resolved against the running App before
startup. An incomplete App installation retains its recovery state; runtime
freshness must prevent a journal from silently downgrading a newer CLI.
Concurrent transactions and another install before restart remain rejected.
macOS keeps a signature-verified previous App for **Restore previous version**;
recovery can restore the original install path even when a failed update moved
the App away entirely. If another installer recreates that path during recovery,
rollback stops without replacing the concurrent installation.
Goal data is not deleted or migrated backwards, so data-schema compatibility
still governs rollback suitability. Older backups may consume disk space.

The embedded Recovery & updates section includes selectable, copyable diagnostics
with the App version, last failure category, installer exit code when available,
runtime identity availability/match results, and (v2) coarse environment facts:
OS version, architecture, whether the runtime executable resolved, and whether a
`python3` in the installer's bounded search path reported a version. The last
failure survives a subsequent update check within the same App process. Copying
never includes raw installer output, environment variables, local paths, or Goal
content. Installation failures, missing/corrupt bundles, and runtime mismatch
show distinct recovery instructions. A terminal `loopx doctor` checks the
terminal-selected runtime; it does not prove that Desktop selected the same
installation or matching revision.

When the update snapshot stays in a terminal phase, the boot screen itself stops
presenting an endless loading state: the main status line immediately shows the current error, stops its wait
counter and expands Recovery & updates. Unchanged invalid selections are
rechecked at most every 30 seconds; an explicit recovery action wakes the
supervisor immediately. It returns to the loading shape as soon as the
snapshot leaves the terminal phase (for example while an explicit repair runs).

### Returning After A Normal Close

The packaged App remembers the selected local Goal, view, Agent and Todo when
its main window closes or the App quits. Reopening uses the newly allocated
loopback origin and returns to that selection without another navigation step.
Selecting **LoopX 管家** before closing instead returns to Manager next time.
This restores a reading position; it never submits a message or starts work.

The optional `workspace-location.json` in the App's private data directory
contains only those selection identifiers. It stores no origin, raw URL, prompt,
credentials or report/session query. Missing, corrupt or obsolete preferences
fall back to the ordinary workspace; unknown views fall back to the frontend's
default. Boot and foreign pages cannot overwrite a saved local selection.
Remote status sources and host-granted workspace contexts are not restored:
they reopen at local Manager, so their Goal identifiers cannot be replayed
against the local source. Vite development navigation is unchanged. Explicit
runtime repair retains its existing root handoff; WebContent crash recovery
continues to retain the current in-process route.

Research uses this same saved-view path. The macOS capture below is a packaged
QA build with the real backend and a disposable synthetic Goal, reopened
directly in Research after a normal quit and a loopback-port change. Window
close/reopen, an explicit return to Manager and a corrupt preference were also
checked. It does not demonstrate model execution or an official App upgrade.

Within a local Goal's Research view, the preference also retains an explicit
case/history choice, selected registered analysis pack and chapter or citation
bookmark. The dashboard rechecks the pack and source when reopening. A missing
or inaccessible pack keeps its existing reader recovery path. The bookmark
must match the selected pack and the dashboard's chapter grammar. Existing
version-1 preferences without research selections continue to open as before.

![Packaged QA reopening the same synthetic Goal in Research](docs/assets/research-reopen-qa.jpg)

For native qualification, use a separately identified packaged App with the
real backend: select a local Goal and Agent page, quit normally, reopen, and
check the same selection on the new port. Also check window-close, an explicit
return to Manager and a corrupt preference in that disposable App profile.
Bind the disposable registry and its `common_runtime_root` at the QA launch
entrypoint, and set `LOOPX_USAGE_PING=0` for all synthetic Core invocations:
a caller-only environment can be lost when a window tool or the
system relaunches the bundle. Verify the reopened process's data route before
observing or operating it; never use the installed App as a fault fixture.
Retain Session IDs and active-Turn readbacks before and after; navigation is
not evidence that work was resumed or accepted. Cross-platform and sustained
use require their own qualification.

## Known Issues

### Fresh Mac without a usable Python stays on the boot screen

On a new macOS machine with no developer environment, the App's automatic
runtime installation can fail with `runtime_install_exit_2`: the installer
requires a usable Python 3.11+ (`python3` reachable through the bounded search
path that covers standard Homebrew locations), and a bare macOS does not ship
one. The automatic install budget (three attempts) exhausts itself, and before
this fix the failure was only visible inside the collapsed Recovery & updates
panel, so the window read as a permanent loading state.

Self-service:

1. Check the boot screen error code or Recovery & updates → Diagnostics
   (`error_code: runtime_install_exit_2`, `environment.python3_found` /
   `python3_version` confirm the missing interpreter).
2. Install Python 3.11+ — for example `brew install python@3.12` or via
   official python.org installer (note that macOS Command Line Tools provides
   Python 3.9, which does not satisfy the Python 3.11+ requirement).
3. Press **Repair this version** (or reopen the App); the live supervisor
   reconnects the same window without a second App restart.

`loopx doctor` run on another machine (for example the Linux host that also
serves your terminal runtime) checks that host's installation. It cannot
diagnose this Mac App's local bootstrap; only the App's own diagnostics do.

### Fresh Mac without a usable Node.js stays on the boot screen

Packaged Desktop builds bundle a checksum-verified Node 24 LTS sidecar
(`loopx-node`, staged via `scripts/desktop_node_sidecar.py` and verified to
meet the unified Node.js 24.21.0+ floor). Desktop passes the regular
executable beside the canonical app binary to its children as `LOOPX_NODE_BIN`.
Core verifies the selected executable before starting its Effect or OAR runtime.
The host search path remains available for tools such as Codex and Claude.
An absent sidecar selects host Node discovery. Desktop clears any inherited
`LOOPX_NODE_BIN` for its children on this path so they use the same host Node
as Desktop diagnostics. A selected sidecar that fails
Core's version check reports a runtime error. Desktop removes host-specific
`NODE_OPTIONS` for the bundled executable and keeps them during host fallback.

In unpackaged development builds (or if the bundled sidecar is unavailable),
the App's automatic runtime installation can still fail with
`runtime_install_exit_1` when no usable host Node.js is reachable: the
candidate's `doctor --deep --installation-only` validation treats the managed
TypeScript Effect runtime as required, and it fails closed while `node` is
missing or older than Node.js 24.21.0 (24 LTS), matching the CLI installation
guide.

During host fallback, the installer and the owned services scan candidate
Node.js directories across `~/.local/bin`, an `NVM_BIN` the inherited PATH
still selects, `/opt/homebrew/bin`, `/usr/local/bin`, the Homebrew keg-only
`node@24` prefix, the inherited process PATH, and on-disk `nvm`, `fnm`,
`volta`, `mise`, and `asdf` installations. When the first `node` on that search
path is older than 24.21.0, Desktop probes the remaining candidates and
prepends the highest qualifying `>= 24.21.0` candidate ahead of the older
binary so an older `/opt/homebrew/bin/node` never shadows an installed
`node@24` or version-manager Node.js 24.21.0+.

Self-service:

1. Check the boot screen error code or Recovery & updates → Diagnostics
   (`error_code: runtime_install_exit_1`, then `environment.node_found` and
   `node_version`). The boot screen names the missing Node.js only when
   `node_found` is `false`, so read the version from Diagnostics.
2. `node_found` is `false`: no `node` is reachable. Install Node.js 24.21.0+,
   for example `brew install node` (the keg-only `brew install node@24` and
   standard `nvm`/`fnm`/`volta`/`mise`/`asdf` layouts are covered by the search
   path) or via the official nodejs.org installer.
3. `node_found` is `true` with a `node_version` older than 24.21.0: no candidate
   in the search path satisfies 24.21.0+, so the App reaches an older Node and
   Core reports `node_unavailable`. Install Node.js 24.21.0+ via Homebrew
   (`brew install node@24`), `nvm`/`fnm`/`volta`/`mise`/`asdf`, or update the
   winning entry such as `~/.local/bin/node` to point at a supported Node you
   have confirmed, such as `/opt/homebrew/opt/node@24/bin/node` after
   `brew install node@24` (`/usr/local/opt/node@24/bin/node` with Intel
   Homebrew), and keep the old file. Do not use `ln -sf`
   on its own: it succeeds even when its target is missing and leaves a
   dangling link in place of the original.

   Run the block below in one Terminal window; every line is chained, so the
   sequence stops before anything is moved when the candidate is missing or
   older than 24.21.0. `--version` prints the candidate for you to read, and
   the third line re-checks the same version numerically.

   ```bash
   (
   node=<supported node binary> &&
   node_qualifies() {
     normalized="$(node_trim "$1")"
     case "$normalized" in
       '' | *$'\n'* | *$'\r'*) return 1 ;;
     esac
     printf '%s\n' "$normalized" | grep -Eq '^v?[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$' || return 1
     printf '%s\n' "$normalized" | awk '
       {
         sub(/^v/, "")
         n = split($0, a, /[.+-]/)
         if (n < 3) exit 1
         maj = a[1] + 0; min = a[2] + 0; pat = a[3] + 0
         if (maj < 24) exit 1
         if (maj == 24 && min < 21) exit 1
         if (maj == 24 && min == 21 && pat < 0) exit 1
         if (maj == 24 && min == 21 && pat == 0) {
           plus = index($0, "+")
           dash = index($0, "-")
           if (dash > 0 && (plus == 0 || dash < plus)) exit 1
         }
         exit 0
       }'
   }
   node_trim() {
     n="${1#"${1%%[![:space:]]*}"}"
     printf '%s' "${n%"${n##*[![:space:]]}"}"
   }
   "$node" --version &&
   raw_ver="$("$node" --version)" &&
   node_ver="$(node_trim "$raw_ver")" &&
   node_qualifies "$node_ver" &&
   node="$(cd "$(dirname "$node")" && pwd)/$(basename "$node")" &&
   raw_ver="$("$node" --version)" &&
   node_ver="$(node_trim "$raw_ver")" &&
   node_qualifies "$node_ver" &&
   mkdir -p ~/.local/bin &&
   lock=~/.local/bin/.node-loopx-repair &&
   if mkdir "$lock" 2>/dev/null; then
     lock_ino="$(stat -f %i "$lock")" &&
     trap 'if [ "$(stat -f %i "$lock" 2>/dev/null)" = "$lock_ino" ]; then rm -rf "$lock"; fi' EXIT
   else
     echo "Another repair is in progress; nothing was changed." &&
     echo "If no repair is actually running, remove $lock by hand and run this again." &&
     exit 1
   fi &&
   backup=~/.local/bin/node.before-loopx."$(date +%Y%m%d-%H%M%S)" &&
   if [ -e ~/.local/bin/node ] || [ -L ~/.local/bin/node ]; then
     mkdir "$backup" &&
     mv ~/.local/bin/node "$backup/node" &&
     if ln -s "$node" ~/.local/bin/node &&
        installed_ino="$(stat -f %i ~/.local/bin/node)" &&
        installed_raw="$("$HOME/.local/bin/node" --version)" &&
        installed_ver="$(node_trim "$installed_raw")" &&
        node_qualifies "$installed_ver"; then
       echo "Node launcher updated to $node (previous entry kept in $backup)"
     else
       # restore only when nothing else owns the entry: absent, or still
       # this operation's own link; a later window's swap stays in place
       if { [ ! -e ~/.local/bin/node ] && [ ! -L ~/.local/bin/node ]; } ||
          [ "$(stat -f %i ~/.local/bin/node 2>/dev/null)" = "$installed_ino" ]; then
         mv "$backup/node" ~/.local/bin/node &&
         rmdir "$backup" &&
         echo "The candidate failed the final check; the original launcher was restored."
       else
         echo "The candidate failed the final check; a newer launcher from another repair was kept, and the previous launcher is still in $backup."
       fi &&
       exit 1
     fi
   else
     if ln -s "$node" ~/.local/bin/node; then
       created_ino="$(stat -f %i ~/.local/bin/node)" &&
       if installed_raw="$("$HOME/.local/bin/node" --version)" &&
          installed_ver="$(node_trim "$installed_raw")" &&
          node_qualifies "$installed_ver"; then
         echo "Node launcher created at ~/.local/bin/node (remove the link to undo)"
       else
         # undo only when the entry is still this operation's own link; a
         # later window's swap has a different inode and stays in place
         if [ "$(stat -f %i ~/.local/bin/node 2>/dev/null)" = "$created_ino" ]; then
           rm -f ~/.local/bin/node
         fi &&
         echo "The candidate failed the final check; nothing was changed." &&
         exit 1
       fi
     else
       # the entry already exists: another window's successful repair owns it
       echo "Another repair created the launcher; nothing was changed." &&
       exit 1
     fi
   fi
   )
   ```

   `node_trim` follows `probe_node()`'s boundary handling: it removes the
   leading and trailing whitespace of the whole captured output — including
   CRLF endings and blank leading lines — and leaves every interior
   character alone, so an interior carriage return fails the shape check
   exactly as it fails Core's fullmatch. `node_qualifies` is the single
   version judgment shared by the candidate and the installed link: the
   normalized output must be exactly one `v?[maj.min.pat]` line with an
   optional prerelease after `-` and an optional build after `+`; malformed
   fields or missing segments fail. The base triple must reach 24.21.0, and
   a base sitting exactly on the minimum is rejected when a prerelease is
   present, while `24.21.0+build-5`, whose hyphen belongs to the build
   metadata, still qualifies. The installed link is qualified through the
   same function after the swap; the failure branches above are the undo
   paths, and the `--version` lines remain as the readback prints. When
   `~/.local/bin/node` does not exist yet — an nvm-managed old Node can be
   first in the search order with no local launcher — the first-creation
   branch creates the link; its `ln` failure means another window's repair
   already created and qualified one, and that entry is left in place.

  The whole repair runs inside one lock inside its own subshell. The block
  takes `~/.local/bin/.node-loopx-repair` with an exclusive `mkdir` before
  either branch and releases the lock when that subshell exits. The repair
  therefore never closes your terminal, not even when a check fails, any
  EXIT hook you had registered stays yours, and a second window stops with
  "Another repair is in progress; nothing was changed." instead of
  interleaving its move, install, final check or rollback between this
  window's steps. Rerun the block after the other window finishes. There is
  no automatic takeover: a repair interrupted without its cleanup — its
  subshell killed outright — leaves the lock in place and every later
  attempt stops with the message above. When nothing is actually running
  (check with `ps` that no repair shell remains), remove that directory by
  hand and run the block again. The cleanup is instance-targeted: it
  removes the lock only while the directory is still the instance this
  repair created — a lock a later window acquired after your manual removal
  has a different inode and survives this repair's exit. The launcher-entry
  inode checks in the two branches guard the rollback the same way.

   The backup is a directory created atomically: a second repair in the same
   second (from this window or another one) fails its `mkdir` and stops with
  the original launcher untouched, so concurrent attempts cannot overwrite
  each other's only copy of the original. Each attempt owns one directory
  holding the launcher it replaced. The failure rollback respects the same
  ownership: the original is moved back only while the entry is still absent
  or still the failed attempt's own link — a later window's verified launcher
  has a different inode and stays in place, and the failed attempt keeps its
  backup for the manual restore below.

   To restore a backup, replace the launcher directory entry in the way that
   preserves the backup's own entry type, and never copy through the current
   link — `cp` would follow it and rewrite the supported Node binary that
   other tools share. The restore takes the same lock as the repair below,
   so it stops while a repair is running and cannot replace a launcher that
   another window is still checking; the same ps-confirmed manual removal
   applies if a lock was left by an interrupted repair. A missing launcher
   is a recoverable state too: an interrupted repair leaves only the
   backup, and `rm -f` accepts that.

   ```bash
   (
   mkdir -p ~/.local/bin &&
   lock=~/.local/bin/.node-loopx-repair &&
   if mkdir "$lock" 2>/dev/null; then
     lock_ino="$(stat -f %i "$lock")" &&
     trap 'if [ "$(stat -f %i "$lock" 2>/dev/null)" = "$lock_ino" ]; then rm -rf "$lock"; fi' EXIT
   else
     echo "Another repair is in progress; nothing was changed." &&
     echo "If no repair is actually running, remove $lock by hand and run this again." &&
     exit 1
   fi &&
   newest=$(ls -td ~/.local/bin/node.before-loopx.* 2>/dev/null | head -1) &&
   [ -n "$newest" ] &&
   staged=~/.local/bin/node.restored."$(date +%Y%m%d-%H%M%S)" &&
   if [ -d "$newest" ]; then src="$newest/node"; else src="$newest"; fi &&
   if [ -L "$src" ]; then
     ln -s "$(readlink "$src")" "$staged"
   else
     cp "$src" "$staged"
   fi &&
   "$staged" --version &&
   rm -f ~/.local/bin/node &&
   mv "$staged" ~/.local/bin/node &&
   shasum ~/.local/bin/node
   )
   ```

   The restore builds the restored entry beside the launcher first, so a
   backup symlink's raw value is recreated where the original launcher lived
   and a relative link resolves exactly as it did before the repair; the
   `--version` line then qualifies that entry where it will live. Only after
   that does the sequence remove the current launcher and move the staged
   entry into place. If no backup exists, the newest one is empty — an
   interrupted repair leaves exactly that — or its entry cannot run, the
   chain stops with the working launcher still in place and a `node.restored-*`
   scratch entry to delete. If the newest backup is unusable but an older one
   is complete, restore that older one by naming it instead of `newest`.

   The backup keeps the launcher's own entry type and raw link value: a
   symlink is recreated with its original target string at the original
   location, so a relative link resolves exactly as it did before the repair
   and a later version-manager update of its target is still followed; a
   regular file is copied byte for byte. The final `shasum` reads the
   restored entry through its route and is the readback that the original
   routing works again. Removing the current entry before the copy is what
   keeps the supported Node binary safe — nothing writes through the link
   into a binary other tools share. To double-check the candidate itself,
   checksum the path you chose as `<supported node binary>`; the restore
   never writes to it.

   `node_found` of `true` with no `node_version` means the App found a `node`
   it could not read a version from: inspect that entry with `ls -l` and the
   same `--version` call before replacing it the same way.
4. Confirm the result through the repair block's own readback. The repair
   qualifies the actual hit entry: its `--version` must exit 0, the raw
   version must satisfy the floor — a plain 24.21.0, build metadata, or a
   prerelease above the floor all qualify — and Core's `probe_node()` then
   reads the same binary as `ready`. A blank `node_version` in Diagnostics
   is the App's numeric display gap, not a qualification failure: when the
   repair printed its success line, or the message that a newer launcher
   from another repair was kept, press **Repair this version**; when it
   printed the restore message, follow the earlier replace-or-restore steps
   instead. The environment reading refreshes every 30 seconds, or reopen
   the App. `node --version` in a terminal only verifies the interactive
   shell, which can select a Node the App does not.
5. Press **Repair this version** (or reopen the App); the environment probe
   refreshes and the live supervisor reconnects the same window without a
   second App restart.

The updater accepts only fixed official HTTPS channels, not browser-provided
commands, paths or download URLs. Its minisign private key
(`TAURI_SIGNING_PRIVATE_KEY`) is confined to the release secret; the App embeds
the public key. PR validation has no signing secret and keeps `--no-sign`
preview builds. Updater minisign signing is distinct from Apple Developer ID
signing and notarization; it also does not change Goal authority, grant
capabilities, or stop running agents on behalf of the user. Services may
briefly disconnect during reconciliation.

The background feed check has a thirty-second deadline and is outside local
workspace startup. A manual **Check for updates** allows 45 seconds for the same
official feed, including redirects; the panel keeps showing its checking state
while the existing workspace remains readable.
A timeout remains an explicit retryable error, never a claim that the App is
current. Archive downloads use the separate connection, idle-read and total
deadlines described above. Installation and recovery boundaries are unchanged.

On non-PR official macOS builds (`desktop-release-artifacts.yml` and
`desktop-updater.yml`), signing and notarization depend on the five core Apple
secrets (`APPLE_CERTIFICATE`, `APPLE_CERTIFICATE_PASSWORD`, `APPLE_ID`,
`APPLE_PASSWORD`, `APPLE_TEAM_ID`; plus optional `KEYCHAIN_PASSWORD`, which
defaults to an ephemeral random password per build if unset, and optional
`APPLE_SIGNING_IDENTITY`):

- **Developer ID + Apple Notarization (all 5 core secrets set):** Tauri signs
  `LoopX.app` with Developer ID Application and Hardened Runtime, notarizes and
  staples `LoopX.app` before zipping `LoopX.app.zip` or packing the updater's
  `.app.tar.gz`, and the release workflow notarizes and staples the `.dmg` with
  `xcrun notarytool` / `xcrun stapler`. Both `.app` and `.dmg` are verified with
  `codesign --verify --deep --strict`, `Authority=Developer ID Application:`,
  `spctl --assess`, `xcrun stapler validate`, and `hdiutil verify`.
- **Ad-hoc integrity signing (all 5 core secrets unset):** Non-PR builds keep
  `"signingIdentity": "-"` (`Signature=adhoc` verified via
  `codesign --verify --deep --strict` and `hdiutil verify`). Partial
  configurations (1–4 of 5 core secrets) fail closed instead of downgrading.
- **Updater signature compatibility across transitions:** `src-tauri` verifies
  updater archives with the embedded minisign key and validates both staged
  candidates and rollback backups with `codesign --verify --deep --strict`
  (`installed_bundle_verifies` / `replace_bundle`), with no ad-hoc-only check.
  Existing ad-hoc installations can upgrade in-app to Developer ID + notarized
  releases (and between Developer ID releases) through the normal updater flow.

When running an ad-hoc-signed or unsigned preview build on macOS Sequoia 15+,
Gatekeeper's initial dialog offers **Move to Trash** by default instead of an
inline **Open Anyway** button. Do not click **Move to Trash**; approve the first
launch using either option below:

1. Click **Done** to dismiss the Gatekeeper dialog, open **System Settings →
   Privacy & Security**, scroll to the Security section, click **Open Anyway**
   next to the `LoopX` prompt, and confirm launch.
2. Or, after verifying the download against `DESKTOP-SHA256SUMS`, clear the
   quarantine attribute in Terminal:

   ```bash
   xattr -dr com.apple.quarantine /Applications/LoopX.app
   ```

## Runtime Model

The shell:

1. immediately renders an embedded startup surface instead of a blank WebView;
2. verifies or starts the unified Core service (`loopx chat`) on `127.0.0.1:8767`
   (serving both `/status.json` and Chat APIs) and, on the default Workbench
   surface, asks the selected CLI to start or reuse its Workbench daemon;
3. loads the versioned LoopX workspace only after Core readiness is verified,
   retrying transient service replacement;
4. opens the existing personal workspace in one native window;
5. terminates only the service process groups it started when the window exits.

On macOS, the shell retries a failed workspace navigation until WebKit commits
the workspace document. A committed slow document can finish without repeated
reloads; explicit runtime repair starts a fresh handoff. Other platforms retain
their existing single navigation attempt because their page-start events do
not provide the same commit acknowledgement. Native startup changes require an
App update; updating the CLI alone does not replace the shell.

An unknown process on either LoopX port is a hard startup error. Existing
services are reused only after a successful response exposes both the exact
top-level JSON fingerprint and the same installed release identity as the
selected `loopx` command. Marker-like text in headers or nested values is not
accepted. A service left running by an older installation is reported as stale
and is replaced automatically only after the shell resolves the listener PID
and confirms that its command is the expected `loopx chat` invocation on the
matching port. If process ownership cannot be confirmed, startup fails closed without sending a termination signal. Unknown
services remain a hard error. Windows currently keeps this owner-facing error
path instead of terminating an existing process automatically.

Release launchers publish a stable process fingerprint that is independent of
their internal Python entry module. The shell also recognizes the historical
fixed-CLI and lightweight-entrypoint launcher shapes, so upgrading LoopX can
replace an already-running older service without asking the operator to find
and stop it manually.

On macOS, when the standard `com.loopx.chat` LaunchAgent
is loaded, Desktop keeps launchd as the single service owner. After replacing a
stale listener it requests a launchd wake and waits through the throttle
interval instead of racing a second Desktop-owned process onto the same port.

The WebView is pinned to the loopback Chat origin served by the installed
LoopX release. Dashboard requests to the status and Chat services remain
restricted to loopback CORS and the existing preview/apply authority boundary.

## Coexistence With `loopx dashboard`

The normal packaged App and `loopx dashboard` share the single machine Core
endpoint on `8767`. The CLI selects the shared Workbench port (default `8796`)
using its saved configuration. The window binds navigation and update permissions
to the exact loopback origin reported at launch. Reopen the App after intentionally
changing that port. The supervisor first qualifies the existing
LoopX listener and its exact runtime identity. It reuses a matching service and
keeps a loaded standard LaunchAgent as its owner; opening a window does not
create another Chat store or external-message consumer. A foreign or
unqualified listener is an error, never another port or an empty history.
A declared but unloaded machine LaunchAgent stays authoritative: the App reports
recovery instead of starting another service with an empty default store.
Core retains original binding, Session, Turn and delegation audience semantics;
sharing the service does not merge private conversations or widen permissions.

Closing a window never stops a borrowed service. Services the App itself starts
still retain the existing owned-process lifecycle; installing a persistent
machine service on a fresh machine is a separate lifecycle qualification.
A configured machine service must retain its original registry and Chat runtime,
rather than replacing them with an empty default store during adoption.

Developer/QA runs may explicitly set `LOOPX_DESKTOP_PRIVATE_ENDPOINTS=1` to use
the existing private-endpoint path (only `0` and `1` are accepted). Private ports
do not isolate stored data: QA must also pin a disposable registry/runtime through
the existing `LOOPX_BIN` test wrapper. In either mode the supervisor watches and
restarts only its own direct children on the same ports, with the same qualified
runtime and at least two seconds between recovery attempts. An occupied private endpoint
is never borrowed or stopped. This isolation is not the ordinary product path.

Both paths retain update errors, maintenance exclusion, existing preview/apply
authority and Core-owned Session recovery. The native shell sends no conversation
input and never replays a Turn to establish service readiness.

普通 App 与网页默认连接同一机器服务；打开窗口不再默认创建另一份 Chat 存储或
外部消息消费者。复用前核验服务及准确运行时身份；原 registry、Chat runtime、
Session 与委派受众保持不变，不混合不同私聊或扩大权限。借用的常驻服务不随窗口
关闭而停止。App 自己启动的服务保留既有生命周期，首次安装常驻服务仍单独验收。
开发隔离须明确设置上述环境变量；服务不可用或来源未核验时显示恢复，不切到空数据。

## Prerequisites

- A working Python interpreter for runtime installation; existing managed
  installations preserve their interpreter. Windows requires a separately
  installed LoopX CLI. Set `LOOPX_BIN` only for deliberate runtime overrides.
- Node.js 24.21.0 or newer (24 LTS) for the managed TypeScript control plane,
  OAR, and Workbench when running unpackaged from source (packaged Desktop
  builds bundle a checksum-verified Node 24 LTS sidecar via
  `scripts/desktop_node_sidecar.py`). See Known Issues when an unpackaged dev
  run stops on the boot screen without it.
- Rust stable and the platform-specific Tauri build dependencies.

Linux requires WebKitGTK 4.1 and GTK 3 development packages. See the
[Tauri prerequisites](https://v2.tauri.app/start/prerequisites/).

## Development

```bash
cd apps/desktop/loopx-control-plane
npm install
python3 ../../../scripts/desktop_runtime_bundle.py
npm run stage:node
npm run dev
```

## Validation

For a process-exit drill, use a separately identified packaged QA App whose
launcher fixes a disposable empty registry and `LOOPX_USAGE_PING=0` before any
Core command. Keep its qualified Core artifact immutable across baseline and
candidate runs. Deny public network access only in that launcher, check for
updates through the actual App, then terminate its exact owned Chat and Status
children separately. Read back both HTTP identities, unchanged peer PID, exact
registry, retained Session and update failure, then normal quit/reopen cleanup.
Never substitute an installed App, real Goal or shared listener as a fixture.
Bind isolation at the QA bundle's executable entrypoint, so a window tool or OS
relaunch cannot drop a caller-only environment. The native services request
`--global-registry`; `LOOPX_REGISTRY` only changes the project default and does
not override that explicit selection. A QA-only CLI launcher must route through
Core's explicit `--registry` and `--runtime-root` arguments instead of that flag.
Fail closed when its fixture binding is absent. Before any UI operation or
public capture, read both service identities, the actual registry/runtime route
and the empty Goal set. A source mismatch invalidates the sample; retain it
privately and stop rather than operating on or publishing the real workspace.
Do not change the user's default registry or `HOME` to obtain isolation.
This qualifies child-exit recovery, not an interrupted model Turn, an
unresponsive process, a signed update installation or cross-OS operation.

This empty-registry macOS QA capture follows separate real Chat and Status
process exits. Both services recovered while the failed network update check
stayed visible. It uses a separately frozen installed Core; it is not a
single-revision release or official installation qualification.

![Packaged QA after private service recovery, retaining the failed update check](docs/assets/native-service-recovery-qa.jpg)

For the ancestry fallback, use that isolated packaged App and a qualified Core
fixture. A QA-only invalid `CURL_CA_BUNDLE` can deny curl's public read while the
existing `gh` still reads the real relation. Compare the old and candidate
native binaries with the same corrupt preference and immutable Core fixture;
read both service identities and the saved selection after the window opens.
Also check that unavailable public transports retain a qualified runtime and
that normal reopening preserves the disposable Session. Remove faults from the
QA launcher afterwards; never change the system proxy or certificate store.

The viewport below is a separately packaged macOS QA shell with an empty
synthetic Goal registry. It records a successful workspace opening, not model
execution, model-selection qualification or an installed-product upgrade. The
ancestry change adds no new UI control or configuration step.

![Packaged QA workspace with zero Goals](docs/assets/native-ancestry-qa.jpg)

```bash
uv run --extra test python scripts/desktop_runtime_bundle.py
uv run --extra test python scripts/desktop_node_sidecar.py
cd apps/desktop/loopx-control-plane/src-tauri
cargo fmt --check
cargo test
cargo clippy --all-targets -- -D warnings

cd ..
./scripts/dashboard.sh build
npm run build
```

For a supported cross-build, pass Tauri the target, for example
`npm run build -- --target aarch64-apple-darwin`. Its build hook stages the
Node sidecar for that same target. With no target argument, a configured
`TAURI_ENV_TARGET_TRIPLE` or `CARGO_BUILD_TARGET` selects the target, otherwise
Tauri resolves the Cargo configuration or host.

The updater's real loopback HTTP/signature checks run with `cargo test`. Its
slow-transfer regressions deliberately exceed thirty seconds and are opt-in:

```sh
cargo test --lib maintenance::transfer_tests -- --ignored --nocapture --skip released_archive
LOOPX_TEST_SIGNED_ARCHIVE="/path/to/LoopX.app.tar.gz" cargo test --lib \
  released_archive_survives_slow_native_transport_and_cache_reopen -- --ignored --nocapture
```

They cover manual feed headers and bodies arriving between 30 and 45 seconds,
a progressing signed download, stalled archive headers and a mid-body stall
through the same native download owner, while service recovery remains usable.
The window runtime is a test runtime; the transport and signature verifier are
real. The ordinary fixture's signed bytes are not an installable App. The
artifact-backed check additionally transfers a complete released archive and
reopens its verified cache using the shipped public key; keep its `.sig` file
beside it. Neither check installs the archive or qualifies signed App
replacement, installed adoption or a real network's throughput. Never point
them at a live registry or workspace.

To qualify the native supervisor against an actual installed Core, first build
the runtime bundle as above with `LOOPX_USAGE_PING=0`, then run from `src-tauri`:

```sh
qa_root="$(mktemp -d)"
mkdir "$qa_root/state"
printf '%s\n' '{"goals":[]}' > "$qa_root/state/registry.global.json"
(
  set -e
  export LOOPX_USAGE_PING=0
  export LOOPX_REGISTRY="$qa_root/state/registry.global.json"
  export LOOPX_RUNTIME_ROOT="$qa_root/state"
  export LOOPX_TEST_PRIVATE_RUNTIME="$qa_root/runtime"
  export LOOPX_TEST_BUNDLE="$PWD/../runtime"
  cargo test --lib real_private_installer_keeps_the_default_cli_owner -- --ignored --nocapture
  cargo test --lib real_private_runtime_serves_and_rejects_stale_identity -- --ignored --nocapture
)
```

Both opt-in tests require the telemetry opt-out before invoking Core. A
disposable registry does not isolate machine-wide usage reporting; this
synthetic run must not contribute adoption or installation telemetry. The
opt-out applies only to this test invocation and leaves user consent unchanged.

The managed-service regression additionally exercises real launchd and both
HTTP backends, switching an explicitly selected older Core to the current
checkout after `npm ci && npm run build:chat` in the dashboard directory:

```sh
LOOPX_USAGE_PING=0 LOOPX_TEST_OLD_RUNTIME=/absolute/path/to/older/loopx \
  uv run --extra test python -m pytest tests/test_managed_service_runtime.py -q -s
```

Run from the checkout root. Only test service labels are redirected to unique
disposable labels; the manager, Core processes, HTTP and stores are real. The
fixture uses temporary registry/account directories and ports, removes its own
services afterwards, and never unloads the machine's standard services. It
checks the target identity, original registry and repeated alignment without
PID changes, including a real manager failure followed by rollback and successful
recovery. Unit cases cover busy Chat, changed configuration, unsupported shells,
failed startup/rollback and interrupted handoff. Native tests cover exact
identity/readiness receipts, automatic recovery without user input, capped
backoff after slow attempts, and preservation of update admission.

This installs only in the disposable root. The second test uses an explicit
local launch pin to route the production supervisor's two services to its own
fresh empty registry and data directory. It checks both artifact identities,
serves the packaged Chat document, reads zero Goals/Sessions, stops and reopens
the services, and rejects
a stale expected identity without leaving owned listeners. It does not launch
the installed App, run a model, or qualify automatic runtime selection, native
window reopening, signed replacement or rendered UI. The incognito WebKit
regression above covers its separate navigation failure boundary.

On macOS, also qualify a released artifact using the opt-in checks below
(run from `src-tauri`, replacing the paths with downloaded release artifacts).
Keep the updater archive's `.sig` file beside it:

```bash
LOOPX_TEST_APP="/path/to/LoopX.app" cargo test --lib \
  real_release_backup_restores_damage_and_rejects_tampering -- --ignored
LOOPX_TEST_SIGNED_ARCHIVE="/path/to/LoopX.app.tar.gz" cargo test \
  --test signed_bundle -- --ignored
LOOPX_TEST_APP="/path/to/older/LoopX.app" \
LOOPX_TEST_SIGNED_ARCHIVE="/path/to/LoopX.app.tar.gz" \
LOOPX_TEST_INSTALL_PARENT="/Volumes/disposable-apfs-test-volume" cargo test --lib \
  real_release_installs_on_another_volume_and_keeps_the_old_app -- --ignored
LOOPX_TEST_APP="/path/to/older/LoopX.app" \
LOOPX_TEST_SIGNED_ARCHIVE="/path/to/LoopX.app.tar.gz" \
LOOPX_TEST_UNSUPPORTED_INSTALL_PARENT="/Volumes/disposable-hfs-test-volume" cargo test --lib \
  real_release_keeps_old_app_when_volume_rejects_atomic_exchange -- --ignored
```

The first check copies the signed App into temporary directories, then exercises
the production restore path after removing its executable, a sealed runtime
resource, or the entire target bundle. It also rejects a tampered backup before
journaling or replacement and checks that the source artifact remains intact.
The second verifies the updater archive with the shipped public key and rejects
modified bytes. The third requires a writable disposable APFS volume separate
from the system temporary directory. It copies the source App into a temporary
directory there, installs a distinct update through the production filesystem
adapter, and verifies both the replacement and retained previous App. It then
restores the pre-install backup through the production recovery adapter on that
same target, checking the old identity, executable and signature, and that the
rollback journal callback ran before replacement. The fourth requires
a writable disposable HFS+ volume and a source App distinct from the update
archive. It first confirms that the filesystem rejects atomic directory exchange,
then verifies that the production installer fails while the original App's
identity, executable and signature remain intact. The extracted candidate also
remains intact; no sequential replacement is accepted. These checks never
launch the App or write to an installed App or user data. They qualify the native
replacement, recovery and signature boundaries; they do
not replace packaged UI checks of download failure, restart, or runtime handoff.

### Recover An Interrupted App Update

On writable macOS installations, the signed update is extracted beside the
installed App and its bundle integrity is verified before the same atomic
exchange used by recovery. This also works when the App is on a different
APFS volume from the system temporary directory. The previous App remains in
the retained staging directory as well as the verified recovery backup. A
failed extraction or exchange leaves the current App in place. Filesystems
without atomic directory exchange, including HFS+, require manual App
replacement; no delete-and-move fallback is used. Administrator-owned install
directories retain the existing system authorization path. Windows installation
and separately managed CLI selection are unchanged.

If replacement leaves the App incomplete and a backup is available, the update
panel exposes **Restore previous version** directly. Restore it, then choose
**Restart to finish**. This removes two navigation disclosures from the failure
path; choosing a healthy installation's rollback remains under Advanced options.
The native updater still verifies the backup before replacement. An unavailable
or invalid backup reports its cause without recommending an unavailable runtime
repair. Restoring the App does not overwrite a separately managed CLI.

| Previous recovery panel | Direct recovery action |
| --- | --- |
| ![Recovery hidden in Advanced options](docs/recovery-before.png) | ![Restore action beside the incomplete-installation message](docs/recovery-after.png) |

These packaged-panel captures use synthetic native status for presentation
comparison; they do not certify an installed update or an executing task's recovery.

`npm run build` produces the configured platform bundles under
`src-tauri/target/release/bundle/`. The release workflow builds macOS `.dmg`
and `.app.zip` artifacts on macOS, Windows `.msi` and `.exe` artifacts on
Windows, and uploads them to the GitHub Release that triggered the workflow.
When the Apple signing and notarization secrets are configured, it verifies
Developer ID signing, Gatekeeper assessment (`spctl`), stapled notarization
tickets (`xcrun stapler validate`), and disk-image integrity before upload;
when all five core Apple secrets are unset, it verifies the ad-hoc macOS app
signature and disk-image integrity instead. A separate `DESKTOP-SHA256SUMS` manifest covers all desktop artifacts
attached by the workflow, and release builds use the Git tag as the desktop
bundle version. A manual rerun for an existing tag is an explicit full desktop
republish: it rebuilds both macOS and Windows assets, preserves the previous
desktop set as a short-lived workflow artifact, validates the complete new
four-file set, replaces all desktop binaries, and uploads the new checksum
manifest last. Binary hashes may therefore change after a manual rerun.

## Disable Or Remove

Close the desktop window to stop service processes owned by the shell. Services
that were already running before the shell opened are left untouched. Removing
the desktop package does not modify LoopX project or runtime state.
