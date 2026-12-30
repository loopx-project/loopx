import assert from "node:assert/strict";
import {test} from "node:test";
import {fixtureHosted, selectScenarioShard} from "./shard.mjs";
import {requireBackendReadback, scenarioCatalog} from "../personal-workspace-browser-smoke.mjs";
import {fetchWorkspaceBackend} from "./scenario-context.mjs";
test("shards cover each current and newly appended scenario exactly once", () => {
  for (const length of [49, 50, 51]) {
    const catalog = Array.from({length}, (_, id) => ({id}));
    assert.equal(selectScenarioShard(catalog), catalog);
    const shards = [1,2,3].map(index => selectScenarioShard(catalog, `${index}/3`));
    const ids = shards.flat().map(row => row.id);
    assert.equal(new Set(ids).size, length);
    assert.deepEqual(ids.sort((a,b) => a-b), catalog.map(row => row.id));
  }
});
test("invalid partitions fail before running a partial acceptance", () => {
  for (const shard of ["", "0/3", "4/3", "1/0", "1/4", "1/NaN", "1/2/3"]) {
    assert.throws(() => selectScenarioShard([1,2,3], shard));
  }
});

test("only the paired bundle omits journeys that serve their own compiled pages", () => {
  // Independent inventory of journeys verified against their own HTTP servers.
  const once = new Set([
    "research-real-benchmark", "research-source-recovery", "research-measurements",
    "research-tool-context", "research-turn-costs", "research-native-reading",
    "research-finding-reader", "research-route-reading", "research-display-language",
    "managed-agent-sessions",
  ]);
  const catalog = [...scenarioCatalog, {id: "new-journey"}];
  const omitted = [];
  for (const index of [1, 2, 3]) {
    const shard = `${index}/3`;
    const full = catalog.filter((_, offset) => offset % 3 === index - 1);
    assert.deepEqual(selectScenarioShard(catalog, shard), full, "Dashboard and release keep every journey");
    const paired = selectScenarioShard(catalog, shard, {pairedBundle: true});
    assert.deepEqual(paired, full.filter(row => !once.has(row.id)));
    omitted.push(...full.filter(row => !paired.includes(row)).map(row => row.id));
  }
  assert.deepEqual(omitted.sort(), [...once].sort());
});

test("a fixture-hosted journey cannot silently start depending on the lane URL", async () => {
  const scenario = fixtureHosted({id: "fixture", requiresBackendReadback: true, async run({url}) { return url; }});
  await assert.rejects(scenario.run({browser: {}, url: "http://localhost/"}), /fixture.*URL/);
  assert.throws(() => requireBackendReadback(scenario, {}), /Required backend readback/);
});

test("a required backend journey cannot qualify from an early return", () => {
  const required = scenarioCatalog.find(scenario => scenario.id === "research-display-language");
  assert.ok(required);
  for (const result of [{coverageEntries: []}, {backendReadbackVerified: false}]) {
    assert.throws(() => requireBackendReadback(required, result), /Required backend readback did not execute/);
  }
  assert.doesNotThrow(() => requireBackendReadback(required, {backendReadbackVerified: true}));
  assert.doesNotThrow(() => requireBackendReadback({id: "ordinary-fixture"}, {coverageEntries: []}));
});

function proxyFixture(method, failures) {
  const calls = [];
  const response = {ok: true};
  return {calls, response, route: {
    request: () => ({method: () => method, url: () => "http://127.0.0.1:5196/api/chat/sessions?goal_id=fixture",
      headers: () => ({host: "127.0.0.1:5196", origin: "http://127.0.0.1:5196"})}),
    fetch: async options => {
      calls.push(options);
      if (failures.length) throw failures.shift();
      return response;
    },
  }};
}

