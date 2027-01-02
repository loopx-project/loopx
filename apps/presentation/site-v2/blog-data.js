/**
 * LoopX Official Website — Verified Bilingual Engineering Blog Data Module
 * Canonical source: apps/presentation/site/public/blog/ (zh & en editions)
 */
(function () {
  "use strict";

  window.LOOPX_BLOG = {
    meta: {
      dmgUrl: "https://github.com/loopx-project/loopx/releases/download/v2.4.10/LoopX_2.4.10_aarch64.dmg",
      repoUrl: "https://github.com/loopx-project/loopx"
    },

    zh: {
      eyebrow: "工程与架构深潜",
      title: "长程 Agent 的设计、事故复盘与实践",
      lead: "记录 LoopX 从状态事务内核、上下文差分交付、多路复用运行时到四个月自举演进的真实工程取舍。点击任意文章阅读完整双语长文与架构图解。",
      readLabel: "阅读全文",
      backHome: "← 返回首页",
      posts: [
        {
          id: "post-oar-integration",
          date: "2026-12-06",
          category: "运行时底座 · 架构实践",
          title: "LoopX 如何深度集成 OAR：能力边界、架构取舍与 Workbench 对接实践",
          summary: "拆解共享常驻多路复用 TS Session Host、8 项关键工程取舍，以及 Workbench 从三跳桥接到纯 Node 直连多宿主 Agent 的完整收敛路线。",
          url: "https://loopx-project.github.io/loopx/blog/zh/oar-integration-architecture/"
        },
        {
          id: "post-context-delivery",
          date: "2026-11-01",
          category: "上下文交付 · 字节审计",
          title: "Agent 读上下文，也需要一套“查书”的方法",
          summary: "追踪 8 项 18 小时长程任务与 213 次模型唤醒：详解单层渐进视图（32.5%）、周期内结构化差分与 3.0% 叠加首读入口的测量基线与恢复机制。",
          url: "https://loopx-project.github.io/loopx/blog/zh/context-delivery/"
        },
        {
          id: "post-ts-control-plane",
          date: "2026-10-16",
          category: "控制面内核 · 工程复盘",
          title: "LoopX 的 TypeScript 语义控制面：分布式事务、长程任务原语与面向 Agent 的 CLI",
          summary: "将完整状态事务、共享 AuthorityStore、零 Any 语义词表，以及条件续跑、持续监控、证据重规划与对等交接原语收敛进同一套内核。",
          url: "https://loopx-project.github.io/loopx/blog/zh/typescript-control-plane-refactor/"
        },
        {
          id: "post-agentic-software",
          date: "2026-10-14",
          category: "开发范式 · 架构演进",
          title: "Agentic Software：从代码生成到长程自主研发",
          summary: "探讨下一代自主研发软件的通用基础设施：当单轮编码不再是瓶颈，如何让目标、验证证据与人类判断跨会话延续为可交付成果。",
          url: "https://loopx-project.github.io/loopx/blog/zh/semantic-software-development/"
        },
        {
          id: "post-ten-more-hours",
          date: "2026-10-05",
          category: "研究札记 · EdgeBench",
          title: "让 Agent 多做十小时，究竟多做出了什么？",
          summary: "从轨迹诊断出发修复评测与续跑：严格区分 Stride 动作选择与真实分数转移，把控制面自身开销一并算进账本，并保留全部反例。",
          url: "https://loopx-project.github.io/loopx/blog/zh/edgebench-feedback-and-memory/"
        },
        {
          id: "post-long-horizon-rsi",
          date: "2026-10-02",
          category: "系统自举 · 设计观点",
          title: "通用长程能力，是 RSI 的先决条件",
          summary: "回顾用 LoopX 开发 LoopX 的四个月自举历史与 6,848 个非合并提交，说明单轮改进如何借助持久状态在下一轮工作中持续复利。",
          url: "https://loopx-project.github.io/loopx/blog/zh/long-horizon-rsi/"
        },
        {
          id: "post-freshness-incidents",
          date: "2026-09-26",
          category: "事故复盘 · 生产实录",
          title: "47 天 5 次新鲜度事故：一次 LoopX 事故复盘",
          summary: "一个跑在 LoopX 上的长程顾问 Agent 在所有健康信号全绿时 5 次基于过期或漏读信源作答——哪里坏了，以及如何用来源新鲜度合同根治隐患。",
          url: "https://loopx-project.github.io/loopx/blog/zh/five-freshness-incidents/"
        },
        {
          id: "post-agent-kanban",
          date: "2026-09-15",
          category: "多 Agent 协作 · 原生看板",
          title: "LoopX：长程 Agent 的原生 Kanban",
          summary: "用四张架构图讲透 Goal、Todo、Claim、Hard Lease 与人工门禁：为什么多 Agent 平级认领比脆弱的中心化 Leader 更稳健。",
          url: "https://loopx-project.github.io/loopx/blog/zh/agent-facing-kanban/"
        }
      ]
    },

    en: {
      eyebrow: "Engineering & Architecture Notes",
      title: "Field notes on building long-horizon agents",
      lead: " candid postmortems, runtime architecture deep dives, and empirical studies from building LoopX — covering state transactions, delta context delivery, OAR multiplexing, and four months of self-bootstrapping.",
      readLabel: "Read article",
      backHome: "← Back to Home",
      posts: [
        {
          id: "post-oar-integration",
          date: "2026-12-06",
          category: "Runtime Foundation · Architecture",
          title: "How LoopX Integrates OAR: Capabilities, Architectural Tradeoffs, and Workbench Convergence",
          summary: "Inside LoopX's shared multiplexed TypeScript Session Host, eight core engineering tradeoffs, and Workbench's shift from a three-hop bridge to direct Node multiplexing.",
          url: "https://loopx-project.github.io/loopx/blog/oar-integration-architecture/"
        },
        {
          id: "post-context-delivery",
          date: "2026-11-01",
          category: "Context Delivery · Byte Audit",
          title: "An Agent needs a way to look things up, too",
          summary: "Tracing eight 18-hour tasks across 213 wakes: how progressive essential views (32.5%), compaction-cycle deltas, and 3.0% stacked initial reads preserve exact facts without full replay.",
          url: "https://loopx-project.github.io/loopx/blog/context-delivery/"
        },
        {
          id: "post-ts-control-plane",
          date: "2026-10-16",
          category: "Control Plane · Engineering",
          title: "LoopX’s TypeScript Semantic Control Plane: Transactions, Task Semantics, and an Agent-Native CLI",
          summary: "Unifying state transactions, a shared AuthorityStore, zero-Any vocabularies, and composable resume, monitor, replan, and peer-handoff primitives in one semantic kernel.",
          url: "https://loopx-project.github.io/loopx/blog/typescript-control-plane-refactor/"
        },
        {
          id: "post-agentic-software",
          date: "2026-10-14",
          category: "Agentic Software · Paradigm",
          title: "Agentic Software: Infrastructure for Long-Horizon Development",
          summary: "Why single-turn code generation is no longer the bottleneck — and what infrastructure is needed to carry goals, evidence, and human feedback into verifiable delivery.",
          url: "https://loopx-project.github.io/loopx/blog/semantic-software-development/"
        },
        {
          id: "post-ten-more-hours",
          date: "2026-10-05",
          category: "Research Notes · EdgeBench",
          title: "What does an agent achieve with ten more hours?",
          summary: "From trace diagnosis to trustworthy long-horizon evaluation: separating Stride action choices from scored transitions, accounting for control-plane cost, and retaining counterexamples.",
          url: "https://loopx-project.github.io/loopx/blog/edgebench-feedback-and-memory/"
        },
        {
          id: "post-long-horizon-rsi",
          date: "2026-10-02",
          category: "Self-Bootstrapping · Design",
          title: "General long-horizon capability is a prerequisite for RSI",
          summary: "Four months of building LoopX with LoopX across 6,848 non-merge commits — showing how durable state lets system improvements compound across rounds.",
          url: "https://loopx-project.github.io/loopx/blog/long-horizon-rsi/"
        },
        {
          id: "post-freshness-incidents",
          date: "2026-09-26",
          category: "Postmortem · Production Ops",
          title: "Five freshness incidents in 47 days: a LoopX postmortem",
          summary: "Our own advisory agent answered from stale, partial, or unread sources five times while every health check stayed green — what broke and the provenance contract that fixed it.",
          url: "https://loopx-project.github.io/loopx/blog/five-freshness-incidents/"
        },
        {
          id: "post-agent-kanban",
          date: "2026-09-15",
          category: "Multi-Agent · Native Kanban",
          title: "LoopX: Native Kanban for long-running agents",
          summary: "Four diagrams explaining Goals, Todos, claims, hard leases, and human gates — and why peer ownership over shared authority beats a fragile central leader agent.",
          url: "https://loopx-project.github.io/loopx/blog/agent-facing-kanban/"
        }
      ]
    }
  };

  window.LOOPX_BLOG.en.lead = window.LOOPX_BLOG.en.lead.trim();
})();
