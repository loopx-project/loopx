/**
 * LoopX Official Website — Voices from X (`voices.js`)
 *
 * Authentic public community posts about LoopX on X (x.com), quoted verbatim as written
 * (collected 2026-12-31; long essays are trimmed cleanly with `…` while preserving
 * verbatim text). Profile avatars are cached locally in `./assets/avatars/<handle>.jpg`
 * for offline/local reliability without hotlink or CORS issues.
 *
 * Schema (modeled after https://quiet.md/voices/voices.js):
 *   `window.LOOPX_VOICES` is an Array<VoiceItem> (also exposes non-enumerable `.items`
 *   alias pointing to the same array for convenience), where each VoiceItem is:
 *   {
 *     name:   string,               // Author display name on X
 *     handle: string,               // X handle without leading "@"
 *     avatar: string,               // Local circular avatar path: "./assets/avatars/<handle>.jpg"
 *     url:    string,               // Direct X post URL: "https://x.com/<handle>/status/<id>"
 *     text:   string,               // Verbatim post text (render via textContent, white-space: pre-line)
 *     lang:   "zh" | "en",          // Post language tag for card `lang` attribute
 *     date:   string                // ISO date "YYYY-MM-DD"
 *   }
 */
"use strict";

(function () {
  const voices = [
    {
      name: "Nova",
      handle: "yang_unplugged",
      avatar: "./assets/avatars/yang_unplugged.jpg",
      url: "https://x.com/yang_unplugged/status/2138562080852860996",
      text: "长程主动的想法是我在体验完 @huangruiteng 的开源项目LoopX后深刻领悟到的，感兴趣的朋友可以试下LoopX。\n\n当Agent可以长程地、7*24小时地为我们服务，我们可以许愿的事情会比现在多上 100 倍。\n\n我们会真正从「许愿式编程」，走进「许愿式生活」。",
      lang: "zh",
      date: "2026-12-31"
    },
    {
      name: "Zheng Cai",
      handle: "zigzagcai",
      avatar: "./assets/avatars/zigzagcai.jpg",
      url: "https://x.com/zigzagcai/status/2109952174822408443",
      text: "I built agent-driven framework with LoopX as workflow engine to automatically optimize inference performance on vLLM. As a case, automatically discovered sequence parallelism for sparse indexer in GLM-5.3-Flash, resulting in 32.6% throughput increase under 1M long context length.",
      lang: "en",
      date: "2026-10-13"
    },
    {
      name: "Tommy Xiao",
      handle: "xds2000",
      avatar: "./assets/avatars/xds2000.jpg",
      url: "https://x.com/xds2000/status/2121959932534899018",
      text: "loopx是我最喜欢的一个开源项目，是你制作长程agent的最佳harness，啥都能做。安装就开启",
      lang: "zh",
      date: "2026-11-15"
    },
    {
      name: "HsiangHui",
      handle: "hsianghui",
      avatar: "./assets/avatars/hsianghui.jpg",
      url: "https://x.com/hsianghui/status/2131062206439809150",
      text: "LoopX is a control plane for long-running agent work. One goal in; it keeps todos, replanning and human sign-off in durable state, so a run survives restarts and prompt compaction. Works with Codex, Claude Code or DeepSeek Harness. Apache-2.0.",
      lang: "en",
      date: "2026-12-11"
    },
    {
      name: "Otter",
      handle: "otterpal24",
      avatar: "./assets/avatars/otterpal24.jpg",
      url: "https://x.com/otterpal24/status/2115021682998190200",
      text: "长任务 goal 一定要用 /loopx skill\n光有记忆是不行的，少了很多纠偏。",
      lang: "zh",
      date: "2026-10-27"
    },
    {
      name: "Lemomo",
      handle: "lemomo_ai",
      avatar: "./assets/avatars/lemomo_ai.jpg",
      url: "https://x.com/lemomo_ai/status/2124174149593784512",
      text: "LoopX 能力越来越强了，花了 62 天，LoopX 底层彻底重构了。以前跑长任务总提心吊胆，新版本提高了稳定性！\n\n不怕断：中途崩了能接着做，不用推倒重来；每一步都有留痕，随时能翻账。\n\n极度省钱：重新读上下文的开销直接砍到了原来的 3%…",
      lang: "zh",
      date: "2026-11-22"
    },
    {
      name: "Justin Ian",
      handle: "JustinIan52763",
      avatar: "./assets/avatars/JustinIan52763.jpg",
      url: "https://x.com/JustinIan52763/status/2138549334237163775",
      text: "看看LoopX呢？大家可以去测测，我觉得VerifyTree的设计是神来之笔",
      lang: "zh",
      date: "2026-12-31"
    },
    {
      name: "meow",
      handle: "meow2149",
      avatar: "./assets/avatars/meow2149.jpg",
      url: "https://x.com/meow2149/status/2129212433227272247",
      text: "分享一个面向 Always-on Agent 的开源项目 LoopX\n\n最近体验了不少多 Agent 协作工具，其中一个比较麻烦的地方是不同 Agent 的上下文相互独立，切换会话或交接任务时，往往需要重新同步需求、进度和决策\n\nLoopX 的解决思路是在现有 Agent Harness 之外建立一个独立的控制层（Control Plane），由 Codex、Claude Code、OpenCode、Pi 等工具负责具体执行，LoopX 则负责维护任务状态和协调后续工作…",
      lang: "zh",
      date: "2026-12-05"
    },
    {
      name: "Chasen",
      handle: "chasen_liao",
      avatar: "./assets/avatars/chasen_liao.jpg",
      url: "https://x.com/chasen_liao/status/2084098014407426242",
      text: "220 小时不漂移这个数字挺有意思的，因为大多数 Agent 框架测试的时候都是几十步的短任务，根本不会遇到长程状态积累的问题。LoopX 把「状态内核」做成单独一层，思路和 Kubernetes 把调度从业务逻辑里分离出来有点像",
      lang: "zh",
      date: "2026-08-03"
    },
    {
      name: "Big Bull",
      handle: "BIGBULLapp",
      avatar: "./assets/avatars/BIGBULLapp.jpg",
      url: "https://x.com/BIGBULLapp/status/2115957715000553714",
      text: "Long-running agent work has a memory problem that nobody wants to own: the goal lives in one session, the decisions live in a chat log, and the evidence that anything was actually done lives nowhere.\n\nLoopX is a local-first control plane for that mess.\n\nIt keeps goals, decisions, ownership and evidence durable across sessions and across runtimes, so you can point Codex, Claude Code or DeepSeek Harness at the same working state instead of re-explaining the project every morning…",
      lang: "en",
      date: "2026-10-30"
    },
    {
      name: "Karim",
      handle: "babykswanson",
      avatar: "./assets/avatars/babykswanson.jpg",
      url: "https://x.com/babykswanson/status/2125408601292390551",
      text: "I only noticed LoopX recently because of (thanks to) the recent T3 Code drama.\n\nThe algorithm has started showing me more content from brilliant Chinese creators, which I am extremely happy about. I wish to connect more with that pocket of the X universe.\n\nCheckout LoopX, strong project!",
      lang: "en",
      date: "2026-11-25"
    }
  ];

  Object.defineProperty(voices, "items", { value: voices, enumerable: false });
  window.LOOPX_VOICES = voices;
})();
