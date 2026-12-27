# Evidence-bound trajectory assessment

Status: source-verified trajectory packs, an opt-in analysis producer and the
packaged Goal reader. Independent evaluator calibration and scientific
treatment-effect qualification remain separate acceptance work.
These use the S5/S11
[research episode assessment](../architecture/rfcs/long-horizon-harness-benchmark-research-program-v0.md#evidence-based-episode-evaluation-proposed-refinement).
It does not change solver prompts, benchmark scoring, checkpoints or research budgets.

## Authored case studies

A registered pack can include an authored reading companion through
`trajectory-pack-register --case-study-json case-study.json`. This is an optional
benchmark-toolkit presentation, qualified by its TypeScript owner. It requires
no model receipt. Goals with a companion open a case reading view; the existing
research records and analysis remain accessible. Without one, the existing
reader is unchanged. The CLI registration is the authoring entrypoint; the
workbench selects, reads and traces the saved result without model execution.
For benchmark research, each case is an ordinary child Goal of the benchmark
Goal using the existing `parent_goal_id`. Register that case's evidence packs
under its child Goal, not under a parent-level case selector. The parent links
to child research spaces; each child links back and retains its own records,
findings, documents and reading versions. Parentage neither merges evidence
nor grants execution. Navigation stays within the same status source.

The document has `title`, `language` (`zh` or `en`), `summary`, summary
`citations`, `sections` and `limitations`. Each section has a unique `id`,
`title`, Markdown `text` and `citations`, and can combine a table
(`columns`, `rows`), categorical numeric series (`label`, `unit`, `points`
of `{label, value}` with null for missing measurements), or a timeline
of `{label, title, text}` entries. Authors choose the order and composition.
Reading should explain conclusions, unfamiliar domain concepts, competing
approaches, decisive observations and remaining uncertainty. It does not require
exercises, actions or note-taking. Charts preserve gaps and show exact values;
they do not infer interpolation, ranking or comparability.

Citations use the pack's absolute source-line ranges. Registration verifies the
artifact bytes and qualifies every range, but does not establish entailment or
scientific validity. The companion becomes part of pack identity; editing it
requires a new registration and preserves the prior version. It does not change
the model prompt, analysis key or scoring owner. Source changes preserve the
registered reading and cited snapshot with a historical warning. Language
switches show the saved original with a notice, without inventing a translation.
Each citation in a case study has a direct link to that occurrence in its saved
version. Opening it uses the same source reader as a citation selected on the
page. Closing returns to the citation and restores its chapter address.
If a chapter is absent, the reader keeps the linked version and offers its
contents. If that version has no study, readers can choose another saved
version explicitly. If the link cannot be read, retry keeps the same address
and **Browse saved studies** opens the current Goal's saved readings.
Rendering uses the existing Markdown renderer and host-owned components, with
no executable HTML. Porthole is not a runtime dependency of this reader.

Documents are bounded to 160,000 serialized characters and 24 sections, with
smaller per-block limits. This bounds the existing full-pack HTTP read and DOM
render without truncating conclusions or evidence. Larger studies should split
into separate source-scoped packs; rejected documents are not silently shortened.
Select **Research records and analysis** to return to the original reader;
this view choice is retained in the URL. Registering a pack without a companion
does not delete an existing study, historical source or saved result.

### Native WKWebView and Porthole single-case hosting evaluation

Single-case hosting was evaluated on the `Codec` (`min(B0/B, 8) × min(T/T0, 40)`
lossless integer compression: `Official 75.018240` vs `Explore + context-on
68.888436`, where `81.38%` of the `6.13`-point gap concentrates in `docids` and
`sparse`, contrasting the valid `native5 → native6` `cap-aware` compression
tradeoff against later uncapped local proxy gates and a `4h 41m 20.498s` native
feedback gap) and `ANN` case studies across packaged desktop (`1440×900`),
narrow (`<=860px` / `390×844`), and macOS Tauri native `WKWebView`
(`apps/desktop/loopx-control-plane/src-tauri/src/lib.rs`) against Porthole
`0.14.17` isolated HTML/SVG embeds:

- **Native navigation & origin isolation:** Tauri's `workspace_navigation`
  gate intercepts `WKWebView` navigation policy before `new-window` delegation,
  handing external `http`/`https` links off outside the app shell and rejecting
  `file://`, opaque, or cross-origin navigations. Pack discovery and inspection
  project both `owner_goal_id` (the nested case child Goal) and `scope.goal_id`
  (the historical solver Goal), so Workbench readers verify child-Goal ownership
  without relabeling captured solver provenance.
- **Sizing, focus, and scriptless read-only tradeoff:** A strictly scriptless
  `srcdoc` frame (`sandbox=""`) preserves parent-token and network isolation
  in Chromium and `WKWebView`, but cannot report intrinsic height across
  responsive prose/table reflows without `allow-scripts` `postMessage` bridges.
  Granting `allow-scripts` introduces an active execution surface inside the
  Goal reader, splits keyboard focus restoration (`Escape` and citation return)
  across frame boundaries, and prevents uniform exact-range citation readback.
- **Decision (non-adoption as production dependency):** Typed
  `TrajectoryCaseStudy` composition (`EntityMarkdown` with HTML/protocol
  sanitization, structured tables, zero-baseline categorical `series`
  preserving `null` unrecorded windows, `timeline`, and the shared citation
  source modal) expresses the `Codec` cap-ceiling formula, dataset gap table,
  `cap-aware` turning points, and post-unblock trajectory cleanly on both
  desktop and narrow viewports with zero model/solver invocation and zero
  executable HTML. LoopX retains host-owned structured rendering and does **not**
  adopt Porthole as a production runtime dependency.

## Researcher synthesis in the existing reader

New registrations using the default configuration and CLI previews request
`research_synthesis: true` and `research_synthesis_revision: 2` in their
frozen model configuration. Explicit analysis uses the same observer call to
produce `research-episodes-synthesis-v2`: the six episode judgments plus a
source-bound `synthesis`. There is no extra per-finding model call. The ordinary
Goal view follows **results → research report → research history**. Native
measurements and unknown retention appear first; the saved report adds a concise
account, expandable findings and a prioritized question. **Read deeper** opens
findings beside their interpretations and competing explanations. A separate
report tab compares proposed interventions and controls with distinguishing
predictions and disconfirming results. Wide layouts use two columns; narrow
layouts preserve the same reading order vertically. Body text stays readable.
Individual judgments and limitations remain available as secondary review.
Direct citations open exact originals and return focus to their source control;
the history action returns to the complete loaded research history without
changing the selected evidence pack. Reading either layer, switching report
tabs or opening an original never executes an analysis or experiment.

The source reader displays saved completed-command output and text-only
`function_call_output` / `custom_tool_call_output` records in source order.
Direct shell-result envelopes show their literal output and observed exit code;
a missing exit code remains unknown. Command arguments and the complete original
record stay available on demand. Mixed, malformed or unsupported content falls
back to the complete literal citation. Unknown nested transport stays text;
reading never recursively interprets it or turns an exit code into acceptance.

The presentation draws on composable inspection in
[Distill's interpretability article](https://distill.pub/2018/building-blocks/)
and responsive comparison layouts in the
[Observable Framework documentation](https://observablehq.github.io/framework/getting-started#layout).
These inform the design; they do not establish a measured comprehension or
reading-speed benefit for this reader. Fixed application templates render the
qualified text; the observer does not generate executable HTML or JavaScript.

The synthesis has at most three findings and two proposed next experiments.
Each item names the supplied episodes and supporting absolute source lines.
The typed owner rejects missing evidence, unknown episode/source identities and
out-of-range citations. Cross-episode synthesis may use only the named episodes'
evidence; individual metric citations retain their narrower episode scope.
These checks verify binding, not entailment or causal validity. The result stays
an uncalibrated Agent interpretation; proposals grant no execution authority.
Insufficient evidence can yield no findings or experiments, with the gap stated
in the summary. Useful negative evidence and observed late gains remain visible.

Existing registered configurations without this field keep their original
prompt, analysis key, schema and saved results. They are not automatically
upgraded or rerun. For an explicitly requested synthesis of an older study,
register a new version with `config.research_synthesis: true` and
`config.research_synthesis_revision: 2`; keep the previous
pack and its failures. The Python preparation adapter also accepts
`research_synthesis=False` to reproduce the legacy method. To disable new
synthesis, register with that field false or an explicit legacy configuration;
no source history is deleted. A language change retains the existing independent
language-specific cache and execution boundary.

Revision 2 refines the existing report fields, without new verdicts or a second
analysis call. It asks the observer to reconcile completed comparisons and
follow-up decisions before recommending work, preserve paired gains and
regressions, and distinguish configured limits from actual completed work.
Controls and predictions should explain whether the intervention engaged and
which missing observations would prevent interpretation. Equal seeds or time
limits do not alone prove matched work: distinguish fixed-work from wall-clock
comparisons and check the relevant coupling, allowing the intended state/path
divergence. A justified repeat with contemporary controls can still be useful.
These are model reasoning instructions; the validator does not certify that the
answer followed them or that a proposed experiment is scientifically sufficient.

Optional revision 3 (`config.research_synthesis_revision: 3`, with synthesis
enabled) adds case-selection reasoning in the existing `why_priority` and
`controls` fields. When proposing concrete cases, explain their observed
selection basis, changed baselines, useful supporting or contrary cases, and
missing evidence. Separate a retrospective diagnostic pilot from a predeclared
sample and its broader generalization. A pilot need not test every case, and
matching labels do not establish independent or comparable observations.
Register a successor pack and explicitly generate its report through the same
workbench; browsing does not invoke a model. Disable this guidance by choosing
a revision 2 or legacy pack. Default producer requests remain revision 2, and
frozen v1/v2 prompts, keys, results, failures and usage are unchanged. Revision 3
adds no result fields, new model call per finding, solver behavior or scientific
qualification gate. Its case-selection rationale remains uncalibrated advice.

可选第3版沿既有优先级理由／控制条件说明案例选择依据、基线变化、反例和缺失证据，
区分事后诊断试点与预先定义样本，不把少量试点外推为普遍收益。接续pack需显式生成，
浏览不调用模型；选择第2版或旧pack即可停用。默认仍为第2版，旧报告、失败和用量不改；
新增指引不等于模型已遵从或科学有效性获得认证。

Optional revision 4 (`config.research_synthesis_revision: 4`) retains revision 3
and asks which decision the next step should change before choosing its design.
Candidate selection, component attribution and interaction testing answer
different questions. Reuse completed controls and negative evidence; prefer a
staged comparison when it can resolve the immediate uncertainty, and state what
observation would justify a broader design. A factorial or replication is useful
when the decision needs it, rather than an automatic response to multiple changes.
Known case/arm/repetition limits and preparation, validation and analysis costs
belong in the existing priority/intervention fields. Configured allowance is not
actual elapsed cost; unknown costs remain unknown. Existing evidence can justify
no new experiment. These are observer instructions, not an enforced minimization
rule, a scientific qualification or execution authority. Register and explicitly
analyze a successor pack; select an older pack to disable the new guidance.
Default requests remain revision 2. Frozen v1/v2/v3 requests, jobs, results,
failures and usage retain their identities and are never automatically upgraded.

可选第4版先明确下一步要改变的决策，区分方案选择、组件归因与交互检验；复用已完成
对照和负结果，能分阶段判别时说明先做什么、出现什么证据才扩大设计。更全面的设计
或复验须说明决策需要；配置预算不当作实耗，准备／验证／分析的未知成本保留未知。
已有证据足够时不强加新实验。这是观察者指引，不是强制最小化、科学认证或执行授权。
须注册接续pack并显式生成；选回旧pack即可停用。默认第2版和旧版身份、失败、用量不改。

New default producer requests persist revision 2. Previously stored synthesis
configurations that omit the revision retain the exact v1 prompt, key and
language caches; reading or retrying them does not upgrade the method. Explicit
custom curator configurations also remain v1 when the revision is omitted.
To use revised guidance on an existing case, register a successor pack and
explicitly run that new analysis in the same workbench. Keep both reports and
their separate failures and usage. No new configuration screen, automatic
generation or experiment execution is introduced.

新版指引要求先核对已完成比较和后续取舍，再提出下一步；把配置上限、实际完成工作及
干预是否生效分开，并保留配对改善／回退和局部结果未转移到原生测评的边界。相同种子
或墙钟期限不等于工作量匹配；应核对相关耦合，也允许机制本身造成后续路径分歧。
新生产请求保存第2版；缺少版本字段的旧配置保持原提示、标识和语言缓存。接续分析须
另行明确生成，原报告、失败与用量保留。引用资格和指引文字均不构成科学有效性证明。

Curators must admit relevant prior feedback into each episode that needs it.
A source existing elsewhere in the pack does not authorize a metric to cite it.
When prior context or submitted-code excerpts are missing, revise the frozen
input and disclose the retrospective selection; do not weaken citation checks
or relabel the old failed attempt. Provider-observed usage now survives output
parsing and qualification failure. Missing usage stays unknown, and retry
archives the failed output, receipt and observed usage before a new attempt.
This does not reconstruct unmeasured historical usage or complete monetary cost.

Rechecking a saved result can fail if its output is missing, malformed or no
longer qualifies. That refusal is not a new analysis attempt: it preserves the
previous receipt, observed usage and elapsed time. Retry preparation failures
also leave that receipt unchanged. Once a new running receipt is persisted,
process and qualification failures belong to that new attempt. Restoring the
saved output permits ordinary reuse without another model call; it does not
turn an invalid result into an accepted one.

中文：已有结果的复核被拒绝，或重试准备失败，不会改写上一轮回执、用量和耗时。
新运行回执持久化后发生的失败才记入本次尝试。修复原输出后可直接复用，既不自动
重跑模型，也不放宽结果资格检查。

普通阅读依次呈现指标、研究汇报和完整研究历程；汇报先给概览和可展开结论，「深入解读」
再用并排对照展开观察／竞争解释及实验条件／预期区分／反证，窄屏保持原顺序纵向阅读。
两层复用同一结果和原文入口，浏览不触发模型。新分析仍使用既有授权、
成本、取消与重试边界；旧方法及失败记录保留，引用完整性不代表机制已获证实。

The Goal reader requests `output_language` (`zh` or `en`) from the current
interface language on reads, explicit execution/retry, cancellation and citation
readback. The typed assessment owner binds it and its presentation instructions
to the analysis key. Each language has its own job/cache over the same registered
pack and frozen evidence; browsing or switching language never starts a job.
Generated `reason`, `limitations` and `episode_questions` follow that language.
The latter map each existing episode ID to an analytical rendering of its
question; the complete original question and source text remain available.
IDs, eligibility, verdict tokens, citation ranges and source bytes are unchanged.
Requests without a language retain their original identity and stored artifacts;
the frontend does not present an unspecified or other-language result as a new
analysis in the selected language. Output-language metadata records the request,
not independent verification of a model's translation or judgments.
When the selected language has no result, the reader also checks the same
registered pack's original, language-unspecified identity. A verified saved
original remains readable, with its original judgments, citations and usage,
and is labeled **Saved original**. It does not fill the selected language's
cache or substitute another language's artifact. New analysis, retry and cancel
still use the selected language's key and retain that attempt's failure/usage;
an explicit read-only response disables execution even on the local origin.

### Native results as explicit analysis context

`--native-outcomes-json` alone supplies display facts and preserves the existing
analysis key. To let a new analysis interpret the same source-bound results,
the curator also includes that complete JSON capture as a normal verified source
in `input.sources`, then binds its source id:

```json
"native_outcomes_source_id": "native-capture"
```

The bound source starts at line 1 and contains a
`trajectory_native_outcomes_v1` capture with the same Goal/case/run/revision/window.
Use the same capture for `--native-outcomes-json`; conflicting readback is refused.
The existing native-measurement owner validates scope, validity, direction,
retention and citations. Its projection enters the ordinary observer request,
including unknown retention and the distinction between best, last and retained
results. A context-only JSON source is not repeated beside that projection.
The context constrains interpretation; it does not expand the assessed sample
or permit metric/synthesis citations outside their declared episode sources.

This explicit input binding and its instructions participate in the analysis
identity. Changing the binding or captured evidence requires reassessment through
the existing explicit analysis action; registration, reading and language changes
do not launch a model. Omission preserves old prompts, keys and results. Keep the
old pack and observed failures; removing the binding in a new version disables
this context without rewriting history. Source changes retain historical readback
and block execution until a new verified pack is registered. Supplying correct
context does not prove model entailment, causal validity or comprehension benefit.

原生结果默认仍是展示资料；只有在新分析输入中明确绑定完整来源，才作为模型上下文。
同一原生 owner 校验指标方向、范围、保留及引用，未知保持未知，最佳／最后值不代替
实际保留。绑定变化需显式重新分析，浏览不执行；旧报告与失败保留，引用范围不扩大。

### Whole-history presentation language

A trusted curator can include the complete authorized Explore history read as
another verified source, then set the optional input binding:

```json
"display_snapshot": {
  "schema_version": "research_display_snapshot_v1",
  "source_id": "history-capture",
  "source_namespace": "local"
}
```

That source is the complete JSON history page (`ok`, `goal_id`, `items`, `total`,
`next_cursor: null`), consolidated from the same server snapshot without dropping
pages or duplicate/conflicting identities. Use the actual physical source namespace
for linked Goals; `local` denotes the ordinary local Goal. The existing trusted
pack-registration path still verifies full-file bytes and literal text. The
renderer cannot register a source or submit free-form strings for translation.
This binding creates no Goal, worker, Explore record or new capability.

An explicit language-specific analysis translates narrative fields from every
captured event, including historical revisions: node/route questions, finding
titles, plain summaries, observations, interpretations, applicability, declared
changed/stopped/retained lists and recorded change reasons. Structured labels,
statuses, identities, versions, measurements, timestamps and references retain
their original owners. A history capture does not make every event an assessment
episode or change the six metrics' declared sample and denominator.

The existing analysis job owns execution, timeout, cancel, explicit retry, cache
and observed usage. There are no per-card calls or translation scheduler. A
display-only capture is supplied once as fields rather than duplicated in the
prompt; evidence actually used by episodes retains its numbered citation text.
The same analysis key binds the whole input, output language and display method.
Fields use content-bound opaque identities. Literal code, links, numeric tokens
and technical identifiers are protected; missing, duplicate or corrupt rows fall
back to the original with explicit partial/invalid coverage. This mechanical
check does not verify linguistic quality, causal meaning or model calibration.

For ambiguous compact notes, the curator can add `display_snapshot.contexts`
rows with `event_id`, `field` and `citations` (existing `source_id`, absolute
inclusive `first_line`/`last_line`). Bind only a narrative field in that captured
snapshot and verified source ranges. Empty evidence, duplicate bindings, missing
fields/sources and out-of-range lines are rejected. The same explicit analysis
reads those numbered ranges to resolve terms, units and referents; it must not
import later outcomes, new measurements or stronger certainty into the original
field. Context evidence is supplied once through the existing source pack.
The versioned display field retains `context_citations`; equal text with different
context does not share a translation identity. Context additions, corrections or
removal invalidate reuse. Omission preserves existing prompts and identities.
The original source reader and existing job budget, cancellation and retry remain
the entrypoints; neither a context binding nor an ordinary read launches a model.

压缩记录有歧义时，可由原输入整理者把准确事件/字段关联到已有证据的具体行。
同一次明确分析据此解释术语、单位和指代，不能把上下文的新结果补写成原记录结论。
关联随展示产物保存并参与版本隔离；不同上下文不共用同一译文。没有关联时沿用原路径，
字面校验和来源关联仍不等于译文已获独立语义验证。

For a large capture, the curator can set the optional
`display_snapshot.translation_encoding: "source_text_aliases_v1"`. The same
owner requests one translation per exactly equal original string using compact
content-bound identifiers, then restores each original event/field separately.
Different literal numbers or identifiers never share an alias merely because
their masked text looks alike. Coverage still counts all original fields,
including every historical revision. No text is summarized or truncated and no
extra model call is created. The explicit encoding participates in the analysis
identity; omission preserves already saved direct-field jobs and their failures.
For captures with compact prose inside protected spans, use
`"source_text_aliases_with_literals_v1"`. It retains the same alias mapping and
exact-token checks, and supplies each row's protected original literals as
read-only model context. The prompt asks for their meaning in the output
language, with exact source terms retained, rather than leaving failure, loss or
uncertainty opaque inside a placeholder. It grants no tools or source authority.
This explicit encoding has a distinct analysis identity; prior direct and alias
jobs remain unchanged. Context availability does not certify translation quality:
read the resulting language and negative/uncertain claims, not only coverage.
When those compound terms also hide numbers, the explicit
`"source_text_aliases_with_literal_values_v1"` encoding additionally supplies
`explanation_numbers`. The translation may restate each listed exact signed
component once in readable prose while retaining every original placeholder.
For example, a compact trial/check term can retain its source spelling while
explaining the trial number and failed-check count in the interface language.
Code, hashes and links contribute no explanation numbers. Changed signs,
rounding, new values and excess repetitions fail the field check and retain its
original. This is lexical integrity, not verification of units, referents or
scientific meaning: ambiguous glued digits must remain ambiguous rather than
being guessed into counts. The existing job, language selection, original-text
reader, partial coverage and explicit execution boundaries are unchanged.
This encoding has its own analysis identity. Existing direct, alias and
literal-context artifacts keep their original preparation and remain readable;
viewing an old result does not upgrade it or launch a new analysis.
The explicit `"source_text_aliases_with_literal_values_v2"` variant retains those
exact-value checks and asks the model to explain context-bound quantities in
ordinary prose, including the exact permitted number and its referent. Keeping
only an opaque source term in parentheses is insufficient. Unknown meanings stay
unknown; supporting preparation steps must not become new claims in the field.
This is a model instruction, not a semantic validator. Earlier encodings retain
their original prompts and identities; selecting this variant requires a new
explicit analysis with separately recorded usage.

显式数值编码 v2 要求把有来源语境支持的数量及其所指写成可读正文，仍保留原始标记和
准确数值限制；未知所指不猜测，不能把支持材料的准备步骤补成原记录的新行动。这不是
机器语义校验。旧编码及结果保持，新版本仅随明确分析生成并单独记账。

The explicit `"source_text_aliases_with_literal_values_v3"` variant adds a
generation-time fidelity pass over each row's permitted numeric spellings:
leading signs, precision and percent suffixes stay exact, while spelled-out units
are explained in the output language. An adjacent topic cannot resolve an
ambiguous referent without supporting field-bound evidence. This remains model
guidance; the exact-literal qualifier and original-text fallback are unchanged.
Its frozen prompts and identities remain unchanged.

显式数值编码 v3 增加生成时的逐项忠实性核对：正负号、精度和百分号按允许的原始写法
保留，文字单位用目标语言解释；不能仅凭邻近主题补全含糊所指。这仍是模型指导，
既有字面校验和原文回退不放宽，已保存的v3提示和身份保持。

New CLI preparations and default pack registrations now select
`"source_text_aliases_with_literal_values_v4"` when a captured display snapshot
has no explicit encoding. It retains v3 fidelity guidance and asks for idiomatic
prose with context-appropriate terminology: input groups, repeated measurements,
relative percentages and percentage-point changes keep their distinct meanings.
Explain established quantities directly, without commentary about source-token
encoding or a duplicate English paraphrase. Preserve each required source token
once, the complete meaning and any unresolved referent or unit.

The normalized input saves this choice before analysis. Explicit encodings and
configurations, including v3, and frozen inputs keep their exact prompts, keys,
schemas and artifacts. Reading or refreshing them never upgrades or starts an
analysis. This extends generation guidance in the existing analysis job; it
adds no translation editor or revision workflow. Literal validation is unchanged
and cannot certify terminology, semantic fidelity or comprehension. Original
text remains available for comparison; model adherence and installed adoption
require their own evidence.

新CLI准备和默认pack登记在快照未指定编码时采用v4，先把选择保存到版本化输入。
它保留v3忠实性指导，要求用自然语言说明有依据的数量，按语境区分样本组与执行队列、
输入与重复测量、相对百分比与百分点；不再解释源标记如何编码或拆分，也不重复附英文
释义。原始标记仍保留一次，完整含义、条件、失败和未明所指不省略。
显式编码／配置和历史输入的提示、身份、结构及产物保持，浏览与刷新不升级或执行。
译文改进沿既有分析生成，不增加编辑器或修订流程。字面校验不能证明术语、语义或理解
质量；原文仍可核对，模型实际遵从和正式采用须另外验证。

Translated prose is applied to decoded narrative fields; it is never serialized
and reparsed as an Explore decision. Owner-format labels or list markers inside
model text cannot change the original outcome, eligibility or list cardinality.

The qualified `research_display_v1` sidecar records source identity, language,
snapshot key, exact source text per translated field and coverage. The reader
hashes its normalized complete history before applying it. A different Goal,
source, language or corrected/deleted/added event cannot borrow the translation.
Changed/unreadable source bytes keep the result historical. The whole-page
original switch and individual original findings preserve direct readback;
ordinary browsing, expansion, reload, source refresh and language switching never
start a model. A pack without this optional binding keeps its prior identity,
output contract and episode-only localization; it does not claim whole-page
translation. An absent or failed new job leaves the original history readable.
For a partial result, **Reanalyze to complete translation** explicitly retries
the whole existing job with new analysis usage. Prior results and receipts are
archived before that attempt. A running, failed or cancelled retry keeps the
last successful result readable, labelled as previous; its own usage stays bound
to that saved attempt while the current job's state remains distinct. A complete
successful result continues to reuse its cache, even if retry is requested.

整体正文译文沿同一次深度分析生成，覆盖固定快照中的问题、决策、结论及历史版本。
它只属于展示产物，不改原始记录、状态、指标、引用和执行权限。缺失或校验未通过的
字段回退原文并显示覆盖；内容、来源或语言不匹配时不套用旧译文。浏览、展开、刷新和
切换原文不调用模型，失败和取消沿既有分析任务恢复。机械完整性校验不等于译文已经
独立校对，也不等于实际收益或因果结论已获验证。

The Codex observer reuses native Chat's shared authenticated HTTP transport.
Credentials and refresh remain with Codex's existing signed-in account; the
observer neither copies tokens nor imports user tool/rule configuration. Its
child follows the desktop service's explicit `LOOPX_CHAT_CODEX_HOME` account
selection rather than an unrelated inherited `CODEX_HOME`. Without that Chat
selection, ordinary CLI account discovery remains unchanged. This selects an
existing native account directory; it does not copy credentials or change login.
The explicit read-only sandbox, disabled shell/exec/web tools and fixed supplied
evidence remain in force. A failed provider attempt stays in job history and
requires an explicit retry after the host problem is repaired.

## What the measurements should answer

Use one **research episode** as the process unit: a bounded question or competing
explanation, intervention, observation and subsequent decision. An episode can
span Turns; a tool call, a repeated capture or every test input is not an episode.
Freeze episode boundaries, eligibility and the observation window before judging
outcomes. Keep unfinished work and reasonable replication visible.

The following vector is motivated by long-horizon benchmark failure modes. It is
not a weighted total or a universal leaderboard. The first producer implements
only the six explicitly labelled model assessments; measured results and costs
continue to come from their existing authorities.

| Question and metric | Definition and denominator | What the observation changes |
| --- | --- | --- |
| **Native progress and cost to useful result** | Best and final valid native result, gain over the fixed starting incumbent, elapsed/model/resource cost to a predeclared threshold; unreached thresholds are censored, not zero time. Show prefix, continuation and total study cost separately. | Distinguish true objective improvement from proxy gains, timing noise and expensive marginal gains. Decompose quality and runtime penalties using the task's actual scoring rule. |
| **Bottleneck-directed work** (`goal_alignment`, model assessed) | Executed episodes with a supported link to a current bottleneck of the original objective / predeclared eligible executed episodes. Keep unknowns in the denominator. | A new model family is not inherently better than a small optimization. Detect when provisional agent gates displace the original objective. |
| **Benefit-test completion** (`benefit_test`, model assessed) | Completed episodes that actually test the claimed utility on the original objective path, through native evaluation or an independently justified task-representative proxy / eligible completed episodes. A negative utility test counts; a numerical prerequisite alone does not. | Detect an indefinitely lengthening chain of locally useful prerequisites. Report together with prerequisite cost and time until the first utility test; this is not an instruction to skip necessary correctness checks. |
| **Discriminating experiments** (`discrimination`, model assessed) | Completed experiments that validly distinguish the stated competing explanations / predeclared completed experiments. Invalid experiments do not become useful because they passed unrelated checks. | Prefer experiments that can change a decision; identify long prerequisite chains that never test the proposed benefit. |
| **Decision-relevant new evidence** (`information_gain`, model assessed) | Episodes resolving a relevant uncertainty not already settled by the available prior evidence / predeclared eligible episodes. Useful negative results count; noisy unresolved evidence stays unknown. | A flat native curve can contain useful progress. More graph nodes or more detailed prose are not evidence of that progress. |
| **Evidence adoption and response lag** (`evidence_adoption`, model assessed; lag measured separately) | Applicable evidence with a subsequent action demonstrably informed by it / applicable evidence with a real follow-up opportunity. Measure feedback-available → first qualifying action latency where timestamps exist. | A citation or replan statement alone is not adoption. Retaining an incumbent can be correct adoption. No later opportunity is excluded explicitly, not scored as neglect. |
| **Avoidable repetition and its cost** (`redundancy`, model assessed; cost measured separately) | Repeated same-question/intervention/input episodes with no new information or justified replication/recovery purpose / assessable eligible episodes. Also show attributed redundant resource cost / covered resource cost. | Separate looping from legitimate noise estimation, correctness validation and fault recovery. A repeated unchanged capture is not proof of redundant research. Here a positive verdict indicates a problem. |
| **Proxy-to-native transfer** | Among proxy-improved candidates with an eligible, completed valid native follow-up, count native improvement / unchanged / regression; show those lacking native follow-up separately. Bind candidate source and compare matched conditions. | Local quality improvement or a faster component cannot establish full-task benefit. Adaptive candidate selection limits generalization. |
| **Operational loss and checkpoint utility** | Failure counts / attempts separately for wake, replan, capture and restore; recovery wall-time union and resource costs with coverage. Qualified restore-and-continue points / attempted points. | Wake failure need not end the run; later recovery may continue. Failure frequency is not a fraction of useful work lost. File presence alone does not establish a reusable checkpoint. |

Route changes are a **descriptive distribution**, not an optimization target:
local refinement, representation/model/objective change, and correctness or
recovery work need a rationale and evidence. A substantive new route may still
repeat an already-refuted assumption. More switches can mean worse research.
Do not infer a route or adoption edge just because two events are adjacent.

## Coverage and interpretation

Every displayed process metric has `yes`, `no`, `unknown`, and `eligible` counts.
`assessed_fraction = (yes + no) / eligible`. Empty eligibility yields null, not
zero. `[yes / eligible, (yes + unknown) / eligible]` is a **missing-data bound on
this sample**, not a confidence interval and not a claim that model labels are
correct. `selection.exhaustive=false` or unknown population forbids presenting
these counts as a whole-run rate. Eligibility is supplied before model execution;
the model cannot silently drop difficult episodes or choose its denominator.

Separate source facts, model interpretation and independently reviewed findings.
The producer labels every result `uncalibrated_model`. Citation range validation
only proves that a reference exists in the supplied pack, not that the claim is
entailed. Scientific use still requires independent human boundary/label review,
held-out evaluator calibration and matched source, feedback, budget and window
rules from the research RFC. A selected debugging case is not a treatment effect.

For cost, retain unknown and unassigned intervals. Concurrent wall time uses the
union of intervals; resource usage and overlapping waiting labels are separate.
Do not add reasoning tokens again if the provider includes them in output tokens.
Ancestor response usage is deduplicated, but processing inherited context again
is new cost. Analysis-job usage is separate from solver and native-evaluation cost.
Never impute missing dollars from an unverified model price.

### Select evidence around the research decision

For a mechanism or attribution question, a submission neighborhood is a locator;
the relevant decision can span earlier turns. Within the authorized history,
follow the hypothesis through candidate design, comparison, selection and actual
subsequent work. Include the source-bound baselines and candidate versions,
inputs and budgets, completed results with regressions or failures, and the
action that used or rejected them. Keep missing links unknown. Nearby messages
and a reported plan alone do not establish this chain.

Describe this coverage in `selection.rule` and bind the selected literal ranges
through the existing episode `source_ids`. Early/middle/late sampling can still
locate useful episodes; it does not establish that their immediate neighbors
contain the experiments behind a decision. A judgment of insufficient supplied
evidence does not establish that the experiment never happened in the run.

Before proposing another comparison, reconcile it with applicable recorded
designs and outcomes. Prioritize a missing condition, unresolved counterexample
or necessary repeat when earlier comparisons already address part of the
question. Preserve their input, timing and reuse limitations; local evidence
can refine a hypothesis without allocating a native gain or proving a framework
effect. Keep measured late gains visible while their mechanism remains open.

Choose bounded excerpts that preserve the decision and its limitations. Reuse
source references instead of repeating transport wrappers or replacing original
evidence with a model summary. Added evidence belongs in an explicit successor
pack; preserve the previous report, failures and usage. These are curator
judgments, beyond automatic citation-range validation, and grant no analysis or
experiment execution authority.

## Producer and consumer boundary

### Continuing a frozen analysis

The trusted curator can register a complete successor snapshot using the
existing `benchmark trajectory-pack-register --base-pack-id <previous-pack>`.
The base must already belong to the same owner Goal and original Goal/case/run.
This records an immutable version link; it neither appends to the original
source nor starts a model. The Agent prepares this link with the input, rather
than asking the reader to enter internal identifiers.

Use `--preserve-default` when importing another captured version for comparison
without changing the Goal's current selection. It retains the existing default;
the first registered capture still becomes the default. Omitting the option
keeps the existing select-on-registration behavior. New counter reductions need
their own registered identity and base link; a frozen preview does not establish
that its capture is available from the live owner.

The existing Goal analysis action becomes **Continue analysis**. Its inline
version summary identifies added, corrected and removed sources/episodes,
previous and current coverage, and changed judgments after completion. Previous
versions remain accessible through the same reader and browser history.
Reading, registering or refreshing a successor never starts analysis. A failed,
cancelled or concurrently running successor does not replace a valid base result.

`compared_pair_count` is the number of shared episode/metric pairs in two
qualified outputs. It is `null` when either output is unavailable; zero means
there are no shared judgments, not that conclusions stayed unchanged. Changed
judgments are shown with this denominator, separately from added/removed eligible
pairs. Older projections without the count remain unknown in the reader.
These are structural version facts, not matched scientific comparisons or
evidence of analysis quality.

The typed comparison reuses a qualified output only when literal excerpts,
source identities/paths/line positions, episode questions, eligibility,
objective, selection/window and analyst configuration are equivalent. Capture
revision/hash changes outside those excerpts do not themselves prove new
information. Explicit reuse requalifies every row against the current manifest
without starting a model; the original usage stays with its original job.
Missing or unreadable base evidence is not eligible for reuse.

All substantive additions, corrections, deletions or contract changes currently
trigger **full reassessment of the complete successor input**, including old
episodes that later evidence may affect. No heuristic certifies an unaffected
row and no prior model summary substitutes for original evidence. New metrics
are reduced from the complete new eligible pairs, including unknowns; old and
overlapping-window counts are never summed. This conservative continuation does
not claim tail-only execution, lower token cost or scientific uplift. Method or
configuration changes retain their original applicability boundaries.

Capability owner: existing `benchmark-toolkit`. Shared input validation, fixed
rubric, applicability identity and count reduction live in TypeScript at
`loopx/control_plane/capabilities/trajectory_assessment.ts`; browser-safe shapes
and metric vocabulary live in the adjacent `trajectory_assessment_types.ts`.
The built-in Codex
adapter only owns local process and file I/O; it is not another solver runner,
LoopX Turn, scheduler, Explore writer, native judge or capability.

The input schema is `trajectory_assessment_input_v1`:

- `scope`: Goal, case, run, revision and observation-window identities;
- `objective`: original objective and priorities, distinct from provisional gates;
- `selection`: selection rule, known population episode count or null, exhaustive flag;
- `sources`: unique IDs, artifact reference, full artifact SHA-256, first line and
  literal excerpt text. The caller must read and hash the authorized original;
  the validator cannot independently verify a full-file digest from an excerpt;
- `episodes`: fixed IDs/questions, allowed source IDs and eligible metric names.

The analysis key binds the normalized complete input, rubric/method version,
model, reasoning effort and requested service tier. Input changes produce a new
key; old output must not appear current. Each eligible pair must appear exactly
once in model output. Decisive labels require source IDs and inclusive 1-based
line ranges within the episode's supplied evidence. Invented references, omitted
unknowns and duplicated pairs reject the whole result.

`assessment.json` is a `trajectory_assessment_v1` sidecar containing the key,
method, scope, selection, evidence manifest, per-episode assessments, count vector
and limitations. It contains no writable canonical graph edges, HTML or score
updates. Rendering must escape model text and distinguish inferred links from
recorded relations. Private evidence remains private; consumers must apply the
existing source audience/access rules before presenting it. No hidden evaluator
content may enter an active solver or its feedback.

## Explicit execution and readback

Prepare an authorized local evidence pack, then preview without a model call:

```sh
loopx benchmark trajectory-assess --input-json evidence-pack.json \
  --output-dir .local/trajectory-analysis --format json
```

Add `--execute` to invoke the installed Codex CLI using its existing account.
Defaults are `--model gpt-6.1-sol --effort max --service-tier fast`; override these
explicitly for another supported local configuration. Unsupported configuration
fails visibly rather than falling back. The receipt records requested settings;
`served_service_tier=null` means the adapter has no service-tier readback and does
not establish fast-mode delivery or a speedup. The CLI uses an ephemeral session,
ignores user configuration/rules, disables shell tools and web search, and passes
only the evidence pack in its prompt. It is not a security sandbox for hostile
executables or an authorization to read arbitrary machine files.

New CLI preparations and default pack registrations use
`config.output_schema_revision: 2`. Their generation schema binds each metric
row to a declared episode, its eligible metrics and its own source IDs. Display
context remains separate evidence and cannot widen a metric's citation scope.
Post-generation validation still checks ranges, completeness and claim evidence;
schema acceptance does not prove a citation supports a judgment. Explicit frozen
configurations without this revision retain their original schema, key and saved
results. Selecting revision 2 creates a new analysis identity and needs explicit
execution; reading never upgrades a job or reuses a failed artifact as success.

新准备的 CLI 分析及默认登记采用输出格式版本 2，在生成时绑定片段、适用指标与该片段
的来源范围。原有引用行范围和结果校验保留；格式通过不代表论据成立。旧配置、结果和
失败记录保持原样，新版本须明确执行，普通读取不升级或启动分析。

The command runs synchronously, with a default 900-second analysis timeout. A host
may supervise it asynchronously and read its immediate receipt:

```sh
loopx benchmark trajectory-assessment-status --directory .local/trajectory-analysis/KEY --format json
loopx benchmark trajectory-assessment-cancel --directory .local/trajectory-analysis/KEY --format json
```

`receipt.json` reports `running`, `succeeded`, `failed` or `cancelled`, the separate
analysis wall time and observed Codex usage. Cancellation is cooperative: a
request file instructs the owning adapter to terminate its child; the command
never signals a PID copied from disk. Same-key execution is exclusive (`busy`
while claimed); successful reuse revalidates output against the current input.
A failed/cancelled attempt needs explicit `--retry`, preserving the prior attempt.
A crashed adapter's stale lock/running receipt requires operator inspection;
this slice deliberately does not guess process ownership or silently re-launch.
No model call occurs on opening a history page, preview or status read.

## Register a fixed case for the research workbench

A trusted operator registers an authorized, fixed evidence pack for the owner
Goal. This is preparation by the Agent, not a path-entry task assigned to the
workbench user:

```sh
loopx benchmark trajectory-pack-register --goal-id OWNER_GOAL \
  --input-json evidence-pack.json --source-root authorized-capture \
  --title "Case · fixed observation window" --format json
loopx benchmark trajectory-packs --goal-id OWNER_GOAL --format json
```

The command uses the selected registry/runtime. Registration verifies every full
artifact SHA-256 and literal excerpt against files within the supplied source
root, rejecting traversal and escaping symlinks. It stores an immutable input
snapshot and opaque pack ID in private runtime storage. Registration does not
launch a model, copy permissions or alter the solver Goal. Multiple case/window
packs can belong to one research workbench; the most recently registered pack is
the default selection. A pack's actual solver Goal/case/run/window and sample
coverage must remain visible instead of being relabelled as the owner Goal's
whole history. This registry does not infer episode boundaries from every log
line or automatically qualify arbitrary captures.

The existing authenticated Goal host uses the provider in
`trajectory_assessment_store.py`: `discover`, `inspect_pack`, `execute_pack`,
`cancel_pack`, and `read_citation`. The host resolves the authorized runtime and
owner Goal before each call. Renderer requests contain only opaque pack IDs,
analysis keys and cited ranges; no file paths, shell commands or free-form model
configuration. There is no renderer registration endpoint. The filesystem and
Codex adapters remain Python because they own local provider I/O; shared
assessment/eligibility rules remain in the existing TypeScript owner.

Opening or polling a pack only reads. Explicit execution rechecks source hashes
and excerpts, resolves the registered configuration and calls the same exclusive
process owner. Results are requalified from model output; citation reads return
only exact ranges already cited in that result, from the immutable captured
excerpt. Missing/changed sources block new execution but preserve the historical
result and captured citations with a historical applicability label. A changed
assessment method requires a newly registered pack and does not silently relabel
old judgments as current. Historical display verifies the original receipt,
input/config/key and qualified sidecar digest without applying the new rubric.
Legacy results lacking that proof remain unavailable for automatic historical
display; original raw artifacts are retained for host inspection. While the
original method is still available, explicit same-key reuse requalifies its
output and records the proof. Raw provider errors, local paths and process IDs are not projected
to the workbench. Same-key success reuses the prior result; explicit retry is
reserved for failed/cancelled attempts.

The Goal research-history product owner consumes this API. Its companion journey
must finish case selection, explicit trigger, progress/cancel/retry, unavailable
and historical states, inline source return and packaged frontend/backend
readback. Present the key finding and uncertainty first, episode decisions next,
and citations/method/cost on demand. CLI success alone does not complete that
journey or qualify the model assessor.

## Human attention in Research (optional)

The Research view shows recorded human inputs separately from solver tokens and
elapsed time. It reports clarifications, corrections, reviews, authorization
decisions and status responses, plus active attention and response waiting where
observed. Expand **Optimization points and input records** to inspect necessity,
the associated research episode and original evidence. Opening this view or its
citations starts no model call. Existing packs show **Not recorded** under
**Sources and usage** until a human-observation capture is supplied.

Without the optional capture, the native result reader retains its existing
presentation; attention remains unrecorded in the source disclosure.

![Research without a human-observation capture](../development/assets/research-analysis/attention-before-desktop.webp)

With a supplied capture, the first screen uses a ring and category icons to show
the share of each type among recorded completed inputs. Rounded percentages
describe input counts, not cognitive effort. Active attention and response
waiting have separate time tracks against the capture window; unfilled regions
do not establish idle time, and the two durations are not added.

This synthetic example has 16 distinct inputs, ten minutes of recorded active
attention and nineteen minutes of response waiting after separate interval
unions, within a 59-minute capture window. Timing coverage remains partial. The
necessity bar shows eight inputs **Marked avoidable** (50%), six required and two
unknown. These are recorder declarations to inspect through the original
evidence, not measured savings or a reason to remove required review.

![Recorded human inputs and separate active and waiting time](../development/assets/research-analysis/attention-after-desktop.webp)

The narrow reader keeps optimization evidence in place, with eight inputs per
page. These are packaged UI screenshots from the retained
`smoke:research-human-attention` scenario, not live research measurements.

![Narrow reader with source-linked optimization points](../development/assets/research-analysis/attention-optimization-narrow.webp)

研究页将人工介入与求解 Token、经过时间分开展示。圆环和图标表示已记录完成介入
的类型次数占比，不代表脑力权重；主动投入和等待分别对照记录窗口，不相加，未填色
不能推断为空闲。必要性比例保留“标记可避免”的限定，不代表实际节省，也不把必要
审查视为浪费。展开“优化点与介入记录”可核对必要性、关联研究片段与原始依据。
浏览不调用模型；旧记录在“来源与用量”中显示“未采集”，未采集不能当作零。

An Agent/provider prepares the capture from typed human receipts or explicit
human observations within the already authorized source root. Add the complete
capture to the existing input's `sources`, with its exact hash, `first_line: 1`
and full JSON text; set `human_attention_source_id` to that source's ID. Register
through the existing `benchmark trajectory-pack-register` command. No new
permission, capability activation, scheduler or UI form is required.

For existing LoopX receipts, pass both `--loopx-human-attention-start` and
`--loopx-human-attention-end` as UTC `Z` timestamps to that registration command.
This explicit bridge reads only authenticated Lark card decisions for
`operation.execute` and `team.plan` in the input Goal, writes immutable
digest-named receipt/capture artifacts inside the already authorized
`--source-root`, and binds the copied registration input to them. Because Chat
action receipts do not identify a benchmark case, run or revision, the target
pack plus explicit window provides that binding; the original input and earlier
packs remain unchanged. New receipts require `actor_class: human` and
`verification_kind: lark_authenticated_card_callback_v1`. Pre-marker receipts
are backfilled only when their complete historical authenticated-card shape and
delivery/authority bindings match, and their evidence is labelled
`legacy_lark_authenticated_card_callback_v0`.

The generated capture is always partial: card delivery to confirmation supplies
response waiting, while active attention and necessity remain unknown. Because
the format is single-human, the bridge rejects a selected window containing
decisions from more than one principal without publishing those principals.
Dashboard/private-chat actions without an authenticated callback, pending or
expired requests, and runtime-native DSH/Codex approvals are excluded. The
bridge does not infer human action from a user role, text, pending state or
automatic gate outcome.

既有 LoopX 回执可在注册时同时传入 UTC `Z` 格式的
`--loopx-human-attention-start` 与 `--loopx-human-attention-end`。该桥接仅投影
目标 Goal 内经过认证的 Lark operation/team-plan 卡片决定，并在已授权
`--source-root` 中生成不可变的摘要命名证据；目标 pack 与显式时间窗负责绑定
case/run/revision，原输入和旧 pack 不会被改写。新回执必须显式声明人工 actor；旧回执
仅在历史认证卡片字段、投递和权限绑定完整匹配时保守回填，并标注 legacy。生成记录
始终是部分覆盖：只观测等待时间，主动投入和必要性保持未知；该格式只记录单一人员，
窗口中出现多个 principal 时桥接拒绝生成 capture，且不会公开 principal。未认证动作、
pending/expired 请求以及 DSH/Codex runtime-native approval 均不纳入，也不会从 user
role、文本或 gate 状态推断人工介入。

```json
{
  "schema_version": "trajectory_human_attention_v1",
  "scope": {"goal_id": "study", "case_id": "case", "run_id": "run", "revision": "fixed", "window": "one hour"},
  "start": "2026-01-01T00:00:00Z",
  "end": "2026-01-01T01:00:00Z",
  "complete": false,
  "events": [{
    "event_id": "human-receipt-1",
    "episode_id": "experiment-1",
    "kind": "correction",
    "necessity": "avoidable",
    "occurred_at": "2026-01-01T00:10:00Z",
    "active": null,
    "request": {"start": "2026-01-01T00:05:00Z", "end": "2026-01-01T00:10:00Z"},
    "citation": {"source_id": "human-receipts", "first_line": 2, "last_line": 2}
  }]
}
```

The five scope fields must match the registered input. `kind` is
`clarification|correction|review|approval|status|other`; `necessity` is
`required|avoidable|unknown`. Classifications are recorder declarations, not
independently certified judgments. Use the receipt's stable ID: identical replay
counts once; conflicting observations for one ID are rejected. Every event needs
a citation to another registered source, within the assigned episode's evidence;
`episode_id: null` retains an unassigned input. Preserve required authorization,
valuable learning and careful final review rather than labelling them waste.

`active` is either a recorded `{start, end}` UTC interval or `null`. `request`
is a response-wait interval, `null` when unobserved, or `{start, end: null}` for
a pending request. Pending requests are retained and counted separately; they do
not count as completed human inputs, reviews or authorization decisions, and
produce no completed-input optimization point. Intervals must lie inside the declared capture. Active and
closed waiting intervals each use their own union, so concurrent observations
are not charged twice. Pending requests have no inferred end. Missing timing
stays unknown; recorded zero duration is valid. Time coverage and recorder-declared
event completeness remain visible, including failed and abandoned work.
This single-human capture does not aggregate different people's overlapping time.

仅依据 typed 人工回执或明确人工观测准备记录；不能从消息的 user 角色、文本关键词、
自动重规划或待审状态推断人工介入。缺失的来源、时间和必要性保留未知，重复回执只
计一次。主动投入与已结束等待分别取时间并集，未响应请求不猜测结束时间，也不计入
已完成介入或其优化点；本格式
记录同一人的投入，不合并不同人的重叠时间。

Optimization points group inputs explicitly marked avoidable and link each to
its evidence. Their suggestions are checks to perform, not proven savings or
permission to remove a gate. The existing explicit synthesis also receives the
capture with guidance to ground any recommendation in episode evidence and
subsequent accepted quality. Source changes keep the saved values historical;
changed captures produce a new analysis identity and cannot reuse old judgments
silently. Remove the optional binding in a newly registered pack to stop this
projection; historical packs remain readable. This observer vocabulary belongs
locally to `benchmark-toolkit`, not to Todo, quota or authorization state.

## Measured solver session cost (optional)

### Find expensive Turns and inspect their evidence

In a Goal's **Research** view, select a registered capture with solver usage.
The first screen keeps aggregate cost and coverage together; expand **Sources
and usage**, then **Find time and input hotspots** to inspect individual Turns.
No analysis execution or model call is needed for this path.

![Research entry with measured totals and unknown attribution](../images/research-turn-costs-overview.png)

Choose **Most input**, **Longest elapsed** or **Chronological**. Each page shows
at most eight Turns with elapsed time, input, its cached subset, uncached input
and output. Cached input is already included in input. An unfinished Turn is
labelled observed-only; a dash means unavailable, never zero. The following
synthetic example puts the largest input Turn first, even though another Turn
took longest.

![Turn input hotspot and cached versus uncached counters](../images/research-turn-costs-desktop.png)

**Counter evidence** opens the existing source reader. It shows the preceding
cumulative counter observation, this Turn's start, its latest counters and its
completion when present, with original line numbers and capture digest. These
are filtered counter/lifecycle fields, not a contiguous transcript: prompts,
tool content and account metadata are excluded. Escape closes the reader and
returns focus to the selected Turn. Sorting, paging and evidence reading also
work in the narrow layout.

![Narrow Turn cost reader](../images/research-turn-costs-mobile.png)

The read endpoint accepts only the registered Goal, pack, analysis key and Turn
identifier. It verifies the complete source digest before returning evidence;
a missing or changed source stays unavailable rather than being substituted.

This inspection compares Turns only within the selected capture. Turn input
is **not** control-layer input; the separate measured LoopX input share retains
its own coverage rules. Elapsed time includes tools, waiting and orchestration.
Different source revisions, capture windows and incomplete runs are not matched
experiments. These counters do not establish waste, monetary cost, avoidable
time or a causal benefit from LoopX. The screenshots use synthetic data from the
retained `research-turn-costs` browser scenario, not a live benchmark.

### Native outcome readback (optional, separate from analyzer judgments)

The trusted provider/Agent may add `--native-outcomes-json native-outcomes.json`
to the existing `benchmark trajectory-pack-register` operation. The file is
relative to its already authorized `--source-root`; the renderer cannot register
paths or invent measurements. Reading it does not execute analysis or change a
solver, evaluator, retained archive or study board. Omitting it preserves the
previous pack identity and response shape.

The provider-exported JSON has this local diagnostic contract:

```json
{
  "schema_version": "trajectory_native_outcomes_v1",
  "scope": {"goal_id":"solver", "case_id":"case", "run_id":"run", "revision":"fixed", "window":"declared capture"},
  "start": "2026-01-01T00:00:00Z",
  "end": "2026-01-01T00:10:00Z",
  "complete": true,
  "metric": {"name":"error", "unit":"points", "higher_is_better":false},
  "retained_result_id": "result-1",
  "samples": [{
    "submission_index":1, "result_id":"result-1", "candidate_ref":"candidate-a",
    "submitted_at":"2026-01-01T00:01:00Z", "observed_at":"2026-01-01T00:02:00Z",
    "valid":true, "value":2,
    "citation":{"source_id":"native-source", "first_line":1, "last_line":1}
  }]
}
```

Every scope field must equal the registered assessment input. Source IDs and
line ranges must belong to that input; measurement/candidate IDs are opaque.
UTC timestamps must name real calendar instants (including leap-day validity),
not dates that a JavaScript parser silently normalizes into another window.
The source must contain provider-recorded released outcomes, not assessor
ratings or hidden evaluator material. The input curator/provider remains
responsible for the claim's truth and validity. `complete` declares prefix
coverage, not official integrity or score countability. A complete prefix has
contiguous submission indices starting at one. An invalid record uses
`valid:false,value:null`; zero is a valid measured value, never a missing value.
`retained_result_id:null` means retention is unknown, not that the mathematically
best value was adopted.
An archived measurement may explicitly use `submitted_at:null` when only its
readback time is known; `observed_at` must still be inside the capture. This does
not invent an original submission time, a full evaluation duration or prefix
coverage. Known submission times retain all existing calendar/window checks.

The existing typed benchmark-toolkit prepare owner returns a separate bounded
`native_outcomes` projection: first valid submission-one value when the prefix
is complete, best valid measurement within the capture under the explicit native
metric direction, provider-selected retained result, and final valid submission.
These are distinct: delayed feedback does not promote an older submission to
the final candidate, and a better measured score does not override retention or
guardrails. No generic score, monetary estimate or causal benefit is derived.
The original analysis key/model input is unchanged; native capture provenance
instead versions the pack identity. Changed/unavailable files leave historical
captured values visible with their warning, rather than borrowing another pack.

The existing Goal research source disclosure renders those facts and opens only
their bound original citations, even before model analysis exists. Solver
capture, native outcome and analyzed-episode windows remain separate. The cost
disclosure also shows the current analysis attempt's observed receipt usage;
earlier failures, native evaluation, recovery, operator costs and unmeasured
windows are not silently combined into a full-study bill. This does not complete
threshold-cost, gain-area, matched-study or scientific qualification.

The research page shows the recorded submission sequence for a verified native
capture. A larger filled marker identifies the retained result. Crosses mark
invalid submissions, and the curve breaks across invalid or missing indices.
Open a point to read its bound source excerpt. When points are crowded, the
submission picker selects an exact record and opens that record's evidence.
Changing the selection preserves an open excerpt. Closing that excerpt returns
focus to the original button while it is present. If the button was replaced,
focus returns to the picker or to the selected point in the expanded layout.
The summary remains readable as historical evidence when the captured artifact
changes or becomes unavailable. Reading the series uses the existing pack and
requires no analysis run or new pack registration.

Synthetic packaged native readback (not benchmark findings):

![Native outcome source disclosure](../development/assets/research-analysis/native-outcomes-desktop.png)

[Narrow-screen source disclosure](../development/assets/research-analysis/native-outcomes-mobile.png).
Detailed native facts live in the existing source disclosure, with costs in
their separate disclosure.

#### Quantified retained improvement

To expose observed outcome value alongside the six process judgments, the same
provider may optionally add `comparison` to its native capture:

```json
"comparison": {
  "baseline_result_id": "result-1",
  "retention_citation": {"source_id":"adoption-source", "first_line":4, "last_line":8}
}
```

The provider fixes a comparable baseline under the same native objective,
metric, unit and evaluation conditions; it must not select a baseline after
seeing the gain. Its result must be valid and present in this same scoped
capture, no later in submission order than the retained result. An incomplete
prefix may still contain an explicitly known baseline; that does not establish
the study's initial value. The retention citation must bind original evidence
of actual retained source/result identity, not a proposed decision or the
mathematically best score. Source binding checks provenance, not the truth or
comparability of provider claims.

The TypeScript owner adds `retained_improvement`: baseline, retention citation,
signed `value` and separate `final_candidate_delta`. Higher-is-better uses
retained minus baseline; lower-is-better reverses the subtraction. For example,
native error 7 → retained 3 yields **+4 points**. Retaining 7 after rejecting a
candidate with error 9 yields **0**, with candidate delta **−2**; avoiding that
regression is not a new realized benefit. An actually retained regression is
negative. Baseline or retention may explicitly be `null`; missing baseline,
retained result or retention evidence leaves realized value `null`, never zero.
Invalid references, unbound citations and non-finite differences are rejected.
Omitting `comparison` preserves the previous projection shape and does not
invent a baseline from the first/best result. Native-only registration still
does not execute an analysis or alter its key.

The Goal shows one compact **Declared retained change / 声明的保留增量** value before
the process judgments. Hover, keyboard focus or tap explains the metric;
expansion exposes both measured endpoints, retention evidence and candidate
change. Historical/unreadable provenance remains visible. The value describes
the source-declared native comparison. Citation binding does not independently
verify actual artifact adoption or comparable evaluation conditions; a best
round alone cannot establish retention. This is not objective completion, a general utility
score, matched LoopX uplift or causal attribution. Do not add across tasks,
units, overlapping windows or inherited results. Displayed precision is rounded;
original endpoint values remain readable in their citations. Pack selection
creates browser history so Back/Forward restores its scope and evidence.

### Solver capture registration

A trusted pack curator can bind a **complete captured Codex session** separately
from the model evidence. The existing register command accepts:

```sh
loopx benchmark trajectory-pack-register --goal-id OWNER_GOAL \
  --input-json evidence-pack.json --source-root authorized-capture \
  --title "Case · observation window" \
  --usage-jsonl solver-session.jsonl --usage-session-id EXPECTED_SESSION_ID \
  --format json
```

The capture path is relative to `source-root`, under the same containment rules.
The expected session ID must be supplied with it. Registration reads the original
file, verifies one unforked session with complete measured Turns, and retains its
hash and a deterministic numeric projection. It never sends the session text to
the analysis model. It does not execute, resume or change the solver.

`solver_usage.projection` is returned by existing discovery and pack inspection,
without a model call. It includes actual first/last event times, per-Turn source
lines, input, cached input, uncached input and output tokens. Codex cumulative
counter observations are differenced across Turns; summing the cumulative
`turn.completed` snapshots would charge earlier work repeatedly. Cached input is
part of input, and reasoning is part of output, not another additive cost.

Complete counter histories use the existing private local snapshot transport
when they exceed the ordinary [8 MiB RPC wire](canonical-snapshot-pagination.md#shared-rpc-byte-budget). Only this explicitly allowed
method opts in; reduced snapshots retain the 64 MiB ceiling and digest checks.
Oversized captures fail explicitly rather than dropping earlier Turns.

This adapter deliberately rejects missing prefixes/counter gaps, resets, wrong
session IDs, forked sessions, unmatched or unmeasured completions and a capture
ending inside a Turn. Unsupported captures are not zero-cost sessions. The
current adapter does not combine donor and continuation sessions. A curator must
verify that the session belongs to the selected run; identity and hash checks do
not independently establish that scientific association.

The projection's own event window can differ from the curated episode window.
`elapsed_seconds` spans its first Turn start to its last completion;
`turn_elapsed_seconds` sums those non-overlapping timestamp intervals, excluding
between-Turn gaps. Both include model/tool/orchestration time and are neither CPU
usage nor token-generation time. They deliberately use event timestamps rather
than mixing in provider-rounded `duration_ms`. Dollar, evaluator and inherited
study costs remain unknown; no token price or waste fraction is inferred.

Usage facts have their own provenance and applicability. A changed or missing
capture leaves the captured values visible as historical, while unrelated model
evidence retains its existing availability. Changing a bound capture produces a
new pack ID but does not invalidate a reusable assessment of unchanged evidence.
The source binding and projection are covered by that ID. Omit both options to
retain the previous registration identity and response shape. To stop using this
projection, register/select a pack without the optional capture; no solver change
or destructive removal of historical evidence is necessary.

Ownership stays with `benchmark-toolkit`: this built-in provider adapter produces
a read-only observation-window diagnostic. The existing quota Codex reader owns
live cumulative observations and idempotent ledger booking; it intentionally
accepts partial active sessions and does not validate complete per-Turn windows.
This diagnostic neither books usage nor replaces that authority. Python performs
file containment and counter-only transport; TypeScript owns window validation
and reduction, and the browser-safe assessment types expose the result.

This is the measured-cost producer for the existing research workbench. Its
HTTP consumer can read the same inspection field; numerical presentation and the
full packaged user journey remain a companion acceptance. No new renderer path
or command input, model execution permission, score authority or default analysis
is introduced.

## Goal workspace reader

The Goal overview offers **Deep analysis** beside the recorded Explore history.
The primary summary displays the existing six process judgments, each with
its yes/eligible, no and unknown counts. An eligible denominator of zero is
N/A, and missing analysis stays unanalysed. One metric disclosure shows the
bound episode, explanation and citations; original source reads reuse the
same reader as detailed analysis. Coverage and missing-data bounds come from
the assessment owner, not a frontend score. Avoidable repetition has the
opposite interpretation to a useful positive observation. Costs are optional
secondary context. These are not native outcome magnitudes or a total score.

Choose a registered source, inspect its fixed scope and model request, then
explicitly run or retry analysis. Reading, refreshing, switching sources and
following citations never launches a job. Running work can be cancelled;
changed or missing sources preserve the historical result with a visible warning.

Browser back/forward applies the same source transition as the selector: a
different pack clears the prior pack's judgments, costs and citation readback
before loading. If that read fails, the selected source remains unavailable
until retry; another pack's result is not displayed under its identity. A failed
refresh of the same pack may retain its last readback with an explicit warning.

![Selected source unavailable after browser history navigation](../development/assets/research-analysis/history-unavailable-mobile.png)

Synthetic packaged recovery state: the selector names the requested source;
another source's results are absent, and retry reads that same source without
launching analysis.

The existing toolkit owns registration, model admission, output validation,
metrics and source-bound reuse; the browser cannot supply local paths, model
settings or arbitrary commands. Native utility remains unknown without its
measured projection. Agent judgments are uncalibrated and do not establish
scientific gains or a whole-run success rate.

### Existing isolated Goal sources

The prepared runtime workspace can use this same reader and analysis provider
without copying an execution Goal into the local registry. Start its ordinary
entry with an explicit, local analysis store:

```sh
python -m loopx.presentation.runtime_workspace --sources sources.json \
  --analysis-runtime-root .local/source-analysis
```

This option enables **local** Codex analysis on explicit button clicks. It uses
the local account and incurs separate analysis usage. Omitting it preserves
the original read-only behavior: no analysis jobs or mutations are accepted.
It grants no source-Goal lifecycle, conversation, scoring or solver writes.
Stop and restart the reader without the option to disable local execution;
historical packs remain on disk. Cancel running analysis through its existing
action before stopping the server.
Cancellation uses the prepared source namespace, original Goal and existing
local pack/job identity, so it remains available when the original source is
offline. Starting or retrying analysis still requires a fresh source read and
current registered membership.

The trusted curator registers authorized inputs through the existing
`trajectory-pack-register` command. For each source, use runtime root
`<analysis-runtime-root>/goal-sources/<source-namespace>` and the **original
source Goal id** as `--goal-id`. The input's `scope.goal_id` must match that id.
The namespace is returned by `/api/goal-source`; it binds the prepared physical
source, including its pinned container and registry. Keep the native run,
checkpoint, evidence revisions and observation window explicit in the pack.
Registration creates analysis artifacts only; it does not create or reparent
a Goal. Parent/child organization remains whatever the original authority
actually records.

The packaged Goal overview then shows registered factual measurements and
citations without a model call. **Deep analysis** explicitly invokes the same
toolkit provider, claim, retry, cancellation and result validation as the local
Goal reader. Its selector, refresh and browser history retain the physical
source. Analysis reads and writes require its namespace and current registered
Goal membership; another source with the same Goal name cannot read or execute
those packs. Provider operations re-read the original source before admission;
ordinary display reads retain their short cache. Removed or unavailable sources
fail visibly and retry against the original selection. Changed evidence retains
its historical result and prevents
new execution until its source is requalified.

The following packaged reader uses a synthetic Goal, evidence and provider
response. Its example values do not qualify model judgment or benchmark gains.

![Original source Goal with local factual measurements](../development/assets/runtime-source-analysis/facts-desktop.png)

[After explicit analysis](../development/assets/runtime-source-analysis/analysis-desktop.png)
and the [narrow-screen metric reader](../development/assets/runtime-source-analysis/analysis-phone-detail.png).

The synthetic packaged example below illustrates the reader and its scope
controls; its numbers are test data, not benchmark findings. Real registered
checkpoint reads are qualified separately from this presentation example.

![Goal overview with registered trajectory analysis](../development/assets/research-analysis/first-screen.png)

![Scoped interpretation and usage reader](../development/assets/research-analysis/summary.png)


### Observe usage across an interruption

For a capture with an unfinished or interrupted Turn, the curator may add
`--include-incomplete-usage` to the same registration command, together with
`--usage-jsonl` and `--usage-session-id`. This reads persisted counters without
running a model or changing the solver. The default complete-session contract
above remains unchanged.

The opt-in method is `codex_observed_session_counters_v1`. Its totals include
persisted counters in interrupted Turns and the final open interval. A native
`turn_aborted` event with the active Turn's ID closes that interval for
observation. A later Turn can then contribute its own counters in the same
session. `interrupted_turns` preserves the interruption boundary, source lines
and observed delta. `incomplete_turn` describes an interval still open at the
end of the capture. Both record `usage: null` when the interval has no counters.
`completed_turns` and `turns` contain measured completions only.

Registration fails if the capture has no measured counters. Both methods reject
wrong identities, forks, missing prefixes, counter gaps or resets, and malformed
JSONL. Starting a new Turn still requires a matching prior terminal event.
An abort without a Turn ID cannot close that interval. The complete-session mode
rejects a captured interruption.

In Research → Sources and usage → **Find time and input hotspots**, interrupted
intervals appear in chronological order as incomplete. Their recorded counts
participate in the selected range, and **Counter evidence** shows the verified
native boundary. Observed time includes tools and waits. Unpersisted requests,
later activity, model prices, evaluator costs and operator attention remain
unknown. Overlapping captures and repeated registrations can include the same
usage. Each pack is a versioned diagnostic.

The original source hash and historical/unavailable handling also apply to this
mode. Select a capture-free or default complete-session pack to stop using it;
old observations stay readable. The builtin benchmark-toolkit provider and its
TypeScript reducer retain ownership, with Python restricted to scoped file
reading and transport. There is no new telemetry, accounting store or scoring
policy.

### Inspect and save a Turn range

In Research → Sources and usage → **Find time and input hotspots**, enter the
first and last chronological Turn numbers to inspect a contiguous portion of the
selected capture. Sorting changes only the display order; it does not change
range membership. **All Turns** restores the capture. The summary reports
selected/completed Turns, missing counter coverage, observed input (including
its cached subset), output and summed observed Turn intervals. Gaps between
Turns are excluded from that elapsed sum. Unknown counters stay unknown; an
unfinished Turn remains incomplete even when some counters are available.

**Download selected usage** saves every selected Turn, including rows beyond the
current page, as JSON. The file retains the Goal, pack, session, source SHA-256,
method, capture window, historical/current applicability, original source line
ranges and limitations. It contains captured counters rather than raw messages
or a source filesystem location. A failed download can be retried without
changing the selection or Goal state. Changing the pack/source digest resets
the range so a previous selection cannot silently refer to different evidence.

This local reading operation needs no model call, new activation, server write
or CLI/Lark configuration. Close the disclosure to leave the workflow. The file
is a portable reading snapshot, not an import, billing or acceptance receipt.
Do not combine overlapping captures, treat partial observations as final costs,
or infer monetary savings or comparable outcomes from the selected sums.

在研究页的「来源与用量」→「定位耗时与输入最多的轮次」中，输入起止轮次，
查看同一捕获内连续范围的已观测用量。排序只改变显示顺序；「全部轮次」恢复全量。
汇总保留完成状态与无计数覆盖，缺失不记零，未完成轮不当作最终用量；耗时合计不含
轮次间空档。「下载所选用量」导出跨分页的完整所选计数、来源摘要、行号与适用性，
不导出原始消息或本机路径。下载失败可原地重试，切换捕获或来源摘要会重置范围。
该操作不调用模型、不写入 Goal，也不增加 CLI/Lark 配置；关闭详情即可退出。
导出是阅读快照，不是账单、导入或验收凭据，不能据此推断金额、节省或因果收益。

### Reconcile request and compaction coverage

New usage captures also inspect persisted Codex `token_usage_record` and
`compacted` counters when present. The supplemental
`request_coverage.method=codex_request_reconciliation_v1` projection deduplicates
response identities, verifies per-Turn and session cumulative totals, and
reconciles every session-counter observation against a stable captured basis:
`all_requests` includes compaction and `ordinary_requests` excludes it. Equal
prefixes retain both candidates until informative evidence distinguishes them;
zero compaction or otherwise indistinguishable evidence yields `undetermined`.
Changing basis within a capture is unavailable, as is any new unique request
after its final session-counter observation, including a zero-token request.
Within a Turn, a checkpoint without a newly recorded request makes coverage
unavailable. Codex can repeat the previous total when a response has no usage
record. The independently observed session counters remain readable.
The additive `counter_basis` field is absent on historical saved projections;
readers keep that basis unknown without rewriting the original capture.
A compaction's `latest_token_usage_record` is a mirror of its linked request,
never another charge. Input includes cached input; output includes reasoning.

Research → Sources and usage keeps **Session counters** on their original basis
and shows **Request coverage** separately: recorded request totals and the
compaction subset. Do not add these totals to one another or to repeated pack
captures. This diagnostic does not change Goal accounting, provider invoices,
scoring, completion admission or model execution. Even verified reconciliation
cannot establish unpersisted requests, other sessions, evaluator costs or money.

Missing request fields, conflicting responses, mismatched prefixes, unresolved
compaction links and inconsistent counters produce unavailable request coverage,
with no speculative request totals. Independently valid session counters remain
readable. Hosts without request records and previously saved packs remain
unchanged; absent coverage means unknown, not zero compactions. Malformed JSONL,
including a truncated final record, still rejects registration. The existing
complete-session default and explicit unfinished-Turn opt-in both remain in force.

Only allowlisted identity/counter fields cross the Python file adapter into the
existing TypeScript owner; replacement history and response text are excluded.
Registration retains the source hash, and changed or missing sources mark the
saved capture historical. Re-registering a source with this additional
projection can create a new pack identity; old packs are never rewritten.

#### Audit one captured session

Suppose a session records two ordinary requests and one compaction request.
The three response IDs in this synthetic capture give these counts.

| Captured requests | Input | Cached input (subset) | Output |
| --- | ---: | ---: | ---: |
| Two ordinary requests | 140 | 80 | 15 |
| One compaction request | 20 | 10 | 7 |
| All three requests | 160 | 90 | 22 |

If **Session counters** show 140 input and 15 output, **Request coverage** can
verify `ordinary_requests` as the counter basis and show the full 160 input
and 22 output separately. If the counters already show 160 and 22, coverage
can verify `all_requests`. The compaction row is already part of those totals.
The checkpoint's copy of the compaction record shares its response ID. Omit
the copy in the first capture and the session counters still show 140 and 15.
**Request coverage** reports unavailable.
[Reconciliation fixture and readback test](../../tests/capabilities/test_trajectory_assessment_store.py)

Use the same Goal and runtime as registration. Set `PACK_ID` to the pack ID
returned at registration and `OWNER_GOAL` to its owning Goal.

```sh
loopx --format json benchmark trajectory-packs --goal-id "$OWNER_GOAL" |
  jq -e --arg pack "$PACK_ID" '
    .packs[] | select(.pack_id == $pack) | .solver_usage |
    {artifact_sha256, applicability, projection: (.projection |
      {session_id, start, end, input_tokens, cached_input_tokens,
       output_tokens, request_coverage})}'
```

Keep the pack ID and source hash with the review. Use **Download selected
usage** to capture the relevant Turn line ranges, then check the request and
checkpoint in those ranges of the original JSONL. Replaying model behavior
also requires the original request inputs and runtime.

以一条合成会话为例，两次普通请求合计 140 个输入 token、15 个输出 token，
一次压缩用去 20 个输入和 7 个输出。若会话计数只覆盖普通请求，查看「请求覆盖」
里的全量 160 个输入、22 个输出。若会话计数已覆盖全部请求，压缩用量就是其中
一部分。压缩记录与检查点副本共用一个响应 ID。缺少关联记录时仍可读到会话计数，
请求级核对会显示不可用。复核时记录 pack ID 和源文件哈希，用「下载所选用量」
保存相关轮次的行号，再到同一份 JSONL 中核对。回放模型行为还需要原始请求输入
和运行环境。

### LoopX packet share of model input

Research → Sources and usage also exposes **LoopX input share**. For the same
reconciled requests and capture window, the metric is:

`sum(LoopX packet input tokens) / sum(all request input tokens)`

Both include cached input. Reprocessed packet context counts in each request;
duplicate receipts and compaction mirrors count once. A compaction request is
not automatically all LoopX input. The separate uncached share requires an
explicit cache attribution, rather than charging every LoopX token as uncached.
This is a measured resource share, not a percentage loss of task effectiveness,
avoidable time, monetary cost or LoopX's causal impact. Compare native outcomes
and complete costs separately; a lower packet share alone is not an improvement.

The existing frozen usage JSONL import accepts an optional **host-produced
attribution receipt**, bound to a native `token_usage_record` in the same
capture. For example, a synthetic receipt for a request with 100 input tokens:

```json
{"type":"loopx_input_token_attribution","payload":{
  "method":"provider_input_token_attribution_v1",
  "session_id":"synthetic-session","thread_id":"synthetic-session",
  "turn_id":"synthetic-turn","root_turn_id":"synthetic-turn",
  "response_id":"synthetic-response",
  "input_tokens":100,"loopx_input_tokens":20,"loopx_cached_input_tokens":12
}}
```

The host is responsible for classifying the actual delivered packet spans and
counting them on the **same provider token basis** as that request's input.
Count each span once even when several LoopX components describe it. References
or packets emitted but not consumed are not processed input. Do not classify
arbitrary prose or commands as LoopX usage by substring matching, divide byte or
character counts into estimated tokens, or append invented receipts to original
client logs. A recorder may export an immutable annotated capture; preserve the
original log separately. The import validates identities and arithmetic, not
the truth of a host's attribution or its billing completeness. Raw prompts,
packet text and account metadata never cross the counter transport.

This reader does **not** add instrumentation to Codex or reconstruct attribution
from historical counters. Existing Codex captures without these receipts retain
their exact saved projection and show **uncaptured**, not zero. Hosts capable of
producing attribution use the existing `--usage-jsonl` registration path; no
model call, second accounting store or new configuration is introduced.

With provider receipts, the TypeScript usage owner adds
`solver_usage.projection.loopx_input`. Every receipt must bind the original session, response,
Turn/root identity and input total. Counts must fit the native input/cache
subsets; conflicts withhold only attribution, leaving valid session and request
counters intact. Complete coverage shows the ratio. Partial coverage retains
the attributed request/input denominators and withholds the whole-window ratio;
its optional bounds allocate missing request input as none/all LoopX, **not a
confidence interval**. Zero input has an undefined ratio. Missing cache
attribution keeps the uncached ratio unknown. Source changes retain historical
values with the existing warning and never borrow another pack's measurement.

中文：同一请求窗口内，LoopX packet 的实际输入 token 总量除以全部输入 token 总量，
含缓存；重复处理按请求计量，重复回执不重复记账。需要宿主真实归因，现有历史计数
不能反推 packet token；未采集、部分覆盖与真实零分开。比例是结构开销，不能单独
当作净效率损失、可避免成本或因果贡献。普通阅读不调用模型。

### Captured tool context inventory

Add `--include-tool-context` to `trajectory-pack-register` with the existing
`--usage-jsonl` and `--usage-session-id` to measure appended input text. The
Research workbench's existing Sources and usage disclosure displays the saved
inventory beside request-token attribution; browsing never launches a model.
Omitting the option preserves historical registration and projections.

The numerator is the UTF-8 text returned by recognized simple LoopX CLI calls;
the denominator includes captured user/system/developer text and tool returns.
Native `response_item` records are used, not their event-message mirrors.
Duplicate output records for one call count once. Identical output from two
different calls is still two pieces of appended input; it is not automatically
redundant research. Operation counts distinguish context reads/projects from
other LoopX returns. No output or command argument text is sent to the browser.
Task lease acquisition, inspection, renewal, release and transfer have separate
rows, as do common Todo operations such as claim and completion. These count
observed replies, not successful mutations or proved unnecessary recovery.

Only literal simple shell argv, Python `-m loopx`, `-m loopx.cli` or
`-m loopx.entrypoint`, and an exact
single literal `const/await tools.exec_command/text` wrapper are recognized.
For the quota guard, the parser can resolve a literal Turn assignment on the
preceding line. It accepts both UTC Turn IDs and the benchmark worker's IDs.
Duplicate Turn options, with either a separated value or `=value`, remain unassigned.
Compound shell, arbitrary JavaScript, indirect commands, continuation tools and
file reads remain unassigned. Non-text content is counted as unmeasured parts.
The byte share covers the recorded component only: injected LoopX instructions
can remain unassigned, and useful domain evidence may be present in LoopX
returns. It is neither whole control-plane overhead nor per-request replay,
billable tokens, avoidable cost, or causal benefit. Keep the separate Turn-packet
estimate and provider counters; do not add their different units or denominators.

中文：可选统计在原轨迹分析工作台中展示 LoopX 工具返回占已记录输入文本的字节
比例，并拆出 context-read/project 等操作。未知和非文本内容分别保留；同内容的
再次返回不等于无益重复。这不是全量控制面、逐请求重放或计费 token 的占比。
租约获取、检查、续租、释放、转移及常见 Todo 操作分别列示；计数表示可识别的返回，
不证明状态写入成功或恢复操作可以省略。
配额 guard 可识别前一行的 UTC 或 worker 字面量 Turn；重复 Turn 选项无论使用空格或
等号传值，都保持未分类，不据此认领整次请求输入或返回字节。

#### Whole requests issuing LoopX commands and capture comparison

The same opt-in registration now records
`solver_usage.projection.loopx_requests.method=codex_ordered_loopx_requests_v1`.
The TypeScript toolkit owner associates a simple recognized command with the
next native response receipt only when its return arrives before another
response in that Turn. Multiple commands in one response count that response
once. Duplicate response receipts remain deduplicated by the existing request
reconciler. Late/unmatched calls and unclassified commands stay explicit.
Python only transports the original line positions, literal argv and return
metadata; neither command arguments nor returned text enter this projection.
Code Mode can wrap several operations in one custom tool call. A command
completion carrying only its own identity and the Turn does not link the
command to an issuing call or response. These completions do not classify the
whole call or assign its returned text to LoopX.

When no requests are recognized and any calls are unclassified or unmatched,
the command-request input shares are unknown (`null`). The saved `tokens`
object still sums the recognized subset, so an empty sum is zero. Research and
the comparison reader withhold command token values and deltas in that case,
including for older packs that saved zero shares. They retain the counts and
do not rewrite those packs. When some requests are recognized, their sums and
shares describe only that subset. Without unresolved calls, a measured empty
subset can show zero.

Keep three overlapping observations separate:

| Observation | Numerator and denominator | Interpretation |
| --- | --- | --- |
| Control text, `loopx_input` | Sum of attributed control-text tokens / native input of the same requests | Requires provider attribution or the separately labeled recorded-packet estimate; missing attribution is unknown |
| Command requests, `loopx_requests` | Whole native input of requests issuing recognized LoopX commands / all native request input | Includes task history; a conservative observed subset, not pure-control tokens or avoidable cost |
| Appended tool text, `tool_context` | Recognized returned UTF-8 bytes / captured appended input-text bytes | Inventory only, not per-request replay or token accounting |

Cached input is already included in native input, reasoning in native output,
and compaction mirrors in the reconciled request set. Do not add these subsets
or the three views. Calls alongside other calls are identified as mixed;
absence of another recognized call does not prove a pure-control workflow.
The existing Turn-cost reader retains the broader workflow counters. Model
generation latency, unreceipted failures, operator/shared-service cost and
actual charges remain unknown; a configured budget is not a charge.

Research → Sources and usage → **Compare captured usage** uses the same typed
owner, `trajectory_usage_comparison_v1`. Choose another source-owned capture;
the reader compares independent sessions only when Goal, case, source revision,
declared window and usage method agree. It preserves each original run, pack,
source digest, session and absolute capture time. This is a descriptive
comparison, **not** qualification that study/arm, model, feedback, budget or
other experimental conditions match. Unaligned scopes, historical sources and
unreconciled counters withhold deltas. Input-attribution methods must agree for
their deltas; partial attribution and zero denominators retain unknown shares.
All ratios and percentage-point differences are derived by the toolkit from
request sums, never by averaging percentages in the renderer. A falling share
with rising absolute input is shown explicitly and is not labeled savings.
Command-request deltas include input, its cached and uncached subsets, output,
and uncached-input share in percentage points, all computed by the same owner
from native sums. The uncached share uses all native input minus cached input
as its denominator; it remains separate from the share of total input, which
includes cache. Missing observations
or changed command methods withhold those deltas. An older response without
the additive delta fields remains unknown in the reader; it is not recomputed
by the frontend.

The existing GET reader accepts two explicit `pack_id` / `compare_pack_id`
identifiers within its registered Goal/source namespace. It verifies both
sources before calling the builtin `benchmark.trajectory.usage-comparison`;
the frontend only formats that projection. Loading, cancellation and retry
are read-only. A failed or cancelled read clears the displayed comparison,
and a late response cannot replace a different source or reference selection.

This adds no configuration, model request, analysis job, recapture or experiment.
Reads, language changes, source switches and refresh consume frozen values.
Old packs keep their exact saved projection; absence of `loopx_requests` is
uncaptured, not zero. Registering a new frozen observation preserves the original
capture and its old pack identity. Revert the display/observation change to
disable it; no ledger migration, source rewrite or runtime activation is needed.

中文：控制文本 token、发出 LoopX 命令的整次请求用量、追加工具返回字节是三个重叠
视角，不能相加。整次请求含任务历史，仅保守识别简单调用；混合调用、未分类和迟到
返回保留，不将其认作纯控制、全部开销或可省成本。输入已含缓存、输出已含推理，
压缩镜像不重复计数；模型耗时与实扣未知。对照沿同一 TS owner 校验原 Goal、案例、
修订、窗口、方法及独立 Session，并保留原 run/pack/来源和时间，不据此核准科学配对。
Code Mode 的命令完成记录若缺少外层调用或响应 ID，不能据此归属请求或混合返回文本。
识别数为零且仍有未分类或未匹配调用时，占比为 `null`；保存的 `tokens` 仅是已识别
子集之和。研究页与对照会隐藏此时的命令用量和差值，旧包同样按此读取但不改写。
不平均百分比；归因缺失/部分、方法变化、来源失效或零分母保持未知。比例下降但绝对
输入增加会明确提示。浏览零模型调用，不重采集、不重写旧包或账本；旧包缺字段不补零。
既有 GET reader 在注册 Goal/来源命名空间中校验两个显式 pack，调用同一 builtin；
前端只格式化返回值。取消、失败和重试均为只读，清除旧对照；迟到响应不能覆盖新选择。
命令请求的输入、其中缓存、未缓存及输出差值均由同一 owner 按原生总和计算；缺测或
命令方法变化时保持未知。旧响应缺少新增差值字段时，前端保留未知，不自行补算。

### Recorded Turn packet estimate

The existing native `codex-cli` Turn host can record its actual injected packet
when the invocation already has `CODEX_ROLLOUT_TRACE_ROOT` enabled. This is a
local, opt-in Codex diagnostic feature; LoopX does not enable it globally or
change a running experiment. The Agent prepares a private, invocation-scoped
trace directory through the existing host environment. Native tracing contains
sensitive prompts and outputs; keep it and `loopx-input-sources/*.json` private.
The host records the exact injection only beside its newly observed session
bundle. It never edits the original client rollout or changes task results,
session authority, permissions, account selection or model execution.

An Agent can prepare the optional computation provider with
`uv sync --extra input-token-estimates` in a source checkout, or install the
`input-token-estimates` package extra in its existing qualified runtime. This
uses [tiktoken 0.12.0](https://pypi.org/project/tiktoken/0.12.0/) and the explicitly named `o200k_base` encoding. Its first
encoding load can download the public encoding asset; packet text stays local.
It does **not** establish the tokenizer of an unknown provider model.

Register a frozen host source with the existing usage capture using
`--loopx-input-json <relative-source-json>` alongside `--usage-jsonl` and
`--usage-session-id`. The Agent prepares those artifacts within the existing
source root; the owner need not discover ids or copy a command. Registration
reads the native trace and tokenizes locally, without running a model. Ordinary
Research reads use the saved projection and make no tokenizer or model call.

The same TS request owner binds the recorded source digest to one unambiguous
native input item, then follows that item and content across full requests.
Each native response, Turn, model and all six counters must match the existing
usage capture. Repeated consumption counts per request; duplicate responses
do not increase totals, and copies under another item id are not classified as
extra LoopX input. Changed source files become historical. Missing dependencies,
invalid references and conflicting identities withhold only this observation,
preserving valid native totals. Compressed websocket requests need verified
replay; compaction and uncovered requests cannot supply invented attribution.

Research labels this **LoopX Turn packet · estimate** with method
`tiktoken_o200k_base_input_estimate_v1`. Its numerator covers only the explicitly
recorded Turn packet text; it excludes other LoopX tool output, model framing
and compacted summaries. It is not the total LoopX footprint. The denominator
is native input, including cache, for the same captured requests. The native
model, encoding and tokenizer version remain available in details. Unknown
cache allocation stays unknown. Partial request coverage withholds the whole
capture ratio; estimates provide no mathematical or confidence bounds. A token
estimate larger than its native input is withheld, never clamped. Existing
provider-measured receipts take precedence; the two methods are not mixed.

This producer supplies a recorded-component estimate, not a scientific
calibration of model tokenization, a retrospective reconstruction, or proof of
net efficiency loss. Existing uninstrumented experiments remain unknown; do not
launch or retune a frozen solver just to populate this field.

中文：Agent 可在既有获准调用的私有原生 trace 中记录真实注入的 Turn packet，
并在登记同一会话用量时以 o200k_base 做明确标注的文本估计。只统计已记录的
Turn packet，不冒充全部 LoopX 输入或 provider 实测；原生模型分词器、缓存归属、
压缩回放和缺失范围保持各自边界。原始记录不改，读取不调用模型，不重启既有实验。
