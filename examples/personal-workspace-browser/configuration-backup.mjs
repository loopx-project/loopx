import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {mkdtemp, readFile, realpath, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join, resolve} from "node:path";
import {repoRoot, outputDir} from "./fixture.mjs";
import {fetchWorkspaceBackend, openWorkspacePage} from "./scenario-context.mjs";
import {exerciseConfigurationComparison} from "./configuration-backup-comparison.mjs";
import {testPythonCommand} from "../../scripts/test-python.mjs";

// Only the backup routes use a real disposable server. Other workspace state
// uses the shared browser fixture; no Host, model or live runtime is contacted.
const serverCode = `
import json,pathlib,sys,loopx,subprocess,os
from loopx.chat.server import ChatHTTPServer,ChatRequestHandler
from loopx.state_backup import build_state_backup_plan,execute_state_backup_plan
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
r=pathlib.Path(sys.argv[1]); runtime=r/'runtime'; registry=r/'registry.json'
registry.write_text(json.dumps({'common_runtime_root':str(runtime),'goals':[{'id':'fixture','repo':str(r),'control_plane':{'optional':{'context':'complete '*10000}}}]}))
p=runtime/'machine/configuration.json';p.parent.mkdir(parents=True)
p.write_text(json.dumps({'schema_version':'loopx_machine_configuration_v0','namespaces':{'goal_storage':{'schema_version':'loopx_goal_storage_defaults_v0','new_goal_provider':'sqlite'}}}))
from loopx.capabilities.configuration_backup import capture_configuration_backup
from loopx.control_plane.effect_runtime import effect_runtime_result
comparison_data=capture_configuration_backup(registry_path=registry,runtime_root=runtime)['data']
comparison_data['machine_configuration']['namespaces']['goal_storage']['new_goal_provider']='file'
comparison_data['goals'].append({'goal_id':'synthetic-next','goal_configuration':{'id':'synthetic-next','name':'Reviewed next study'}})
(r/'comparison-after.json').write_text(json.dumps(effect_runtime_result('configuration.backup',{'action':'capture','data':comparison_data})))
source_project=r/'source-project';source_project.mkdir()
source_runtime=r/'source-runtime';source_registry=r/'source-registry.json'
(source_project/'ACTIVE.md').write_text('# Original Goal\\n\\nPreserve every unfinished commitment.\\n')
source_registry.write_text(json.dumps({'common_runtime_root':str(source_runtime),'goals':[{'id':'recovery-fixture','repo':str(source_project),'state_file':'ACTIVE.md','coordination':{'registered_agents':['worker']}}]}))
projection=build_todo_runtime_shadow_projection(goal_id='recovery-fixture',todos=[{'schema_version':'todo_item_v0','todo_id':'todo_recovery_work','role':'agent','status':'open','done':False,'archive_state':'active','source_section':'Agent Todo','text':'Preserve the original commitment','task_class':'advancement_task'}],handoff_mode='soft_claim')
provider=(pathlib.Path(loopx.__file__).parent/'control_plane/coordination/local_authority_provider.ts').as_uri()
source_provider=os.environ.get('LOOPX_RECOVERY_TEST_PROVIDER','sqlite');assert source_provider in ('file','sqlite')
script='import {selectLocalSqliteAuthority,openLocalAuthorityStore} from '+json.dumps(provider)+';let input="";for await(const c of process.stdin)input+=c;const r=JSON.parse(input);if(r.provider==="sqlite")await selectLocalSqliteAuthority(r.root,r.goal,true);const s=await openLocalAuthorityStore(r.root,r.goal);const x=await s.commitAuthority({expected_provider_revision:null,operation_id:"original-work",events:[],receipts:[],next_projection:r.projection});if(x.status!=="applied")throw new Error(JSON.stringify(x));console.log(JSON.stringify({provider_revision:x.provider_revision,cursor:x.cursor}));'
source_position=json.loads(subprocess.run(['node','--no-warnings','--experimental-sqlite','--experimental-strip-types','--input-type=module','-e',script],input=json.dumps({'root':str(source_runtime),'goal':'recovery-fixture','provider':source_provider,'projection':projection}),text=True,check=True,capture_output=True).stdout)
saved=execute_state_backup_plan(build_state_backup_plan(project=source_project,runtime_root=source_runtime,registry_path=source_registry,output_dir=r/'source-backup',backup_id='recovery-fixture',include_registry_projects=False,include_automations=False,include_skills=False))
source_project.rename(r/'unavailable-project');source_runtime.rename(r/'unavailable-runtime');source_registry.rename(r/'unavailable-registry.json')
assert not source_project.exists() and not source_runtime.exists() and not source_registry.exists()
s=ChatHTTPServer(('127.0.0.1',0),ChatRequestHandler);s.registry_path=registry;s.runtime_root=runtime;s.verbose=False
print(json.dumps({'port':s.server_address[1],'python':sys.executable,'module_path':loopx.__file__,'archive':saved['archive_path'],'manifest':saved['manifest_path'],'source_provider':source_provider,'source_position':source_position,'original_sources_absent':True}),flush=True);s.serve_forever()
`;

