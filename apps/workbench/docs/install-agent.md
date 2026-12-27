# 安装 LoopX Workbench

本指南安装 `loopx-project/loopx` 仓库里的 `apps/workbench`，不安装上游 Calli。先确认主机有 Git、Node.js 22+ 和 npm。系统依赖需要另行安装时，先向用户说明具体命令及影响。

## 预览、安装与版本

默认安装当前 `main`；要复现某个版本，将下面的 `main` 替换为完整提交 SHA 或 tag。脚本和源码使用同一个 ref。先用 `--dry-run` 检查安装目录与版本。

```bash
ref=main
curl -fsSL "https://raw.githubusercontent.com/loopx-project/loopx/$ref/apps/workbench/install.sh" -o /tmp/loopx-workbench-install.sh
LOOPX_WORKBENCH_REF="$ref" bash /tmp/loopx-workbench-install.sh --dry-run
LOOPX_WORKBENCH_REF="$ref" bash /tmp/loopx-workbench-install.sh
```

`--dry-run` 只输出步骤，不下载源码、不写配置、不启动服务。`--no-service` 安装并打印前台启动命令；macOS 或没有 systemd 用户会话的 Linux 也走此路径。安装器输出完整提交 SHA、Workbench 目录、访问地址和 token；将 token 交给发起安装的用户，不粘贴到公开日志或 PR。

默认布局：

- Git 克隆：`~/.local/share/loopx-workbench`，可由 `LOOPX_WORKBENCH_HOME` 覆盖。
- 应用和 npm workspaces：`~/.local/share/loopx-workbench/apps/workbench`。
- 配置：`~/.config/loopx-workbench/.env`；设置 `XDG_CONFIG_HOME` 时跟随该目录。
- 数据：`~/.local/state/loopx-workbench/data`；设置 `XDG_STATE_HOME` 时跟随该目录。全新独立安装默认使用数据目录下的 `projects/` 作为工作区。可在首次安装时用 `LOOPX_WORKBENCH_WORKDIRS` 指定已有项目；更新保留已有配置。

使用 shallow、partial clone 和 sparse checkout，检出 `apps/workbench`、网页构建所需的共享源码 `loopx/control_plane` 及 Git cone 模式保留的父目录文件。Git 服务不支持 partial clone 时会退回下载该浅历史所需的对象；不会检出整个仓库。`LOOPX_WORKBENCH_REPO` 可以覆盖 Git 来源，例如 `file:///path/to/loopx`。更新时继续传入同样的来源与目录。

## 连接 LoopX Core

安装器只构建 Workbench，不包含或自动启动 Python Core。不要在这个稀疏检出中运行 `python3 -m loopx.cli`。普通 agent 会话不依赖 Core；创建、查看和继续 Goal 需要 Core 与它所用注册表对应的 CLI。

