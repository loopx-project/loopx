/**
 * LoopX Official Website — Verified Bilingual Evidence & Showcases Data Module
 * Canonical sources:
 *  1. LHTB 46-task study: benchmark/LHTB/studies/five-arm-gpt56sol-max/data.json & apps/presentation/site/src/lhtb-copy.json
 *  2. Context Delivery 8-task 18h byte audit: apps/presentation/site/public/blog/data/long-horizon-audit.json & context-delivery
 *  3. Public-safe trajectories & external user cases: docs/showcases/showcase-catalog.json
 */
(function () {
  "use strict";

  window.LOOPX_EVIDENCE = {
    meta: {
      dmgUrl: "https://github.com/loopx-project/loopx/releases/download/v2.4.10/LoopX_2.4.10_aarch64.dmg",
      repoUrl: "https://github.com/loopx-project/loopx"
    },

    zh: {
      pageEyebrow: "实证与真实案例",
      pageTitle: "把长程运行交给可核验的证据",
      pageLead: "不做只靠自述的演示。从 46 项长程终端基准、213 次模型唤醒的上下文审计，到跨越 200+ 小时的开源工程与外部用户实战，逐项公开收益与适用边界。",
      backHome: "← 返回首页",
      downloadMac: "下载 macOS 版",
      closingTitle: "把下一个跨天目标交给 LoopX",
      closingSub: "免费开源，本地 SQLite 权威存储。直接接入你正在使用的 Codex、Claude Code 与 DeepSeek Harness。",

      navPills: [
        { id: "evidence-lhtb", metric: "+17.3%", label: "LHTB 长程基准" },
        { id: "evidence-context", metric: "3.0%", label: "渐进差分上下文" },
        { id: "evidence-showcases", metric: "200+ h", label: "真实工程案例" }
      ],

      lhtb: {
        eyebrow: "01 · 长程终端基准对照（LHTB）",
        headline: "同一模型跑 46 项长程任务，平均得分提升 17.3%",
        summary: "在 Long-Horizon Terminal-Bench 全部 46 个容器化任务（覆盖软件逆向、科学仿真、研究复现、系统优化与专业工作流九大领域，统一使用 GPT-5.6 Sol · max 推理档位）中，隐藏验证器只按最终交付产物打分，模型自报“已完成”不计分。",
        stats: [
          {
            value: "0.4948",
            label: "LoopX Heartbeat 平均 Reward",
            detail: "较 Plain Codex（0.4218）提升 +17.3%，较原生 Codex Goal（0.4475）提升 +10.6%。"
          },
          {
            value: "32.6%",
            label: "高完成度任务占比（Reward > 0.80）",
            detail: "46 题中达成 15 题；高于原生 Goal 的 14 题（30.4%）与 Plain 的 12 题（26.1%）。"
          },
          {
            value: "23 胜 13 平",
            label: "逐题对比原生 Codex Goal",
            detail: "46 题逐题严格比较取得 23 胜、13 平、10 负；严格满分阈值（≥0.95）通过 7/46（15.2%），与 Plain 持平。"
          }
        ],
        bars: [
          {
            name: "LoopX Heartbeat（持久工作状态 + 周期复核）",
            score: 0.4948,
            maxScore: 1,
            displayValue: "0.4948",
            delta: "+17.3% vs Plain · +10.6% vs Goal",
            isHighlight: true,
            note: "跨轮次持久化工作区、Registry 与 Todo，每推进 3 个有效节点触发计划复核；>0.80 通过 15/46，≥0.95 严格通过 7/46。"
          },
          {
            name: "原生 Codex Goal（仅跨轮保留目标声明）",
            score: 0.4475,
            maxScore: 1,
            displayValue: "0.4475",
            delta: "基线对照 02",
            isHighlight: false,
            note: "维持长程目标提示，但无独立 Todo 租约、调度守卫与证据回写；>0.80 通过 14/46，≥0.95 严格通过 4/46。"
          },
          {
            name: "Plain Codex（单会话内自主规划执行）",
            score: 0.4218,
            maxScore: 1,
            displayValue: "0.4218",
            delta: "基线对照 01",
            isHighlight: false,
            note: "标准会话内调用工具直至自行收口；>0.80 通过 12/46，≥0.95 严格通过 7/46。"
          }
        ],
        pillars: [
          {
            title: "拒绝过早收口。",
            body: "模型口头宣布完成只算线索，不算交付。在 SWE-Marathon 的 zstd 解码器案例中，Plain 在 6 项可见测试通过后停在隐藏测试 25/37；受控续跑继续构建 156 项协议与内存安全检查，最终通过 37/37。"
          },
          {
            title: "可累积进度题型获益最显著。",
            body: "研究复现与逻辑空间规划类任务的组均值稳定领先两种基线：分阶段实验历史、路线账本与可重放检查天然契合跨轮持久状态。"
          },
          {
            title: "公开透明的证据边界。",
            body: "本组数据每题每模式保留 1 条有效轨迹，包含替代运行且运行时长与计费口径不完全相同（LoopX 实录 $551.73，Plain 与原生 Goal 估算 $212.97 / $344.25），用于展示“计算换效果”的可核查信号，而非等预算效率排名。"
          }
        ],
        domains: {
          title: "按 9 大任务领域拆解（46 题逐组跑分）",
          lead: "按任务要求做的事后分析分组（非官方逐题分类，每组 4–7 题）。Δ 为 LoopX Heartbeat 减基线的组内平均 Reward，胜 / 平 / 负按未四舍五入分数逐题严格比较，不代表统计显著性：收益集中在研究复现、逻辑谜题与专业工作流，并非普遍提升。",
          sourceLabel: "查看 GitHub 原始 46 题评测数据",
          sourceUrl: "https://github.com/loopx-project/loopx/tree/main/benchmark/LHTB",
          wtlLabel: "胜 / 平 / 负",
          columns: ["任务领域", "题数", "vs Plain Codex", "vs 原生 Goal", "观察结论"],
          rows: [
            { key: "research", label: "研究复现与建模", count: 4, vsPlainDelta: "+0.2802", vsPlainWtl: "4 / 0 / 0", vsGoalDelta: "+0.2179", vsGoalWtl: "2 / 2 / 0", note: "4 题均高于 Plain；ALP、Foldseek 与 Goal 持平。", isPositive: true },
            { key: "puzzles", label: "逻辑与空间谜题", count: 4, vsPlainDelta: "+0.2739", vsPlainWtl: "3 / 0 / 1", vsGoalDelta: "+0.1374", vsGoalWtl: "3 / 0 / 1", note: "两侧均 3 胜 1 负；Sudoku 低于 Goal，Chess 低于 Plain。", isPositive: true },
            { key: "professional", label: "APEX 专业工作流", count: 4, vsPlainDelta: "+0.1022", vsPlainWtl: "3 / 1 / 0", vsGoalDelta: "+0.0407", vsGoalWtl: "3 / 0 / 1", note: "组均值正向；法律事项低于 Goal，IB244 与 Plain 持平。", isPositive: true },
            { key: "multimodal", label: "多模态分析", count: 6, vsPlainDelta: "-0.0034", vsPlainWtl: "1 / 3 / 2", vsGoalDelta: "+0.0058", vsGoalWtl: "3 / 3 / 0", note: "6 题对两种基线的单题绝对差均 < 0.05。", isPositive: false },
            { key: "science", label: "科学计算与仿真", count: 7, vsPlainDelta: "+0.0161", vsPlainWtl: "2 / 2 / 3", vsGoalDelta: "+0.0099", vsGoalWtl: "3 / 2 / 2", note: "均值接近；两侧配对差值中位数均为 0。", isPositive: false },
            { key: "earth", label: "地球、气候与能源", count: 6, vsPlainDelta: "-0.0108", vsPlainWtl: "2 / 2 / 2", vsGoalDelta: "+0.0382", vsGoalWtl: "3 / 2 / 1", note: "相对 Plain 没有组均值优势，对 Goal 略高。", isPositive: false },
            { key: "software", label: "软件修复与工具链", count: 6, vsPlainDelta: "-0.0188", vsPlainWtl: "0 / 4 / 2", vsGoalDelta: "+0.0991", vsGoalWtl: "2 / 3 / 1", note: "对 Plain 无胜出题：4 平 2 负；部分收益只对 Goal 成立。", isPositive: false },
            { key: "games", label: "游戏与策略", count: 4, vsPlainDelta: "-0.0112", vsPlainWtl: "1 / 0 / 3", vsGoalDelta: "+0.0971", vsGoalWtl: "3 / 0 / 1", note: "2048 提升；Snake、Mario、Generals 均低于 Plain。", isPositive: false },
            { key: "systems", label: "系统、性能与安全", count: 5, vsPlainDelta: "+0.1732", vsPlainWtl: "1 / 1 / 3", vsGoalDelta: "-0.1450", vsGoalWtl: "1 / 1 / 3", note: "对 Plain 的组收益由 PoC 拉动；对 Goal 的损失由 DuckDB 主导。", isPositive: false }
          ]
        }
      },

      extraBenchmarks: {
        sweMarathon: {
          id: "evidence-swe-marathon",
          tag: "SWE-Marathon",
          metricBadge: "+25% 严格完成",
          title: "跨越“虚假完成”，在口头收工后继续自验证。",
          homeSummary: "15 项多小时仓库级任务严格二值完成率提升 25%（0.333 vs 0.267）；zstd 解码器从第 52 步的 25/37 隐藏测试继续证伪推进至 37/37 满分。",
          detailHeadline: "SWE-Marathon v1.1：在 Agent 自报“完成”之后继续证伪",
          detailSummary: "在 15 个多小时真实软件工程匹配任务（共 45 次试验，GPT-5.6 Sol · high 推理，30% 时限预算）中，LoopX Turn 将模型口头宣布完成视为待检验信号，通过重读工作树与独立验收兑现隐藏长尾质量。",
          stats: [
            { value: "0.333", label: "二值严格 Reward（较双基线 0.267 提升 +25%）" },
            { value: "0.778", label: "Partial 进度均分（Plain 0.710 · 原生 Goal 0.767）" },
            { value: "37 / 37", label: "zstd 隐藏验收（Plain 第 52 步停在 25/37）" }
          ],
          bars: [
            {
              name: "LoopX Turn（外部调度续跑 + 自验证）",
              ratio: 33.3,
              maxRatio: 100,
              displayValue: "0.333",
              note: "Partial 0.778 · 跨轮续跑 42 次；zstd 个案推进至第 453 步自建 156 项 RFC 与内存安全检查。",
              isHighlight: true
            },
            {
              name: "原生 Codex Goal（保留目标提示）",
              ratio: 26.7,
              maxRatio: 100,
              displayValue: "0.267",
              note: "Partial 0.767 · 续跑 7 次；提升了任务内部分进度，但未提高严格二值完成率。",
              isHighlight: false
            },
            {
              name: "Plain Codex（单会话固定目标基线）",
              ratio: 26.7,
              maxRatio: 100,
              displayValue: "0.267",
              note: "Partial 0.710 · 续跑 0 次；可见 fixture 通过后过早收口退出。",
              isHighlight: false
            }
          ],
          boundaryNote: "证据边界：排除 5 个 GPU 任务的 15 题匹配子集，每题每臂 1 次试验；LoopX Turn 实录成本更高（$830 vs 基线 $368 / $533），用于揭示持续证伪机制而非单位美元效率结论。"
        },

        deepSwe: {
          id: "evidence-deepswe",
          tag: "DeepSWE 113 题",
          metricBadge: "省时 13.8%–21.1%",
          title: "外部契约更早证伪，需求覆盖更高且总耗时更短。",
          homeSummary: "113 道冻结工程任务公开 Feature 覆盖率提升 +2.0~2.1 个百分点，累计总耗时反而减少 13.8%–21.1%，最难 29 道长尾题多解 2 题且省时 16.4%。",
          detailHeadline: "DeepSWE 113 题行为分析：更早推翻错误假设，反而少绕弯路",
          detailSummary: "基于 DeepSWE 113 道真实代码库冻结样本（DeepSeek V4 Flash · max 推理 + Codex）：将公开契约独立验证落实为显式责任后，失败探针不再被模型合理化忽略，显著减少了在错误内部表示上反复自证的无效长尾。",
          stats: [
            { value: "+2.1 pp", label: "公开需求 Feature 覆盖提升（90.1% vs 87.9%）" },
            { value: "−21.1%", label: "无 Hint 全样本 113 题累计耗时（697.8h vs 884.9h）" },
            { value: "−16.4%", label: "最慢 25% 长尾 29 题耗时（且完成数 14 vs 12 题）" }
          ],
          bars: [
            {
              name: "LoopX · 无 Hint 全样本累计耗时（113 题）",
              ratio: 78.9,
              maxRatio: 100,
              displayValue: "697.8 h",
              note: "较原生 Goal 基线（884.9 h）省时 21.1%，同时 Feature 等权覆盖率由 87.8% 升至 89.8%（+2.0 pp）。",
              isHighlight: true
            },
            {
              name: "LoopX + SWE Hint 全样本累计耗时（113 题）",
              ratio: 86.2,
              maxRatio: 100,
              displayValue: "774.9 h",
              note: "较 Goal + SWE Hint 基线（899.1 h）省时 13.8%，Feature 覆盖率由 87.9% 升至 90.1%（+2.1 pp）。",
              isHighlight: true
            },
            {
              name: "原生 Goal 基线参照（无 Hint / 含 Hint）",
              ratio: 100,
              maxRatio: 100,
              displayValue: "884.9–899.1 h",
              note: "长尾最慢 29 题累计耗时 373.3 h（解出 12 题），同期 LoopX 仅耗时 311.9 h（解出 14 题）。",
              isHighlight: false
            }
          ],
          boundaryNote: "证据边界：公开披露全样本 Feature 覆盖率、原始 wall-clock 耗时与精选反例机制分析（不发布完整榜单总成功率）；耗时含成功与失败运行，属观察性行为发现而非等质量加速保证。"
        }
      },

      context: {
        eyebrow: "02 · 面向 7×24 Agent 的渐进式上下文交付",
        headline: "同周期续跑首读体积压至原包 3.0%，拒绝全量重放",
        summary: "长程任务每轮唤醒若反复塞入全量历史，上下文很快臃肿失焦；只留摘要又会丢失关键依据。LoopX 在 8 项 18 小时长程任务、共 213 次模型唤醒（含 112 次同周期续跑）中对控制面字节开销进行了完整审计。",
        stats: [
          {
            value: "3.0%",
            label: "同周期续跑首读正文占比",
            detail: "112 次周期内续跑叠加渐进裁剪与结构化差分，首读正文净减 97.0%（含 CLI JSON 封装为 5.0%）。"
          },
          {
            value: "32.5%",
            label: "全量唤醒单层渐进视图",
            detail: "覆盖全部 213 次唤醒：完整包由 22.41 MB 降至 7.29 MB（净减 67.5%），历史长尾按需展开。"
          },
          {
            value: "213 / 112",
            label: "审计唤醒轮次 / 同周期续跑",
            detail: "横跨 Grid、VLIW、FFmpeg、OpenTTD、Ad、Borden、Rust 与 ANN 八类 18 小时工程与优化任务。"
          }
        ],
        bars: [
          {
            name: "Full 全量捕获重放基线",
            ratio: 100,
            maxRatio: 100,
            displayValue: "100%",
            tag: "22.41 MB（213 次唤醒）",
            isHighlight: false,
            note: "未经裁剪的完整控制面状态包（112 次同周期续跑对应原包分母约 12.53 MB）。"
          },
          {
            name: "单层无损结构化 Delta 文件",
            ratio: 35.8,
            maxRatio: 100,
            displayValue: "35.8%",
            tag: "−64.2% · 112 次同周期续跑",
            isHighlight: false,
            note: "尚未叠加渐进选读的单路无损差分文件（4.49 MB / 约 12.53 MB），完整复用未变化结构子树。"
          },
          {
            name: "单层 Progressive 必要视图",
            ratio: 32.5,
            maxRatio: 100,
            displayValue: "32.5%",
            tag: "−67.5% · 全部 213 次唤醒",
            isHighlight: false,
            note: "折叠当前决策暂不需要的未选中候选与历史长尾（7.29 MB / 22.41 MB，各题区间 26.5%–39.0%）。"
          },
          {
            name: "Progressive + Delta 叠加首读（含 CLI 封装）",
            ratio: 5.0,
            maxRatio: 100,
            displayValue: "5.0%",
            tag: "−95.0% · 含元数据外壳",
            isHighlight: false,
            note: "112 次同周期续跑首屏入口连同 CLI JSON 元数据一并计入的实测占比。"
          },
          {
            name: "Progressive + Delta 叠加首读正文",
            ratio: 3.0,
            maxRatio: 100,
            displayValue: "3.0%",
            tag: "−97.0% · 首读核心载荷",
            isHighlight: true,
            note: "同周期续跑首屏有效正文仅占原包 3.0%（各题 1.8%–4.7%），模型把注意力留给本轮真正的变化。"
          }
        ],
        pillars: [
          {
            title: "受压缩周期约束的结构化差分。",
            body: "完整事实先落盘存证。在同一已核验的 context_epoch 内只传输结构增删改；无需模型从冗长聊天记录里人工比对上一轮改了什么。"
          },
          {
            title: "摘要失配时原子回切完整基线。",
            body: "一旦宿主发生上下文压缩、开启新会话或基线指纹校验不匹配，系统立即原子回切至最新完整基线，绝不悬空叠加过期差分。"
          },
          {
            title: "严谨区分单层裁剪与首读入口。",
            body: "32.5% 与 35.8% 分别衡量两种独立单层机制；3.0% 为 112 次周期内续跑的首读入口正文占比（不代表整轮模型总输入），在近 18 小时等时长配对任务中 4 组有 3 组领先或持平。"
          }
        ]
      },

      showcases: {
        eyebrow: "03 · 跨天工程轨迹与外部独立用户实战",
        headline: "跨越 200+ 小时自然时长，进展与分支依然清晰可查",
        summary: "长程系统真正的考验不在前十分钟，而在几十轮交接、等待评审与方向修正之后。以下轨迹图与独立开发者案例均按公开证据强度如实标注事实边界。",
        trajectories: [
          {
            id: "traj-openviking",
            badge: "公开贡献序列 · 200+ 小时自然时长",
            title: "OpenViking 跨轮 Issue-to-PR 持续交付轨迹",
            caption: "跨越 200+ 小时项目自然时长（wall-clock），将每一次聚焦型 PR 修复、维护者评审意见与仓库级可复用修复知识解耦存证，跨会话恢复零断档。点击可放大检视完整任务分支图。",
            image: "./assets/trajectory-openviking.png"
          },
          {
            id: "traj-ml-experiment",
            badge: "脱敏实录 · 多谱系实验治理",
            title: "Auto ML 候选分支追踪与复现收敛轨迹",
            caption: "锁定基线与评估契约后，同时保留正向增益、负向实验与无效谱系记录，在有界并发复现完成后交由人类拍板晋级或停止（注：本图为脱敏 owner-run 机制展示，不代表生产结论或外部机构背书）。",
            image: "./assets/trajectory-ml-experiment.png"
          }
        ],
        cases: [
          {
            id: "case-vllm",
            tag: "外部独立用户 · 上游已合并",
            metricBadge: "+32.59% 总吞吐",
            title: "vLLM 长上下文稀疏索引优化合入上游主干",
            body: "推理工程师 Zheng Cai 公开报告以 LoopX 作为自动化优化工作流引擎，持续驱动 profiling、论文与源码调研、假设实验及正确性核验。产出的稀疏索引计算均衡切分 PR #54951 已合入 vLLM 上游（GLM-5.3-Flash、1M 输入、4×H200、TP4、C1 实测总吞吐 +32.59%，TTFT 由 54.15s 降至 40.39s）。",
            linkLabel: "查看 vLLM PR #54951",
            linkUrl: "https://github.com/vllm-project/vllm/pull/54951"
          },
          {
            id: "case-engine-refactor",
            tag: "外部独立用户 · 公开仓库实证",
            metricBadge: "7 个合并 PR",
            title: "单体存储引擎拆解为 7 个可独立审阅的合并 PR",
            body: "面对混合 9 类职责与约 60 个方法的单体 Engine，开发者借助 LoopX 锚定公开架构目标，将重构拆分为可渐进验证的组件抽取序列，避免了难以评审的巨型 Diff，7 个阶段性 PR 已在公开仓库全部合入。",
            linkLabel: "查看公开重构 Issue #166",
            linkUrl: "https://github.com/zilliztech/mfs/issues/166"
          },
          {
            id: "case-cpp-replan",
            tag: "外部独立用户 · 自动调研重规划",
            metricBadge: ">13 小时运行",
            title: "13+ 小时 C++ 算法精度攻坚与路径重规划",
            body: "复杂 C++ 算法长程调优极易陷入局部参数空转。用户在零参数微操的情况下交由 LoopX 运行逾 13 小时：当原路径受阻时自动触发公开技术调研，引入调用图记忆分析工具定位耦合瓶颈，显著提升最终精度并保留完整实验解释。",
            linkLabel: "查看所引公开分析工具",
            linkUrl: "https://github.com/DeusData/codebase-memory-mcp"
          },
          {
            id: "case-four-day",
            tag: "外部独立用户 · 无人值守与批次治理",
            metricBadge: "连续 4 天零干预",
            title: "连续 4 天无人干预推进与周期成果汇总结算",
            body: "独立用户在飞书开发者群授权分享：Agent 在 4 天窗口内无需人工催促持续推进有效任务，并通过周期报告入口供事后审阅；而在 LoopX 自身公开 Git 记录中，10 小时夜间窗口内亦受控合入 22 次提交（含 10 个带编号 PR），全程严守审阅门禁。",
            linkLabel: "查看 LoopX 开源仓库",
            linkUrl: "https://github.com/loopx-project/loopx"
          }
        ]
      }
    },

    en: {
      pageEyebrow: "Empirical Proof & Real-World Cases",
      pageTitle: "Long-horizon agent work, backed by auditable proof",
      pageLead: "Self-reported agent completion is never the finish line. Explore the 46-task LHTB benchmark study, the 213-wake context byte audit, and 200+ hours of public engineering trajectories and independent user outcomes — complete with explicit evidence boundaries.",
      backHome: "← Back to Home",
      downloadMac: "Download for macOS",
      closingTitle: "Hand off your next multi-day goal to LoopX",
      closingSub: "Free and open source, backed by local SQLite authority. Works seamlessly with your local Codex, Claude Code, and DeepSeek Harness.",

      navPills: [
        { id: "evidence-lhtb", metric: "+17.3%", label: "LHTB Benchmark" },
        { id: "evidence-context", metric: "3.0%", label: "Delta Context" },
        { id: "evidence-showcases", metric: "200+ h", label: "Real-World Cases" }
      ],

      lhtb: {
        eyebrow: "01 · Long-Horizon Terminal-Bench (LHTB)",
        headline: "+17.3% higher mean reward across 46 long-horizon tasks",
        summary: "Evaluated across all 46 containerized tasks in Long-Horizon Terminal-Bench — spanning software reverse engineering, scientific simulation, ML paper reproduction, systems optimization, and professional workflows using GPT-5.6 Sol at max reasoning. Hidden verifiers grade final artifacts only; self-reported completion earns zero credit.",
        stats: [
          {
            value: "0.4948",
            label: "LoopX Heartbeat mean reward",
            detail: "+17.3% over Plain Codex (0.4218) and +10.6% over native Codex Goal (0.4475) on the same 46 tasks."
          },
          {
            value: "32.6%",
            label: "High-completion rate (Reward > 0.80)",
            detail: "15 of 46 tasks above 0.80 — ahead of native Goal (14/46, 30.4%) and Plain Codex (12/46, 26.1%)."
          },
          {
            value: "23W · 13T",
            label: "Head-to-head vs. native Goal",
            detail: "23 wins, 13 ties, and 10 losses across unrounded task scores; matches Plain on strict ≥0.95 solves (7/46, 15.2%)."
          }
        ],
        bars: [
          {
            name: "LoopX Heartbeat (Durable state + periodic plan review)",
            score: 0.4948,
            maxScore: 1,
            displayValue: "0.4948",
            delta: "+17.3% vs Plain · +10.6% vs Goal",
            isHighlight: true,
            note: "Persists workspace, registry, and Todos across fresh wakes, triggering plan review every 3 advancing Todos; 15/46 above 0.80, 7/46 at ≥0.95."
          },
          {
            name: "Native Codex Goal (Persistent objective without LoopX state)",
            score: 0.4475,
            maxScore: 1,
            displayValue: "0.4475",
            delta: "Baseline 02",
            isHighlight: false,
            note: "Retains a cross-turn objective prompt without LoopX Todo leases, quota guards, or review writeback; 14/46 above 0.80, 4/46 at ≥0.95."
          },
          {
            name: "Plain Codex (Single-session autonomous execution)",
            score: 0.4218,
            maxScore: 1,
            displayValue: "0.4218",
            delta: "Baseline 01",
            isHighlight: false,
            note: "Plans and executes inside a standard session without persistent Goal or control-plane state; 12/46 above 0.80, 7/46 at ≥0.95."
          }
        ],
        pillars: [
          {
            title: "Verification continues after 'done'.",
            body: "A model saying 'done' is treated as a claim to falsify, not authority. In the SWE-Marathon zstd decoder study, Plain stopped at 25/37 hidden checks once 6 visible tests passed; governed continuation built a 156-check RFC and memory-safety suite to pass 37/37."
          },
          {
            title: "Strongest gains where progress accumulates.",
            body: "Research reproduction and constraint-puzzle task groups beat both baselines on group mean: multi-run experiment logs, route ledgers, and replayable checks compound cleanly when state survives across turns."
          },
          {
            title: "Explicit evidence boundary.",
            body: "One effective trajectory per task-arm cell, including replacement trials with differing runtime limits and cost accounting (LoopX recorded $551.73 vs. estimated $212.97 Plain / $344.25 Goal). Demonstrates auditable compute-for-outcome leverage rather than equal-budget efficiency."
          }
        ],
        domains: {
          title: "Breakdown across 9 task domains (46 tasks)",
          lead: "Analyst-defined, post-hoc groups based on task demands (not an official mapping; 4–7 tasks each). Δ is mean LoopX Heartbeat reward minus the baseline; wins / ties / losses use strict comparisons of unrounded scores and do not imply significance. Gains concentrate in research, puzzles, and professional workflows rather than appearing everywhere.",
          sourceLabel: "View raw 46-task benchmark on GitHub",
          sourceUrl: "https://github.com/loopx-project/loopx/tree/main/benchmark/LHTB",
          wtlLabel: "W / T / L",
          columns: ["Task domain", "Tasks", "vs Plain Codex", "vs native Goal", "Current signal"],
          rows: [
            { key: "research", label: "Research & modeling", count: 4, vsPlainDelta: "+0.2802", vsPlainWtl: "4 / 0 / 0", vsGoalDelta: "+0.2179", vsGoalWtl: "2 / 2 / 0", note: "All 4 beat Plain; ALP and Foldseek tie Goal.", isPositive: true },
            { key: "puzzles", label: "Logic & spatial puzzles", count: 4, vsPlainDelta: "+0.2739", vsPlainWtl: "3 / 0 / 1", vsGoalDelta: "+0.1374", vsGoalWtl: "3 / 0 / 1", note: "3 wins, 1 loss on each side; Sudoku trails Goal, Chess trails Plain.", isPositive: true },
            { key: "professional", label: "APEX professional work", count: 4, vsPlainDelta: "+0.1022", vsPlainWtl: "3 / 1 / 0", vsGoalDelta: "+0.0407", vsGoalWtl: "3 / 0 / 1", note: "Positive means; law trails Goal, IB244 ties Plain.", isPositive: true },
            { key: "multimodal", label: "Multimodal analysis", count: 6, vsPlainDelta: "-0.0034", vsPlainWtl: "1 / 3 / 2", vsGoalDelta: "+0.0058", vsGoalWtl: "3 / 3 / 0", note: "All 6 have absolute task deltas < 0.05 against both baselines.", isPositive: false },
            { key: "science", label: "Science & simulation", count: 7, vsPlainDelta: "+0.0161", vsPlainWtl: "2 / 2 / 3", vsGoalDelta: "+0.0099", vsGoalWtl: "3 / 2 / 2", note: "Similar means; median paired deltas are 0 against both.", isPositive: false },
            { key: "earth", label: "Earth, climate & energy", count: 6, vsPlainDelta: "-0.0108", vsPlainWtl: "2 / 2 / 2", vsGoalDelta: "+0.0382", vsGoalWtl: "3 / 2 / 1", note: "No mean advantage over Plain; slightly ahead of Goal.", isPositive: false },
            { key: "software", label: "Software repair & toolchains", count: 6, vsPlainDelta: "-0.0188", vsPlainWtl: "0 / 4 / 2", vsGoalDelta: "+0.0991", vsGoalWtl: "2 / 3 / 1", note: "No wins over Plain: 4 ties, 2 losses; some gains are Goal-only.", isPositive: false },
            { key: "games", label: "Games & strategy", count: 4, vsPlainDelta: "-0.0112", vsPlainWtl: "1 / 0 / 3", vsGoalDelta: "+0.0971", vsGoalWtl: "3 / 0 / 1", note: "2048 improves; Snake, Mario and Generals all trail Plain.", isPositive: false },
            { key: "systems", label: "Systems, performance & security", count: 5, vsPlainDelta: "+0.1732", vsPlainWtl: "1 / 1 / 3", vsGoalDelta: "-0.1450", vsGoalWtl: "1 / 1 / 3", note: "PoC drives the gain over Plain; DuckDB drives the loss against Goal.", isPositive: false }
          ]
        }
      },

      extraBenchmarks: {
        sweMarathon: {
          id: "evidence-swe-marathon",
          tag: "SWE-Marathon",
          metricBadge: "+25% Binary Solve",
          title: "Keeps verifying after self-declared 'done' to close hidden gaps.",
          homeSummary: "+25% higher binary solve rate across 15 multi-hour tasks (0.333 vs. 0.267); zstd decoder advances from 25/37 hidden checks at Step 52 to 37/37 at Step 453.",
          detailHeadline: "SWE-Marathon v1.1: Continuing falsification after 'done'",
          detailSummary: "Across 15 matched multi-hour software engineering tasks (45 trials, GPT-5.6 Sol · high reasoning, 30% timeout budget), LoopX Turn treats model-declared completion as an unverified claim — rereading the worktree and running adversarial checks to capture hidden long-tail correctness.",
          stats: [
            { value: "0.333", label: "Binary solve reward (+25% over 0.267 baselines)" },
            { value: "0.778", label: "Mean partial score (Plain 0.710 · Native Goal 0.767)" },
            { value: "37 / 37", label: "zstd hidden checks (Plain stopped at 25/37 on Step 52)" }
          ],
          bars: [
            {
              name: "LoopX Turn (Governed continuation + verification)",
              ratio: 33.3,
              maxRatio: 100,
              displayValue: "0.333",
              note: "Partial 0.778 · 42 continuations; built a 156-check RFC & memory-safety suite on zstd to pass 37/37 hidden tests.",
              isHighlight: true
            },
            {
              name: "Native Codex Goal (Persistent objective prompt)",
              ratio: 26.7,
              maxRatio: 100,
              displayValue: "0.267",
              note: "Partial 0.767 · 7 continuations; lifted within-task partial progress without lifting binary solve rate.",
              isHighlight: false
            },
            {
              name: "Plain Codex (Single-session baseline)",
              ratio: 26.7,
              maxRatio: 100,
              displayValue: "0.267",
              note: "Partial 0.710 · 0 continuations; exited prematurely as soon as visible fixtures passed.",
              isHighlight: false
            }
          ],
          boundaryNote: "Evidence boundary: 15 non-GPU matched tasks with 1 trial per cell; LoopX Turn incurred higher total spend ($830 vs. $368 / $533 baselines) and isolates post-'done' verification mechanics rather than cost-normalized efficiency."
        },

        deepSwe: {
          id: "evidence-deepswe",
          tag: "DeepSWE 113 Tasks",
          metricBadge: "13.8%–21.1% Faster",
          title: "Early external-contract probes lift feature coverage in less time.",
          homeSummary: "Across 113 frozen repository tasks, public feature coverage rose +2.0–2.1 pp while total wall-clock runtime dropped 13.8%–21.1% (and 16.4% faster on the 29 longest tasks).",
          detailHeadline: "DeepSWE 113-Task Freeze: Falsifying bad assumptions earlier saves detours",
          detailSummary: "Evaluated on 113 frozen real-repository tasks (DeepSeek V4 Flash · max reasoning + Codex): enforcing independent external-caller probes keeps failed counterexamples active until code changes, cutting hours otherwise wasted defending flawed internal representations.",
          stats: [
            { value: "+2.1 pp", label: "Feature assertion coverage lift (90.1% vs. 87.9%)" },
            { value: "−21.1%", label: "No-hint 113-task wall-clock (697.8h vs. 884.9h)" },
            { value: "−16.4%", label: "Top-25% long-tail 29-task time (14 vs. 12 full solves)" }
          ],
          bars: [
            {
              name: "LoopX · No-Hint 113-task wall-clock total",
              ratio: 78.9,
              maxRatio: 100,
              displayValue: "697.8 h",
              note: "21.1% less runtime than Native Goal (884.9 h) while lifting equal-weighted feature coverage from 87.8% to 89.8% (+2.0 pp).",
              isHighlight: true
            },
            {
              name: "LoopX + SWE Hint 113-task wall-clock total",
              ratio: 86.2,
              maxRatio: 100,
              displayValue: "774.9 h",
              note: "13.8% less runtime than Goal + SWE Hint (899.1 h) while lifting feature coverage from 87.9% to 90.1% (+2.1 pp).",
              isHighlight: true
            },
            {
              name: "Native Goal baseline (No-Hint / With SWE Hint)",
              ratio: 100,
              maxRatio: 100,
              displayValue: "884.9–899.1 h",
              note: "On the slowest 29 long-tail tasks, Goal spent 373.3 h (12 solves) vs. LoopX's 311.9 h (14 solves).",
              isHighlight: false
            }
          ],
          boundaryNote: "Evidence boundary: Discloses full-cohort feature coverage, raw wall-clock totals, and paired behavior traces (without overall leaderboard pass rates); durations include pass and fail runs and represent descriptive behavioral observations."
        }
      },

      context: {
        eyebrow: "02 · Progressive & Delta Context Delivery",
        headline: "Same-cycle resume initial reads cut to 3.0% of full payload",
        summary: "Replaying full state on every wake bloats long-horizon context; keeping only lossy summaries erases the exact facts a decision depends on. LoopX audited control-plane byte delivery across eight 18-hour tasks spanning 213 model wakes (101 baseline reads + 112 same-cycle resumes).",
        stats: [
          {
            value: "3.0%",
            label: "Same-cycle initial-read body share",
            detail: "Stacking progressive view pruning with in-cycle structured deltas reduces initial-read body bytes by 97.0% (5.0% including CLI JSON envelope)."
          },
          {
            value: "32.5%",
            label: "Single-layer progressive view",
            detail: "Across all 213 wakes, essential progressive payloads drop from 22.41 MB to 7.29 MB (−67.5%) while keeping long-tail history expandable on demand."
          },
          {
            value: "213 / 112",
            label: "Audited wakes / in-cycle resumes",
            detail: "Measured across eight 18-hour tasks: Grid Robot, VLIW, FFmpeg, OpenTTD, Ad Placement, Borden, Rust Workspace, and ANN Vector Search."
          }
        ],
        bars: [
          {
            name: "Full state replay baseline",
            ratio: 100,
            maxRatio: 100,
            displayValue: "100%",
            tag: "22.41 MB across 213 wakes",
            isHighlight: false,
            note: "Unpruned control-plane capture re-sent on every wake (~12.53 MB denominator across the 112 in-cycle wakes)."
          },
          {
            name: "Single-layer lossless Delta file",
            ratio: 35.8,
            maxRatio: 100,
            displayValue: "35.8%",
            tag: "−64.2% · 112 in-cycle wakes",
            isHighlight: false,
            note: "Unpruned lossless structured delta file on disk (4.49 MB / ~12.53 MB) reusing unchanged subtrees within a verified epoch."
          },
          {
            name: "Single-layer Progressive essential view",
            ratio: 32.5,
            maxRatio: 100,
            displayValue: "32.5%",
            tag: "−67.5% · all 213 wakes",
            isHighlight: false,
            note: "Folds unselected candidates and historical long-tail records until requested (7.29 MB / 22.41 MB; 26.5%–39.0% per task)."
          },
          {
            name: "Progressive + Delta initial read (with CLI envelope)",
            ratio: 5.0,
            maxRatio: 100,
            displayValue: "5.0%",
            tag: "−95.0% · includes JSON wrapper",
            isHighlight: false,
            note: "Measured first-screen payload across 112 same-cycle resumes including CLI metadata framing."
          },
          {
            name: "Progressive + Delta initial-read body",
            ratio: 3.0,
            maxRatio: 100,
            displayValue: "3.0%",
            tag: "−97.0% · core resume payload",
            isHighlight: true,
            note: "Only 3.0% of the full state body is read up front on same-cycle resumes (1.8%–4.7% across tasks), keeping model attention on what changed."
          }
        ],
        pillars: [
          {
            title: "Compaction-cycle structured deltas.",
            body: "Full sources stay persisted on disk. Within a verified context_epoch, LoopX encodes only structural additions, edits, and removals so agents never waste tokens diffing stale chat history."
          },
          {
            title: "Atomic fallback on digest mismatch.",
            body: "Whenever host compaction occurs, a new session starts, or a baseline digest mismatches, delivery atomically falls back to a fresh full baseline — never chaining dangling deltas."
          },
          {
            title: "Clear accounting of single-layer vs. first-read bytes.",
            body: "32.5% and 35.8% measure separate single-layer reductions; 3.0% measures the stacked initial-read entry body on 112 in-cycle wakes (not whole-turn token input), leading or tying 3 of 4 duration-matched 18h pairs."
          }
        ]
      },

      showcases: {
        eyebrow: "03 · 200+ Hour Trajectories & Independent Builders",
        headline: "200+ hours of wall-clock work, still legible and reviewable",
        summary: "The real test of a control plane begins after dozens of handoffs, review pauses, and route changes. Every public trajectory and external user report below separates repository facts from user-reported context.",
        trajectories: [
          {
            id: "traj-openviking",
            badge: "Public Contribution · 200+ Hours Elapsed",
            title: "OpenViking Multi-Turn Issue-to-PR Delivery Trajectory",
            caption: "Spans 200+ hours of wall-clock project lifetime across focused PR deliveries, maintainer review loops, and reusable repository fix knowledge without losing task ownership. Click to inspect the full graph.",
            image: "./assets/trajectory-openviking.png"
          },
          {
            id: "traj-ml-experiment",
            badge: "Redacted Showcase · Multi-Branch ML",
            title: "Auto ML Candidate Lineage & Evidence Convergence",
            caption: "Locks baseline and evaluation contracts while keeping positive gains, negative trials, and invalid lineages traceable across bounded replicates until human promotion or stop (redacted owner-run mechanism showcase, not an employer endorsement or standalone benchmark).",
            image: "./assets/trajectory-ml-experiment.png"
          }
        ],
        cases: [
          {
            id: "case-vllm",
            tag: "Independent User · Merged Upstream",
            metricBadge: "+32.59% Throughput",
            title: "vLLM long-context sparse-indexer optimization merged upstream",
            body: "Inference engineer Zheng Cai publicly reported using LoopX as the workflow engine for continuous profiling, paper/code research, hypothesis testing, and correctness checks. The resulting cost-balanced sparse-indexer PR #54951 merged into upstream vLLM (+32.59% total-token throughput and 54.15s → 40.39s server TTFT at 1M input on 4×H200, TP4, C1).",
            linkLabel: "Inspect vLLM PR #54951",
            linkUrl: "https://github.com/vllm-project/vllm/pull/54951"
          },
          {
            id: "case-engine-refactor",
            tag: "Independent User · Public Repo Proof",
            metricBadge: "7 Merged PRs",
            title: "Monolithic storage Engine decomposed across 7 merged PRs",
            body: "Starting from a monolithic Engine mixing ~9 responsibility areas and ~60 methods, a developer anchored the decomposition to one durable goal and landed staged, reviewable component extractions across seven merged pull requests instead of one unreviewable diff.",
            linkLabel: "Inspect public Issue #166",
            linkUrl: "https://github.com/zilliztech/mfs/issues/166"
          },
          {
            id: "case-cpp-replan",
            tag: "Independent User · Autonomous Replan",
            metricBadge: ">13h Run",
            title: "13+ hour C++ precision run with public-research replanning",
            body: "Rather than thrashing local parameters across context compressions, a >13-hour multi-stage C++ accuracy goal triggered public research when the initial route stalled, adopted an open-source call-graph memory MCP to isolate coupling bottlenecks, and preserved an auditable trail.",
            linkLabel: "Inspect referenced MCP tool",
            linkUrl: "https://github.com/DeusData/codebase-memory-mcp"
          },
          {
            id: "case-four-day",
            tag: "Independent User · Unattended Continuity",
            metricBadge: "4-Day Unattended",
            title: "Four-day zero-intervention run & 10-hour 22-commit reviewable batch",
            body: "An independent operator shared a four-day unattended run that sustained useful progress with periodic report readbacks; in public Git evidence on LoopX itself, a 10-hour overnight window landed 22 reviewable merged commits (10 PR-numbered) under strict validation and human gates.",
            linkLabel: "Inspect LoopX GitHub Repo",
            linkUrl: "https://github.com/loopx-project/loopx"
          }
        ]
      }
    }
  };

  window.LOOPX_EVIDENCE.zh.sweMarathon = window.LOOPX_EVIDENCE.zh.extraBenchmarks.sweMarathon;
  window.LOOPX_EVIDENCE.zh.deepSwe = window.LOOPX_EVIDENCE.zh.extraBenchmarks.deepSwe;
  window.LOOPX_EVIDENCE.en.sweMarathon = window.LOOPX_EVIDENCE.en.extraBenchmarks.sweMarathon;
  window.LOOPX_EVIDENCE.en.deepSwe = window.LOOPX_EVIDENCE.en.extraBenchmarks.deepSwe;
})();