export const configurationBackupScenario = {
  id: "configuration-backup",
  async run({browser, url}) {
    const env = {...process.env};
    const plan = testPythonCommand(serverCode, {repoRoot, env});
    const root = await realpath(await mkdtemp(join(tmpdir(), "loopx-configuration-browser-")));
    const server = spawn(plan.command, [...plan.args, root], {cwd: repoRoot, env, stdio: ["ignore", "pipe", "pipe"]});
    let diagnostics = "", closed = false;
    server.stderr.on("data", data => {diagnostics = (diagnostics + data).slice(-8000);});
    server.on("error", error => {diagnostics = (diagnostics + error.message).slice(-8000);});
    const closedPromise = new Promise(accept => server.once("close", () => {closed = true; accept();}));
    let context;
    try {
      const backend = await new Promise((accept, reject) => {
        let output = "";
        const cleanup = () => {
          clearTimeout(timer);
          server.stdout.off("data", onData);
          server.off("error", onError);
          server.off("exit", onExit);
        };
        const fail = message => {cleanup(); reject(new Error(`${message}: ${diagnostics}`));};
        const onError = error => fail(`backup backend spawn failed: ${error.message}`);
        const onExit = (code, signal) => fail(`backup backend exited ${code ?? signal}`);
        const onData = data => {
          output += data;
          const newline = output.indexOf("\n");
          if (newline < 0) return;
          try {
            const ready = JSON.parse(output.slice(0, newline));
            assert.ok(Number.isInteger(ready.port) && ready.port > 0 && ready.port <= 65535);
            assert.equal(ready.python, plan.command, "backup backend must use the selected interpreter");
            assert.equal(typeof ready.module_path, "string");
            cleanup(); accept(ready);
          } catch (error) {fail(`invalid backup backend readiness: ${error.message}`);}
        };
        const timer = setTimeout(() => fail("backup backend did not start within 30 seconds"), 30000);
        server.stdout.on("data", onData);
        server.once("error", onError);
        server.once("exit", onExit);
      });
      const {port} = backend;
      context = await openWorkspacePage(browser, url, {beforeGoto: async (_api, page) => {
        await page.route("**/api/chat/configuration-backup/**", async route => {
          const response = await fetchWorkspaceBackend(route, `http://127.0.0.1:${port}`);
          await route.fulfill({response});
        });
        await page.route("**/api/chat/state-recovery**", async route => {
          const response = await fetchWorkspaceBackend(route, `http://127.0.0.1:${port}`);
          await route.fulfill({response});
        });
      }});
      const {page} = context;
      await page.getByRole("button", {name: "设置", exact: true}).click();
      await page.locator(".personal-settings-tabs").getByRole("button", {name: "能力中心", exact: true}).click();
      const panel = page.locator("details").filter({has: page.getByText("配置备份与恢复", {exact: true})});
      await panel.locator("summary").click();
      const downloaded = page.waitForEvent("download");
      await panel.getByRole("button", {name: "下载配置备份"}).click();
      const download = await downloaded, bytes = await readFile(await download.path());
      const backup = JSON.parse(bytes);
      assert.equal(backup.data.machine_configuration.namespaces.goal_storage.new_goal_provider, "sqlite");
      assert.equal(backup.data.goals[0].goal_configuration.control_plane.optional.context.length, 90000);
      await exerciseConfigurationComparison({page, panel, beforeBytes: bytes, afterBytes: await readFile(join(root, "comparison-after.json")), root});
      const input = panel.getByLabel("恢复备份文件");
      await input.setInputFiles({name: "backup.json", mimeType: "application/json", buffer: bytes});
      await panel.getByRole("button", {name: "恢复为隔离检查点"}).click();
      await panel.getByText("检查点已恢复并核对；当前设置及存储 provider 未改变。", {exact: false}).waitFor();
      await page.screenshot({path: resolve(outputDir, "configuration-backup-restored.png"), animations: "disabled"});
      await input.setInputFiles({name: "bad.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify({...backup, sha256: "changed"}))});
      await panel.getByRole("alert").waitFor();
      assert.equal(await panel.getByRole("button", {name: "恢复为隔离检查点"}).count(), 0);
      await panel.getByRole("radio", {name: "完整归档检查", exact: true}).check();
      const recovery = panel.getByRole("region", {name: "完整备份检查"});
      await recovery.scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, "state-recovery-ready.png"), animations: "disabled"});
      await recovery.getByLabel("完整归档", {exact: true}).setInputFiles(backend.archive);
      await recovery.getByLabel("配套清单", {exact: true}).setInputFiles(backend.manifest);
      await recovery.getByLabel("配套清单", {exact: true}).focus();
      await page.keyboard.press("Tab");
      assert.equal(await page.evaluate(() => document.activeElement.textContent), "验证并建立隔离副本");
      const uploadedArchive = page.waitForResponse(response =>
        new URL(response.url()).pathname === "/api/chat/state-recovery/archive"
        && response.request().method() === "POST");
      await page.keyboard.press("Enter");
      const uploadResponse = await uploadedArchive;
      assert.ok(uploadResponse.ok(), `Archive upload failed (HTTP ${uploadResponse.status()})`);
      await recovery.getByText("隔离副本已核对；Goal 尚未启用。", {exact: true}).waitFor();
      await recovery.getByText("recovery-fixture", {exact: false}).first().waitFor();
      await recovery.getByText("保存的任务: 1", {exact: false}).waitFor();
      const verificationDetails = recovery.locator("details");
      await verificationDetails.locator("summary").click();
      await verificationDetails.getByText("归档字节:", {exact: false}).waitFor();
      const recordedMeasurements = await verificationDetails.locator("p").filter({hasText: "归档字节:"}).innerText();
      await verificationDetails.getByText(backend.source_position.provider_revision, {exact: true}).waitFor();
      await verificationDetails.getByText(backend.source_position.cursor, {exact: true}).waitFor();
      const recordedCheckpoint = await verificationDetails.locator("p").filter({hasText: "备份中的存储检查点"}).innerText();
      await verificationDetails.scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, "state-recovery-measurements.png"), animations: "disabled"});
      await verificationDetails.locator("summary").click();
      assert.equal(backend.original_sources_absent, true);
      const registryAfter = JSON.parse(await readFile(join(root, "registry.json"), "utf8"));
      assert.deepEqual(registryAfter.goals.map(goal => goal.id), ["fixture"], "inspection must not register the restored Goal");
      await recovery.getByRole("status").scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, "state-recovery-audit.png"), animations: "disabled"});
      await recovery.getByLabel("完整归档", {exact: true}).setInputFiles({name: "damaged.tar.gz", mimeType: "application/gzip", buffer: Buffer.from("damaged")});
      await recovery.getByRole("button", {name: "验证并建立隔离副本", exact: true}).click();
      await recovery.getByRole("alert").waitFor();
      assert.equal(await recovery.getByText("保存的任务: 1", {exact: false}).count(), 0, "a changed input must clear the old success view");
      await recovery.getByRole("button", {name: "历史检查结果", exact: true}).click();
      const history = recovery.getByLabel("历史备份检查", {exact: true});
      await history.getByRole("button").click();
      await recovery.getByText("已读取历史检查记录；尚未重新验证副本。", {exact: true}).waitFor();
      await page.setViewportSize({width: 390, height: 844});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
      await recovery.getByRole("status").scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, "state-recovery-mobile.png"), animations: "disabled"});
      await recovery.getByRole("status").evaluate(element => element.scrollIntoView({block: "start"}));
      await page.screenshot({path: resolve(outputDir, "state-recovery-mobile-result.png"), animations: "disabled"});
      await recovery.getByRole("button", {name: "历史检查结果", exact: true}).click();
      await recovery.getByLabel("历史备份检查", {exact: true}).getByRole("button").click();
      await page.setViewportSize({width: 1512, height: 982});
      await page.reload();
      await page.getByRole("button", {name: "设置", exact: true}).or(page.locator(".personal-settings-tabs")).first().waitFor();
      if (await page.getByRole("button", {name: "设置", exact: true}).count()) await page.getByRole("button", {name: "设置", exact: true}).click();
      await page.locator(".personal-settings-tabs").getByRole("button", {name: "能力中心", exact: true}).click();
      const reopened = page.locator("details").filter({has: page.getByText("配置备份与恢复", {exact: true})});
      await reopened.locator("summary").click();
      await reopened.getByRole("radio", {name: "完整归档检查", exact: true}).check();
      await reopened.getByRole("button", {name: "历史检查结果", exact: true}).click();
      await reopened.getByLabel("历史备份检查", {exact: true}).getByRole("button").click();
      await reopened.getByText("已读取历史检查记录；尚未重新验证副本。", {exact: true}).waitFor();
      await reopened.locator(".personal-recovery-result details summary").click();
      assert.equal(await reopened.locator(".personal-recovery-result details p").filter({hasText: "归档字节:"}).innerText(), recordedMeasurements,
        "historical readback must retain original measured values, not time the reload");
      assert.equal(await reopened.locator(".personal-recovery-result details p").filter({hasText: "备份中的存储检查点"}).innerText(), recordedCheckpoint,
        "historical readback must retain the captured authority position");
      await page.getByRole("button", {name: "语言", exact: true}).click();
      await page.getByRole("radio", {name: "English", exact: true}).check();
      await page.locator(".personal-settings-tabs").getByRole("button", {name: /Capabilit/}).click();
      const english = page.locator("details").filter({has: page.getByText("Configuration backup and recovery", {exact: true})});
      await english.locator("summary").click();
      await english.getByRole("radio", {name: "Full archive inspection", exact: true}).check();
      await english.getByRole("button", {name: "Previous inspections", exact: true}).click();
      await english.getByLabel("Previous backup inspections", {exact: true}).getByRole("button").click();
      await english.getByText("Historical inspection loaded; the copy has not been reverified.", {exact: true}).waitFor();
      await english.locator(".personal-recovery-result details summary").click();
      await english.getByText("Checkpoint in backup:", {exact: false}).waitFor();
      await english.getByText(backend.source_position.provider_revision, {exact: true}).waitFor();
      await english.getByRole("status").scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, "state-recovery-english.png"), animations: "disabled"});
      // Optional real 20,001-commit fixture produced by the ordinary backup
      // command. Keep this after original-history readback so both audits remain
      // independent; archive member/byte/time limits still apply.
      if (process.env.LOOPX_RECOVERY_HISTORY_ARCHIVE) {
        assert.ok(process.env.LOOPX_RECOVERY_HISTORY_MANIFEST);
        const capacity = english.getByRole("region", {name: "Full backup inspection", exact: true});
        await capacity.getByLabel("Full archive", {exact: true}).setInputFiles(process.env.LOOPX_RECOVERY_HISTORY_ARCHIVE);
        await capacity.getByLabel("Matching manifest", {exact: true}).setInputFiles(process.env.LOOPX_RECOVERY_HISTORY_MANIFEST);
        const inspected = page.waitForResponse(response =>
          new URL(response.url()).pathname === "/api/chat/state-recovery/verify"
          && response.request().method() === "POST");
        await capacity.getByRole("button", {name: "Verify and create isolated copy", exact: true}).click();
        const response = await inspected;
        assert.ok(response.ok(), `History inspection failed (HTTP ${response.status()})`);
        const audit = await response.json();
        const goals = audit.components.filter(row => row.owner_kind === "coordination_authority");
        assert.equal(goals.length, 1);
        assert.equal(goals[0].state, "readable");
        assert.equal(goals[0].facts.history_commits, 20001);
        assert.equal(goals[0].facts.cursor, "20001");
        assert.equal(audit.execution_authority_granted, false);
        assert.equal(audit.activation_eligible, false);
        assert.equal(audit.workspace.registered, false);
        await capacity.getByText("Isolated copy inspected; Goal execution remains inactive.", {exact: true}).waitFor();
        await capacity.getByText("Recorded tasks: 1 · Historical commits: 20001", {exact: true}).waitFor();
        assert.equal(await capacity.getByRole("alert").count(), 0);
        const registryAfterCapacity = JSON.parse(await readFile(join(root, "registry.json"), "utf8"));
        assert.deepEqual(registryAfterCapacity.goals.map(goal => goal.id), ["fixture"],
          "large-history inspection must not register the restored Goal");
        await page.setViewportSize({width: 390, height: 844});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
        await capacity.getByRole("status").scrollIntoViewIfNeeded();
        await page.screenshot({path: resolve(outputDir, "state-recovery-history-capacity.png"), animations: "disabled"});
        await page.setViewportSize({width: 1512, height: 982});
      }
      // Reuse this real disposable settings backend for the default/opt-out
      // journey; no live machine preferences or Goal execution are touched.
      await page.route("**/api/chat/machine-configuration**", async route => {
        const response = await fetchWorkspaceBackend(route, `http://127.0.0.1:${port}`);
        await route.fulfill({response});
      });
      async function openContextSettings() {
        await page.reload();
        const settings = page.getByRole("button", {name: "Settings", exact: true});
        if (await settings.count()) await settings.click();
        await page.locator(".personal-settings-tabs").getByRole("button", {name: /Capabilit/}).click();
        await page.getByRole("button", {name: /Progressive context/}).click();
        return page.getByRole("switch", {name: "Read context progressively", exact: true});
      }
      let contextSwitch = await openContextSettings();
      await page.screenshot({path: resolve(outputDir, "context-default-on-desktop.png"), animations: "disabled"});
      assert.equal(await contextSwitch.isChecked(), true, "Unconfigured Codex must show its effective on default");
      assert.equal(await page.locator(".personal-capability-detail [role=switch]").count(), 2);
      await page.setViewportSize({width: 390, height: 844});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
      await contextSwitch.scrollIntoViewIfNeeded();
      await page.screenshot({path: resolve(outputDir, "context-default-on-mobile.png"), animations: "disabled"});
      await page.setViewportSize({width: 1512, height: 982});
      await contextSwitch.click();
      await page.getByText("Progressive reads preference saved.", {exact: true}).waitFor();
      const storedSettings = () => readFile(join(root, "runtime/machine/configuration.json"), "utf8").then(JSON.parse);
      const deltaOnly = (await storedSettings()).namespaces.context_delivery;
      assert.deepEqual([deltaOnly.schema_version, deltaOnly.mode, deltaOnly.delta_delivery],
        ["context_delivery_machine_defaults_v1", "off", "auto"]);
      contextSwitch = await openContextSettings();
      assert.equal(await contextSwitch.isChecked(), false, "A saved off must survive reload and the new on default");
      const deltaSwitch = page.getByRole("switch", {name: "Use cross-turn delta automatically on supported hosts"});
      assert.equal(await deltaSwitch.isChecked(), true);
      await deltaSwitch.click();
      await page.getByText("Cross-turn delta preference saved.", {exact: true}).waitFor();
      assert.equal(await contextSwitch.isChecked(), false);
      const applyRoute = "**/api/chat/machine-configuration/apply";
      await page.route(applyRoute, route => route.fulfill({status: 503, contentType: "application/json", body: JSON.stringify({ok: false, error: "Fixture unavailable"})}));
      await contextSwitch.click();
      await page.locator(".personal-capability-detail").getByRole("alert").waitFor();
      assert.equal((await storedSettings()).namespaces.context_delivery.mode, "off", "Failed apply must preserve saved off");
      await page.unroute(applyRoute);
      await contextSwitch.click();
      await page.getByText("Progressive reads preference saved.", {exact: true}).waitFor();
      const afterSettings = await storedSettings();
      assert.deepEqual([afterSettings.namespaces.context_delivery.mode, afterSettings.namespaces.context_delivery.delta_delivery],
        ["on", "off"]);
      assert.equal(afterSettings.namespaces.goal_storage.new_goal_provider, "sqlite", "The opt-out/on transaction must preserve sibling settings");
      return {coverageEntries: context.coverageEntries, errors: context.errors, backend, verified: `Actual settings backend: Codex default on, saved off/reload, failed apply and explicit on; Packaged configuration recovery and full archive inspection; real ${backend.source_provider} head/history after original-source loss, no Goal registration, keyboard, corrupt-input recovery, immutable history reload and narrow viewport`};
    } finally {
      try {await context?.close();} finally {
        if (!closed) {
          server.kill("SIGTERM");
          const timer = setTimeout(() => server.kill("SIGKILL"), 5000);
          try {await closedPromise;} finally {clearTimeout(timer);}
        }
        await rm(root, {recursive: true, force: true});
      }
    }
  },
};