先按 [LoopX 仓库安装说明](https://github.com/loopx-project/loopx#readme) 单独安装 Core。如果从源码运行，使用另一个完整 LoopX checkout，并在那里安装依赖。保持 Core 和 CLI 使用同一环境、注册表以及兼容版本。在 Workbench 的 `.env` 中按实际环境配置，例如：

```dotenv
LOOPX_WORKBENCH_LOOPX_CORE_URL=http://127.0.0.1:8767
LOOPX_WORKBENCH_LOOPX_CMD=/path/to/core/.venv/bin/python -m loopx.cli
LOOPX_WORKBENCH_LOOPX_CWD=/path/to/full/loopx
LOOPX_WORKBENCH_LOOPX_REGISTRY=/path/to/registry.global.json
```

已安装 `loopx` CLI 且使用默认注册表时，可以省略后三项。Core 的启动与停止由它自己的部署流程管理；安装 Workbench 不会重启已有 Core。首次安装也可通过环境变量 `LOOPX_WORKBENCH_LOOPX_CORE_URL` 设置生成配置中的 Core 地址，已有 `.env` 不会被覆盖。

安装器用 `/healthz` 检查 Core 连通性，并在不可达时说明 Goal 功能不可用。启动 Workbench 后，验证：

1. 按安装器打印的命令启动，或查看 `systemctl --user status loopx-workbench`。
2. 访问所打印地址，输入 token，确认 Workbench `/api/health` 正常。
3. 通过带 Workbench token 的 `/api/loopx/healthz` 检查 Core 代理；无法连接时应返回 `502`、`loopx_core_unavailable` 和目标地址。
4. 修正 `.env` 或启动 Core 后，按下节方式重启 Workbench 并重试。连通性通过不代表已验证 Goal 创建和会话恢复，需按用户授权另外验收。

## 用 LoopX CLI 管理 Workbench

新版 LoopX CLI 提供 `loopx workbench start|status|stop`，用法见
[统一启动命令](../README.md#统一启动命令)。它需要已安装并构建的 Workbench，
默认不接管本安装器创建的 systemd 服务，也不改变 Core 的独立安装边界。
使用 `--no-service` 安装后，可通过 `start --workbench-dir` 指定应用，
通过 `--env-file` 和 `--state-dir` 复用安装器的配置与数据。
`status` 只读；`stop` 不删除数据，有正在运行的会话时需等结束或明确加 `--force`。

从本仓库构建的 CLI 首次启动时会查找当前运行时的全局 Goal 注册表（默认 `~/.loopx/registry.global.json`）。它将活跃 Goal 的本地目录和启动目录与现有本机 Core 的项目授权核对。已登记的活跃 Goal 位于 Core 授予 `workspace_write` 的项目之内时，Workbench 会列出该 Goal 的具体目录。仅登记的 Goal 可在 Goal 列表中查看。每次新的工作台请求都会按 Core 当前授权核对候选目录；撤回项目写授权后，目录会从项目列表移除。Core 不可用时仅保留显式选择的目录和工作台自身目录。开发源码检出在 Core 可达且未接管其授权时可作为默认项目。安装版本找不到可写项目时使用状态目录下的 `data/scratch`。

要手动选择目录，可以运行 `loopx workbench start --workdir ./project-a --workdir ./project-b --registry ./goals.json`。CLI 会保存显式选择，重启后继续使用。需要切换时先停止该 Workbench，再用新的参数启动。已有配置文件里的 `LOOPX_WORKBENCH_WORKDIRS` 和 `LOOPX_WORKBENCH_LOOPX_REGISTRY`（以及历史 `LOOCHAT_*` 键）也可继续使用，显式 CLI 选择优先。

从源码运行兼容入口 `npm start` 时，工作台也按 Core 当前授权发现项目。要固定目录，可在该实例的 `.env` 中设置 `LOOPX_WORKBENCH_WORKDIRS`。启动时显式传入的 `WORKBENCH_WORKDIRS` 优先。 从旧源码版本更新后，若保留的 daemon 构建不支持启动就绪通知，首次启动会用本地构建依赖重建 daemon。已有的网页构建和实例配置继续使用。

**升级已有的 CLI 托管服务。** 系统登录启动时，旧版注册记录会从原先注册的 LoopX 安装位置恢复 Core。使用
`loopx workbench status --format json` 查看 `oar_session_owner`，值为 `core` 表示 OAR 会话由共享 Core 管理。
如果提示 daemon 版本过旧，等当前会话空闲后执行 `loopx workbench stop`，在对应版本的 `apps/workbench`
目录执行 `npm ci && npm run build`，再用原来的状态目录执行 `loopx workbench start --autostart`。
如果原 Core 安装已移动，先执行 `loopx workbench stop --disable-autostart` 移除旧服务注册，再用目标安装的
`loopx workbench start --autostart` 重新注册。使用过自定义 `--state-dir` 时，以上每条 `loopx` 命令都传入该目录。

## 迁移已有本地会话与 Attached LoopX 目标

Workbench 采用非侵入式叠加架构，不搬迁 `~/.codex`、`~/.claude`、`~/.gemini` 等原生目录，也不改写 `.loopx` 权威存储：

1. **零中断接入已在运行的 LoopX Core：** 若本机已有运行中的 Core（默认 `http://127.0.0.1:8767`），直接执行 `loopx workbench start`，CLI 探测 `/healthz` 可达即以 `managed: false` 复用现有服务。对话、状态与报告共用此地址。自定义端口时，在工作台的 `.env` 设置 `LOOPX_WORKBENCH_LOOPX_CORE_URL`；旧的 `LOOPX_WORKBENCH_LOOPX_STATUS_URL` / `LOOCHAT_LOOPX_STATUS_URL` 已停用，可移除。仅在 `:8767` 未启动时，才使用 `loopx workbench start --with-core` 由当前状态目录托管拉起 Core。
2. **导入本机普通会话（Codex、Claude Code、TRAE CLI、pi、Antigravity）：** 启动后 `LocalSessions` 自动扫描本机既有会话（过滤 `/usage` 探针与过宽目录；设置 `LOOPX_WORKBENCH_LOCAL_SCAN=off` 可关闭）。在侧栏导入面板点击任一会话即可按原 `sessionId` 接续；若会话所在项目目录尚未列入 `LOOPX_WORKBENCH_WORKDIRS`，点击导入时会自动写入生效数据目录下的 `workdirs.json`（即 `<LOOPX_WORKBENCH_DATA_DIR>/workdirs.json`，未设置 `LOOPX_WORKBENCH_DATA_DIR` 时默认为 `<state-dir>/data/workdirs.json`）——由 `loopx workbench start --with-core` 托管拉起的 Core 会自动携带指向该生效文件的 `--scan-roots-file` 动态发现该目录，而复用已在运行的外部 Core（`managed: false`）时，仅当该外部 Core 启动时已显式配置指向同一生效 `workdirs.json` 的 `--scan-roots-file`（或静态 `--scan-path` 已覆盖该目录）才会在 Core 侧同步可见。Antigravity 同时覆盖 `agy` CLI（`~/.gemini/antigravity-cli`）与桌面 App（`~/.gemini/antigravity`）顶层会话导入与整会话分叉；DeepSeek Harness 与 zcode 支持在工作台内新建和恢复会话，暂不提供外部历史列表导入。
3. **自动识别与挂接 Attached / Bootstrap LoopX 会话：** `SessionEnricher` 同时读取 Core `GET /api/attached-sessions` 绑定表（`basis: core`）和本地会话文件首尾的 `/loopx` 引导线索（`basis: content`）。位于允许工作区内、属于活跃 Goal 且**空闲满 60 秒**的会话会自动导入并绑定至该 Goal 注册根目录（自动关闭跨 Agent `autoHandover`；此前无写入会话的外部 Goal 默认按 `read_only` 上限安全挂接，绝不抢占正在运行的宿主轮次）。
4. **原地关联普通线程与查看受管原会话：** 已在工作台内打开的同目录普通线程可通过 Goal 升级/关联入口原地绑定至活跃 Goal（保留原 `threadId`、历史记录与 Git worktree），也可从 Goal 页执行 `join` 新开绑定对话，或在 **Goal 详情 → 原会话（Original conversations）** 中按 `(Goal, Agent, sessionId)` 选择特定 `managed_runtime` 原会话并查看其历史记录。发送消息、推进一轮和自动续跑按当前会话的权限及 Core 可用性显示。完整产品路径、前端底座融合矩阵与在审切片边界见 [数字员工工作台、前端底座融合与飞书协作全景路线图](../../../docs/product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)。

### 交接 Agent

在本机用工作台所有者身份打开 **loop**，选中要交接的会话。

- **已挂接的会话**可在原会话上方选择 **交接给 LoopX 托管**，也可从侧栏的更多操作进入。支持 Core 明确绑定的本机 Antigravity 和 Codex App 会话。只从正文推断出 Goal 的会话不提供交接。选择接手方后，如需调整核验所用的模型或订阅，展开 **只读核对原会话**。托管会话默认自动续跑，可在确认前关闭。
- **已托管的会话**可在续跑设置旁选择 **交接 Agent**。只有一个目标时，按钮直接显示接手方名称。接手方在新的上游线程中继续，沿用身份、目标、工作树、会话历史和原调度。旧执行器的订阅绑定不会转给新执行器，全局登录保持不变。

按窗口中列出的可用选项选择执行器、模型和思考强度，核对权限变化和续跑时间。若接手方最低要求高于当前权限，窗口会列出所需提升。**允许完整访问并交接** 意味着接手方可以在工作树外读写文件和执行命令。确认后检查会话上方的执行器、模型和下一次运行时间。若选项目录加载失败，可在原处重试。

已托管会话交接失败后，窗口会重新核对原任务。若会话已变化，请关闭窗口，重新检查当前会话。多成员 Goal 中，若原会话仍空闲、工作区可写且自动续跑关闭，支持预检的 Core 可提供 **准备独立工作树**。点击后，Core 按当前授权检查工作树，必要时创建。准备不会开启续跑、发送消息或重试交接。看到工作树就绪后，关闭窗口，重新选择接手方并确认权限。

#### 将已挂接的 Agent 交给 LoopX 托管

- **订阅。** 本机账号服务提供可用订阅时，交接窗口会列出本地名称。默认跟随本机设置，也可以给不同的 loop 选择不同的订阅。指定后会话只使用该账号。账号不可用时，先恢复原订阅，再核对上一次运行结果。
- **读取。** 自动挂接保留会话指针，原文由宿主保存。工作台用宿主的活动时间排序，打开时才读原文，支持查找、翻页和展开长消息。旧导入记录与工作台操作保留在「工作台记录」。历史导入时间和消息数都不能确认原会话的最后进展。
- **切换。** 工作台先核实当前 Goal 实例、注册绑定、空闲状态和可用模型。若同一 Agent 在其他宿主有已归档的绑定，工作台会保留它。其他绑定仍可运行、状态不明或无法唯一匹配时，交接会暂停。接手会话先只读核对原会话，工作台校验该轮回执，并再次检查来源和接手身份。通过后才使用 Core 的精确解绑命令移除原绑定及对应的 AGY 唤醒配置。原文件留在宿主，托管身份沿用原 Goal 和注册 Agent。托管会话默认开启自动续跑。交接时可关闭，也可在交接后随时切换。续跑沿用该身份的目标调度、额度和最小间隔，不会强制立即开跑或新增对外通知。
- **续跑检查。** 开启续跑后，支持预检的 Core 会在解绑前检查接手会话。分配到需要独立工作树的任务时，Core 在已有授权范围内自动建树并复核。需要等调度间隔时，工作台显示最早可运行时间。检查失败后可从托管会话重新检查，保留回复渠道、配额和原任务的审批条件。
- **原会话续跑。** 开始前会列出将停止的唤醒和任务。工作台停用原对话的自动分叉和额度恢复续跑，暂停仅绑定到它的定时任务，保留任务及运行记录。对 AGY，Core 还会移除该会话的恢复钩子和 macOS 守护进程。工作台再次核对解绑和停用结果，才按交接时的选择设置托管续跑并读回确认。其他对话、全局设置和接手会话的权限不变。运行中或已排队的工作不会被强行取消。对于 Codex App 自己管理的自动任务，先在宿主暂停，工作台只读核验。
- **使用。** 原侧栏行显示「已托管」，按该托管会话的活动时间排序。点开即可继续对话，选「原会话」可回看宿主内容。扫描只读活动元数据，刷新页面不会复制历史、创建接手者或发起任务。
- **中断。** 原会话忙碌或内容变化时，等它空闲后重新核对。读取或解绑未确认时，从同一菜单继续，保留已确认的接手会话。若创建结果不明、目标实例变更或已有另一托管会话，先从 Goal 详情核实归属，避免并行写入。回退工作台版本不会恢复已解除的宿主绑定。需要重新绑定时，先停止托管续跑并确认无活动轮次，再通过 Core 管理绑定。

接手者可用首轮「交接详情」中的本机命令前缀 `loopx-context session REF` 继续取证。指向的索引记录交接时的文件标识、范围、消息偏移与摘要，依赖原文件。可用 `locate` 查覆盖范围、`timeline [BEFORE]` 向前翻页、`search TEXT [BEFORE]` 查找或 `read_slice EVENT [OFFSET]` 读取正文。仅返回用户和助手消息，排除工具流与推理。每页至多 8 条预览，每次正文至多 8,000 个 Unicode 码点。追加内容可在原会话查看，交接索引保持原边界。源文件被替换、截断或所读记录校验失败时会报错。历史内容仅作证据，当前权限与任务状态仍以 Core 为准。

同一读取接口供工作台使用。所有者向 `/api/loopx/session-reader/<threadId>` 提交带 `operation` 的 POST 请求，首次读取后用返回的 `revision` 固定翻页范围。服务端用线程的宿主适配器定位原文件。以后可接入其他检索后端，当前搜索为本机文本匹配。

## 更新、重启与卸载

从源码用 `scripts/install-local.sh` 安装为默认 CLI 时，安装器会在新版本目录构建 Workbench。后续升级若工作台输入、Node 和 npm 版本均匹配，安装器校验并复用上一版本的依赖和构建产物；产物缺失或校验失败时重新构建。首次构建需要能运行 `npm ci` 和 `npm run build`。安装目录保留网页静态产物、daemon 和内置扩展的运行依赖。若要开发或重新构建前端，请在源码检出中运行 `npm ci`。观察安装输出中的 `Workbench runtime built and verified` 或 `Workbench runtime reused and verified` 可确认实际路径。

使用默认工作台目录时，下次停止并启动后使用当前 CLI 随附的工作台。通过 `--workbench-dir` 显式固定的开发目录继续生效。已在运行的会话可以等到空闲时再重启。

更新时重跑同一个安装入口；分支 ref 获取最新提交，完整 SHA 则保持固定版本。安装器打印实际检出的 SHA。存在源码改动或安装后新增的本地提交时，先保存到另一个工作目录，再更新。上游 Calli 的已有克隆不能就地当作本仓库更新：请选择新的 `LOOPX_WORKBENCH_HOME`；原有配置与数据仍保留。

Linux 服务的 `WorkingDirectory` 指向 `apps/workbench`。`scripts/install-service.sh` 和 `scripts/restart.sh` 都从自身目录定位应用，因此在安装后的应用目录内运行：

```bash
cd ~/.local/share/loopx-workbench/apps/workbench
scripts/restart.sh               # 构建、等线程空闲、重启并检查健康
scripts/install-service.sh --remove
```

`--no-service` 安装不会管理手动启动的进程。更新前先正常停止自己启动的 Workbench，更新后重跑安装器打印的前台命令。

```bash
LOOPX_WORKBENCH_REF="$ref" bash /tmp/loopx-workbench-install.sh --uninstall --dry-run
LOOPX_WORKBENCH_REF="$ref" bash /tmp/loopx-workbench-install.sh --uninstall
```

卸载只停止属于这个克隆的 systemd 服务并删除克隆；配置、token 和线程数据保留。手动运行的进程需先正常退出；指向其他目录的同名服务不会被停止。Core 是独立安装，卸载 Workbench 不会删除或停止 Core。
