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
4. **原地关联普通线程与查看受管原会话：** 已在工作台内打开的同目录普通线程可通过 Goal 升级/关联入口原地绑定至活跃 Goal（保留原 `threadId`、历史记录与 Git worktree），也可从 Goal 页执行 `join` 新开绑定对话，或在 **Goal 详情 → 原会话（Original conversations）** 中按 `(Goal, Agent, sessionId)` 选择特定 `managed_runtime` 原会话并查看其历史记录（当前已安装基线仅提供原会话选择与只读历史回看；在同一原会话内直接发送消息与发起受管待办 `native_turn` 依赖尚开放的 [#10086](https://github.com/loopx-project/loopx/pull/10086)）。完整产品路径、前端底座融合矩阵与在审切片边界见 [数字员工工作台、前端底座融合与飞书协作全景路线图](../../../docs/product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)。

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
