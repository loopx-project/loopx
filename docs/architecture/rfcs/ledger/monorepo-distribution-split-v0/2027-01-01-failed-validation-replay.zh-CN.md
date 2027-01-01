# 从 Core 切换到 Standard 后重放验证失败的结果

[发行包拆分](../../monorepo-distribution-split-v0.zh-CN.md)，R1/M3，基线 `5c4007f48b`。

独立安装的 Core 中，宿主报告已完成，但最后一个平方数有误，独立验证失败。
将文件改为正确值后，在另一个 Standard 安装环境中用原 Turn 恢复，不提供宿主适配器。
File 和 SQLite 都重放了原来的失败结果。Todo 保持开放，宿主合计只运行一次，未扣额度。

准备好可离线安装的同版 2.4.10 wheel，设置 `LOOPX_STANDARD_TEST_WHEELHOUSE`，
运行 `python -m pytest -q tests/test_core_standard_distribution.py`。
在 macOS arm64、Python 3.12.16、Node 24.24.0 上，9 项全部通过。
这为已有的成功恢复场景补了负例，未验收公开发行、新 Turn 修复或原生宿主恢复。
运行逻辑和存储格式均未改变。
