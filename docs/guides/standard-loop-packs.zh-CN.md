# 标准 Loop Pack：5 分钟中立快速上手

LoopX 保持微内核领域中立：Core 只负责 Goal、Todo、Turn、租约、配额与验证回执，
可复用的领域工作流以 **Domain Pack** 形态挂载，绝不授予 Goal 权限或合并权限。

本指南面向新用户与开源贡献者，提供 5 分钟、零云凭据、零外部 IM / 聊天机器人依赖的
本地上手路径，覆盖三个标准包：

1. **Issue 闭环修复（`issue-fix`）** —— 可复现 Issue 接入、验收闭环验证与证据回写
   （[first-bugfix-loop.zh-CN.md](first-bugfix-loop.zh-CN.md)、
   [issue-fix-acceptance-loop-v0.md](../reference/protocols/issue-fix-acceptance-loop-v0.md)）。
2. **Exact-Head PR 评审（`exact-head-pr-review`）** —— 确定性精确提交评审包、评审正文契约校验，
   以及本地优先就绪检查（`wait_for_ci=false`），不授予合并权限。
3. **长程消融实验（`long-horizon-ablation`）** —— 版本化假设账本、训练/评测数据窗口守卫，
   以及配对实验重规划。

## 环境要求

- Git、Python 3.11+ 与 `uv`
- Node.js 24 LTS（`>=24.21.0`，TypeScript 控制面 manifest 单一权威使用）
- 干净的 LoopX 仓库克隆并同步测试依赖：

```bash
uv sync --extra test
```

## 一键运行全部三个标准包

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py
```

同步依赖后，预计五分钟内可跑完三项检查。成功时会看到三行带耗时的 `[PASS]`，退出码为零。
如果出现 `[FAIL]`，先看失败阶段，再用下方对应命令单独重跑该包。

每项检查使用临时主目录和 LoopX 运行时目录。运行器保留可执行文件搜索路径和 BYOC 零外发设置，
过滤父进程的 `PYTHONOPTIMIZE`、`GIT_DIR` 等变量，确保断言生效且 Git 在预期仓库内运行。

按单个包运行，或输出可机读的 JSON（含规范 `manifest_digest` 与 qualification 回执摘要）：

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack issue-fix --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack exact-head-pr-review --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --pack long-horizon-ablation --format json
```

完整运行时，请确认 `ok` 和每个包的 `smoke_executed` 都为 true。
`--validate-only` 和 `--manifest` 均会跳过工作流检查。校验成功时会返回
`validate_only: true` 和 `smoke_executed: false`。可先用随包清单试跑，再换成自己的路径。

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --format json
uv run --extra test python examples/loop-packs/run-standard-packs.py --manifest examples/loop-packs/issue-fix/manifest.json --format json
```

> **验证边界说明：** 样板运行器默认使用明确标注的离线合成 BYOC 预览守卫
> （`byoc_observation_mode: "synthetic_offline_preview"`），方便外部贡献者在本地直接跑通；
> 如需真实宿主 BYOC 零外发强制校验，请在隔离的 loopback-only 环境中设置
> `LOOPX_BYOC_ZERO_EGRESS=1` 并显式传入 `--live-byoc`
> （`byoc_observation_mode: "live_host_probe"`，宿主隔离未就绪时将 fail-closed 拒绝）。

仅在已隔离到本机回环网络并设置 `LOOPX_BYOC_ZERO_EGRESS=1` 的环境中运行以下可选检查。

```bash
uv run --extra test python examples/loop-packs/run-standard-packs.py --validate-only --live-byoc --format json
```

## 标准包结构

`examples/loop-packs/<slug>/manifest.json` 全部遵循 `loopx_domain_pack_manifest_v0`
（由 `loopx/control_plane/domain_pack/manifest.ts` 唯一定义）：

- **`capabilities`**：仓库内相对路径声明的 operator / verifier 入口，带明确的 `side_effect`
  上限（`read_only`、`workspace_write`、`external_gated`）与 `requires_network` 声明。
- **`verify_tree_pack`**：绑定公开 `L0_core` / `L1_public` 校验，对外部贡献者优雅降级可选私有
  `L2` / `L3` 包。
- **`byoc_policy`**：声明零外发与遥测抑制边界（`LOOPX_BYOC_ZERO_EGRESS=1`）。
- **`authority_policy`**：强制 `grants_goal_authority: false`、`grants_merge_authority: false`，
  确保任何标准包都不能越权绕过 LoopX 治理门禁。

## 下一步

- **英文指南：** [Standard Loop Packs: 5-Minute Neutral Quickstart](standard-loop-packs.md)。
- **构建可独立安装的 Domain Pack：** 参考
  [packages/loopx-domain-pack-reference](../../packages/loopx-domain-pack-reference/README.md)
  与 [Extensions and Capabilities](../reference/extensions.md)。
- **参与开源贡献：** 查看 [CONTRIBUTING.md](../../CONTRIBUTING.md)、
  [Contributor Task Board](../development/contributor-tasks.md) 与
  [Testing and Quality](../development/testing-and-quality.md)。
