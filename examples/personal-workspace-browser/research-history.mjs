import assert from "node:assert/strict";
import {execFileSync, spawn} from "node:child_process";
import {mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {resolve} from "node:path";
import {createInterface} from "node:readline";
import {resolveTestPython, testPythonCommand} from "../../scripts/test-python.mjs";
import {outputDir, repoRoot} from "./fixture.mjs";
import {fetchWorkspaceBackend, openWorkspacePage} from "./scenario-context.mjs";
import { legacyDashboardPath } from "../legacy-dashboard-paths.mjs";

// Presentation-only race fixture; the HTTP/process authority is tested in
// tests/presentation/test_research_analysis_api.py. No model is dispatched here.
export function analysisReadback(selected = "a") {
  const scope = {goal_id: "synthetic-solver", case_id: "synthetic-case", run_id: "synthetic-run", revision: "fixed", window: "fixed synthetic sample"};
  const selection = {rule: "Synthetic purpose sample", population_episodes: null, exhaustive: false};
  const config = {model: "fixture", effort: "max", service_tier: "unknown"};
  const packs = ["a", "b", "c", "d"].map(id => ({pack_id: id.repeat(64), title: `Synthetic analysis ${id.toUpperCase()}`, scope, selection, config,
    episode_count: id === "c" ? 1 : 2, source_count: 1, analysis_key: (id === "c" ? "e" : "c").repeat(64), method_version: "research-episodes-v2", availability: "available", reason_code: null}));
  const snapshot = {ok: true, catalog: {availability: "available", reason_code: null, default_pack_id: packs[0].pack_id, packs}, pack: {
    ...packs[selected === "d" ? 3 : selected === "c" ? 2 : selected === "b" ? 1 : 0], objective: "Measure actual utility", applicability: "current",
    ...(selected === "c" ? {} : {solver_usage: {artifact: "capture.jsonl", artifact_sha256: "d".repeat(64), applicability: selected === "b" ? "historical" : "current", reason_code: selected === "b" ? "source_changed" : null,
      projection: {session_id: "synthetic-session", method: "codex_complete_session_counters_v1", start: "2026-01-01T00:00:00Z", end: "2026-01-01T00:01:01Z", completed_turns: 1, counter_observations: 1,
        input_tokens: 1100, cached_input_tokens: 1000, uncached_input_tokens: 100, output_tokens: 20, elapsed_seconds: 61, turn_elapsed_seconds: 61,
        turns: [{turn_id: "synthetic-turn", start: "2026-01-01T00:00:00Z", end: "2026-01-01T00:01:01Z", first_line: 2, last_line: 3, elapsed_seconds: 61, usage: {input_tokens: 1100, cached_input_tokens: 1000, uncached_input_tokens: 100, output_tokens: 20}}], limitations: []}}}),
    episodes: selected === "c" ? [{id: "episode", question: "Is this experiment discriminative?", source_ids: ["source"], eligible_metrics: ["discrimination"]}]
      : [{id: "episode", question: "Does a useful diagnosis prove original-objective utility?", source_ids: ["source"], eligible_metrics: ["goal_alignment", "benefit_test", "discrimination", "information_gain", "evidence_adoption", "redundancy"]}, {id: "uncertain", question: "Was the later decision informed by this evidence?", source_ids: ["source"], eligible_metrics: ["evidence_adoption"]}],
    ...(["a", "b", "d"].includes(selected) ? {native_outcomes: {artifact: "native-outcomes.json", artifact_sha256: "9".repeat(64),
      applicability: selected === "b" ? "historical" : "current", reason_code: selected === "b" ? "source_changed" : null,
      projection: {method: "source_bound_native_outcomes_v1", scope, start: "2026-01-01T00:00:00Z", end: "2026-01-01T00:10:00Z",
        complete: selected !== "d", metric: {name: "error", unit: "points", higher_is_better: false}, sample_count: 3, valid_count: 2,
        ...Object.fromEntries(["initial", "best_valid", "retained", "final_valid"].map(key => [key, {submission_index: key === "initial" ? 1 : 3,
          result_id: key === "initial" ? "native-initial" : "native-final", candidate_ref: key === "initial" ? "candidate-first" : "candidate-retained",
          submitted_at: "2026-01-01T00:01:00Z", observed_at: "2026-01-01T00:02:00Z", value: key === "initial" ? 7 : 3,
          citation: {source_id: "source", first_line: 1, last_line: 2}}])), limitations: []}}} : {}),
    job: {status: "succeeded", attempt: 2, analysis_wall_seconds: 12, usage: {input_tokens: 30, output_tokens: 4}, config},
    result: {schema_version: "trajectory_assessment_v1", method_version: "research-episodes-v2", analysis_key: (selected === "c" ? "e" : "c").repeat(64), scope, selection,
      calibration: "uncalibrated_model", evidence_manifest: [{id: "source", artifact: "facts.txt", artifact_sha256: "f".repeat(64), first_line: 1}], limitations: ["Synthetic presentation fixture; not a scientific result"],
      metrics: [...(selected === "c" ? [{metric: "benefit_test", yes: 0, no: 0, unknown: 0, eligible: 0, assessed_fraction: null, missing_data_bounds: null}, {metric: "discrimination", yes: 0, no: 0, unknown: 1, eligible: 1, assessed_fraction: 0, missing_data_bounds: [0, 1]}]
        : [{metric: "benefit_test", yes: 0, no: 1, unknown: 0, eligible: 1, assessed_fraction: 1, missing_data_bounds: [0, 0]}, {metric: "evidence_adoption", yes: 1, no: 0, unknown: 1, eligible: 2, assessed_fraction: .5, missing_data_bounds: [.5, 1]}]),
        ...["goal_alignment", "information_gain", "redundancy", selected === "c" ? "evidence_adoption" : "discrimination"].map(metric => selected === "c" ? ({metric, yes: 0, no: 0, unknown: 0, eligible: 0, assessed_fraction: null, missing_data_bounds: null}) : ({metric, yes: metric === "redundancy" ? 0 : 1, no: metric === "redundancy" ? 1 : 0, unknown: 0, eligible: 1, assessed_fraction: 1, missing_data_bounds: metric === "redundancy" ? [0, 0] : [1, 1]}))],
      assessments: selected === "c" ? [{episode_id: "episode", metric: "discrimination", verdict: "unknown", reason: "Available evidence cannot separate the explanations.", citations: []}]
        : [{episode_id: "episode", metric: "benefit_test", verdict: "no", reason: "The diagnostic changed, but original-objective utility was not tested.", citations: [{source_id: "source", first_line: 1, last_line: 2}]}, {episode_id: "episode", metric: "evidence_adoption", verdict: "yes", reason: "A later decision explicitly used this evidence.", citations: [{source_id: "source", first_line: 1, last_line: 2}]}, {episode_id: "uncertain", metric: "evidence_adoption", verdict: "unknown", reason: "The later decision is not observed.", citations: []}, ...[
          {metric: 'goal_alignment', verdict: 'yes', reason: 'Synthetic evidence ties the intervention to the stated bottleneck.'},
          {metric: 'discrimination', verdict: 'yes', reason: 'Synthetic control separates the competing explanations.'},
          {metric: 'information_gain', verdict: 'yes', reason: 'Synthetic evidence resolves the declared uncertainty.'},
          {metric: 'redundancy', verdict: 'no', reason: 'Synthetic evidence records a new question rather than repeating a settled result.'}
        ].map(item => ({...item, episode_id: 'episode', citations: [{source_id: 'source', first_line: 1, last_line: 2}]}))]},
  }};
  if (selected === "b") {
    snapshot.pack.native_outcomes.projection.sample_count = 4;
    snapshot.pack.native_outcomes.projection.valid_count = 3;
    snapshot.pack.native_outcomes.projection.final_valid = {...snapshot.pack.native_outcomes.projection.final_valid,
      submission_index: 4, result_id: "native-later", candidate_ref: "candidate-later", value: 5};
  }
  if (["a", "b", "d"].includes(selected)) {
    const native = snapshot.pack.native_outcomes.projection;
    native.retained_improvement = {
      baseline: selected === "d" ? null : selected === "b" ? native.retained : native.initial,
      retention_citation: {source_id: "source", first_line: 1, last_line: 2},
      value: selected === "d" ? null : selected === "b" ? 0 : 4,
      final_candidate_delta: selected === "d" ? null : selected === "b" ? -2 : 4,
    };
  }
  if (selected === "d") {
    const usage = snapshot.pack.solver_usage.projection;
    usage.method = "codex_observed_session_counters_v1";
    usage.incomplete_turn = {turn_id: "unfinished", start: usage.end, observed_through: usage.end,
      first_line: 4, last_line: 5, counter_observations: 1,
      usage: {input_tokens: 400, cached_input_tokens: 300, uncached_input_tokens: 100, output_tokens: 8}};
    usage.input_tokens += 400; usage.cached_input_tokens += 300;
    usage.uncached_input_tokens += 100; usage.output_tokens += 8;
  }
  if (selected === "d") {snapshot.pack.result = null; snapshot.pack.job = null; snapshot.pack.native_outcomes.projection.initial = null;}
  return snapshot;
}

// Repeated question templates are valid source data. Presentation must keep
// their complete wording readable without repeating it in every collapsed row.
function comparisonReadback() {
  const snapshot = analysisReadback(), p = snapshot.pack;
  const names = ["variant-alpha", "variant-beta", "variant-gamma", "edge-aware"];
  p.episode_count = 4;
  p.episodes = names.map(id => ({id,
    question: id === "edge-aware" ? `${id} 是否只检验局部代理？不能据此推断原生收益；不同问题必须保留，不能并入其他片段。`
      : `${id} 的实验是否检验原始目标，并被后续候选选择实际采用？负结果、控制差异与未知分别保留。`,
    source_ids: ["source"], eligible_metrics: p.result.metrics.map(row => row.metric)}));
  p.result.metrics = p.result.metrics.map(row => ({...row, yes: 1, no: 0, unknown: 3, eligible: 4, assessed_fraction: .25, missing_data_bounds: [.25, 1]}));
  p.result.assessments = p.result.metrics.flatMap(({metric}) => names.map((episode_id, index) => ({
    episode_id, metric, verdict: index === 3 ? "yes" : "unknown",
    reason: index === 3 ? "Synthetic evidence connects the intervention to the measured bottleneck."
      : "Synthetic evidence identifies the candidate, but does not establish the intervention or its relationship to the bottleneck.",
    citations: [{source_id: "source", first_line: 1, last_line: 2}],
  })));
  return snapshot;
}

export async function startHistoryOwner(fixture, {workspaceDirectory = false, provider = "sqlite", assetsDir} = {}) {
  const fixtures = Array.isArray(fixture) ? fixture : fixture ? [fixture] : [];
  const backendCommand = testPythonCommand(`
import runpy
sys.argv = ${JSON.stringify(["examples/personal-workspace-browser/research-history-backend.py", ...fixtures.flatMap(path => ["--fixture", path]), "--provider", provider, ...(assetsDir ? ["--assets-dir", assetsDir] : []), ...(workspaceDirectory ? ["--workspace-directory"] : [])])}
runpy.run_path(sys.argv[0], run_name="__main__")
`);
  const child = spawn(backendCommand.command, backendCommand.args,
    {cwd: repoRoot, env: {...process.env, LOOPX_USAGE_PING: "0"}, stdio: ["ignore", "pipe", "pipe"]});
  let diagnostic = "";
  child.stderr.on("data", chunk => {diagnostic = (diagnostic + chunk).slice(-4000);});
  const lines = createInterface({input: child.stdout});
  const close = async () => {
    lines.close();
    if (child.exitCode === null && child.signalCode === null) {
      const exited = new Promise(accept => child.once("exit", accept));
      child.kill("SIGTERM"); await exited;
    }
  };
  try {
    const ready = await new Promise((accept, reject) => {
      const timer = setTimeout(() => reject(new Error(`History owner startup timed out: ${diagnostic}`)), 20_000);
      child.once("error", error => {clearTimeout(timer); reject(error);});
      child.once("exit", () => {clearTimeout(timer); reject(new Error(`History owner exited: ${diagnostic}`));});
      lines.once("line", line => {
        clearTimeout(timer);
        try {accept(JSON.parse(line));} catch (failure) {reject(failure);}
      });
    });
    assert(Number.isSafeInteger(ready.port) && ready.port > 0);
    return {...ready, base: `http://127.0.0.1:${ready.port}`, close};
  } catch (failure) {await close(); throw failure;}
}

async function readElapsedTimePrecision(browser) {
  const directory = await mkdtemp(resolve(tmpdir(), "loopx-recorded-time-"));
  let owner, page;
  try {
    execFileSync(resolveTestPython(), ["-c", `
from datetime import datetime, timedelta, timezone
import json, sys
from pathlib import Path
from loopx.capabilities.explore.result_log import build_explore_node_event

start = datetime(2026, 1, 1, tzinfo=timezone.utc)
for elapsed in (1900, 0, 9, 61002):
    goal = f'recorded-time-{elapsed}'
    events = [build_explore_node_event(goal_id=goal, node_id=f'record-{index}',
        title=f'Record {index + 1}', recorded_at=at.isoformat(timespec='milliseconds'))
        for index, at in enumerate((start, start + timedelta(milliseconds=elapsed)))]
    Path(sys.argv[1], f'{elapsed}.json').write_text(json.dumps({'goal_id': goal, 'events': events}))
`, directory], {cwd: repoRoot});
    owner = await startHistoryOwner([1900, 0, 9, 61002].map(elapsed => resolve(directory, `${elapsed}.json`)));
    page = await browser.newPage({viewport: {width: 1440, height: 900}});
    await page.addInitScript(() => {
      if (!localStorage.getItem("loopx-pw-locale")) localStorage.setItem("loopx-pw-locale", "en");
    });
    const ticks = page.locator(".research-axis time");
    const open = async elapsed => {
      const goal = `recorded-time-${elapsed}`;
      const query = new URLSearchParams({goalId: goal, view: "research", statusUrl: `/status.json?goal_id=${goal}`});
      await page.goto(`${owner.base}/chat/?${query}`, {waitUntil: "domcontentloaded"});
      await ticks.first().waitFor();
    };
    await open(1900);
    await ticks.nth(2).waitFor();
    assert.deepEqual(await ticks.allTextContents(), ["0s", "1s", "1.9s"], "Distinct recorded times have distinct labels");
    assert.equal(await ticks.last().getAttribute("datetime"), "PT1.9S");
    assert.equal(new Set(await ticks.evaluateAll(elements => elements.map(element => element.title))).size, 3,
      "The absolute clock labels distinguish ticks within the same minute");
    await page.setViewportSize({width: 390, height: 844});
    await page.waitForFunction(() => document.querySelectorAll(".research-axis time").length === 2);
    assert.deepEqual(await ticks.allTextContents(), ["0s", "1.9s"], "The narrow endpoint keeps its recorded precision");
    await open(0);
    assert.deepEqual(await ticks.allTextContents(), ["0s"], "Coincident records share one tick");
    await open(9);
    assert.deepEqual(await ticks.allTextContents(), ["0s", "9ms"], "Subsecond spans retain their millisecond label");
    await page.evaluate(() => localStorage.setItem("loopx-pw-locale", "zh-CN"));
    await open(61002);
    assert.equal(await ticks.last().textContent(), "1 分 1.002 秒", "A longer span retains fractional seconds in Chinese");
  } finally {
    await page?.close();
    await owner?.close();
    await rm(directory, {recursive: true, force: true});
  }
}

// An original event is the reading identity even when the finding id is reused.
export async function readRevisedFinding(browser) {
  const directory = await mkdtemp(resolve(tmpdir(), "loopx-revised-finding-"));
  const fixture = resolve(directory, "history.json"), goal = "synthetic-revised-finding";
  const event = (kind, id, at, fields = {}) => ({schema_version: "loopx_explore_result_event_v0",
    goal_id: goal, event_kind: kind, event_id: id, result_id: id, title: id,
    recorded_at: `2026-01-01T${at}:00Z`, ...fields});
  const finding = (id, at, fields) => event("finding", id, at, {node_id: "question", status: "tentative", ...fields});
  const events = [event("node", "question", "00:00", {node_kind: "question", status: "open", title: "Same finding, successive judgments"}),
    event("node", "neighbor", "01:30", {node_kind: "question", status: "open"}),
    event("node", "last", "18:00", {node_kind: "question", status: "open"}),
    finding("early-event", "03:00", {}),
    finding("middle-event", "09:00", {result_id: "shared-finding", title: "Middle tentative judgment", summary: "MIDDLE-ORIGINAL: evidence is still uncertain."}),
    finding("late-event", "18:00", {result_id: "shared-finding", title: "Late confirmed judgment", status: "confirmed", summary: "LATE-CONFIRMED: later evidence changes the conclusion."}),
    finding("neighbor-middle", "08:00", {node_id: "neighbor"}), finding("neighbor-late", "17:00", {node_id: "neighbor", status: "confirmed"}),
    finding("last-finding", "18:00", {node_id: "last", status: "confirmed"})];
  await writeFile(fixture, JSON.stringify({goal_id: goal, display_name: "Synthetic revision reading", events}));
  execFileSync(resolveTestPython(), ["-c", `
import json, sys
from pathlib import Path
from loopx.capabilities.explore.result_log import build_explore_node_event, build_explore_finding_event
path = Path(sys.argv[1]); capture = json.loads(path.read_text())
rows = []
for source in capture['events']:
    row = dict(source)
    kind, result = row.pop('event_kind'), row.pop('result_id')
    row.pop('schema_version'); row.pop('event_id')
    rows.append(build_explore_node_event(node_id=result, **row) if kind == 'node'
        else build_explore_finding_event(finding_id=result, **row))
capture['events'] = rows
path.write_text(json.dumps(capture))
`, fixture], {cwd: repoRoot});
  const capture = JSON.parse(await readFile(fixture, "utf8"));
  const ids = Object.fromEntries(events.map((row, index) => [row.event_id, capture.events[index].event_id]));
  let owner, page;
  try {
    owner = await startHistoryOwner(fixture);
    page = await browser.newPage({viewport: {width: 1440, height: 900}, timezoneId: "UTC"});
    await page.addInitScript(() => localStorage.setItem("loopx-pw-locale", "zh-CN"));
    const url = `${owner.base}/chat/?goalId=${goal}&view=research&statusUrl=%2Fstatus.json`;
    for (const width of [1440, 390]) {
      await page.setViewportSize({width, height: 900});
      await page.goto(url, {waitUntil: "domcontentloaded"});
      const history = page.locator(".research-history"), reader = history.locator(".research-history-detail");
      await history.getByRole("status").filter({hasText: "9 / 9"}).waitFor();
      const middle = history.getByRole("button", {name: /^中段 ·/});
      await middle.click();
      assert.match(await middle.getAttribute("aria-label"), /来源记为确认 0.*暂定结论 2/);
      const point = history.locator('.research-timeline [data-research-nodes~="question"]');
      assert.equal((await point.getAttribute("data-research-nodes")).split(" ").length > 1, width === 390,
        "Desktop opens a point; narrow screens retain the nearby-point collection");
      await point.click();
      if (width === 390) await reader.locator('[data-research-node="question"] > button').click();
      const body = reader.locator(".research-recorded-finding");
      await body.waitFor();
      await page.screenshot({path: resolve(outputDir, `revised-finding-${width}.png`), animations: "disabled"});
      assert.match(await body.innerText(), /Middle tentative judgment.*暂定.*MIDDLE-ORIGINAL/s);
      assert.doesNotMatch(await body.innerText(), /LATE-CONFIRMED/);
      assert.equal(new URL(page.url()).searchParams.get("research_event"), ids["middle-event"]);
      await page.reload({waitUntil: "domcontentloaded"});
      await body.getByText("MIDDLE-ORIGINAL: evidence is still uncertain.", {exact: true}).waitFor();
      assert.match(await body.locator("small").innerText(), /09:00.*暂定/);
      const picker = reader.getByRole("combobox", {name: "选择问题结论"});
      assert.equal(await picker.locator("option").count(), 3, "Both versions of one finding remain selectable");
      await picker.selectOption(ids["late-event"]);
      await body.getByText("LATE-CONFIRMED: later evidence changes the conclusion.", {exact: true}).waitFor();
      assert.match(await body.locator("small").innerText(), /18:00.*来源记为确认/);
      await page.goBack();
      await body.getByText("MIDDLE-ORIGINAL: evidence is still uncertain.", {exact: true}).waitFor();
      await page.goForward();
      await body.getByText("LATE-CONFIRMED: later evidence changes the conclusion.", {exact: true}).waitFor();
      await page.goBack();
      await body.getByText("MIDDLE-ORIGINAL: evidence is still uncertain.", {exact: true}).waitFor();
      const exact = new URL(page.url()); exact.searchParams.set("research_event", "missing-event");
      await page.goto(exact.href, {waitUntil: "domcontentloaded"});
      await reader.getByRole("status").filter({hasText: "此记录中找不到所选结论"}).waitFor();
      assert.equal(await body.count(), 0, "An absent exact version cannot silently borrow a later one");
      exact.searchParams.delete("research_event");
      await page.goto(exact.href, {waitUntil: "domcontentloaded"});
      await body.getByText("LATE-CONFIRMED: later evidence changes the conclusion.", {exact: true}).waitFor();
      assert.equal(new URL(page.url()).searchParams.get("research_event"), ids["late-event"], "Existing finding-id links still select the current version");
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    }
  } finally {if (page) await page.close(); if (owner) await owner.close(); await rm(directory, {recursive: true, force: true});}
}

// Whole-page comparison pressure: repeated conditions must not bury the next
// decision, while its exact original finding remains one keyboard action away.
async function readDecisionTrail(browser) {
  const directory = await mkdtemp(resolve(tmpdir(), "loopx-decision-reading-"));
  const fixture = resolve(directory, "history.json");
  execFileSync(resolveTestPython(), ["-c", `
import json, sys
from pathlib import Path
from loopx.capabilities.explore.result_log import build_explore_node_event, build_explore_finding_event
goal = 'synthetic-decision-reading'
events = []
for question in range(4):
    node = f'question-{question}'
    title = ['对照能否区分修复机制与额外运行时间，并支持下一轮选择？',
             'Did the fixed-budget comparison support a different candidate?',
             '新的证据是否改变了原问题的判断，哪些失败与未知仍需保留？',
             '较早的问题还有哪些反例需要保留？'][question]
    events.append(build_explore_node_event(goal_id=goal, node_id=node, title=title,
        recorded_at='2026-01-01T00:00:00Z'))
    for record in range(5):
        changed = [] if question == 1 and record == 4 else [f'改用对照方案 {record}，先比较相同预算下的有效结果，再决定是否进入下一轮。' * 3]
        stopped = [f'STOP {index}: 停止将局部测量直接当作原始目标收益；同一来源中的负结果仍保留。' * 3 for index in range(2)]
        retained = [f'RETAIN {index}: 保留原始目标、固定预算、历史失败与未知原因，不能从代理改进推断完整任务通过。' * 3 for index in range(3)]
        interpretation = 'Outcome: ' + ('no_change' if not changed else 'replan')
        for key, values in [('changed', changed), ('stopped', stopped), ('retained', retained)]:
            if values: interpretation += ' ' + key + ': ' + ' '.join('- ' + value for value in values)
        summary = 'Input revision: synthetic-v1 Applicability: current Observation: OBSERVATION: 对照未检验完整任务收益。 Interpretation: ' + interpretation
        assert len(summary) < 2000
        events.append(build_explore_finding_event(goal_id=goal, node_id=node,
            finding_id=f'decision-{question}-{record}', title=f'Comparison {question}, decision {record}',
            summary=summary, status=['confirmed', 'refuted', 'tentative'][record % 3],
            recorded_at=f'2025-12-31T0{record}:00:00Z' if question == 3 else f'2026-01-0{question + 1}T0{record}:00:00Z'))
events.append(build_explore_finding_event(goal_id=goal, node_id='question-3',
    finding_id='undated-decision', title='Undated decision', status='tentative', recorded_at='unknown',
    summary='Input revision: synthetic-v1 Applicability: current Observation: Time unavailable. Interpretation: Outcome: wait'))
Path(sys.argv[1]).write_text(json.dumps({'goal_id': goal, 'display_name': 'Synthetic decision reading', 'events': events}, ensure_ascii=False))
`, fixture], {cwd: repoRoot});
  let owner, page;
  try {
    owner = await startHistoryOwner(fixture);
    page = await browser.newPage({viewport: {width: 1280, height: 900}});
    await page.addInitScript(() => {if (!localStorage.getItem('loopx-pw-locale')) localStorage.setItem('loopx-pw-locale', 'zh-CN');});
    await page.goto(`${owner.base}/chat/?goalId=${owner.goal_id}&view=research&statusUrl=%2Fstatus.json`, {waitUntil: 'domcontentloaded'});
    const history = page.locator('.research-history');
    await history.getByRole('status').filter({hasText: '25 / 25'}).waitFor();
    const readLatePhase = async (locale, size) => {
      const late = history.getByRole('button', {name: locale === 'zh-CN' ? /^后段 ·/ : /^Late ·/});
      await late.focus();
      await late.press('Enter');
      assert.equal(await late.getAttribute('aria-pressed'), 'true');
      assert.equal(await history.locator('.research-decision-key .is-replan').evaluate(key => key.parentElement.textContent.trim()),
        locale === 'zh-CN' ? '转向 19' : 'Replan 19', 'Selecting a period keeps the whole-history decision count');
      await page.screenshot({path: resolve(outputDir, 'recorded-phase-' + size + '-' + locale + '.png'), animations: 'disabled'});
      assert.equal(await history.locator('[data-research-nodes~="question-2"]:not(.is-dimmed)').count(), 1,
        'A question with a late record stays highlighted at its earlier first record');
      assert.equal(await history.locator('[data-research-nodes~="question-3"].is-dimmed').count(), 1,
        'A question with no records in the selected phase stays dimmed');
      assert.match(await late.getAttribute('aria-label'), locale === 'zh-CN' ? /2 个有记录的研究项/ : /2 research items with records/);
      await late.press('Enter');
    };
    const key = history.locator('.research-decision-key');
    assert.equal(await key.locator('span').count(), 3, 'Dated outcomes and unknown times are accounted for separately');
    assert.equal(await key.locator('.is-no_change').evaluate(mark => mark.parentElement.textContent.trim()), '无变化 1');
    assert.match(await key.innerText(), /时间未知 1/);
    assert.equal(await key.locator('.is-wait').count(), 0, 'An undated decision is not placed on the elapsed axis');
    const marks = await history.locator('.research-decision-ticks span').evaluateAll(elements => elements.map(element => {
      const style = getComputedStyle(element);
      return {type: element.className, fill: style.backgroundColor, rotate: style.rotate};
    }));
    assert.equal(marks.length, 20);
    assert.equal(marks.filter(mark => mark.type === 'is-replan').length, 19);
    const replan = marks.find(mark => mark.type === 'is-replan');
    assert.notEqual(replan.fill, 'rgba(0, 0, 0, 0)', 'Recorded changes of direction must be visible on the plot');
    assert.notEqual(replan.rotate, marks.find(mark => mark.type === 'is-no_change').rotate);
    assert.equal(await key.locator('.is-replan').evaluate(mark => getComputedStyle(mark).backgroundColor), replan.fill,
      'The legend uses the same visible mark as the plot');
    await readLatePhase('zh-CN', 'desktop');
    const middle = history.getByRole('button', {name: /^中段 ·/});
    await middle.press('Enter');
    await history.locator('.research-timeline [data-research-nodes~="question-1"]').click();
    const phaseDetail = history.locator('.research-history-detail');
    await phaseDetail.locator('[data-research-node="question-1"] > button').click();
    const phaseCapture = JSON.parse(await readFile(fixture, "utf8"));
    const phaseEventId = id => phaseCapture.events.find(event => event.result_id === id).event_id;
    const phaseFinding = phaseDetail.getByRole('combobox', {name: '选择问题结论'});
    assert.equal(await phaseFinding.inputValue(), phaseEventId('decision-1-2'), 'Opening a highlighted question starts with the last finding recorded in the selected period');
    await page.screenshot({path: resolve(outputDir, 'recorded-phase-finding-desktop.png'), animations: 'disabled'});
    await phaseFinding.selectOption(phaseEventId('decision-1-4'));
    assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-1-4', 'An explicit finding outside the selected period remains readable');
    await phaseDetail.press('Escape');
    await phaseDetail.press('Escape');
    await middle.press('Enter');
    const trail = history.locator('.research-trail');
    const group = trail.locator('.research-trail-question').first();
    const assertReturn = async control => {
      assert(await control.evaluate(e => e === document.activeElement), 'Return restores the exact finding control');
      assert(await control.evaluate(e => {
        const r = e.getBoundingClientRect();
        return [r.top + 4, r.bottom - 4].every(y => e.contains(document.elementFromPoint(r.x + r.width / 2, y)));
      }), 'The returned entry is readable above the footer and below the sticky header');
    };
    assert.equal(await trail.locator('.research-trail-question').count(), 3);
    assert.equal(await group.locator('[data-research-decision]').count(), 3);
    assert.match(await group.locator('header').innerText(), /已反驳 2.*暂定结论 1|暂定结论 1.*已反驳 2/s);
    await page.screenshot({path: resolve(outputDir, 'decision-trail-first-desktop.png'), animations: 'disabled'});
    await trail.evaluate(e => e.scrollIntoView({block: 'start'}));
    await page.screenshot({path: resolve(outputDir, 'decision-trail-desktop.png'), animations: 'disabled'});
    await trail.locator('.research-trail-question').last().evaluate(e => e.scrollIntoView({block: 'start'}));
    await page.screenshot({path: resolve(outputDir, 'decision-trail-lower-desktop.png'), animations: 'disabled'});
    await page.setViewportSize({width: 390, height: 844});
    await page.emulateMedia({reducedMotion: 'reduce'});
    await trail.evaluate(e => e.scrollIntoView({block: 'start'}));
    await page.screenshot({path: resolve(outputDir, 'decision-trail-phone.png'), animations: 'disabled'});
    const rowsHeight = await group.locator('.research-trail-list').evaluate(e => e.getBoundingClientRect().height);
    await writeFile(resolve(outputDir, 'decision-trail-reading.json'), JSON.stringify({rowsHeight}, null, 2));
    assert(rowsHeight <= 500, `Three recent decisions must be comparable within one phone screen, rather than three repeated documents (${rowsHeight}px)`);
    for (const locale of ['zh-CN', 'en']) {
      await page.evaluate(value => localStorage.setItem('loopx-pw-locale', value), locale);
      await page.reload({waitUntil: 'domcontentloaded'});
      await history.getByRole('status').filter({hasText: '25 / 25'}).waitFor();
      await readLatePhase(locale, 'phone');
      const row = group.locator('[data-research-decision]').first();
      assert.match(await row.innerText(), locale === 'zh-CN' ? /停止 2.*保留 3/s : /Stopped 2.*Retained 3/s);
      await row.scrollIntoViewIfNeeded();
      await row.focus(); await row.press('Enter');
      const detail = history.locator('.research-history-detail');
      await detail.waitFor();
      assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-2-4');
      const original = detail.locator('.research-recorded-finding > .research-finding-sections');
      assert.match(await original.innerText(), /OBSERVATION: 对照未检验完整任务收益/);
      for (const text of ['STOP 0:', 'STOP 1:', 'RETAIN 0:', 'RETAIN 1:', 'RETAIN 2:']) assert((await original.innerText()).includes(text));
      assert.equal(await original.locator('li').count(), 6, 'The exact reader keeps every changed, stopped and retained item');
      if (locale === 'zh-CN') {
        await page.screenshot({path: resolve(outputDir, 'decision-trail-reader-phone.png'), animations: 'disabled'});
        await original.locator('dd').last().scrollIntoViewIfNeeded();
        await page.screenshot({path: resolve(outputDir, 'decision-trail-reader-tail-phone.png'), animations: 'disabled'});
      }
      await detail.press('Escape');
      await assertReturn(row);
      const returned = await row.boundingBox();
      assert(returned.y >= 0 && returned.y + returned.height <= 844, 'Return brings the original decision back into the reading viewport');
      const noChange = trail.locator('.research-trail-question').nth(1).locator('[data-research-decision]').first();
      await noChange.click();
      assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-1-4');
      assert.match(await original.innerText(), /STOP 0:/, 'A decision with no changed list still has complete stopped and retained evidence');
      await detail.press('Escape');
      await group.getByRole('button', {name: locale === 'zh-CN' ? '显示更早记录 · 2' : 'Show earlier records · 2', exact: true}).click();
      assert.equal(await group.locator('[data-research-decision]').count(), 5, 'Earlier decisions stay reachable');
      const oldest = group.locator('[data-research-decision]').last();
      await oldest.click();
      assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-2-0');
      await page.reload({waitUntil: 'domcontentloaded'});
      await history.getByRole('status').filter({hasText: '25 / 25'}).waitFor();
      await detail.waitFor();
      assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-2-0', 'Reload keeps the exact historical finding');
      await page.screenshot({path: resolve(outputDir, `decision-return-reader-${locale}.png`), animations: 'disabled'});
      await detail.press('Escape');
      await page.screenshot({path: resolve(outputDir, `decision-return-list-${locale}.png`), animations: 'disabled'});
      assert.equal(await group.locator('[data-research-decision]').count(), 5, 'Returning after reload reveals the historical decision, not only the latest three');
      await assertReturn(oldest);
      const historicalReturn = await oldest.boundingBox();
      assert(historicalReturn.y >= 0 && historicalReturn.y + historicalReturn.height <= 844, 'The reloaded historical entry returns to the reading viewport');
      await page.goBack(); await detail.waitFor();
      assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-2-0');
      await page.goForward(); await detail.waitFor({state: 'hidden'});
      await assertReturn(oldest);
      await oldest.click(); await detail.waitFor();
      await page.goBack(); await detail.waitFor({state: 'hidden'});
      await assertReturn(oldest);
      await oldest.click(); await detail.waitFor();
      await detail.press('Escape');
      const previousDecision = group.locator('[data-research-decision]').nth(3);
      await previousDecision.click(); await detail.waitFor();
      await page.goBack(); await detail.waitFor({state: 'hidden'});
      await assertReturn(previousDecision);
      await page.goBack(); await detail.waitFor();
      assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-2-0');
      await detail.press('Escape');
      await assertReturn(oldest);
      await page.goBack(); await detail.waitFor();
      await page.goBack(); await detail.waitFor({state: 'hidden'});
      await assertReturn(oldest);
      await trail.getByRole('button', {name: locale === 'zh-CN' ? '显示更多问题 · 1' : 'Show more questions · 1', exact: true}).click();
      const earlierQuestion = trail.locator('.research-trail-question').last();
      await earlierQuestion.getByRole('button', {name: locale === 'zh-CN' ? '显示更早记录 · 3' : 'Show earlier records · 3', exact: true}).click();
      const earlierDecision = earlierQuestion.getByRole('button', {name: /Comparison 3, decision 0/});
      await earlierDecision.click(); await page.reload({waitUntil: 'domcontentloaded'});
      await history.getByRole('status').filter({hasText: '25 / 25'}).waitFor();
      await detail.waitFor();
      assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-3-0');
      await detail.press('Escape');
      assert.equal(await trail.locator('.research-trail-question').count(), 4, 'A bookmarked finding also reveals its older question');
      assert.equal(await earlierQuestion.locator('[data-research-decision]').count(), 5);
      await assertReturn(earlierDecision);
      await page.screenshot({path: resolve(outputDir, `decision-return-earlier-question-${locale}.png`), animations: 'disabled'});
      if (locale === 'en') {
        await trail.evaluate(e => e.scrollIntoView({block: 'start'}));
        await page.screenshot({path: resolve(outputDir, 'decision-trail-english-phone.png'), animations: 'disabled'});
      }
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    }
    await page.setViewportSize({width: 1280, height: 900});
    const desktopOrigin = trail.locator('.research-trail-question').last().getByRole('button', {name: /Comparison 3, decision 0/});
    await desktopOrigin.click(); await page.reload({waitUntil: 'domcontentloaded'});
    await history.getByRole('status').filter({hasText: '25 / 25'}).waitFor();
    const desktopReader = history.locator('.research-history-detail');
    await desktopReader.waitFor();
    assert.equal(new URL(page.url()).searchParams.get('research_finding'), 'decision-3-0');
    await page.screenshot({path: resolve(outputDir, 'decision-return-reader-desktop.png'), animations: 'disabled'});
    await desktopReader.press('Escape');
    await assertReturn(desktopOrigin);
    await page.screenshot({path: resolve(outputDir, 'decision-return-list-desktop.png'), animations: 'disabled'});
    const readback = await (await page.request.get(`${owner.base}/fixture/readback`)).json();
    assert.equal(readback.source_unchanged, true);
    assert.equal(readback.mutation_attempts, 0, 'Reading and returning cannot perform a write');
  } finally {
    await page?.close();
    await owner?.close();
    await rm(directory, {recursive: true, force: true});
  }
}

export const researchHistoryScenario = {
  id: "research-history",
  async run({browser, collectCoverage, url, pairedBundle = false}) {
    // These readers start their own HTTP owners serving the same compiled UI in
    // both jobs. Only the last journey uses the selected build and coverage.
    if (!pairedBundle) await this.readCapturedHistory(browser);
    return this.readWorkspaceHistory({browser, collectCoverage, url});
  },
  async readCapturedHistory(browser) {
    await readElapsedTimePrecision(browser);
    await readDecisionTrail(browser);
    await readRevisedFinding(browser);
    // The ordinary journey uses the real source verifier and HTTP owner, with
    // no intercepted analysis response and no analysis process or Goal writes.
    const nativeOwner = await startHistoryOwner(legacyDashboardPath(repoRoot, "src/data/fixtures/research-native-readback.json"));
    const nativePage = await browser.newPage({viewport: {width: 1280, height: 900}});
    try {
      await nativePage.addInitScript(() => {
        if (!localStorage.getItem('loopx-pw-locale')) localStorage.setItem('loopx-pw-locale', 'zh-CN');
      });
      // A captured research reader has no execution services. Its home must
      // identify the read-only source, rather than diagnose the owner's machine.
      await nativePage.goto(`${nativeOwner.base}/chat/?view=overview&statusUrl=%2Fstatus.json`, {waitUntil: 'domcontentloaded'});
      await nativePage.locator('.personal-home-goal-card').filter({hasText: 'Synthetic research'}).waitFor();
      await nativePage.locator('.personal-status-source-meta .is-connected').waitFor();
      assert.match(await nativePage.locator('.personal-status-source').innerText(), /Research preview/);
      assert.equal(await nativePage.getByTestId('runtime-readiness').count(), 0, 'Reading captured research must not ask the owner to install an Agent runtime');
      assert.equal(await nativePage.locator('.personal-channel-composer').count(), 0, 'The read-only source offers no execution composer');
      await nativePage.screenshot({path: resolve(outputDir, 'research-readonly-home-desktop.png'), animations: 'disabled'});
      await nativePage.setViewportSize({width: 390, height: 844});
      assert(await nativePage.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      const sourceBadge = nativePage.locator('.personal-channel-header .personal-read-only-source');
      assert(await sourceBadge.locator('small').evaluate(e => {
        const range = document.createRange(); range.selectNodeContents(e);
        const text = range.getBoundingClientRect(), badge = e.parentElement.getBoundingClientRect();
        return text.left >= badge.left && text.right <= badge.right;
      }), 'The source name must not clip the visible read-only restriction');
      const sourceHelp = sourceBadge.getByRole('button', {name: 'Research preview · 只读', exact: true});
      await sourceHelp.focus();
      assert.match(await nativePage.getByRole('tooltip').innerText(), /执行控制在原运行环境/);
      await nativePage.keyboard.press('Escape');
      assert(await sourceHelp.evaluate(e => e === document.activeElement));
      await nativePage.screenshot({path: resolve(outputDir, 'research-readonly-home-mobile.png'), animations: 'disabled'});
      await nativePage.setViewportSize({width: 1280, height: 900});
      await nativePage.getByRole('button', {name: '对话', exact: true}).click();
      const emptyConversation = nativePage.locator('.personal-timeline-empty');
      await emptyConversation.waitFor();
      assert.match(await emptyConversation.innerText(), /对话记录/);
      assert.equal(await emptyConversation.locator('p, button, a').count(), 0, 'A read-only empty conversation must not invite an unavailable execution action');
      assert.equal(await nativePage.locator('.personal-channel-composer').count(), 0);
      await nativePage.evaluate(() => localStorage.setItem('loopx-pw-locale', 'en'));
      await nativePage.reload({waitUntil: 'domcontentloaded'});
      await nativePage.getByText('No conversation records', {exact: true}).waitFor();
      await sourceBadge.getByRole('button', {name: 'Research preview · Read only', exact: true}).focus();
      assert.match(await nativePage.getByRole('tooltip').innerText(), /execution remains on its source/);
      await nativePage.keyboard.press('Escape');
      assert.equal(await emptyConversation.locator('p, button, a').count(), 0);
      await nativePage.evaluate(() => localStorage.setItem('loopx-pw-locale', 'zh-CN'));
      const query = new URLSearchParams({goalId: 'synthetic-research-readback', view: 'research', statusUrl: '/status.json?goal_id=synthetic-research-readback'});
      await nativePage.goto(`${nativeOwner.base}/chat/?${query}`, {waitUntil: 'domcontentloaded'});
      const native = nativePage.getByRole('region', {name: '原生测量', exact: true});
      await native.waitFor();
      assert.match(await nativePage.locator('.personal-status-source').innerText(), /Research preview/, 'Goal-scoped reads preserve the read-only source');
      assert.match(await native.innerText(), /2 \/ 3.*项有效结果/s);
      assert.equal(await native.locator('[data-native-point="best_valid"] strong').textContent(), '3');
      assert.equal(await native.locator('[data-native-point="initial"] strong').textContent(), '7');
      assert.match(await native.locator('[data-native-point="retained"]').innerText(), /未知/);
      assert(await native.locator('[data-native-point="best_valid"] strong').evaluate(e => parseFloat(getComputedStyle(e).fontSize) >= 32));
      assert(await native.locator('[data-native-point="initial"] strong').evaluate(e => parseFloat(getComputedStyle(e).fontSize) >= 16));
      assert.match(await native.locator('.research-native-scope').innerText(), /UTC/);
      assert.doesNotMatch(await native.locator('.research-native-scope').innerText(), /T00:00:00Z/);
      assert.equal(await native.locator('.research-native-basis').evaluate(e => e.open), false);
      assert.equal(await nativePage.locator('.research-progress-basis').evaluate(e => e.open), false);
      const pendingScope = nativePage.locator('.research-progress-scope');
      assert.equal(await pendingScope.innerText(), '尚无分析器判读', 'Prepared input counts cannot be mistaken for completed judgments');
      const pendingHelp = nativePage.getByRole('button', {name: '所选范围尚未分析', exact: true});
      await pendingHelp.focus();
      assert.match(await nativePage.getByRole('tooltip').innerText(), /分析输入 · \d+ 个片段/);
      await nativePage.keyboard.press('Escape');
      assert.equal(await nativePage.locator('.research-progress > header .context-help-trigger').count(), 1, 'Result state and interpretation share one heading help entry');
      await nativePage.screenshot({path: resolve(outputDir, 'research-native-default-desktop.png'), animations: 'disabled'});
      await native.getByRole('button', {name: /首次提交.*查看原始证据/}).click();
      const original = nativePage.getByRole('region', {name: '引用原文', exact: true});
      await original.waitFor();
      await original.getByText(/Synthetic baseline: candidate-one measured error 7 points/).waitFor();
      assert.match(await original.innerText(), /Synthetic baseline: candidate-one measured error 7 points/);
      await original.press('Escape');
      assert.equal(await nativePage.locator('.research-analysis').count(), 0, 'Reading a native citation does not open or run model analysis');
      await nativePage.setViewportSize({width: 390, height: 844});
      await native.getByRole('heading', {name: '原生测量', exact: true}).click();
      await nativePage.evaluate(() => {for (const e of document.querySelectorAll('*')) if (e.scrollTop) e.scrollTop = 0;});
      assert(await nativePage.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await nativePage.screenshot({path: resolve(outputDir, 'research-native-default-mobile.png'), animations: 'disabled'});
      const readback = await (await nativePage.request.get(`${nativeOwner.base}/fixture/readback`)).json();
      assert.equal(readback.source_unchanged, true);
      assert.equal(readback.mutation_attempts, 0);
      for (const method of ['POST', 'PUT', 'DELETE']) {
        const refused = await nativePage.request.fetch(`${nativeOwner.base}/api/chat/turns`, {method, data: {agent_id: 'codex', text: 'Synthetic request'}});
        assert.equal(refused.status(), 405, 'Source presentation never grants execution writes');
      }
      const fenced = await (await nativePage.request.get(`${nativeOwner.base}/fixture/readback`)).json();
      assert.equal(fenced.source_unchanged, true);
      assert.equal(fenced.mutation_attempts, 3);
    } finally {
      await nativePage.close();
      await nativeOwner.close();
    }
    // Saved synthesis crosses the actual qualification/process/HTTP boundary.
    // Its fixture is synthetic: these checks qualify reading and provenance,
    // not the scientific usefulness of a real model's interpretation.
    const synthesisOwner = await startHistoryOwner(legacyDashboardPath(repoRoot, "src/data/fixtures/research-synthesis-readback.json"));
    const synthesisPage = await browser.newPage({viewport: {width: 1280, height: 900}, hasTouch: true});
    try {
      await synthesisPage.addInitScript(() => {if (!localStorage.getItem('loopx-pw-locale')) localStorage.setItem('loopx-pw-locale', 'zh-CN');});
      const query = new URLSearchParams({goalId: 'synthetic-research-readback', view: 'research', statusUrl: '/status.json?goal_id=synthetic-research-readback'});
      await synthesisPage.goto(`${synthesisOwner.base}/chat/?${query}`, {waitUntil: 'domcontentloaded'});
      const synthesis = synthesisPage.getByRole('region', {name: '研究汇报', exact: true});
      await synthesis.waitFor();
      assert.match(await synthesis.innerText(), /积极信号.*最终保留.*仍未知/s);
      assert.equal(await synthesis.locator('.research-synthesis-finding').count(), 2);
      assert(await synthesis.locator('.research-synthesis-summary').evaluate(e => parseFloat(getComputedStyle(e).fontSize) >= 16), 'Main research account must be readable body text');
      assert.equal(await synthesis.locator('details[open]').count(), 0, 'Ordinary reading starts with observations; reasoning is optional detail');
      const authorship = synthesis.getByRole('button', {name: 'Agent 分析 · 未校准', exact: true});
      await authorship.focus();
      await synthesisPage.getByRole('tooltip').getByText(/引用可读不等于解释已被独立核验/).waitFor();
      await synthesisPage.keyboard.press('Escape');
      assert(await authorship.evaluate(e => e === document.activeElement), 'Dismissing provenance keeps the ordinary report in focus');
      await authorship.evaluate(e => e.blur());
      await synthesisPage.mouse.move(1, 1);
      assert.equal(await synthesisPage.locator('.research-effect-metrics:visible').count(), 0, 'Metric counts do not replace the research account');
      const processJudgments = synthesisPage.locator('.research-progress > details').filter({hasText: '六项过程判读'});
      assert.equal(await processJudgments.count(), 1, 'Ordinary reading retains process judgments when the report has its own reading layer');
      assert.equal(await processJudgments.evaluate(e => e.open), false, 'Process judgments remain optional detail');
      await processJudgments.locator(':scope > summary').click();
      assert.equal(await processJudgments.locator('[data-metric]').count(), 6);
      assert.match(await processJudgments.locator('[data-metric="evidence_adoption"]').getAttribute('aria-label'), /0 \/ 1.*未知 1/);
      assert.match(await processJudgments.locator('[data-metric="goal_alignment"]').getAttribute('aria-label'), /不适用/);
      await processJudgments.locator(':scope > summary').click();
      assert.equal(await synthesisPage.locator('.research-effect-metrics:visible').count(), 0);
      await synthesisPage.evaluate(() => {for (const e of document.querySelectorAll('*')) if (e.scrollTop) e.scrollTop = 0;});
      assert(await synthesisPage.evaluate(() => {
        const summary = document.querySelector('.research-synthesis-summary').getBoundingClientRect();
        const viewport = document.querySelector('.personal-channel-scroll').getBoundingClientRect();
        return summary.top >= viewport.top && summary.bottom <= viewport.bottom;
      }), 'The first viewport answers what the study found, including its unknowns');
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-synthesis-ordinary-desktop.png'), animations: 'disabled'});
      assert(await synthesisPage.evaluate(() => {
        const results = document.querySelector('.research-progress');
        const report = document.querySelector('.research-synthesis');
        const history = document.querySelector('.research-history-heading');
        return Boolean(results && report && history
          && (report.compareDocumentPosition(results) & Node.DOCUMENT_POSITION_FOLLOWING)
          && (results.compareDocumentPosition(history) & Node.DOCUMENT_POSITION_FOLLOWING));
      }), 'The report answers the research question before readers inspect measurements and history');
      const reading = synthesisPage.getByRole('navigation', {name: '研究阅读', exact: true});
      await reading.getByRole('button', {name: '汇报', exact: true}).click();
      assert(await synthesisPage.evaluate(() => document.activeElement?.contains(document.querySelector('.research-synthesis'))));
      await reading.getByRole('button', {name: '指标', exact: true}).click();
      assert(await synthesisPage.evaluate(() => document.activeElement?.contains(document.querySelector('.research-progress'))));
      await synthesis.locator('.research-synthesis-finding > summary').first().click();
      // A reader must be able to separate the observed result from its
      // interpretation in both reading modes, including stacked narrow views.
      const assertFindingAccount = async reader => {
        const account = reader.locator('.research-report-account').first();
        const observed = account.locator(':scope > div').nth(0);
        const interpreted = account.locator(':scope > div').nth(1);
        assert(await observed.getByRole('heading', {name: '观察与依据', exact: true}).isVisible());
        assert.match(await observed.innerText(), /第三次候选误差为 3.*第二次候选无效/s);
        assert.equal(await observed.getByRole('button', {name: /^证据 1: facts/}).count(), 1);
        assert(await interpreted.getByRole('heading', {name: '解释', exact: true}).isVisible());
        assert.match(await interpreted.innerText(), /尚不能定位机制.*随机波动/s);
        assert.equal(await interpreted.getByRole('button', {name: /^证据/}).count(), 0, 'An observation citation must not label the interpretation as proven');
      };
      await assertFindingAccount(synthesis);
      await synthesis.getByRole('button', {name: /^证据 1: facts/}).first().click();
      const source = synthesisPage.getByRole('region', {name: '引用原文', exact: true});
      await source.waitFor();
      await source.getByText(/Synthetic baseline: candidate-one/).waitFor();
      assert.match(await source.innerText(), /Synthetic baseline.*Synthetic later result/s);
      await source.press('Escape');
      assert.equal(await synthesisPage.getByRole('region', {name: '轨迹深度分析', exact: true}).count(), 0);
      await synthesisPage.setViewportSize({width: 390, height: 844});
      await assertFindingAccount(synthesis);
      await synthesis.locator('.research-synthesis-finding > summary').first().click();
      await synthesisPage.evaluate(() => {for (const e of document.querySelectorAll('*')) if (e.scrollTop) e.scrollTop = 0;});
      assert(await synthesisPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      assert(await synthesisPage.evaluate(() => {
        const summary = document.querySelector('.research-synthesis-summary').getBoundingClientRect();
        const viewport = document.querySelector('.personal-channel-scroll').getBoundingClientRect();
        return summary.top >= viewport.top && summary.bottom <= viewport.bottom;
      }), 'A narrow first viewport retains the substantive report instead of only metric labels');
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-synthesis-ordinary-mobile.png'), animations: 'disabled'});
      await reading.getByRole('button', {name: '汇报', exact: true}).click();
      await synthesisPage.mouse.move(1, 1);
      if (await synthesisPage.locator('.context-help-popover:popover-open').count()) await synthesisPage.keyboard.press('Escape');
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-synthesis-report-mobile.png'), animations: 'disabled'});
      await synthesisPage.getByRole('button', {name: '深入解读', exact: true}).click();
      const analysis = synthesisPage.getByRole('region', {name: '轨迹深度分析', exact: true});
      await analysis.waitFor();
      assert.equal(await synthesisPage.getByRole('region', {name: '研究汇报', exact: true}).count(), 1, 'One reading focus when expanded');
      assert.match(await analysis.innerText(), /竞争解释.*随机波动/s);
      await assertFindingAccount(analysis);
      const unretained = analysis.locator('.research-report-account').nth(1);
      assert.match(await unretained.innerText(), /原始记录没有保留信息.*保留结果未知/s);
      assert.equal(await unretained.getByRole('heading', {name: '竞争解释', exact: true}).count(), 0, 'Missing alternatives are not filled with an invented explanation');
      const savedOverview = await analysis.locator('.research-synthesis-summary').innerText();
      // Saved links and the first return from another view preserve reading.
      // Exercise a fresh panel mount at each width, then repeat the round trip.
      for (const viewport of [{width: 390, height: 844}, {width: 1280, height: 900}]) {
        await synthesisPage.setViewportSize(viewport);
        await synthesisPage.reload({waitUntil: 'domcontentloaded'});
        await analysis.locator('.research-synthesis-summary').waitFor();
        assert.match(await analysis.locator('.analysis-report-meta').innerText(), /固定窗口.*3 个研究片段.*定向抽样/s,
          'The selected report identity, episode count and partial sampling remain visible');
        const scopeHelp = analysis.getByRole('button', {name: '分析范围', exact: true});
        await scopeHelp.hover();
        await synthesisPage.getByRole('tooltip').waitFor({state: 'visible'});
        await synthesisPage.getByRole('tooltip').hover();
        await synthesisPage.keyboard.press('Escape');
        await scopeHelp.focus();
        const scopeInfo = synthesisPage.getByRole('tooltip');
        await scopeInfo.getByText('Agent 分析 · 未校准', {exact: true}).waitFor();
        assert.match(await scopeInfo.innerText(), /不代表全程.*引用存在不代表模型解释已被独立核验/s);
        await synthesisPage.keyboard.press('Escape');
        assert(await scopeHelp.evaluate(e => e === document.activeElement));
        assert(await analysis.isVisible(), 'Closing scope help does not close the report');
        if (viewport.width === 390) {
          await scopeHelp.tap();
          await scopeInfo.waitFor({state: 'visible'});
          assert(await scopeInfo.evaluate(e => e.scrollWidth <= e.clientWidth + 1), 'The same full scope explanation is readable by touch');
          await synthesisPage.keyboard.press('Escape');
        }
        await analysis.evaluate(e => e.scrollIntoView({block: 'start'}));
        assert(await analysis.locator('.research-report-account').first().locator(':scope > div').nth(1).locator('p').evaluate(e => {
          const body = e.closest('.personal-channel-scroll').getBoundingClientRect(), paragraph = e.getBoundingClientRect();
          return paragraph.top >= body.top && paragraph.bottom <= body.bottom;
        }), 'The first short finding exposes both its observation and interpretation without scrolling past repeated metadata');
        await synthesisPage.screenshot({path: resolve(outputDir, `research-deep-link-${viewport.width}.png`), animations: 'disabled'});
        assert(await analysis.locator('.research-synthesis-summary').evaluate(e => {
          const box = e.getBoundingClientRect();
          return box.top >= 0 && box.bottom <= innerHeight - 48;
        }), 'A saved deep-report link reveals the actual account in the first viewport');
        const laterFinding = analysis.locator('.research-report-finding').last();
        for (let visit = 0; visit < 2; visit++) {
          const readingTop = await laterFinding.evaluate(async e => {
            e.scrollIntoView({block: 'center'});
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            return e.getBoundingClientRect().top;
          });
          await synthesisPage.getByRole('button', {name: '任务', exact: true}).click();
          await synthesisPage.getByRole('button', {name: '研究', exact: true}).click();
          // The existing panel entrance animation must settle before measuring.
          await synthesisPage.waitForFunction(top => {
            const finding = document.querySelector('.personal-goal-view-panel:not([hidden]) .research-report-finding:last-child');
            return finding && Math.abs(finding.getBoundingClientRect().top - top) < 3;
          }, readingTop);
        }
      }
      await synthesisPage.setViewportSize({width: 390, height: 844});
      assert(await analysis.locator('.research-report-tabs').evaluate(tabs => {
        const overview = tabs.parentElement.querySelector('.research-synthesis-summary');
        return Boolean(overview && (tabs.compareDocumentPosition(overview) & Node.DOCUMENT_POSITION_FOLLOWING));
      }), 'Choose findings or experiments before reading a potentially long overview');
      await analysis.getByRole('tab', {name: /结论与解释/}).focus();
      await synthesisPage.keyboard.press('ArrowRight');
      assert.equal(await analysis.getByRole('tab', {name: /下一步实验/}).getAttribute('aria-selected'), 'true');
      assert.equal(await analysis.locator('.research-synthesis-summary').count(), 0, 'Experiment reading starts with the experiment instead of repeating the report overview');
      assert.match(await analysis.innerText(), /固定条件.*随机序列.*推翻解释的结果/s);
      assert.equal(await analysis.locator('.analysis-method').first().evaluate(e => e.open), false, 'Episode judgments remain available as secondary verification');
      await synthesisPage.mouse.move(1, 1);
      if (await synthesisPage.locator('.context-help-popover:popover-open').count()) await synthesisPage.keyboard.press('Escape');
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-synthesis-deep-mobile.png'), animations: 'disabled'});
      await synthesisPage.setViewportSize({width: 1280, height: 900});
      await analysis.getByRole('tab', {name: /结论与解释/}).click();
      assert.equal(await analysis.locator('.research-synthesis-summary').innerText(), savedOverview, 'Returning to findings restores the complete saved overview');
      await assertFindingAccount(analysis);
      await analysis.evaluate(e => e.scrollIntoView({block: 'start'}));
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-synthesis-deep-desktop.png'), animations: 'disabled'});
      // The report already declares its episode lineage. Follow those exact
      // identities, not the whole Goal's history or a title/time heuristic.
      const review = analysis.locator('.analysis-method').first();
      const related = analysis.locator('.research-report-finding .research-review-episodes').first();
      await related.click();
      assert.deepEqual(await review.locator('[data-analysis-episode]').evaluateAll(rows => rows.map(row => row.dataset.analysisEpisode)), ['search-episode', 'control-episode']);
      assert.equal(await review.locator('.analysis-episode[open]').getAttribute('data-analysis-episode'), 'search-episode');
      await synthesisPage.waitForFunction(() => document.activeElement?.closest('[data-analysis-episode]')?.dataset.analysisEpisode === 'search-episode');
      assert.match(await review.innerText(), /证据不足/);
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-related-episodes-desktop.png'), animations: 'disabled'});
      await review.locator('.analysis-episode[open] .analysis-citations button').first().click();
      await source.getByText(/Synthetic baseline: candidate-one/).waitFor();
      await source.press('Escape');
      await synthesisPage.waitForFunction(() => document.activeElement?.closest('[data-analysis-episode]')?.dataset.analysisEpisode === 'search-episode');
      await review.getByRole('button', {name: '返回汇报', exact: true}).click();
      assert.equal(await review.evaluate(e => e.open), false);
      assert(await related.evaluate(e => e === document.activeElement));

      const retention = analysis.locator('.research-report-finding .research-review-episodes').nth(1);
      await retention.click();
      assert.deepEqual(await review.locator('[data-analysis-episode]').evaluateAll(rows => rows.map(row => row.dataset.analysisEpisode)), ['retention-episode']);
      assert.match(await review.locator('.analysis-episode[open]').innerText(), /证据不足/);
      await review.getByRole('button', {name: '显示全部片段', exact: true}).click();
      assert.deepEqual(await review.locator('[data-analysis-episode]').evaluateAll(rows => rows.map(row => row.dataset.analysisEpisode)), ['search-episode', 'control-episode', 'retention-episode']);
      assert.equal(await review.getByRole('status', {name: '全部片段', exact: true}).innerText(), '3 / 3', 'The reading scope describes the episodes actually shown');
      const subset = review.getByRole('button', {name: '只看相关片段', exact: true});
      assert(await subset.evaluate(e => e === document.activeElement), 'Changing scope retains the same control focus');
      await subset.click();
      assert.deepEqual(await review.locator('[data-analysis-episode]').evaluateAll(rows => rows.map(row => row.dataset.analysisEpisode)), ['retention-episode']);
      assert.equal(await review.getByRole('status', {name: '相关片段', exact: true}).innerText(), '1 / 3');
      await review.getByRole('button', {name: '返回汇报', exact: true}).click();
      assert(await retention.evaluate(e => e === document.activeElement));

      await related.click();
      const nextExperiments = analysis.getByRole('tab', {name: /下一步实验/});
      await nextExperiments.click();
      await review.getByRole('button', {name: '返回汇报', exact: true}).click();
      assert(await nextExperiments.evaluate(e => e === document.activeElement), 'A removed report trigger returns to the current report tab');
      const experiment = analysis.locator('.research-report-experiment .research-review-episodes').first();
      await synthesisPage.setViewportSize({width: 390, height: 844});
      await experiment.click();
      assert.deepEqual(await review.locator('[data-analysis-episode]').evaluateAll(rows => rows.map(row => row.dataset.analysisEpisode)), ['control-episode']);
      assert(await synthesisPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      assert(await review.locator('.analysis-episode[open] > summary').evaluate(row => row.getBoundingClientRect().top < innerHeight - 80), 'The chosen episode is visible after a narrow-screen jump');
      assert(await review.locator('.analysis-episode[open] > summary').evaluate(row => {
        const name = row.querySelector('.analysis-episode-name').getBoundingClientRect();
        const verdict = row.querySelector('.analysis-episode-verdict').getBoundingClientRect();
        return verdict.top >= name.bottom;
      }), 'Narrow episode verdicts reflow below the full selected question');
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-related-episodes-mobile.png'), animations: 'disabled'});
      await review.getByRole('button', {name: '返回汇报', exact: true}).click();
      assert(await experiment.evaluate(e => e === document.activeElement));
      assert.equal(await analysis.getByRole('tab', {name: /下一步实验/}).getAttribute('aria-selected'), 'true');
      await synthesisPage.setViewportSize({width: 1280, height: 900});
      const packBeforeHistory = new URL(synthesisPage.url()).searchParams.get('research_pack');
      await analysis.getByRole('button', {name: '研究历程', exact: true}).click();
      assert.equal(await analysis.count(), 0);
      assert.equal(new URL(synthesisPage.url()).searchParams.get('research_pack'), packBeforeHistory);
      await synthesisPage.waitForFunction(() => document.activeElement?.classList.contains('research-history-heading'));
      await reading.getByRole('button', {name: '汇报', exact: true}).click();
      await synthesisPage.getByRole('button', {name: '深入解读', exact: true}).click();
      await analysis.getByRole('button', {name: '关闭分析', exact: true}).click();
      await synthesisPage.waitForFunction(() => document.activeElement?.textContent?.includes('深入解读'));
      await synthesisPage.evaluate(() => localStorage.setItem('loopx-pw-locale', 'en'));
      await synthesisPage.reload({waitUntil: 'domcontentloaded'});
      await synthesisPage.setViewportSize({width: 390, height: 844});
      await synthesisPage.getByRole('button', {name: 'Read deeper', exact: true}).click();
      const english = synthesisPage.getByRole('region', {name: 'Trajectory analysis', exact: true});
      await english.waitFor();
      assert.match(await english.locator('.analysis-report-meta').innerText(), /3 research episodes.*Purposive sample/);
      await english.getByRole('button', {name: 'Analysis scope', exact: true}).focus();
      await synthesisPage.getByRole('tooltip').getByText('Agent analysis · uncalibrated', {exact: true}).waitFor();
      await synthesisPage.keyboard.press('Escape');
      assert(await english.getByRole('button', {name: 'Research history', exact: true}).isVisible());
      const englishAccount = english.locator('.research-report-account').first();
      assert(await englishAccount.getByRole('heading', {name: 'Observation and evidence', exact: true}).isVisible());
      assert(await englishAccount.getByRole('heading', {name: 'Interpretation', exact: true}).isVisible());
      assert.match(await englishAccount.locator(':scope > div').nth(1).innerText(), /mechanism remains unresolved.*Random variation/s);
      const englishReview = english.locator('.analysis-method').first();
      const englishOrigin = english.locator('.research-report-finding .research-review-episodes').first();
      await englishOrigin.click();
      assert.equal(await englishReview.getByRole('status', {name: 'Related episodes', exact: true}).innerText(), '2 / 3');
      await englishReview.getByRole('button', {name: 'Show all episodes', exact: true}).click();
      assert.equal(await englishReview.getByRole('status', {name: 'All episodes', exact: true}).innerText(), '3 / 3');
      await englishReview.getByRole('button', {name: 'Related episodes only', exact: true}).click();
      assert.deepEqual(await englishReview.locator('[data-analysis-episode]').evaluateAll(rows => rows.map(row => row.dataset.analysisEpisode)), ['search-episode', 'control-episode']);
      assert.match(await englishReview.locator('[data-analysis-episode="control-episode"] > summary').innerText(), /Unknown 1/);
      await synthesisPage.screenshot({path: resolve(outputDir, 'research-related-episodes-mobile-en.png'), animations: 'disabled'});
      await englishReview.getByRole('button', {name: 'Back to report', exact: true}).click();
      assert(await englishOrigin.evaluate(e => e === document.activeElement));

      // Reading a remote source and executing on it are separate facts. Keep
      // the real saved HTTP/store result, changing only source identity and
      // explicit transport observations for the negative/recovery cases.
      const readonlyStatus = `${synthesisOwner.base}/status.json?goal_id=synthetic-research-readback`;
      await synthesisPage.route(target => target.pathname === '/status.json', async route => {
        if (new URL(route.request().url()).searchParams.get('view') === 'workspace-directory') {
          return route.fulfill({status: 404, json: {error: 'Use the complete captured status source'}});
        }
        const response = await route.fetch(), value = await response.json();
        value.local_dashboard_api = {...value.local_dashboard_api, read_only_sources: [
          {id: 'research-readonly', label: 'Read-only research', status_url: readonlyStatus},
        ]};
        await route.fulfill({response, json: value});
      });
      let readonlyState = 'saved', readonlyWrites = 0;
      await synthesisPage.route(target => target.pathname === '/api/chat/research-analysis', async route => {
        if (route.request().method() !== 'GET') {
          readonlyWrites++;
          return route.fulfill({status: 405, json: {error: 'Read-only source'}});
        }
        if (readonlyState === 'read-error') return route.fulfill({status: 503, json: {error: 'Synthetic read failure'}});
        const response = await route.fetch(), value = await response.json();
        assert.notEqual(value.execution_enabled, true, 'The isolated owner does not enable model dispatch');
        if (readonlyState === 'empty' || readonlyState === 'failed') value.pack.result = null;
        if (readonlyState === 'empty') value.pack.job = null;
        if (readonlyState === 'failed') value.pack.job = {status: 'failed', attempt: 2,
          analysis_wall_seconds: 4, usage: {input_tokens: 10, output_tokens: 5}};
        if (readonlyState === 'running') value.pack.job = {status: 'running', attempt: 2};
        if (readonlyState === 'changed') Object.assign(value.pack, {availability: 'unavailable', reason_code: 'source_changed'});
        await route.fulfill({response, json: value});
      });
      const readonlyQuery = new URLSearchParams({goalId: 'synthetic-research-readback', view: 'research',
        research_analysis: 'synthetic-research-readback', statusUrl: readonlyStatus});
      const readonlyPanel = synthesisPage.locator('.research-analysis');
      for (const [locale, unavailableText, emptyText] of [
        ['zh-CN', '分析暂不可用，请刷新重试。', '此来源尚无已保存的分析。'],
        ['en', 'Analysis is unavailable; refresh to retry.', 'This source has no saved analysis yet.'],
      ]) {
        readonlyState = 'saved';
        await synthesisPage.evaluate(locale => localStorage.setItem('loopx-pw-locale', locale), locale);
        await synthesisPage.goto(`${synthesisOwner.base}/chat/?${readonlyQuery}`, {waitUntil: 'domcontentloaded'});
        await readonlyPanel.locator('.research-report-tabs').waitFor();
        assert.equal(await readonlyPanel.getByText(unavailableText, {exact: true}).count(), 0,
          'A readable saved report is not unavailable merely because this source cannot execute');
        readonlyState = 'empty';
        await synthesisPage.reload({waitUntil: 'domcontentloaded'});
        await readonlyPanel.getByText(emptyText, {exact: true}).waitFor();
        assert.equal(await readonlyPanel.locator('.analysis-primary').count(), 0,
          'A read-only empty source offers reading recovery instead of a generation action');
        assert.equal(await readonlyPanel.getByText(unavailableText, {exact: true}).count(), 0);
        if (locale === 'zh-CN') {
          await readonlyPanel.evaluate(e => e.scrollIntoView({block: 'start', behavior: 'instant'}));
          await synthesisPage.screenshot({path: resolve(outputDir, 'readonly-analysis-empty-phone.png'), animations: 'disabled'});
        }
      }
      await synthesisPage.evaluate(() => localStorage.setItem('loopx-pw-locale', 'zh-CN'));
      readonlyState = 'running';
      await synthesisPage.reload({waitUntil: 'domcontentloaded'});
      const cancelAnalysis = readonlyPanel.getByRole('button', {name: '取消分析', exact: true});
      await cancelAnalysis.waitFor({state: 'attached'});
      assert(await cancelAnalysis.isDisabled(),
        'A stored running receipt cannot enable cancellation on a read-only source');
      await readonlyPanel.evaluate(e => e.scrollIntoView({block: 'start', behavior: 'instant'}));
      await synthesisPage.screenshot({path: resolve(outputDir, 'readonly-analysis-running-phone.png'), animations: 'disabled'});
      readonlyState = 'failed';
      await synthesisPage.reload({waitUntil: 'domcontentloaded'});
      await readonlyPanel.getByText('上次分析未完成；失败记录已保留。', {exact: true}).waitFor();
      assert.match(await readonlyPanel.getByLabel('本次分析用量').innerText(), /4\.0s.*10.*5/s);
      assert.equal(await readonlyPanel.getByRole('button', {name: '重试分析', exact: true}).count(), 0);
      await readonlyPanel.evaluate(e => e.scrollIntoView({block: 'start', behavior: 'instant'}));
      await synthesisPage.screenshot({path: resolve(outputDir, 'readonly-analysis-failed-phone.png'), animations: 'disabled'});
      readonlyState = 'changed';
      await synthesisPage.reload({waitUntil: 'domcontentloaded'});
      await readonlyPanel.getByText('原始来源已变化；保留历史分析，重新核对后才能再次分析。', {exact: true}).waitFor();
      await readonlyPanel.locator('.research-report-tabs').waitFor();
      readonlyState = 'saved';
      await synthesisPage.reload({waitUntil: 'domcontentloaded'});
      await readonlyPanel.locator('.research-report-tabs').waitFor();
      readonlyState = 'read-error';
      await readonlyPanel.getByRole('button', {name: '刷新分析结果', exact: true}).click();
      await readonlyPanel.getByRole('alert').filter({hasText: '刷新失败，保留上次结果。'}).waitFor();
      await readonlyPanel.locator('.research-report-tabs').waitFor();
      readonlyState = 'saved';
      await readonlyPanel.getByRole('button', {name: '重试读取', exact: true}).click();
      await readonlyPanel.getByRole('alert').waitFor({state: 'hidden'});
      assert.equal(readonlyWrites, 0, 'Reading, failed reads and readonly job observations never request execution');
      const readback = await (await synthesisPage.request.get(`${synthesisOwner.base}/fixture/readback`)).json();
      assert.equal(readback.source_unchanged, true);
      assert.equal(readback.mutation_attempts, 0, 'Reading either layer and citations starts no model or state write');
    } finally {
      await synthesisPage.close();
      await synthesisOwner.close();
    }
  },
  async readWorkspaceHistory({browser, collectCoverage, url}) {
    const capture = JSON.parse(await readFile(legacyDashboardPath(repoRoot, "src/data/fixtures/edgebench-research-history.json")));
    let owner = await startHistoryOwner([
      "edgebench-research-history.json", "edgebench-graph-checkpoint-history.json", "edgebench-ad-checkpoint-history.json",
    ].map(name => legacyDashboardPath(repoRoot, "src/data/fixtures", name)));
    let collisionOwner, emptyOwner, temporary;
    let context;
    const pages = [];
    const findingReads = [];
    let unavailable = false;
    let analysisFixture = false, holdOldAnalysis = false, slowStarted, releaseOld, oldDelivered;
    let holdCitation = false, failedCitation = false, citationStarted, releaseCitation;
    let unavailableAnalysis = false, failedAnalysisPack = "a", episodeMetadataLimit = null, comparisonFixture = false;
    let analysisWrites = 0, analysisReads = 0, localizedFixture = false, continuationFixture = false, equivalentContinuation = false;
    let versionComparison = "shared", inputShare;
    let unavailableTask = false;
    const taskReads = [];
    try {
      // Live refreshes can keep the network busy. Each navigation below waits
      // for its own history, detail or action before checking page state.
      const navigation = {waitUntil: "domcontentloaded"};
      context = await openWorkspacePage(browser, url, {collectCoverage, gotoWaitUntil: navigation.waitUntil, beforeGoto: async (_, page) => {
        await page.route("**/api/chat/research-analysis**", async route => {
          if (route.request().method() !== "GET") {analysisWrites++; return route.fulfill({status: 403, json: {error: "Read-only presentation fixture"}});}
          analysisReads++;
          if (!analysisFixture) return route.fulfill({json: {ok: true, catalog: {availability: "unavailable", reason_code: "no_available_pack", default_pack_id: null, packs: []}, pack: null}});
          const query = new URL(route.request().url()).searchParams;
          const language = query.get('output_language');
          if (language === null && new URL(route.request().url()).pathname === '/api/chat/research-analysis') {
            const original = analysisReadback(["b", "c", "d"].find(id => query.get("pack_id") === id.repeat(64)) ?? "a");
            original.pack.result = null; original.pack.job = null;
            return route.fulfill({json: original});
          }
          assert(['zh', 'en'].includes(language), 'Language-scoped analysis and citation reads retain their requested language');
          if (new URL(route.request().url()).pathname.endsWith('/citation')) {
            if (holdCitation) {citationStarted(); await new Promise(resolve => {releaseCitation = resolve;});}
            if (failedCitation) return route.fulfill({status: 503, json: {error: 'Synthetic citation transport unavailable'}});
            return route.fulfill({json: {
              source_id: 'source', first_line: 1, last_line: 2, artifact: 'facts.txt', applicability: 'current',
              text: 'Synthetic original evidence.\nDiagnostic measurements do not test native utility.'
            }});
          }

          const selected = ["b", "c", "d"].find(id => query.get("pack_id") === id.repeat(64)) ?? "a";
          if (holdOldAnalysis && selected === "a") {slowStarted(); await new Promise(resolve => {releaseOld = resolve;});}
          const readback = comparisonFixture ? comparisonReadback() : analysisReadback(selected);
          if (inputShare !== undefined) {
            const usage = readback.pack.solver_usage.projection;
            Object.assign(usage, {input_tokens: 1_000_000, cached_input_tokens: 600_000, uncached_input_tokens: 400_000, loopx_input: inputShare});
            Object.assign(usage.turns[0].usage, {input_tokens: usage.input_tokens, cached_input_tokens: usage.cached_input_tokens, uncached_input_tokens: usage.uncached_input_tokens});
            usage.request_coverage = {method: 'codex_request_reconciliation_v1', status: 'verified', counter_basis: 'all_requests',
              unique_requests: 1, compaction_requests: 0, duplicate_records: 0, counter_observations: 1, observed_through: usage.end,
              all_requests: {input_tokens: usage.input_tokens, cached_input_tokens: usage.cached_input_tokens, cache_write_input_tokens: 0,
                output_tokens: usage.output_tokens, reasoning_output_tokens: 0, total_tokens: usage.input_tokens + usage.output_tokens},
              compaction: {input_tokens: 0, cached_input_tokens: 0, cache_write_input_tokens: 0, output_tokens: 0, reasoning_output_tokens: 0, total_tokens: 0}};
          }
          if (continuationFixture) {
            const p = readback.pack, base = selected === 'b';
            p.pack_id = (base ? 'b' : 'a').repeat(64);
            p.analysis_key = (base ? '8' : '9').repeat(64);
            p.scope = {...p.scope, revision: base ? 'original-capture' : 'later-evidence', window: base ? '09:00–12:00' : '09:00–14:00'};
            p.result.scope = p.scope; p.result.analysis_key = p.analysis_key;
            p.title = base ? 'Synthetic original analysis' : 'Synthetic analysis with later evidence';
            if (!base) p.continuation = {
              base_pack_id: 'b'.repeat(64), base_analysis_key: '8'.repeat(64), base_title: 'Synthetic original analysis',
              base_scope: {...p.scope, revision: 'original-capture', window: '09:00–12:00'}, current_scope: p.scope,
              sources: {added: ['follow-up'], revised: [], removed: []}, episodes: {added: [], revised: ['variant-alpha'], removed: []},
              can_reuse: false, configuration_changed: false, objective_changed: false, base_available: true, base_episode_count: 4,
              reassessed_episode_ids: p.episodes.map(e => e.id), new_pair_count: 0, removed_pair_count: 0,
              compared_pair_count: versionComparison === "disjoint" ? 0 : p.result.assessments.length,
              verdict_changes: [{episode_id: 'variant-alpha', metric: 'benefit_test', before: 'yes', after: 'unknown'}],
            };
            if (!base && ["disjoint", "unchanged"].includes(versionComparison)) p.continuation.verdict_changes = [];
            if (!base && versionComparison === "legacy") delete p.continuation.compared_pair_count;
          }
          for (const pack of [...readback.catalog.packs, readback.pack]) pack.config = {...pack.config, output_language: language};
          if (readback.pack.result) {
            readback.pack.result.output_language = language;
            if (localizedFixture) {
              readback.pack.result.episode_questions = readback.pack.episodes.map(episode => ({episode_id: episode.id,
                question: language === 'zh' ? `${episode.id} 是否检验原始目标？` : `Did ${episode.id} test the original objective?`}));
              for (const assessment of readback.pack.result.assessments) assessment.reason = language === 'zh'
                ? '来源只记录了实验结果，缺少干预与目标瓶颈的联系。' : 'The source records the result but not the intervention’s link to the objective bottleneck.';
              if (continuationFixture) for (const row of readback.pack.result.assessments) {
                if (row.metric === 'benefit_test') row.reason = language === 'zh' ? '后续对照未覆盖原始任务收益，判断保留未知。' : 'The later control does not cover original-task utility; the judgment remains unknown.';
                if (row.metric === 'evidence_adoption') row.reason = language === 'zh' ? '后续选择记录未标明采用版本，尚不能建立采用关系。' : 'The later selection does not identify an adopted revision, so adoption remains unestablished.';
              }
              readback.pack.result.limitations = [language === 'zh' ? '合成展示；不是科学校准结果。' : 'Synthetic presentation; not scientific calibration.'];
            }
          }
          if (episodeMetadataLimit === 0) delete readback.pack.episodes;
          else if (episodeMetadataLimit !== null) readback.pack.episodes = readback.pack.episodes.slice(-episodeMetadataLimit);
          if (equivalentContinuation && selected === 'a') {
            Object.assign(readback.pack.continuation, {can_reuse: true,
              sources: {added: [], revised: [], removed: []}, episodes: {added: [], revised: [], removed: []}, reassessed_episode_ids: [], verdict_changes: []});
            readback.pack.result = null; readback.pack.job = null;
          }
          await route.fulfill(unavailableAnalysis && selected === failedAnalysisPack
            ? {status: 503, json: {error: "Synthetic analysis read unavailable"}}
            : {json: readback});
          if (holdOldAnalysis && selected === "a") oldDelivered();
        });
        // The document URL also contains ?statusUrl=/status.json. Only proxy
        // the status endpoint; navigation must reach the frontend server.
        await page.route(url => url.pathname === "/status.json", async route => {
          const response = await fetchWorkspaceBackend(route, owner.base);
          if (new URL(route.request().url()).searchParams.get('view') === 'workspace-directory') {
            assert.equal(response.status(), 404, 'Captured readers use the full-status fallback with source identity');
            return route.fulfill({response});
          }
          assert.equal(response.status(), 200);
          await route.fulfill({response});
        });
        await page.route("**/api/chat/explore-results?*", async route => {
          const query = new URL(route.request().url()).searchParams;
          if (query.get("view") === "findings") findingReads.push({goal: query.get("goal_id"), cursor: query.get("cursor")});
          if (unavailable) return route.fulfill({status: 503, json: {error: "Isolated history transport unavailable"}});
          const response = await fetchWorkspaceBackend(route, owner.base);
          if (response.status() === 409) return route.fulfill({response});
          assert.equal(response.status(), 200);
          const value = await response.json();
          if (query.get("view") === "history") pages.push({goalId: query.get("goal_id"), packet: value});
          await route.fulfill({response, json: value});
        });
        await page.route("**/api/chat/todo/detail?*", async route => {
          taskReads.push(new URL(route.request().url()).searchParams.get("goal_id"));
          if (unavailableTask) return route.fulfill({status: 503, json: {error: "Synthetic task source unavailable"}});
          await route.fulfill({response: await fetchWorkspaceBackend(route, owner.base)});
        });
      }});
      const {page, api} = context;
      const selectedNodes = () => {
        const raw = new URL(page.url()).searchParams.get('research_node');
        return raw?.startsWith('[') ? JSON.parse(raw) : raw ? [raw] : [];
      };
      await page.locator(".personal-goal-link", {hasText: capture.display_name}).click();
      const tabs = page.getByRole("navigation", {name: "Goal 视图"});
      assert.equal(pages.length, 0, "Overview must not fetch full research history");
      assert.equal(await page.locator(".research-history").count(), 0, "Research is not a second long section in Overview");
      await page.locator(".personal-goal-tabs").getByRole("button", {name: "研究", exact: true}).click();
      assert.equal(new URL(page.url()).searchParams.get("view"), "research");
      const history = page.getByRole("region", {name: "研究历程", exact: true});
      await history.getByRole("status").filter({hasText: "76 / 76"}).waitFor();
      assert.equal(pages.length, 2, "The complete Portfolio checkpoint requires every bounded HTTP page");
      assert.deepEqual(pages.filter(value => value.goalId === capture.goal_id)
        .flatMap(value => value.packet.items).map(row => row.event_id), capture.events.map(row => row.event_id));
      assert.equal(await history.locator('.analysis-read-empty').count(), 0,
        'No analysis source must not add another explanation card above the recorded history');
      const sourceHelp = history.getByRole('button', {name: '分析来源未就绪', exact: true});
      await sourceHelp.waitFor();
      assert.equal(await history.getByRole('button', {name: '分析说明', exact: true}).count(), 0,
        'Source state and optional analysis guidance share one contextual entry');
      assert.doesNotMatch(await history.innerText(), /尚无可分析的授权轨迹包/);
      await sourceHelp.hover();
      const sourceExplanation = page.locator('.context-help-popover:popover-open');
      await sourceExplanation.hover();
      assert.match(await sourceExplanation.innerText(), /尚无可分析的授权轨迹包/);
      await page.keyboard.press('Escape');
      await sourceHelp.focus();
      await sourceExplanation.waitFor({state: 'visible'});
      await page.keyboard.press('Escape');
      assert(await sourceHelp.evaluate(e => e === document.activeElement));
      const readsBeforeRefresh = analysisReads;
      const analysisRefreshed = page.waitForResponse(response => new URL(response.url()).pathname === '/api/chat/research-analysis');
      await history.getByRole('button', {name: '刷新记录', exact: true}).click();
      await analysisRefreshed;
      await sourceHelp.waitFor();
      assert(analysisReads > readsBeforeRefresh, 'The shared research refresh still reads the analysis owner');
      await page.setViewportSize({width: 390, height: 844});
      await sourceHelp.click();
      await sourceExplanation.waitFor({state: 'visible'});
      const sourceBounds = await sourceExplanation.boundingBox();
      assert(sourceBounds.x >= 0 && sourceBounds.x + sourceBounds.width <= 390);
      await history.getByRole('heading', {name: '研究历程', exact: true}).click();
      await sourceExplanation.waitFor({state: 'hidden'});
      await history.getByRole('button', {name: '深度分析', exact: true}).click();
      const unavailablePanel = history.getByRole('region', {name: '轨迹深度分析', exact: true});
      await unavailablePanel.getByRole('status').filter({hasText: '分析来源未就绪'}).waitFor();
      assert.equal(await unavailablePanel.locator('header p').count(), 0, 'An empty reader does not repeat analysis instructions');
      await unavailablePanel.press('Escape');
      await page.waitForFunction(element => element === document.activeElement,
        await history.getByRole('button', {name: '深度分析', exact: true}).elementHandle());
      assert(await history.getByRole('button', {name: '深度分析', exact: true}).evaluate(e => e === document.activeElement));
      assert.equal(analysisWrites, 0, 'Unavailable analysis, help and recovery are reads');
      await page.setViewportSize({width: 1280, height: 900});
      await history.locator(".research-phases").waitFor();
      const early = history.locator(".research-phase").first();
      await early.click();
      assert.equal(new URL(page.url()).searchParams.get("research_phase"), "0");
      await history.getByRole("button", {name: "关系图", exact: true}).click();
      await page.goBack();
      assert.equal(await history.getByRole("button", {name: "时间线", exact: true}).getAttribute("aria-pressed"), "true");
      assert.equal(await early.getAttribute("aria-pressed"), "true");
      await page.goBack();
      assert.equal(await early.getAttribute("aria-pressed"), "false");
      await tabs.getByRole("button", {name: "概览", exact: true}).click();
      assert.equal(await history.isVisible(), false);
      await tabs.getByRole("button", {name: "研究", exact: true}).click();
      await history.waitFor();
      assert.equal(analysisWrites, 0, "Browsing and returning never starts analysis");
      assert.equal(await history.locator('.research-route').count(),0,'The solver recorded no routes or parent links');
      assert.equal(await history.locator('.research-decision-ticks span').count()>0,true,'Actual recorded decisions remain visible');
      await page.screenshot({path:resolve(outputDir,'research-history-portfolio-viewport.png'),animations:'disabled'});
      await history.evaluate(element=>element.scrollIntoView({block:'start'}));
      await page.screenshot({path:resolve(outputDir,'research-history-portfolio-timeline.png'),animations:'disabled'});
      const day = history.locator(".research-unlinked-days button").first();
      await day.click();
      const realDetail=history.locator('.research-history-detail');
      const questionName='Do the tested cost-gated one-session executions improve the frozen forecast strategy?';
      await realDetail.getByRole('button',{name:new RegExp(questionName.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'))}).waitFor();
      assert.equal(await realDetail.locator('.research-recorded-finding').count(),0,'A date group is a question index, not a stack of complete documents');
      await realDetail.getByRole('button',{name:new RegExp(questionName.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'))}).click();
      await realDetail.getByRole('heading',{name:'Do the tested cost-gated one-session executions improve the frozen forecast strategy?',exact:true}).waitFor();
      assert.match(await realDetail.textContent(),/daily trials1\.53-2\.99\/199-719%/);
      await realDetail.locator('.research-node-provenance > summary').click();
      assert.match(await realDetail.textContent(),/evidence:opportunity-cost-gates/);
      await realDetail.getByRole('button',{name:'返回问题列表',exact:true}).click();
      assert.equal(await realDetail.locator('.research-question-index button:focus').count(),1,'Closing a question restores its exact index control');
      const realDay=new URL(page.url()).searchParams.get('research_group');
      await page.reload(navigation);
      await realDetail.waitFor();
      assert.equal(new URL(page.url()).searchParams.get('research_group'),realDay);
      assert(await realDetail.evaluate(e=>e===document.activeElement),'Reload restores the selected reader after its actual content mounts');
      await page.screenshot({path:resolve(outputDir,'research-history-portfolio-detail.png'),animations:'disabled'});
      await realDetail.press('Escape');
      await page.goBack();
      await realDetail.waitFor();
      await page.goForward();
      await realDetail.waitFor({state:'hidden'});
      await history.getByRole("button", {name: "关系图", exact: true}).click();
      assert.equal(await history.locator(".research-history-edges g").count(),0,'Do not manufacture source edges for a visually rich graph');
      assert.equal(await history.locator(".research-history-edges .is-grouping").count(),0);
      await page.screenshot({path:resolve(outputDir,'research-history-portfolio-graph.png'),animations:'disabled'});
      await history.getByRole('button',{name:'时间线',exact:true}).click();
      const beforeRefreshAxis = await history.locator(".research-axis time").allTextContents();
      assert(beforeRefreshAxis.length >= 2);
      unavailable=true;
      await history.getByRole('button',{name:'刷新记录',exact:true}).click();
      await history.getByRole('alert').waitFor();
      assert.match(await history.textContent(),/76 \/ 76/,'A failed refresh retains the complete real capture');
      assert.deepEqual(await history.locator(".research-axis time").allTextContents(), beforeRefreshAxis, "A failed refresh retains the verified time scale");
      const readError = history.locator('.research-history-read-error');
      assert.match(await readError.innerText(), /刷新失败，当前记录已保留/);
      assert.equal(await readError.getByRole('tooltip').isVisible(), false, 'Technical failure detail stays secondary');
      assert.doesNotMatch(await readError.innerText(), /可继续阅读|技术详情默认收起/);
      await readError.getByRole('button', {name: '研究记录读取详情', exact: true}).focus();
      assert.match(await readError.getByRole('tooltip').innerText(), /Isolated history transport unavailable/);
      await page.keyboard.press('Escape');
      await readError.screenshot({path:resolve(outputDir,'research-history-refresh-error.png'),animations:'disabled'});
      unavailable=false;
      await readError.getByRole('button',{name:'重试',exact:true}).click();
      await history.getByRole('alert').waitFor({state:'hidden'});
      await page.setViewportSize({width:390,height:844});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      await page.screenshot({path:resolve(outputDir,'research-history-portfolio-mobile.png'),animations:'disabled'});
      await page.setViewportSize({width:1512,height:982});
      const checkpoints=[];
      for(const [file,label] of [['edgebench-graph-checkpoint-history.json','graph'],['edgebench-ad-checkpoint-history.json','ad']]) {
        const other=JSON.parse(await readFile(legacyDashboardPath(repoRoot, 'src/data/fixtures', file)));
        const previousUrl = page.url();
        const previousSelection = selectedNodes();
        pages.length=0;
        await page.locator('.personal-goal-link',{hasText:other.display_name}).click();
        assert.equal(new URL(page.url()).searchParams.get('view'), 'research', 'Comparing Goals must keep the research reading context');
        await history.getByRole('status').filter({hasText:`${other.events.length} / ${other.events.length}`}).waitFor();
        // A prior Goal's retry can finish after navigation. Bind observations to
        // the requested Goal; foreign records inside its response still fail.
        assert.deepEqual(pages.filter(value=>value.goalId===other.goal_id)
          .flatMap(value=>value.packet.items).map(row=>row.event_id),other.events.map(row=>row.event_id),`${label}: all original pages, without cross-Goal records`);
        assert.equal(await history.locator('.research-history-detail').count(),0, 'A different Goal must not adopt the prior evidence selection');
        assert.equal(await history.locator('.research-route').count(),0);
        await page.goBack();
        assert.equal(page.url(), previousUrl, 'Back restores the prior Goal and its own evidence URL');
        assert.deepEqual(selectedNodes(), previousSelection);
        await page.goForward();
        await history.getByRole('status').filter({hasText:`${other.events.length} / ${other.events.length}`}).waitFor();
        assert.equal(await history.locator('.research-history-detail').count(),0);
        await history.evaluate(element=>element.scrollIntoView({block:'start'}));
        await page.screenshot({path:resolve(outputDir,`research-history-${label}-timeline.png`),animations:'disabled'});
        await history.locator('.research-unlinked-days button').first().click();
        await realDetail.waitFor();
        assert.match(await realDetail.textContent(),new RegExp(other.events[0].title.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')));
        await page.screenshot({path:resolve(outputDir,`research-history-${label}-detail.png`),animations:'disabled'});
        checkpoints.push({goal_id:other.goal_id,event_count:other.events.length,history_pages:Math.ceil(other.events.length/40)});
      }
      // The saved-finding reader uses the same real backend and retains full
      // source content; metadata stays optional and failures cannot show stale facts.
      const saved = page.locator(".research-saved-evidence");
      await saved.locator(":scope > summary").click();
      const evidence = saved.locator(".goal-explore-results");
      await evidence.locator(".goal-team-result-reader").waitFor();
      const item = evidence.locator(".goal-team-result-list button").first();
      await item.focus(); await item.press("Enter");
      const reader = evidence.locator(".goal-team-result-reader");
      await page.waitForFunction(() => document.activeElement?.classList.contains("goal-team-result-reader"));
      assert(await reader.locator(".explore-finding-prose").count(), "Decode the existing writer format into readable sections");
      const bodyStyle = await reader.locator("p").first().evaluate(el => ({size: parseFloat(getComputedStyle(el).fontSize), color: getComputedStyle(el).color}));
      assert(bodyStyle.size >= 16, "Evidence is body text, not a wall of captions");
      await reader.getByText("来源与范围", {exact: true}).click();
      await reader.getByText("完整原文", {exact: true}).click();
      assert.match(await reader.locator(".explore-finding-raw").textContent(), /Input revision:/, "The complete original remains available");
      unavailable = true;
      await evidence.getByRole("button", {name: "刷新证据"}).click();
      await evidence.getByRole("alert").waitFor();
      assert.equal(await evidence.locator(".goal-team-result-reader").count(), 0);
      unavailable = false;
      await evidence.getByRole("button", {name: "刷新证据"}).click();
      await reader.waitFor();
      const selectedFinding = await reader.locator("h4").textContent();
      const readerScroll = await page.locator(".personal-channel-scroll").evaluate(el => el.scrollTop);
      await tabs.getByRole("button", {name: "概览", exact: true}).click();
      await tabs.getByRole("button", {name: "研究", exact: true}).click();
      await reader.waitFor();
      assert.equal(await reader.locator("h4").textContent(), selectedFinding);
      const returnedScroll = await page.locator(".personal-channel-scroll").evaluate(el => el.scrollTop);
      assert(Math.abs(returnedScroll - readerScroll) < 2, "Returning to Research preserves its reading position");
      // A populated mobile reader must expose every record without a long
      // horizontal card strip. The selected record remains complete below it.
      await page.setViewportSize({width:390, height:844});
      const picker = evidence.getByRole("combobox", {name:"选择结论"});
      await picker.waitFor();
      assert.equal(await evidence.getByRole("navigation", {name:"选择结论"}).isVisible(), false);
      const lastFinding = await picker.locator("option").last().getAttribute("value");
      await picker.selectOption(lastFinding);
      assert.equal(await reader.locator("h4").count(), 1);
      await reader.getByText("来源与范围", {exact:true}).click();
      assert((await reader.textContent()).includes(lastFinding), "Selected identity is available in full provenance");
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      await page.setViewportSize({width:1512, height:982});
      await evidence.getByRole("button", {name:"下一页",exact:true}).click();
      await reader.waitFor();
      assert(findingReads.at(-1).cursor, "Exercise an actual later findings page");
      const findingGoal = findingReads.at(-1).goal;
      // Evict the saved snapshot through the production cache, without a timer
      // or a mocked expiry response. Refresh must offer a usable recovery path.
      for (let i = 0; i < 8; i++) {
        const response = await fetch(`${owner.base}/api/chat/explore-results?goal_id=${encodeURIComponent(findingGoal)}&view=findings`);
        assert.equal(response.status, 200);
        assert.equal((await response.json()).goal_id, findingGoal);
      }
      await evidence.getByRole("button", {name: "刷新证据"}).click();
      await evidence.getByRole("alert").waitFor();
      assert.equal(await reader.count(), 0, "Expired evidence cannot remain visible as current");
      await evidence.getByRole("button", {name: "刷新证据"}).click();
      await reader.waitFor();
      assert.equal(findingReads.at(-1).cursor, null, "Retry starts a new snapshot instead of replaying the expired cursor");
      assert.equal(await reader.locator("h4").textContent(), selectedFinding);
      await evidence.getByRole("button", {name: "下一页", exact: true}).click();
      await reader.waitFor();
      assert(findingReads.at(-1).cursor, "Recovered pagination still reaches later findings");
      const graphCapture = JSON.parse(await readFile(legacyDashboardPath(repoRoot, 'src/data/fixtures/edgebench-graph-checkpoint-history.json')));
      const readsBeforeSwitch = findingReads.length;
      await page.locator('.personal-goal-link',{hasText:graphCapture.display_name}).click();
      await saved.locator(":scope > summary").click();
      await reader.waitFor();
      const newReads = findingReads.slice(readsBeforeSwitch).filter(read => read.goal === graphCapture.goal_id);
      assert(newReads.length > 0);
      assert(newReads.every(read => read.cursor === null), "A different Goal starts from its own first page, never the previous Goal's cursor");
      await saved.locator(":scope > summary").click();
      const readback=await(await fetch(`${owner.base}/fixture/readback`)).json();
      assert.equal(readback.source_unchanged,true);
      assert.equal(readback.mutation_attempts,0);
      await writeFile(resolve(outputDir,'research-history-readback.json'),JSON.stringify({
        source:'Three real research checkpoints; original text, timestamps, IDs and references',event_count:76,
        explicit_edges:0,parent_nodes:0,initial_pages:2,checkpoints,...readback,
      },null,2));

      // A separate, explicitly synthetic regression supplies the coincident
      // route absent from the real data. Never enrich the solver capture to
      // satisfy a test or make its graph appear better connected.
      temporary=await mkdtemp(resolve(tmpdir(),'loopx-history-targets-'));
      const goal='hit-target-fixture';
      const fixture=resolve(temporary,'capture.json');
      execFileSync(resolveTestPython(),['-c',`
import json, sys
from pathlib import Path
from loopx.capabilities.explore.result_log import build_explore_node_event, build_explore_finding_event
goal='hit-target-fixture'
events=[build_explore_node_event(goal_id=goal,node_id=f'hit-{index}',title=f'Synthetic hit target {index}',
    summary=('完整原始说明 retained without truncation. '*20) if index==7 else 'Pointer regression only',
    status='blocked' if index==5 else 'open',blocked_reason='Synthetic source unavailable' if index==5 else None,
    parent_id='hit-0' if index else None,
    recorded_at='2026-01-01T00:00:00Z' if index<9 else '2026-01-01T18:00:00Z') for index in range(10)]
events.append(build_explore_finding_event(goal_id=goal,finding_id='negative',node_id='hit-6',
    title='Synthetic negative',summary='Negative pointer regression',status='refuted',recorded_at='2026-01-01T00:00:00Z',
    evidence_refs=['probe:synthetic'], execution_observation={
        'schema_version':'explore_execution_observation_v0','candidate_sha256':'a'*64,
        'input_revision':'synthetic-v1','planned_method_id':'scheduler','executed_method_id':'mask-selection',
        'change_reason':'The control isolated a different first intervention.',
        'elapsed_seconds':0.2,'limit_seconds':30,'search_iterations':None,'exit_code':0,
        'stop_reason':'process_exit:0','evidence_refs':['probe:synthetic']}))
events.append(build_explore_finding_event(goal_id=goal,finding_id='unresolved',node_id='hit-6',
    title='Synthetic unresolved follow-up',summary='A later question remains unknown; the negative result is retained.',
    status='tentative',recorded_at='2026-01-01T18:00:00Z'))
Path(sys.argv[1]).write_text(json.dumps({'goal_id':goal,'display_name':'Synthetic pointer regression','events':events}))
`,fixture],{cwd:repoRoot});
      collisionOwner=await startHistoryOwner(fixture);
      const realOwner=owner; owner=collisionOwner;
      await realOwner.close();
      await page.setViewportSize({width:1280,height:900});
      await page.goto(new URL(`?goalId=${goal}&view=research&statusUrl=%2Fstatus.json`,url).href,navigation);
      await history.getByRole('status').filter({hasText:'12 / 12'}).waitFor();
      assert(await history.locator('.research-density .is-gap').count() > 0, 'The sparse capture includes recording gaps');
      const gapLegend = history.getByText('无记录', {exact: true});
      assert(await gapLegend.isVisible(), 'Recording-gap color must be explained without opening optional help');
      assert.equal(await gapLegend.locator('i').evaluate(e => getComputedStyle(e).backgroundColor),
        await history.locator('.research-density .is-gap').first().evaluate(e => getComputedStyle(e).backgroundColor),
        'The visible key identifies the actual recording-gap marks');
      const timelineHelp = history.getByRole('button', {name:'时间线读法', exact:true});
      await timelineHelp.focus();
      const barLegend = page.locator('.context-help-popover:popover-open .research-density-help');
      await barLegend.waitFor();
      assert.match(await barLegend.innerText(), /柱高为事件数/);
      assert.equal(await barLegend.locator('i').evaluate(e => getComputedStyle(e).borderTopColor),
        await history.locator('.research-density span:not(.is-gap)').first().evaluate(e => getComputedStyle(e).borderTopColor),
        'The on-demand bar key matches the real density bars');
      await page.keyboard.press('Escape');
      assert(await timelineHelp.evaluate(e => e === document.activeElement));
      // The default reading must survive a locale switch, not only the zh copy.
      await page.evaluate(key => localStorage.setItem(key, 'en'), 'loopx-pw-locale');
      await page.reload(navigation);
      const englishHistory = page.getByRole('region', {name: 'Research history', exact: true});
      await englishHistory.getByRole('button', {name:'Reading the timeline', exact:true}).focus();
      const englishBarLegend = page.locator('.context-help-popover:popover-open .research-density-help');
      await englishBarLegend.waitFor();
      assert.match(await englishBarLegend.innerText(), /Bar height is events/);
      await page.keyboard.press('Escape');
      await englishHistory.getByText('No records', {exact: true}).waitFor()
        .catch(error => {throw new Error(`The English reading keeps the recording-gap key: ${error.message}`);});
      await page.evaluate(key => localStorage.setItem(key, 'zh-CN'), 'loopx-pw-locale');
      await page.reload(navigation);
      await history.getByRole('button', {name:'时间线读法', exact:true}).waitFor();
      const target = await history.locator(".research-timeline-marker").first().evaluate(button => {
        const box = button.getBoundingClientRect(), dot = getComputedStyle(button, "::after");
        const count=button.querySelector('span');
        const text=document.createRange();
        if (count) text.selectNodeContents(count);
        const textBox=count ? text.getBoundingClientRect() : box;
        return {width: box.width, height: box.height, dotWidth: dot.width, dotHeight: dot.height, border: dot.borderTopStyle,
          countOffset: Math.abs(textBox.x+textBox.width/2-box.x-box.width/2)};
      });
      assert(target.width >= 44 && target.height >= 44, "A readable marker has a separate touch target");
      assert.equal(target.dotWidth, target.dotHeight, "A point is not stretched into a status bar by button minimums");
      assert.notEqual(target.border,'none','A grouped count has a visible circle, not a bare number');
      assert(target.countOffset<1,'The count is centred in its own marker, not beside an empty circle');
      for (const viewport of [{width: 1280, height: 900}, {width: 390, height: 844}]) {
        await page.setViewportSize(viewport);
        assert(await gapLegend.isVisible(), 'The recording-gap key remains visible on desktop and narrow layouts');
        await timelineHelp.focus();
        await barLegend.waitFor();
        assert.match(await barLegend.innerText(), /柱高为事件数/);
        await page.keyboard.press('Escape');
        assert(await timelineHelp.evaluate(e => e === document.activeElement), 'On-demand reading help returns focus at both widths');
        const target = history.locator('.research-route-track [data-research-nodes~="hit-6"]');
        await target.scrollIntoViewIfNeeded();
        await page.screenshot({path: resolve(outputDir, `research-history-targets-${viewport.width}.png`), animations:'disabled'});
        // Actual pointer targeting preserves every declared member in a compact
        // index. A chosen question opens its complete evidence, never a neighbour.
        const ids = (await target.getAttribute('data-research-nodes')).split(' ');
        const box = await target.boundingBox();
        await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
        const detail = history.locator('.research-history-detail');
        await detail.waitFor();
        assert.deepEqual(selectedNodes(),ids);
        assert(ids.includes('hit-6'));
        for (const id of ids) assert.equal(await detail.locator(`[data-research-node="${id}"]`).count(),1,'Every grouped member remains reachable');
        assert.equal(await detail.locator('.research-recorded-finding').count(),0,'Opening a large group does not expand all original evidence');
        assert.match(await detail.innerText(),/Synthetic source unavailable/,'A blocked exception remains visible in the compact index');
        const widthBefore = await history.locator('.research-history-canvas').evaluate(e=>e.getBoundingClientRect().width);
        await detail.locator('[data-research-node="hit-7"] button').click();
        assert.equal(await detail.locator('.research-reader-content > p').filter({hasText:'完整原始说明'}).innerText(),'完整原始说明 retained without truncation. '.repeat(20).trim(),'A question with no finding still leads with its complete recorded description');
        const reading = await detail.evaluate(e=>({font:parseFloat(getComputedStyle(e).fontSize),maxHeight:getComputedStyle(e).maxHeight}));
        assert(reading.font >= 16, 'Original prose is reading text, not a small metadata label');
        assert.equal(reading.maxHeight,'none','Complete evidence uses the page scroll, not a second fixed-height text trap');
        await detail.getByRole('button',{name:'返回问题列表',exact:true}).click();
        assert(await detail.locator('[data-research-node="hit-7"] button').evaluate(e=>e===document.activeElement));
        await page.screenshot({path:resolve(outputDir, `research-question-index-${viewport.width}.png`), animations:'disabled'});
        await detail.locator('[data-research-node="hit-6"] button').click();
        assert.equal(await history.locator('.research-history-canvas').evaluate(e=>e.getBoundingClientRect().width),widthBefore,'Reading never squeezes the whole-history graph');
        assert.equal(await detail.locator('.research-recorded-finding').count(),1,'A question reads one complete finding at a time');
        await detail.getByRole('combobox',{name:'选择问题结论',exact:true}).selectOption({index: 0});
        await detail.getByText('实际执行与资源观测', {exact:true}).click();
        assert(await detail.getByText('scheduler → mask-selection', {exact:true}).isVisible());
        assert(await detail.getByText('未测量', {exact:true}).isVisible(), 'Unknown iterations must not become zero');
        assert(await detail.getByText('0.2 / 30', {exact:true}).isVisible());
        await page.screenshot({path:resolve(outputDir, `research-execution-${viewport.width}.png`), animations:'disabled'});
        assert.deepEqual(selectedNodes(),['hit-6']);
        await detail.getByRole('button',{name:'完整研究问题',exact:true}).focus();
        await page.locator('.context-help-popover:popover-open').getByText('Synthetic hit target 6',{exact:true}).waitFor();
        await page.keyboard.press('Escape');
        await detail.press('Escape');
        assert.deepEqual(selectedNodes(),ids,'Escape returns to the original group');
        assert(await detail.locator('[data-research-node="hit-6"] button').evaluate(e=>e===document.activeElement));
        await page.reload(navigation);
        await detail.waitFor();
        assert.deepEqual(selectedNodes(),ids,'Grouped selection survives reload');
        await detail.press('Escape');
        await page.goBack();
        await detail.waitFor();
        assert.deepEqual(selectedNodes(),ids,'Browser Back restores the group');
        await page.goForward();
        await detail.waitFor({state:'hidden'});
        await target.focus();
        await target.press('Enter');
        await detail.waitFor();
        assert.deepEqual(selectedNodes(),ids,'Keyboard and pointer expose the same records');
        await detail.press('Escape');
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
        const collisions = await history.locator('.research-route-track, .research-swarm').evaluateAll(tracks => tracks.flatMap(track => {
          const boxes = [...track.querySelectorAll('button')].map(button => button.getBoundingClientRect()).sort((a,b) => a.x-b.x);
          return boxes.slice(1).filter((box,index) => boxes[index].right > box.left + .1);
        }));
        assert.equal(collisions.length,0,'No adjacent target can steal a pointer hit after resize');
      }
      await page.setViewportSize({width:1280,height:900});
      await history.evaluate(element => {for (let parent=element.parentElement;parent;parent=parent.parentElement) parent.scrollTop=0;});
      await page.screenshot({path: resolve(outputDir, 'research-history-grouped-viewport.png'), animations:'disabled'});
      await history.screenshot({path: resolve(outputDir, "research-history-recorded-timeline.png"), animations: "disabled"});
      await history.getByRole("button", {name: "关系图", exact: true}).click();
      assert.equal(await history.locator(".research-history-edges g").count(),0);
      assert.equal(await history.locator(".research-history-edges .is-grouping").count(),9);
      await page.screenshot({path: resolve(outputDir, "research-history-recorded-overview.png"), animations: "disabled"});
      await history.getByRole("button", {name: /^Synthetic hit target 0/}).click();
      await history.locator(".research-history-detail").waitFor();
      const selected = new URL(page.url()).searchParams.get("research_node");
      await page.reload(navigation);
      await history.locator(".research-history-detail").waitFor();
      assert.equal(new URL(page.url()).searchParams.get("research_node"), selected);
      assert(await history.locator('.research-history-detail').evaluate(e=>e===document.activeElement),'Saved evidence focus is restored after reload');
      assert.match(await history.textContent(), /12 \/ 12/);
      await page.screenshot({path: resolve(outputDir, "research-history-recorded-desktop.png"), animations: "disabled"});
      await history.screenshot({path: resolve(outputDir, "research-history-recorded-detail.png"), animations: "disabled"});
      unavailable = true;
      await history.getByRole("button", {name: "刷新记录", exact: true}).click();
      await history.getByRole("alert").waitFor();
      assert.match(await history.textContent(), /12 \/ 12/, "A failed refresh cannot erase a verified complete capture");
      assert.equal(new URL(page.url()).searchParams.get("research_node"), selected);
      unavailable = false;
      await history.getByRole("button", {name: "刷新记录", exact: true}).click();
      await history.getByRole("alert").waitFor({state: "hidden"});
      await history.locator(".research-history-detail").press("Escape");
      assert.equal(await history.locator(".research-history-detail").count(), 0);
      await page.setViewportSize({width: 390, height: 844});
      await page.emulateMedia({reducedMotion: "reduce"});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: resolve(outputDir, "research-history-recorded-mobile.png"), animations: "disabled"});
      // Same Goal, different packs with the same analysis key: an old poll
      // must not replace the newly selected pack or its interpretation.
      analysisFixture = true;
      await page.reload(navigation);
      const progress = history.getByRole("region", {name: "长程效果与用量", exact: true});
      await progress.locator(`.research-progress-scope[data-pack-id="${"a".repeat(64)}"]`).waitFor();
      const effects = progress.locator('.research-effect-metrics');
      await effects.waitFor();
      // A measured nonzero share must not read as none, or a near-full share
      // as all. Exercise the actual reader, including its exact counts.
      for (const locale of ['zh-CN', 'en']) {
        await page.evaluate(locale => localStorage.setItem('loopx-pw-locale', locale), locale);
        const localizedProgress = page.getByRole('region', {name: locale === 'zh-CN' ? '长程效果与用量' : 'Long-horizon results and usage', exact: true});
        for (const [tokens, expected] of [[20, '<0.1%'], [0, '0%'], [999_999, '>99.9%'], [1_000_000, '100%']]) {
          inputShare = {method: 'provider_input_token_attribution_v1', status: 'complete',
            attributed_requests: 1, total_requests: 1, attributed_input_tokens: 1_000_000, total_input_tokens: 1_000_000,
            loopx_input_tokens: tokens, loopx_cached_input_tokens: null, input_fraction: tokens / 1_000_000,
            uncached_input_fraction: null, input_fraction_bounds: [tokens / 1_000_000, tokens / 1_000_000]};
          await page.reload(navigation);
          const basis = localizedProgress.locator('.research-progress-basis');
          if (!await basis.evaluate(e => e.open)) {
            await basis.locator(':scope > summary').focus();
            await page.keyboard.press('Enter');
          }
          const share = localizedProgress.locator('[data-loopx-input-share]');
          await share.waitFor({state: 'visible'});
          if (tokens === 20) for (const width of [1280, 390]) {
            await page.setViewportSize({width, height: width === 390 ? 844 : 900});
            await share.evaluate(e => e.closest('.research-usage').scrollIntoView({block: 'start', behavior: 'instant'}));
            await page.screenshot({path: resolve(outputDir, `research-input-share-${locale}-${width}.png`), animations: 'disabled'});
            assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
          }
          assert.equal(await share.textContent(), expected, 'None and all are reserved for exact endpoints');
          const detail = share.locator('xpath=../..').locator('.research-usage-detail');
          if (!await detail.evaluate(e => e.open)) {
            await detail.locator('summary').focus();
            await page.keyboard.press('Enter');
          }
          await detail.locator('dl').waitFor({state: 'visible'});
          assert.equal(await detail.locator('dd').nth(0).innerText(), `${tokens.toLocaleString('en-US')} tokens`);
          assert.equal(await detail.locator('dd').nth(1).innerText(), '1,000,000 tokens');
          if (tokens === 20) {
            await detail.evaluate(e => e.scrollIntoView({block: 'center', behavior: 'instant'}));
            await page.screenshot({path: resolve(outputDir, `research-input-share-${locale}-detail-390.png`), animations: 'disabled'});
          }
          await basis.locator(':scope > summary').focus();
          await page.keyboard.press('Enter');
        }
      }
      inputShare = undefined;
      await page.evaluate(() => localStorage.setItem('loopx-pw-locale', 'zh-CN'));
      await page.reload(navigation);
      await effects.waitFor();
      assert.equal(await effects.locator('.research-effect-metric').count(), 6, 'All six analyzer metrics are primary without opening analysis or cost details');
      assert.equal(await progress.locator('.research-progress-basis').evaluate(e => e.open), false, 'Sources and cost share one secondary disclosure by default');
      const primaryNative = progress.getByRole('region', {name: '原生测量', exact: true});
      assert.equal(await primaryNative.isVisible(), true, 'Ordinary reading exposes measured results without opening provenance or requesting a model');
      assert.equal(await primaryNative.evaluate(native => Boolean(native.compareDocumentPosition(document.querySelector('.research-effect-metrics')) & Node.DOCUMENT_POSITION_FOLLOWING)), true,
        'Measured task outcomes precede the separate model judgments');
      // Optional methodology must be reachable without crowding the results,
      // changing counts or invoking analysis. Exercise the same disclosure with
      // pointer, keyboard and touch-sized layout, including Escape in a panel.
      const metricHelp = progress.getByRole('button', {name: '指标说明', exact: true});
      const help = progress.getByRole('tooltip');
      assert.equal(await help.isVisible(), false);
      assert.match(await progress.innerText(), /未校准/);
      assert.doesNotMatch(await progress.innerText(), /范围外或未捕获/);
      await metricHelp.hover();
      await help.waitFor({state: 'visible'});
      await help.hover();
      assert.match(await help.innerText(), /未知仍在分母/);
      await page.keyboard.press('Escape');
      await help.waitFor({state: 'hidden'});
      await metricHelp.focus();
      await help.waitFor({state: 'visible'});
      await page.keyboard.press('Escape');
      assert.equal(await metricHelp.evaluate(e => e === document.activeElement), true);
      await page.setViewportSize({width: 390, height: 844});
      await metricHelp.click();
      await help.waitFor({state: 'visible'});
      const helpBounds = await help.boundingBox();
      assert(helpBounds.x >= 0 && helpBounds.x + helpBounds.width <= 390);
      await progress.getByRole('heading', {name: '研究结果', exact: true}).click();
      await help.waitFor({state: 'hidden'});
      assert.match(await effects.locator('[data-metric="evidence_adoption"]').innerText(), /1 \/ 2.*未知 1/s);
      assert.doesNotMatch(await effects.locator('[data-metric="evidence_adoption"]').innerText(), /不适用/,
        'An unknown eligible episode stays in the denominator, not in exclusions');
      await page.setViewportSize({width: 1280, height: 900});
      const benefitMetric = effects.locator('[data-metric="benefit_test"]');
      const metricDetail = progress.locator('.research-effect-evidence');
      assert.match(await benefitMetric.innerText(), /0 \/ 1/);
      await page.setViewportSize({width: 1440, height: 1000});
      await progress.evaluate(element => element.scrollIntoView({block: 'start'}));
      await page.screenshot({path: resolve(outputDir, 'research-effect-viewport.png'), animations: 'disabled'});
      const metricGeometry = await effects.locator('.research-effect-metric').evaluateAll(elements => elements.map(element => ({
        top: Math.round(element.getBoundingClientRect().top),
        labelSize: parseFloat(getComputedStyle(element.querySelector('.research-effect-title')).fontSize),
        numberSize: parseFloat(getComputedStyle(element.querySelector('.research-effect-number')).fontSize),
      })));
      assert.equal(new Set(metricGeometry.map(item => item.top)).size, 1,
        'A wide viewport gives the six primary effects one compact band, leaving room for the history');
      assert(metricGeometry.every(item => item.labelSize >= 14 && item.numberSize >= 24),
        'Primary metric labels and values use readable body/title typography, not metadata type');
      assert.doesNotMatch(await effects.innerText(), /否 0|未知 0/,
        'Routine zero-valued qualifiers do not repeat beneath every metric');
      await page.setViewportSize({width: 390, height: 844});
      await progress.evaluate(element => element.scrollIntoView({block: 'start'}));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: resolve(outputDir, 'research-effect-mobile-viewport.png'), animations: 'disabled'});
      await page.setViewportSize({width: 1280, height: 900});
      await page.screenshot({path: resolve(outputDir, 'research-eligibility-desktop.png'), animations: 'disabled'});
      assert.match(await benefitMetric.innerText(), /不适用 1/,
        'The sample includes a second episode explicitly excluded from this metric');
      const metricPositions = () => effects.locator('.research-effect-metric').evaluateAll(items => items.map(item => ({x: item.offsetLeft, y: item.offsetTop, width: item.offsetWidth})));
      const closedPositions = await metricPositions();
      await benefitMetric.focus(); await benefitMetric.press('Enter');
      assert.deepEqual(await metricPositions(), closedPositions, 'Reading evidence must not reorder or resize any of the six comparable metrics');
      await page.waitForFunction(() => document.activeElement?.classList.contains('research-effect-evidence'));
      assert.equal(await metricDetail.evaluate(element => element === document.activeElement), true, 'Keyboard opening reaches the evidence region');
      assert.equal(await effects.locator('[aria-expanded="true"]').count(), 1);
      await metricDetail.press('Escape');
      assert.equal(await benefitMetric.evaluate(element => element === document.activeElement), true, 'Escape returns to the same metric');
      await benefitMetric.press('Enter');
      await metricDetail.locator('.research-assessment > summary').click();
      assert.match(await metricDetail.innerText(), /original-objective utility was not tested/);
      assert.match(await metricDetail.locator('.research-effect-excluded').innerText(), /Was the later decision informed by this evidence\?/,
        'One expansion identifies the declared exclusion rather than requiring the selection-rule prose');
      await metricDetail.locator('.research-effect-excluded').scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, 'research-eligibility-detail.png'), animations: 'disabled'});
      await page.setViewportSize({width: 390, height: 844});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await metricDetail.locator('.research-effect-excluded').scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, 'research-eligibility-mobile.png'), animations: 'disabled'});
      await page.setViewportSize({width: 1280, height: 900});
      assert.match(await effects.locator('[data-metric="evidence_adoption"]').innerText(), /未知 1/);

      assert.equal(await history.getByRole("region", {name: "轨迹深度分析", exact: true}).count(), 0, "Expanding existing effects never opens or executes model analysis");
      const sourceTrigger = metricDetail.getByRole('button', {name: /source.*行 1–2/});
      await sourceTrigger.click();
      const citedOriginal = history.getByRole('region', {name: '引用原文', exact: true});
      await citedOriginal.getByText(/Diagnostic measurements/).waitFor();
      assert.match(await citedOriginal.innerText(), /Diagnostic measurements do not test native utility/);
      const analysisClosed = async () => {
        assert.equal(await history.getByRole('region', {name: '轨迹深度分析', exact: true}).count(), 0,
          'Reading one original must not expand a second list of the same analysis episodes');
        assert.equal(new URL(page.url()).searchParams.has('research_analysis'), false,
          'Citation reads preserve the explicit analysis navigation state');
      };
      await analysisClosed();
      const sourceReached = () => page.waitForFunction(() => {
        const source = document.querySelector('[aria-label="引用原文"]');
        const rect = source?.getBoundingClientRect();
        return source === document.activeElement && rect.top >= 0 && rect.bottom <= innerHeight;
      });
      await sourceReached();
      await page.screenshot({path: resolve(outputDir, 'research-citation-desktop.png'), animations: 'disabled'});
      await citedOriginal.press('Escape');
      await page.waitForFunction(() => document.activeElement?.closest('.research-effect-evidence'));
      assert(await sourceTrigger.evaluate(element => element === document.activeElement), 'Closing the source returns to the exact citation trigger');
      await page.setViewportSize({width: 390, height: 844});
      holdCitation = true;
      const citationPending = new Promise(resolve => {citationStarted = resolve;});
      await sourceTrigger.click();
      await citationPending;
      await sourceReached();
      assert.match(await citedOriginal.innerText(), /正在读取引用原文/);
      releaseCitation();
      await citedOriginal.getByText(/Diagnostic measurements/).waitFor();
      await sourceReached();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await analysisClosed();
      await page.screenshot({path: resolve(outputDir, 'research-citation-mobile.png'), animations: 'disabled'});
      await citedOriginal.press('Escape');
      // Closing just the original invalidates its pending response too.
      const lateCitation = new Promise(resolve => {citationStarted = resolve;});
      await sourceTrigger.click();
      await lateCitation;
      await citedOriginal.getByRole('button', {name: '关闭原文', exact: true}).click();
      const citationDelivered = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/citation'));
      releaseCitation();
      await citationDelivered;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      holdCitation = false;
      assert.equal(await citedOriginal.count(), 0);
      assert(await sourceTrigger.evaluate(element => element === document.activeElement));
      await analysisClosed();
      failedCitation = true;
      await sourceTrigger.click();
      await citedOriginal.getByRole('alert').waitFor();
      await sourceReached();
      assert.match(await citedOriginal.innerText(), /Synthetic citation transport unavailable/);
      await analysisClosed();
      await citedOriginal.press('Escape');
      failedCitation = false;
      await sourceTrigger.click();
      await citedOriginal.getByText(/Diagnostic measurements/).waitFor();
      await sourceReached();
      await citedOriginal.press('Escape');
      await analysisClosed();
      await page.setViewportSize({width: 1280, height: 900});
      await progress.locator('.research-progress-basis > summary').click();
      const inputReading = progress.locator('.research-input-reading');
      assert.match(await inputReading.innerText(), /1,?100.*1,?000.*100/s,
        'Session input includes cache, with cached and uncached subsets kept distinct');
      // Actual observations precede provenance; details and help remain operable.
      assert.equal(await progress.locator('.research-usage-detail').evaluate(e => e.open), false);
      assert.doesNotMatch(await progress.innerText(), /codex_complete_session_counters_v1/);
      await progress.locator('.research-usage-detail > summary').focus();
      await page.keyboard.press('Enter');
      assert.match(await progress.innerText(), /1,?100.*1,?000/s);
      assert.match(await progress.innerText(), /codex_complete_session_counters_v1/);
      await progress.locator('.research-usage-detail > summary').press('Enter');
      assert.match(await progress.innerText(), /30.*4.*tokens/s, "Analysis attempt cost is distinct from solver usage");
      await progress.getByRole('button', {name: '分析开销范围', exact: true}).focus();
      assert.match(await progress.getByRole('tooltip').innerText(), /更早失败.*恢复.*评测/s);
      await page.keyboard.press('Escape');
      await progress.locator('.research-progress-basis > summary').click();
      for (const limit of [1, 0]) {
        episodeMetadataLimit = limit;
        await page.reload(navigation);
        await progress.locator(`.research-progress-scope[data-pack-id="${"a".repeat(64)}"]`).waitFor();
        assert.match(await benefitMetric.innerText(), /0 \/ 1/);
        assert.doesNotMatch(await benefitMetric.innerText(), /不适用/,
          'Partial or absent metadata cannot establish exclusions from the arithmetic count gap');
        assert.match(await effects.locator('[data-metric="evidence_adoption"]').innerText(), /未知 1/);
      }
      episodeMetadataLimit = null;
      await page.evaluate(() => localStorage.setItem('loopx-pw-locale', 'en'));
      await page.reload(navigation);
      const englishBenefit = page.locator('.research-progress [data-metric="benefit_test"]');
      await englishBenefit.waitFor();
      assert.match(await englishBenefit.innerText(), /Ineligible 1/);
      await englishBenefit.focus();
      await englishBenefit.press('Enter');
      assert.match(await page.locator('.research-progress .research-effect-excluded').innerText(), /Was the later decision informed/);
      await page.evaluate(() => localStorage.setItem('loopx-pw-locale', 'zh-CN'));
      await page.reload(navigation);
      await progress.locator(`.research-progress-scope[data-pack-id="${"a".repeat(64)}"]`).waitFor();
      const basis = progress.locator('.research-progress-basis');
      assert.equal(await basis.evaluate(e => e.open), false);
      const improvement = progress.getByRole('region', {name: '声明的保留增量', exact: true});
      assert.equal(await improvement.locator('[data-retained-improvement]').textContent(), '+4');
      await improvement.getByRole('button', {name: '成果增量说明', exact: true}).focus();
      await improvement.getByRole('tooltip').waitFor({state: 'visible'});
      assert.match(await improvement.getByRole('tooltip').innerText(), /不证明实际文件采用/, 'Source-declared retention does not establish independent artifact adoption');
      await page.keyboard.press('Escape');
      await improvement.locator('summary').click();
      await improvement.getByRole('button', {name: '查看原文', exact: true}).click();
      await citedOriginal.getByText(/Synthetic original evidence/).waitFor();
      await citedOriginal.press('Escape');
      await analysisClosed();
      await improvement.locator('summary').click();
      await basis.locator(':scope > summary').click();
      const nativeResults = progress.getByRole('region', {name: '原生测量', exact: true});
      assert.equal(await nativeResults.locator('[data-native-point="initial"] strong').textContent(), '7', 'Native measurements retain their source-bound endpoints');
      assert.equal(await nativeResults.locator('[data-native-point="retained"] strong').textContent(), '3');
      await nativeResults.locator('.research-native-basis > summary').click();
      assert.match(await nativeResults.locator('.research-native-basis').innerText(), /candidate-first.*提交 1/s, 'Exact submission identity is available on demand');
      await nativeResults.locator('.research-native-basis > summary').click();
      assert.match(await nativeResults.innerText(), /越低越好/);
      await nativeResults.getByRole('button', {name: /首次提交.*查看原始证据/}).scrollIntoViewIfNeeded();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Native details remain readable on a narrow screen');
      await page.screenshot({path: resolve(outputDir, "research-native-outcomes-mobile.png"), animations: "disabled"});
      await page.setViewportSize({width:1280,height:900});
      await page.screenshot({path: resolve(outputDir, "research-native-outcomes-desktop.png"), animations: "disabled"});
      await nativeResults.getByRole('button', {name: /首次提交.*查看原始证据/}).click();
      await citedOriginal.waitFor();
      await citedOriginal.getByText(/Synthetic original evidence/).waitFor();
      assert.match(await citedOriginal.innerText(), /Synthetic original evidence/);
      await citedOriginal.press('Escape');
      await analysisClosed();
      await basis.locator(':scope > summary').click();
      await benefitMetric.click();
      assert.match(await progress.innerText(), /0 \/ 1/);
      assert.match(await progress.innerText(), /1 \/ 2/);
      await page.setViewportSize({width:1280,height:900});
      await page.evaluate(() => {for (const e of document.querySelectorAll('*')) if(e.scrollTop) e.scrollTop=0;});
      await page.screenshot({path: resolve(outputDir, "research-analysis-first-screen.png"), animations: "disabled"});
      await progress.screenshot({path: resolve(outputDir, "research-analysis-summary.png"), animations: "disabled"});

      await history.getByRole("button", {name: "查看分析", exact: true}).click();
      const analysis = history.getByRole("region", {name: "轨迹深度分析", exact: true});
      await analysis.locator("header p").first().filter({hasText: /^Synthetic analysis A$/}).waitFor();
      assert.match(await analysis.innerText(), /原目标收益|original-objective/);
      assert.equal(await analysis.locator('.analysis-episode > summary').count(), 2, 'The reader starts with one comparable row per episode');
      const firstEpisode = analysis.locator('.analysis-episode').first();
      assert.equal(await analysis.locator('.analysis-episode[open]').count(), 0);
      assert.match(await firstEpisode.locator(':scope > summary').getAttribute('aria-label'), /Does a useful diagnosis prove original-objective utility\?.*收益检验.*尚未检验收益.*证据采用.*有依据/s);
      assert.equal(await analysis.locator('.analysis-citations button:visible').count(), 0);
      await firstEpisode.locator(':scope > summary').focus();
      await firstEpisode.locator(':scope > summary').press('Enter');
      assert.match(await firstEpisode.innerText(), /utility was not tested/);
      assert.equal(await firstEpisode.getByText('The diagnostic changed, but original-objective utility was not tested.', {exact: true}).count(), 1,
        'A rationale appears once, not again in the other judgments');
      const analysisCitation = firstEpisode.locator('.analysis-citations button').first();
      await analysisCitation.click();
      await citedOriginal.getByText(/Diagnostic measurements/).waitFor();
      await sourceReached();
      assert.equal(await analysis.isVisible(), true, 'An explicitly opened analysis stays open when reading its original');
      await citedOriginal.press('Escape');
      await page.waitForFunction(() => document.activeElement?.closest('.analysis-citations'));
      assert(await analysisCitation.evaluate(element => element === document.activeElement));
      holdCitation = true;
      const analysisCitationPending = new Promise(resolve => {citationStarted = resolve;});
      await analysisCitation.click();
      await analysisCitationPending;
      await analysis.getByRole('button', {name: '关闭分析', exact: true}).click();
      const analysisCitationDelivered = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/citation'));
      releaseCitation();
      await analysisCitationDelivered;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      holdCitation = false;
      assert.equal(await citedOriginal.count(), 0, 'Closing the parent cancels a pending original without reopening either reader');
      await analysisClosed();
      await page.waitForFunction(() => document.activeElement?.getAttribute('aria-expanded') === 'false' && /查看分析/.test(document.activeElement.textContent));
      await history.getByRole('button', {name: '查看分析', exact: true}).click();
      await firstEpisode.locator(':scope > summary').click();
      await firstEpisode.locator(':scope > summary').press('Enter');
      await analysis.getByRole('button', {name: '分析范围', exact: true}).focus();
      await analysis.getByRole('tooltip').waitFor({state: 'visible'});
      await page.keyboard.press('Escape');
      await analysis.getByRole('tooltip').waitFor({state: 'hidden'});
      assert.equal(await analysis.isVisible(), true, 'Dismissing help must not close the analysis or lose context');
      await firstEpisode.locator(':scope > summary').click();
      holdCitation = true;
      const scopedCitationPending = new Promise(resolve => {citationStarted = resolve;});
      await analysisCitation.click();
      await scopedCitationPending;
      const started = new Promise(resolve => {slowStarted = resolve;});
      const delivered = new Promise(resolve => {oldDelivered = resolve;});
      holdOldAnalysis = true;
      await analysis.getByRole("button", {name: "刷新分析结果", exact: true}).click();
      await started;
      await progress.getByRole("combobox").focus();
      await progress.getByRole("combobox").selectOption("b".repeat(64));
      await analysis.locator("header p").first().filter({hasText: /^Synthetic analysis B$/}).waitFor();
      assert.equal(await progress.getByRole("combobox").evaluate(select => select === document.activeElement), true, "The source selector keeps keyboard focus across loading");
      const scopedCitationDelivered = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/citation'));
      releaseCitation(); await scopedCitationDelivered; holdCitation = false;
      releaseOld(); await delivered; holdOldAnalysis = false;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await citedOriginal.count(), 0, 'A late original from a previous pack cannot appear in the new scope');
      assert.equal(await progress.getByRole('combobox').evaluate(select => select === document.activeElement), true);
      assert.equal(await analysis.locator("header p").first().textContent(), "Synthetic analysis B", "A delayed same-Goal read cannot undo a pack selection");
      assert.match(await progress.innerText(), /历史捕获|historical/i);
      assert.equal(await improvement.locator('[data-retained-improvement]').textContent(), '0', 'A rejected candidate does not create realized gain');
      await basis.locator(':scope > summary').click();
      assert.match(await nativeResults.innerText(), /历史原生测量/, 'Stale measurements retain their historical identity');
      const currentSource = nativeResults.getByRole('button',{name:'当前来源未核验',exact:true});
      assert.equal(await nativeResults.locator(':scope > .research-progress-title .context-help-trigger').count(), 1, 'Historical measurement state and its basis share the owning heading');
      assert.equal(await nativeResults.locator(':scope > .context-help').count(), 0, 'A historical warning is not an orphan glyph between the heading and data');
      await currentSource.focus();
      await page.getByRole('tooltip').getByText(/当前结果未核验/).waitFor();
      await page.keyboard.press('Escape');
      assert.equal(await nativeResults.locator('[data-native-point="retained"] strong').textContent(), '3');
      assert.equal(await nativeResults.locator('[data-native-point="final_valid"] strong').textContent(), '5', 'The last submission is not silently presented as retained or best');
      await page.reload(navigation);
      await analysis.locator("header p").first().filter({hasText: /^Synthetic analysis B$/}).waitFor();
      await page.setViewportSize({width: 390, height: 844});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: resolve(outputDir, "research-analysis-mobile.png"), animations: "disabled"});
      // Browser history changes source identity too. While A is delayed or
      // unavailable, B's interpretation/cost must not be shown under A's URL.
      // Use the real selector-created history entry, rather than fabricating
      // pushState here: source selection itself must preserve Back/Forward.
      const backStarted = new Promise(resolve => {slowStarted = resolve;});
      const backDelivered = new Promise(resolve => {oldDelivered = resolve;});
      holdOldAnalysis = unavailableAnalysis = true;
      await page.goBack();
      await backStarted;
      try {
        assert.equal(await progress.getByRole("combobox").inputValue(), "a".repeat(64));
        assert.equal(await progress.locator(".research-effect-metrics").count(), 0,
          "A pending history read cannot borrow the previously displayed pack's judgments");
        assert.equal(await progress.locator(".research-progress-scope").count(), 0,
          "The previous pack's displayed scope is cleared, while source options remain available");
      } finally {releaseOld(); await backDelivered; holdOldAnalysis = false;}
      await analysis.getByRole("alert").waitFor();
      assert.equal(await progress.locator(".research-effect-metrics").count(), 0,
        "A failed history read cannot retain another pack's judgments");
      assert.equal(await progress.getByRole("status").count(), 0,
        "An unavailable source is not an indefinitely loading source");
      await progress.scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, "research-analysis-history-unavailable-mobile.png"), animations: "disabled"});
      unavailableAnalysis = false;
      await analysis.getByRole("button", {name: "重试读取", exact: true}).click();
      await analysis.locator("header p").first().filter({hasText: /^Synthetic analysis A$/}).waitFor();
      await page.goForward();
      await analysis.locator("header p").first().filter({hasText: /^Synthetic analysis B$/}).waitFor();
      await analysis.press("Escape");
      await analysis.waitFor({state: "hidden"});
      await page.waitForFunction(() => document.activeElement?.textContent?.trim() === "查看分析");
      assert.equal(await history.getByRole("button", {name: "查看分析", exact: true}).evaluate(button => button === document.activeElement), true);
      await progress.getByRole("combobox").focus();
      await progress.getByRole("combobox").selectOption("c".repeat(64));
      await progress.locator(`.research-progress-scope[data-pack-id="${"c".repeat(64)}"]`).waitFor();
      assert.match(await progress.locator('.research-progress-scope').innerText(), /1 个片段 · .*未校准/, 'Stored judgments retain their visible coverage and calibration boundary');
      assert.equal(await progress.locator('.research-progress-basis > summary').getByRole('button',{name:/完整成本未知/}).isVisible(),true,'The cost boundary remains discoverable with the details closed');
      await progress.locator('.research-progress-basis > summary').click();
      assert.match(await progress.locator('.research-usage-heading').first().innerText(), /未采集|Not captured/);
      assert.doesNotMatch(await progress.innerText(), /未测，不记零|unmeasured, not zero/i, 'Missing counters remain a concise state, not a default explanation');
      await progress.getByRole('button', {name: '求解用量未采集', exact: true}).focus();
      assert.match(await progress.getByRole('tooltip').innerText(), /未测，不记零|unmeasured, not zero/i);
      assert.doesNotMatch(await progress.getByRole('tooltip').innerText(), /本次完整捕获|This complete capture/);
      await page.keyboard.press('Escape');
      await progress.locator('.research-progress-basis > summary').click();
      assert.equal(await analysis.count(), 0, "Changing a factual scope preserves the closed analysis panel");
      assert.match(await progress.innerText(), /不适用|N\/A/);
      assert.match(await effects.locator('[data-metric="benefit_test"]').innerText(), /不适用 1/,
        'A wholly ineligible metric preserves its explicitly excluded sample count');
      assert.doesNotMatch(await effects.locator('[data-metric="discrimination"]').innerText(), /不适用/,
        'An all-unknown but eligible metric has no declared exclusion');
      assert.doesNotMatch(await progress.innerText(), /0%/);
      assert.equal(await nativeResults.count(), 0, 'A missing native capture cannot borrow the previous scope');
      assert.equal(await improvement.count(), 0, 'An absent comparison preserves the prior process-only surface');
      assert.equal(await progress.getByRole('button',{name:/原生测量未采集.*完整成本未知/}).isVisible(),true);
      await history.getByRole("button", {name: "查看分析", exact: true}).click();
      await analysis.locator("header p").first().filter({hasText: /^Synthetic analysis C$/}).waitFor();
      await analysis.getByRole('button', {name: '关闭分析', exact: true}).click();
      await analysis.waitFor({state: 'hidden'});
      await progress.getByRole('combobox').selectOption('d'.repeat(64));
      await progress.locator(`.research-progress-scope[data-pack-id="${"d".repeat(64)}"]`).waitFor();
      await progress.locator('.research-progress-basis > summary').click();
      assert.match(await progress.innerText(), /末轮未完成|final Turn incomplete/);
      assert.match(await progress.innerText(), /400.*8.*tokens/s, "Persisted unfinished usage is visible without declaring total cost");
      assert.match(await progress.locator('.research-analysis-cost').innerText(), /未采集|Not captured/);
      assert.equal(await progress.locator('.research-analysis-values').count(), 0, 'An uncaptured analysis attempt does not add invented readings');
      assert.doesNotMatch(await progress.innerText(), /仅含已持久化用量|Persisted usage only/, 'The same unfinished-state explanation does not compete with its counters');
      const unfinishedHelp = progress.getByRole('button', {name: '末轮用量说明', exact: true});
      await unfinishedHelp.focus();
      assert.match(await progress.getByRole('tooltip').innerText(), /不能据此判定运行已结束/);
      await page.keyboard.press('Escape');
      assert(await unfinishedHelp.evaluate(element => element === document.activeElement));
      await progress.locator('.research-progress-basis > summary').click();
      assert.equal(await progress.getByRole('button',{name:'所选范围尚未分析',exact:true}).isVisible(),true);
      assert.equal(await progress.locator('.research-progress-scope').innerText(), '尚无分析器判读');
      assert.equal(await nativeResults.isVisible(), true, 'An unanalysed pack still exposes its recorded outcomes with cost details closed');
      assert.equal(await progress.locator('.research-effect-metrics').count(), 0, 'An unanalysed cost pack never borrows another pack’s judgments');
      assert.equal(await analysis.count(), 0, 'Choosing an unanalysed source never requests analysis');
      assert.equal(await improvement.locator('[data-retained-improvement]').textContent(), '—', 'Missing comparison evidence is unknown, never zero');
      failedAnalysisPack = "d"; unavailableAnalysis = true;
      await tabs.getByRole('button', {name: '概览', exact: true}).click();
      await tabs.getByRole('button', {name: '研究', exact: true}).click();
      await history.locator('.analysis-read-error').waitFor();
      assert.equal(await nativeResults.locator('[data-native-point="retained"] strong').textContent(), '3', 'A failed same-scope refresh keeps recorded native facts');
      await history.getByRole('button', {name: '深度分析', exact: true}).click();
      await analysis.waitFor();
      assert(await analysis.getByRole('button', {name: '分析所选范围', exact: true}).isDisabled(), 'A stale unanalysed pack cannot start a model while its refresh is unavailable');
      assert.equal(analysisWrites, 0, 'The entry opens recovery instead of executing from a stale snapshot');
      unavailableAnalysis = false; failedAnalysisPack = "a";
      await analysis.getByRole('button', {name: '重试读取', exact: true}).click();
      await analysis.getByRole('alert').waitFor({state: 'hidden'});
      assert(await analysis.getByRole('button', {name: '分析所选范围', exact: true}).isEnabled(), 'A successful owner read restores the existing explicit analysis action');
      assert.match(await analysis.locator('.analysis-scope').innerText(), /\d+ 个输入片段/);
      await analysis.press('Escape');
      await analysis.waitFor({state: 'hidden'});
      await basis.locator(':scope > summary').click();
      assert.equal(await nativeResults.locator('[data-native-point="retained"] strong').textContent(), '3', 'Native facts do not require an analyzer result');
      assert.match(await nativeResults.innerText(), /部分窗口 · 起点未知/);
      assert.match(await nativeResults.locator('[data-native-point="initial"]').innerText(), /未知/);
      const nativeCitation = nativeResults.locator('[data-native-point="retained"]').getByRole('button');
      await nativeCitation.focus(); await nativeCitation.press('Enter');
      await citedOriginal.waitFor();
      await citedOriginal.press('Escape');
      await analysisClosed();
      // Analysis sources do not require an Explore log. The real read-only
      // backend must keep their measurements discoverable with zero events.
      const emptyFixture = resolve(temporary, "empty.json");
      await writeFile(emptyFixture, JSON.stringify({goal_id: goal, display_name: "Synthetic empty Explore history", events: []}));
      const linkedGoal = "linked-reading";
      const linkedEvents = JSON.parse(execFileSync(resolveTestPython(), ["-c", `
import json
from loopx.capabilities.explore.result_log import build_explore_node_event, build_explore_finding_event
print(json.dumps([
    build_explore_node_event(goal_id='linked-reading', node_id='question', title='Read complete evidence', node_kind='question', summary='Fixed synthetic input'),
    build_explore_finding_event(goal_id='linked-reading', node_id='question', finding_id='observation', title='A negative observation', status='refuted', summary='The change did not improve the original objective.', evidence_refs=['artifact:synthetic-input'], agent_id='researcher')]))
`], {cwd: repoRoot, encoding: "utf8"}));
      const completeTask = "Preserve every original requirement. " + "The input, negative evidence and unknown results stay distinct. ".repeat(15) + "FINAL_ACCEPTANCE: verify the complete stored source.";
      const taskFixture = resolve(temporary, "linked-tasks.json");
      await writeFile(taskFixture, JSON.stringify({goal_id: linkedGoal, display_name: "Synthetic linked-task reading", events: linkedEvents,
        todos: [{schema_version: "todo_item_v0", todo_id: "todo_linked_reading", index: 1, role: "agent", status: "open", done: false,
          archive_state: "active", source_section: "Agent Todo", claimed_by: "researcher", task_class: "advancement_task",
          text: completeTask, explore_result_node_refs: ["question"]}]}));
      emptyOwner = await startHistoryOwner([emptyFixture, taskFixture]);
      const previousOwner = owner; owner = emptyOwner; await previousOwner.close();
      analysisFixture = false;
      await page.reload(navigation);
      await history.getByRole("status").filter({hasText: "0 / 0"}).waitFor();
      const emptyHistory = history.locator('.research-history-empty');
      await emptyHistory.screenshot({path: resolve(outputDir, 'research-history-empty.png'), animations: 'disabled'});
      assert.equal(await page.locator("[data-testid='goal-research-mode']").count(), 0,
        'Manual research-mode switch is retired under adaptive AcceptanceTree');
      await emptyHistory.getByTestId('open-goal-research-settings').waitFor();

      analysisFixture = true;
      await page.reload(navigation);
      await progress.locator(':scope > header select').selectOption('d'.repeat(64));
      await progress.locator(`.research-progress-scope[data-pack-id="${"d".repeat(64)}"]`).waitFor();
      await history.getByRole('status').filter({hasText: '0 / 0'}).waitFor();
      assert.equal(await emptyHistory.count(), 0,
        'Saved measurements remain readable without a redundant empty-history setup card');
      assert.match(await history.locator('.research-history-coverage').innerText(), /这个 Goal 尚无研究历程/);

      comparisonFixture = true;
      await progress.locator(':scope > header select').selectOption('a'.repeat(64));
      await progress.locator(`.research-progress-scope[data-pack-id="${"a".repeat(64)}"]`).waitFor();
      await page.reload(navigation);
      const comparison = progress.locator('[data-metric="goal_alignment"]');
      await comparison.click();
      assert.match(await comparison.innerText(), /1 \/ 4.*未知 3/s);
      const rows = metricDetail.locator('.research-assessment');
      assert.equal(await rows.count(), 4);
      assert.deepEqual(await rows.locator('.research-assessment-name').allTextContents(),
        ['variant-alpha', 'variant-beta', 'variant-gamma', 'edge-aware 是否只检验局部代理？不能据此推断原生收益；不同问题必须保留，不能并入其他片段。'],
        'Only exact shared questions use identity rows; a different comparison remains complete');
      assert.equal(await metricDetail.locator('.research-assessment-shared-question').count(), 1);
      assert.match(await metricDetail.locator('.research-assessment-shared-question').innerText(), /负结果、控制差异与未知分别保留/);
      assert.match(await rows.first().locator(':scope > summary').getAttribute('aria-label'), /variant-alpha 的实验是否检验原始目标/);
      assert.deepEqual(await rows.locator('.research-assessment-verdict').allTextContents(), ['证据不足', '证据不足', '证据不足', '有依据']);
      assert.equal(await rows.locator('.research-assessment-body:visible').count(), 0);
      assert.equal(await metricDetail.locator('.research-effect-citations button:visible').count(), 0);
      const interpretation = metricDetail.getByRole('button', {name: '目标关联 · 判读口径', exact: true});
      await interpretation.focus();
      await metricDetail.getByRole('tooltip').waitFor({state: 'visible'});
      assert.match(await metricDetail.getByRole('tooltip').innerText(), /25%.*25%–100%/s);
      await page.keyboard.press('Escape');
      await page.setViewportSize({width: 1440, height: 1000});
      await progress.scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, 'research-assessment-comparison.png'), animations: 'disabled'});
      const firstRow = rows.first().locator(':scope > summary');
      await firstRow.focus(); await firstRow.press('Enter');
      assert.equal(await rows.first().locator('.research-assessment-question:visible').count(), 0,
        'Expanding a rationale does not repeat the shared question');
      assert.match(await rows.first().innerText(), /does not establish the intervention/);
      const fullQuestion = rows.first().getByText('完整问题', {exact: true});
      await fullQuestion.click();
      assert.match(await rows.first().locator('.research-assessment-question').innerText(), /variant-alpha 的实验是否检验原始目标/);
      await fullQuestion.click();
      const comparisonCitation = rows.first().getByRole('button', {name: /source.*行 1–2/});
      await comparisonCitation.click();
      await citedOriginal.waitFor(); await citedOriginal.press('Escape');
      await page.waitForFunction(element => element === document.activeElement, await comparisonCitation.elementHandle());
      assert.equal(await comparisonCitation.evaluate(element => element === document.activeElement), true,
        'Returning from original evidence restores the exact expanded row');
      await firstRow.press('Enter');
      await page.setViewportSize({width: 390, height: 844});
      await comparison.scrollIntoViewIfNeeded();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      const collapsedQuestion = rows.first().locator('.research-assessment-name');
      assert.equal(await collapsedQuestion.innerText(), 'variant-alpha', 'The shared paragraph is not repeated in each narrow row');
      assert(await metricDetail.locator('.research-assessment-shared-question').evaluate(element => element.clientHeight >= element.scrollHeight),
        'The shared question wraps fully, including negation and uncertainty');
      const narrowPositions = await metricPositions();
      await effects.locator('[data-metric="information_gain"]').click();
      assert.deepEqual(await metricPositions(), narrowPositions, 'Narrow metric navigation preserves the comparison band');
      assert.equal(await metricDetail.count(), 1, 'One metric evidence region replaces the previous selection');
      assert.equal(await comparison.getAttribute('aria-expanded'), 'false');
      await comparison.click();
      await metricDetail.evaluate(element => element.scrollIntoView({block: 'start'}));
      await page.screenshot({path: resolve(outputDir, 'research-assessment-comparison-mobile.png'), animations: 'disabled'});
      await rows.last().locator(':scope > summary').click();
      await rows.last().getByText(/Synthetic evidence connects/).waitFor();
      assert(await rows.last().locator('.research-assessment-name').evaluate(element => {
        const style = getComputedStyle(element);
        return style.display === 'block' && style.webkitLineClamp === 'none' && style.overflow === 'visible';
      }), 'Expanding the row restores the complete question without a second copy');
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: resolve(outputDir, 'research-assessment-expanded-mobile.png'), animations: 'disabled'});
      await metricDetail.getByRole('button', {name: '收起指标详情', exact: true}).click();
      assert.equal(await comparison.evaluate(element => element === document.activeElement), true);
      localizedFixture = true;
      await page.reload(navigation);
      await progress.locator('[data-metric="goal_alignment"]').click();
      assert.equal(await metricDetail.locator('.research-assessment-name').first().innerText(), 'variant-alpha 是否检验原始目标？',
        'The metric reader uses the same localized question as deep analysis');
      assert.equal(await metricDetail.locator('.research-assessment-shared-question').count(), 0, 'Small questions retain their full wording');
      await metricDetail.press('Escape');
      await history.getByRole('button', {name: '查看分析', exact: true}).click();
      const chineseAnalysis = history.getByRole('region', {name: '轨迹深度分析', exact: true});
      const episodeRows = chineseAnalysis.locator('.analysis-episode');
      await episodeRows.first().locator('.analysis-episode-name').filter({hasText: 'variant-alpha 是否检验原始目标？'}).waitFor();
      assert.equal(await episodeRows.count(), 4);
      assert.equal(await chineseAnalysis.locator('.analysis-episode[open]').count(), 0);
      assert.equal(await chineseAnalysis.locator('.analysis-episode-body:visible').count(), 0,
        'Opening deep analysis does not expand every question and rationale');
      assert.equal(await chineseAnalysis.locator('.analysis-citations button:visible').count(), 0);
      const episodeSummary = episodeRows.first().locator(':scope > summary');
      await episodeSummary.focus(); await episodeSummary.press('Enter');
      assert.equal(await episodeRows.first().locator('.analysis-episode-name').innerText(), 'variant-alpha 是否检验原始目标？');
      assert.equal(await episodeRows.first().getByText('variant-alpha 是否检验原始目标？', {exact: true}).count(), 1,
        'The localized question is the row title and is not repeated in its expanded body');
      assert.match(await episodeRows.first().innerText(), /来源只记录了实验结果/);
      const episodeCitation = episodeRows.first().getByRole('button', {name: /source.*行 1–2/}).first();
      await episodeCitation.click(); await citedOriginal.waitFor(); await citedOriginal.press('Escape');
      assert.equal(await episodeCitation.evaluate(element => element === document.activeElement), true);
      assert.equal(await episodeRows.first().locator('[data-analysis-judgment]').count(), 6, 'Every metric and its verdict remain available');
      await episodeRows.first().getByText('来源只记录了实验结果，缺少干预与目标瓶颈的联系。', {exact: true}).waitFor();
      assert.equal(await episodeRows.first().getByText('来源只记录了实验结果，缺少干预与目标瓶颈的联系。', {exact: true}).count(), 1,
        'Identical rationales with identical evidence are read once across all six judgments');
      const originalQuestion = chineseAnalysis.locator('.analysis-episode').first().getByText('原始研究问题', {exact: true});
      await originalQuestion.click();
      assert.match(await chineseAnalysis.locator('.analysis-episode').first().innerText(), /variant-alpha 的实验是否检验原始目标/);
      await originalQuestion.click();
      await episodeSummary.click();
      await page.setViewportSize({width: 1440, height: 1000});
      await chineseAnalysis.evaluate(element => element.scrollIntoView({block: 'start'}));
      await page.screenshot({path: resolve(outputDir, 'research-analysis-reading-desktop.png'), animations: 'disabled'});
      await page.setViewportSize({width: 390, height: 844});
      await chineseAnalysis.evaluate(element => element.scrollIntoView({block: 'start'}));
      assert(await chineseAnalysis.evaluate(element => element.scrollWidth <= element.clientWidth + 1));
      assert(await episodeRows.first().evaluate(element => element.scrollWidth <= element.clientWidth + 1));
      await page.screenshot({path: resolve(outputDir, 'research-analysis-reading-mobile.png'), animations: 'disabled'});
      await episodeSummary.click();
      assert(await episodeRows.first().evaluate(element => element.scrollWidth <= element.clientWidth + 1), 'Expanded evidence wraps within a narrow row');
      await page.screenshot({path: resolve(outputDir, 'research-analysis-reading-expanded-mobile.png'), animations: 'disabled'});
      await page.evaluate(key => localStorage.setItem(key, 'en'), 'loopx-pw-locale');
      await page.reload(navigation);
      const englishAnalysis = page.getByRole('region', {name: 'Trajectory analysis', exact: true});
      await englishAnalysis.locator('.analysis-episode-name').first().filter({hasText: 'variant-alpha'}).waitFor();
      assert.equal(await englishAnalysis.locator('.analysis-episode[open]').count(), 0, 'Language changes reset optional episode details');
      await englishAnalysis.locator('.analysis-episode > summary').first().click();
      assert.match(await englishAnalysis.locator('.analysis-episode > summary').first().getAttribute('aria-label'), /Did variant-alpha test the original objective\?/);
      await englishAnalysis.locator('.analysis-episode').first().getByText('Full question', {exact: true}).click();
      await englishAnalysis.locator('.analysis-episode').first().getByText('Did variant-alpha test the original objective?', {exact: true}).waitFor();
      assert.doesNotMatch(await englishAnalysis.innerText(), /来源只记录了实验结果/);
      await page.evaluate(key => localStorage.setItem(key, 'zh-CN'), 'loopx-pw-locale');
      await page.reload(navigation);
      await chineseAnalysis.locator('.analysis-episode > summary').first().filter({hasText: 'variant-alpha'}).waitFor();
      assert.equal(await chineseAnalysis.locator('.analysis-episode[open]').count(), 0);
      continuationFixture = true;
      await page.reload(navigation);
      // Version bookkeeping is optional detail; the saved analysis leads.
      const version = chineseAnalysis.locator('.analysis-continuation');
      await version.getByText('版本与变化', {exact: true}).waitFor();
      assert.equal(await version.locator('details').getAttribute('open'), null);
      assert.doesNotMatch(await version.innerText(), /新增来源|已复核全部|original-capture/);
      await version.locator('summary').focus();
      await page.keyboard.press('Enter');
      await version.getByText(/已复核全部 4 片段/).waitFor();
      await version.getByText(/共同判断 \d+ 项 · 变化 1 项/).waitFor();
      assert.match(await version.innerText(), /original-capture.*later-evidence/s);
      assert.match(await version.innerText(), /variant-alpha.*已做收益检验.*证据不足/);
      await version.locator('summary').click();
      await page.setViewportSize({width: 1440, height: 1000});
      await chineseAnalysis.evaluate(element => element.scrollIntoView({block: 'start'}));
      await page.screenshot({path: resolve(outputDir, 'research-analysis-continuation-desktop.png'), animations: 'disabled'});
      const previousVersion = version.getByRole('button', {name: '查看上一版', exact: true});
      await previousVersion.focus(); await previousVersion.press('Enter');
      await chineseAnalysis.getByText('Synthetic original analysis', {exact: true}).waitFor();
      assert.equal(await chineseAnalysis.locator('.analysis-continuation').count(), 0);
      await page.goBack(navigation);
      await version.getByText('版本与变化', {exact: true}).waitFor();
      await page.reload(navigation);
      await version.getByText('版本与变化', {exact: true}).waitFor();
      for (const [mode, label] of [["unchanged", /共同判断 \d+ 项 · 变化 0 项/], ["disjoint", "无共同判断项"], ["legacy", "共同判断项数量未知。"]]) {
        versionComparison = mode;
        await page.reload(navigation);
        await version.getByText('版本与变化', {exact: true}).click();
        await version.getByText(label, {exact: true}).waitFor();
        if (mode !== "unchanged") assert.doesNotMatch(await version.innerText(), /共同判断 \d+ 项 · 变化 0 项|0 项判断变化/);
      }
      versionComparison = "shared";
      await page.reload(navigation);
      await page.setViewportSize({width: 390, height: 844});
      await chineseAnalysis.evaluate(element => element.scrollIntoView({block: 'start'}));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: resolve(outputDir, 'research-analysis-continuation-mobile.png'), animations: 'disabled'});
      await page.evaluate(key => localStorage.setItem(key, 'en'), 'loopx-pw-locale');
      await page.reload(navigation);
      await page.getByRole('button', {name: 'Previous version', exact: true}).waitFor();
      versionComparison = "disjoint";
      await page.reload(navigation);
      await page.getByText('Version and changes', {exact: true}).click();
      await page.getByText('No shared judgments', {exact: true}).waitFor();
      versionComparison = "shared";
      equivalentContinuation = true;
      await page.reload(navigation);
      await page.getByRole('button', {name: 'Reuse analysis', exact: true}).first().waitFor();
      await page.getByRole('button', {name: 'About deep analysis', exact: true}).click();
      await page.getByText('This action reuses existing judgments without a model call; original usage stays with the previous version.', {exact: true}).waitFor();
      await page.keyboard.press('Escape');
      // A source can expose complete saved findings without a complete Task
      // association endpoint. Unknown links must never be presented as zero.
      await page.route("**/api/chat/explore-results?*", route => {
        const query = new URL(route.request().url()).searchParams;
        if (query.get("goal_id") === linkedGoal) return route.fallback();
        if (query.get("view") === "history") return route.fallback();
        assert.equal(query.get("view"), "findings");
        return route.fulfill({json: {ok: true, goal_id: query.get("goal_id"), total: 2, next_cursor: null,
          items: [0, 1].map(index => ({finding_id: `saved-${index}`, node_id: "question", finding: `Saved observation ${index + 1}`,
            question: "Does this observation support the original objective?", scope: "Fixed synthetic input",
            summary: "The measured change did not improve the original objective. Keep the negative result and investigate the next unresolved question. " +
              "The observation applies to the fixed input only; comparison with a different input remains unverified.",
            status: "refuted", agent_id: "researcher", evidence_refs: ["artifact:fixed-input"],
            last_updated_at: "2026-01-01T12:00:00Z", linked_todos: [], linked_todos_available: false}))}});
      });
      await page.getByText("Read saved findings", {exact: true}).click();
      const sourceReader = page.getByRole("region", {name: "Explore evidence", exact: true});
      const sourceBody = sourceReader.locator(".goal-team-result-reader");
      await sourceBody.waitFor();
      await sourceBody.getByText("Linked tasks · —", {exact: true}).click();
      assert.match(await sourceBody.innerText(), /Complete task associations are not available/);
      assert.doesNotMatch(await sourceBody.innerText(), /No links found/);
      await page.setViewportSize({width: 1440, height: 1000});
      await sourceReader.evaluate(element => element.scrollIntoView({block: "start"}));
      await page.screenshot({path: resolve(outputDir, "source-saved-findings-desktop.png"), animations: "disabled"});
      await page.setViewportSize({width: 390, height: 844});
      await sourceBody.scrollIntoViewIfNeeded();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: resolve(outputDir, "source-saved-findings-mobile.png"), animations: "disabled"});
      // The association list is a bounded preview; expansion must read the
      // canonical Task, including requirements beyond the preview's limit.
      await page.setViewportSize({width: 1440, height: 1000});
      await page.locator('.personal-goal-link', {hasText: "Synthetic linked-task reading"}).click();
      await page.getByText("Read saved findings", {exact: true}).click();
      await sourceBody.waitFor();
      await sourceBody.getByText("Linked tasks · 1", {exact: true}).click();
      const linkedTask = sourceBody.locator('.explore-linked-tasks details');
      assert.equal(taskReads.length, 0, "Collapsed associations perform no Task reads");
      assert.doesNotMatch(await linkedTask.innerText(), /FINAL_ACCEPTANCE/);
      unavailableTask = true;
      await linkedTask.locator('summary').focus(); await linkedTask.locator('summary').press('Enter');
      await linkedTask.getByRole('alert').waitFor();
      assert.equal(await linkedTask.locator('.explore-finding-raw').count(), 0, "An unavailable source cannot label a preview as the complete request");
      unavailableTask = false;
      await linkedTask.getByRole('button', {name: "Retry", exact: true}).click();
      await linkedTask.locator('.explore-finding-raw').waitFor();
      assert.equal(await linkedTask.locator('.explore-finding-raw').textContent(), completeTask);
      assert(taskReads.every(value => value === linkedGoal), "Each detail read stays bound to the selected Goal");
      await page.setViewportSize({width: 390, height: 844});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      assert.equal(analysisWrites, 0, "Cached, reload, switch and keyboard reading never request execution");
      assert.equal(api.turnRequests.length, 0, "Reading the graph cannot start an Agent");
      return {note: "Three unchanged real checkpoint histories through production HTTP + packaged UI; per-Goal complete pagination, genuine negative evidence, no invented edges, reload/back/forward, mobile and failed refresh. Separate synthetic coincident-target regression; no benchmark qualification or model dispatch.",
        coverageEntries: await context.close()};
    } finally {
      if (context && !context.page.isClosed()) await context.close();
      await owner.close();
      if(collisionOwner && collisionOwner!==owner) await collisionOwner.close();
      if(emptyOwner && emptyOwner!==owner) await emptyOwner.close();
      if(temporary) await rm(temporary,{recursive:true,force:true});
    }
  },
};
