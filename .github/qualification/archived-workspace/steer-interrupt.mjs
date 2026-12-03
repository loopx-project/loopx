import assert from "node:assert/strict";
import {access, writeFile, readFile} from "node:fs/promises";
import {setTimeout as delay} from "node:timers/promises";
import {chromium} from "playwright";

const [origin, goal, agent, sid, outputDir, initial, correction] = process.argv.slice(2);
const route = "/api/chat/sessions/" + sid;
const destination = origin + "/chat/?" + new URLSearchParams({
  goalId: goal, view:"conversation", workAgent:agent, statusUrl:"/status.json"
});
const browser = await chromium.launch({headless:true, executablePath:process.env.R2_CHROMIUM_PATH,
  args:["--disable-background-networking", "--no-first-run"]});
const context = await browser.newContext({locale:"zh-CN", viewport:{width:1400,height:900}});
await context.route("**/*", route => new URL(route.request().url()).origin === origin
  ? route.continue() : route.abort());
const page = await context.newPage();
page.setDefaultTimeout(25_000);
const observed = {ok:false, page_errors:[]};
page.on("pageerror", error => observed.page_errors.push(error.message));

function post(path) {
  const pending = page.waitForResponse(response => response.request().method() === "POST"
    && new URL(response.url()).pathname === path, {timeout:30_000});
  pending.catch(() => {});
  return pending;
}
async function waitForTestEvent(name) {
  const expires = Date.now() + 30_000;
  while (Date.now() < expires) {
    try {
      await access(outputDir + "/" + name);
      return;
    } catch {}
    await delay(35);
  }
  throw new Error("Missing native observation " + name);
}
try {
  await page.goto(destination, {waitUntil:"domcontentloaded"});
  const composer = page.getByRole("textbox", {name:"向 LoopX 发送消息",exact:true});
  await composer.waitFor();
  const chooser = page.getByRole("combobox", {name:"工作会话",exact:true});
  if (await chooser.count()) await chooser.selectOption("managed:" + sid);
  await composer.fill(initial);
  const accepted = post(route + "/turns");
  await page.getByRole("button", {name:"发送",exact:true}).click();
  const response = await accepted;
  assert.equal(response.status(), 202);
  observed.initial = await response.json();
  assert.equal(observed.initial.session_id, sid);
  const turnRoute = route + "/turns/" + observed.initial.turn_id;
  const interrupt = page.getByRole("button", {name:"中断本轮",exact:true});
  await interrupt.waitFor();
  await waitForTestEvent("native-running.json");
  const steered = post(turnRoute + "/steer");
  await composer.fill(correction);
  await composer.press("Meta+Enter");
  const steeringResponse = await steered;
  assert.equal(steeringResponse.status(), 200, await steeringResponse.text());
  observed.correction = await steeringResponse.json();
  assert.equal(observed.correction.turn_id, observed.initial.turn_id);
  await waitForTestEvent("model-observed-steer.json");
  observed.native_model = JSON.parse(await readFile(outputDir + "/model-observed-steer.json", "utf-8"));
  assert.equal(observed.native_model.upper_bound, 5);
  const stopped = post(turnRoute + "/interrupt");
  await interrupt.click();
  const stopResponse = await stopped;
  assert.equal(stopResponse.status(), 200, await stopResponse.text());
  observed.interruption = await stopResponse.json();
  assert.equal(observed.interruption.status, "interrupted");
  await page.reload({waitUntil:"domcontentloaded"});
  await page.getByText(correction, {exact:true}).waitFor();
  observed.correction_visible_after_reload = true;
  observed.ok = true;
} catch (error) {
  observed.error = String(error);
  observed.body = (await page.locator("body").innerText({timeout:1400}).catch(() => "")).slice(-3000);
  throw error;
} finally {
  await writeFile(outputDir + "/browser-steer.json", JSON.stringify(observed,null,2) + "\n");
  await browser.close();
}