test("native socket failures retain bounded GET and HEAD recovery", async () => {
  for (const method of ["GET", "HEAD"]) {
    for (const code of ["ECONNRESET", "ECONNREFUSED", "EPIPE"]) {
      const fixture = proxyFixture(method, [Object.assign(new Error("native socket failure"), {code})]);
      assert.equal(await fetchWorkspaceBackend(fixture.route, "http://127.0.0.1:9123"), fixture.response);
      assert.equal(fixture.calls.length, 2);
      assert.deepEqual(fixture.calls[0], fixture.calls[1]);
      assert.equal(fixture.calls[0].url, "http://127.0.0.1:9123/api/chat/sessions?goal_id=fixture");
      assert.equal(fixture.calls[0].headers.origin, "http://127.0.0.1:9123");
    }
  }
  const fixture = proxyFixture("GET", [new Error("route.fetch: write EPIPE\nCall log:\nrequest")]);
  assert.equal(await fetchWorkspaceBackend(fixture.route, "http://127.0.0.1:9123"), fixture.response);
  assert.equal(fixture.calls.length, 2);
});

test("persistent socket failure cannot exceed the existing three attempts", async () => {
  const errors = Array.from({length: 3}, () => Object.assign(new Error("socket failure"), {code: "EPIPE"}));
  const last = errors[2];
  const fixture = proxyFixture("GET", errors);
  await assert.rejects(fetchWorkspaceBackend(fixture.route, "http://127.0.0.1:9123"), error => error === last);
  assert.equal(fixture.calls.length, 3);
});

test("write requests and arbitrary diagnostic prose never authorize a retry", async () => {
  for (const method of ["POST", "PUT", "PATCH", "DELETE"]) {
    const error = Object.assign(new Error("socket failure"), {code: "EPIPE"});
    const fixture = proxyFixture(method, [error]);
    await assert.rejects(fetchWorkspaceBackend(fixture.route, "http://127.0.0.1:9123"), observed => observed === error);
    assert.equal(fixture.calls.length, 1);
  }
  const error = new Error("Backend result mentioned EPIPE; this is not a socket signature");
  const fixture = proxyFixture("GET", [error]);
  await assert.rejects(fetchWorkspaceBackend(fixture.route, "http://127.0.0.1:9123"), observed => observed === error);
  assert.equal(fixture.calls.length, 1);
});

test("shared fixture checks run once while both selected builds keep their acceptance", async () => {
  const mixed = scenarioCatalog.filter(row => row.runFixture);
  assert.deepEqual(mixed.map(row => row.id).sort(), [
    "attached-host-follow-up", "navigation-sorting", "research-history",
  ]);
  const browser = {};
  for (const journey of mixed) {
    for (const mode of [
      {url: "http://localhost/", collectCoverage: true, pairedBundle: false},
      {url: "http://localhost/chat/", collectCoverage: false, pairedBundle: true},
      {url: "http://localhost/chat/", collectCoverage: false}, // standalone or release
    ]) {
      const visits = [];
      const coverageEntries = [journey.id];
      const scenario = {
        ...journey,
        async runFixture(actual) {
          assert.equal(actual, browser);
          visits.push("fixture");
          return "checked fixture";
        },
        async runWorkspace(actual) {
          assert.deepEqual(actual, {browser, url: mode.url, collectCoverage: mode.collectCoverage});
          visits.push("workspace");
          return {coverageEntries, note: "checked app"};
        },
      };
      const result = await scenario.run({browser, ...mode});
      assert.deepEqual(visits, mode.pairedBundle ? ["workspace"] : ["fixture", "workspace"]);
      assert.equal(result.coverageEntries, coverageEntries);
      assert.equal(result.note, mode.pairedBundle ? "checked app" : "checked fixture checked app");
    }
  }
});

test("failure in either required part of a mixed journey rejects acceptance", async () => {
  const scenario = {
    ...scenarioCatalog.find(row => row.id === "navigation-sorting"),
    async runFixture() { throw new Error("fixture failed"); },
    async runWorkspace() { throw new Error("workspace failed"); },
  };
  await assert.rejects(scenario.run({}), /fixture failed/);
  await assert.rejects(scenario.run({pairedBundle: true}), /workspace failed/);
});
