// Packaged App, real canonical SQLite catalog and HTTP reader; synthetic data only.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {mkdir} from "node:fs/promises";
import {resolve} from "node:path";
import {createInterface} from "node:readline";
import {testPythonCommand} from "../../../../scripts/test-python.mjs";
import {launchBrowser, loadPlaywright} from "../../../../examples/dashboard-browser-smoke-support.mjs";

const repo = resolve(import.meta.dirname, "../../../..");
const output = resolve(repo, "output/playwright/material-catalog-search");
await mkdir(output, {recursive:true});
const command = testPythonCommand(`import runpy; runpy.run_path(${JSON.stringify(resolve(repo, "examples/personal-workspace-browser/material_search_fixture.py"))}, run_name="__main__")`, {repoRoot:repo});
const child = spawn(command.command, command.args, {cwd:repo, stdio:["pipe", "pipe", "pipe"], env:{...process.env, LOOPX_USAGE_PING:"0"}});
const closed = once(child, "exit");
let diagnostics = "";
child.stderr.on("data", data => diagnostics += data);
const queued = [], waiting = [];
createInterface({input:child.stdout}).on("line", line => {
  try {
    const value = JSON.parse(line), index = waiting.findIndex(item => item.event === value.event);
    if (index < 0) queued.push(value); else waiting.splice(index,1)[0].receive(value);
  } catch { /* Startup messages are not fixture events. */ }
});
const next = event => new Promise((accept,reject) => {
  const timer = setTimeout(() => reject(Error(`${event}: ${diagnostics}`)),90000);
  const receive = value => {clearTimeout(timer); accept(value);};
  const index = queued.findIndex(item => item.event === event);
  if(index < 0) waiting.push({event,receive}); else receive(queued.splice(index,1)[0]);
});
const fixture = async action => {child.stdin.write(action+"\n"); return next(action);};
let browser, page;
try {
  const ready = await next("ready");
  browser = await launchBrowser(loadPlaywright().chromium);
  page = await browser.newPage({viewport:{width:1440,height:1000}});
  await page.addInitScript(() => {if(window === window.top) localStorage.setItem("loopx-pw-locale", "en");});
  const errors=[], posts=[];
  page.on("request", request=>{if(request.method()==="POST") posts.push({path:new URL(request.url()).pathname,body:request.postDataJSON()});});
  page.on("pageerror",error=>errors.push(error.message));
  await fixture("hold-first");
  await page.goto(`${ready.origin}/chat/`);
  await page.getByTestId("personal-brief-reviews").locator("button[data-attention-id]").first().click();
  await next("first-held");
  const initialPanel=page.getByRole("region",{name:"Review materials"});
  await initialPanel.getByRole("button",{name:/Back to|Return to/}).click();
  const firstResponse=page.waitForResponse(response=>new URL(response.url()).pathname==="/api/chat/report-reviews");
  await fixture("release"); await firstResponse;
  await initialPanel.locator(".result-catalog-row").nth(39).waitFor({timeout:5000});
  assert.equal(await initialPanel.getAttribute("aria-busy"),"false");
  assert.equal(await initialPanel.getByRole("alert").count(),0);
  const restored=await fixture("inspect");
  assert.equal(restored.catalog_reads,2,"Unloaded catalog is fetched again after leaving the reader");
  await page.goto(`${ready.origin}/chat/?goalId=research&view=files`);
  const panel=page.getByRole("region",{name:"Review materials"});
  const rows=panel.locator(".result-catalog-row");
  const search=async value=>{
    await panel.getByRole("searchbox",{name:"Material title or Agent"}).fill(value);
    await panel.getByRole("button",{name:"Search",exact:true}).click();
  };
  const settled=()=>panel.locator('[role="status"]').filter({hasText:/materials? found|No matching materials/}).waitFor();
  await rows.nth(39).waitFor();
  assert.equal(await rows.count(),40);
  assert.equal(await rows.filter({hasText:"retained edition"}).count(),0);
  if (process.env.LOOPX_MATERIAL_BEFORE === "1") {
    for (const width of [1440,390]) {
      await page.setViewportSize({width,height:width===390?844:1000});
      await page.screenshot({path:resolve(output,`before-${width}.png`)});
    }
    console.log(JSON.stringify({beforeCapture:true,canonicalRows:85}));
  } else {
  await panel.getByRole("button", {name:"More materials",exact:true}).click();
  await rows.nth(79).waitFor();
  await panel.getByRole("button", {name:"More materials",exact:true}).click();
  await rows.nth(84).waitFor();
  const loadedCatalog=await fixture("inspect");
  await rows.filter({hasText:"retained edition"}).click();
  await panel.getByRole("heading",{name:"预算 Café [v2].* — retained edition",exact:true}).waitFor();
  await panel.getByRole("button",{name:/Back to|Return to/}).click();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await rows.count(),85,"Returning preserves all already loaded catalog pages");
  assert.equal((await fixture("inspect")).catalog_reads,loadedCatalog.catalog_reads,"Loaded catalog is not fetched again");
  assert.equal(await rows.last().evaluate(node=>node===document.activeElement),true);
  await panel.getByRole("searchbox").fill("🧪".repeat(201));
  assert.equal(await panel.getByRole("button",{name:"Search",exact:true}).isDisabled(),true);
  await panel.getByRole("alert").filter({hasText:"Enter at most 200 characters."}).waitFor();
  for (const width of [1440,390]) {
    await page.setViewportSize({width,height:width===390?844:1000});
    await search("CAFE\u0301"); await settled();
    assert.equal(await rows.count(),1);
    await rows.first().click();
    await panel.getByRole("heading",{name:"预算 Café [v2].* — retained edition",exact:true}).waitFor();
    await panel.getByRole("button",{name:/Back to|Return to/}).click();
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    await page.waitForFunction(()=>document.querySelector('.goal-report-reviews')?.getAttribute('aria-busy') === 'false');
    await settled(); await rows.first().waitFor();
    assert.equal(await rows.first().evaluate(node=>node===document.activeElement),true);
    assert.equal(await panel.getByRole("searchbox").inputValue(),"CAFE\u0301");
    await page.screenshot({path:resolve(output,`search-${width}.png`)});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await search("missing-edition"); await settled();
    assert.equal(await rows.count(),0);
    await panel.getByRole("button",{name:"Clear",exact:true}).click();
    await rows.nth(39).waitFor();
  }
  await fixture("hold"); await search("Weekly"); await next("held");
  await search("peer"); await settled(); assert.equal(await rows.count(),1);
  const late=page.waitForResponse(response=>new URL(response.url()).searchParams.get("query")==="Weekly");
  await fixture("release"); await late;
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await rows.count(),1); assert.match(await rows.first().innerText(),/retained edition/);
  await fixture("fail"); await search("budget");
  await panel.getByRole("alert").waitFor(); assert.equal(await rows.count(),0);
  assert.equal(await panel.getByText(/No matching materials/).count(),0);
  await fixture("recover"); await search("peer"); await settled(); assert.equal(await rows.count(),1);
  await fixture("migration"); await search("peer");
  await panel.getByRole("alert").filter({hasText:/authority migration/}).waitFor();
  assert.equal(await panel.getByText(/No matching materials/).count(),0);
  await panel.getByRole("button",{name:"Clear",exact:true}).click();
  await panel.getByRole("alert").filter({hasText:/authority migration/}).waitFor();
  await fixture("recover");
  await panel.getByRole("button",{name:"Refresh",exact:true}).click(); await rows.nth(39).waitFor();
  await search("peer"); await settled();
  await page.setViewportSize({width:1440,height:1000});
  await fixture("hold"); await search("Weekly"); await next("held");
  await page.locator('[data-reorder-goal="other"] .personal-goal-link').click();
  await fixture("release");
  await page.locator('[data-reorder-goal="research"] .personal-goal-link').click();
  await page.getByRole("button",{name:/Materials|Files/,exact:true}).click();
  await rows.nth(39).waitFor();
  assert.equal(await panel.getByRole("searchbox").inputValue(),"");
  const after=await fixture("inspect");
  assert.equal(after.unchanged,true);
  assert.deepEqual(after.posts, posts.map(request=>request.path));
  for (const request of posts) {
    assert.equal(request.path,"/api/chat/content-media");
    assert.deepEqual(request.body,{goal_id:"research",action:"list"});
  }
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({ok:true,firstPageReturnRecovery:true,loadedCatalogNotReloaded:true,canonicalRows:85,fullInventorySearch:true,literalUnicode:true,
    exactEdition:true,emptyRecovery:true,lateQueryIgnored:true,goalSwitch:true,sourceRecovery:true,canonicalStateUnchanged:true}));
  }
} catch(error) {
  console.error(diagnostics);
  if(page) {await page.screenshot({path:resolve(output,"failure.png")}); console.error((await page.locator("body").innerText()).slice(0,3500));}
  throw error;
} finally {
  child.stdin.write("release\nstop\n");
  await browser?.close();
  const [code]=await closed;
  assert.equal(code,0,diagnostics);
}
