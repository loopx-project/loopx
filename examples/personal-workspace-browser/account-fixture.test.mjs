// The account inventory must remain independently testable without a dashboard build.
import assert from "node:assert/strict";
import test from "node:test";
import { withAccountFixture } from "./account-fixture.mjs";

test("status reads never rescan login holders and explicit reads recover without account effects", async () => {
  await withAccountFixture(async ({origin, control}) => {
    async function read(path) {
      const response = await fetch(origin + "/api/chat/codex-accounts" + path, {signal: AbortSignal.timeout(5000)});
      assert.equal(response.status, 200);
      return response.json();
    }
    const initial = await read("/clients");
    assert.equal(initial.ok, true);
    assert.equal(initial.complete, true);
    assert.equal(initial.clients.length, 21);
    assert.deepEqual(initial.clients.filter(c => !c.restartable).map(c => c.pid).sort(), [303, 404]);
    assert.deepEqual(initial.clients.filter(c => c.kind === "app").map(c => c.pid).sort((a, b) => a - b),
      Array.from({length: 18}, (_, i) => 1000 + i));
    assert.equal(initial.clients.find(c => c.pid === 303).manager.instance, "colima-example");
    assert.equal(initial.clients.find(c => c.pid === 202).service, "dev.example.renamed-chat-with-a-long-installed-service-label");

    for (let i = 0; i < 2; i++) assert.equal((await read("")).ok, true);
    assert.deepEqual((await control("inspect")).calls, ["clients", "status", "status"]);

    await control("unavailable");
    const failed = await read("/clients");
    assert.equal(failed.ok, false);
    assert.equal(failed.code, "ownership_unverified");
    assert.equal("clients" in failed, false);
    await control("partial");
    const partial = await read("/clients");
    assert.equal(partial.complete, false);
    assert.equal(partial.clients.length, 21);
    await control("empty");
    assert.deepEqual(await read("/clients"), {ok: true, complete: true, clients: []});
    await control("sparse");
    assert.deepEqual((await read("/clients")).clients.map(c => c.pid), [303]);
    await control("many");
    assert.deepEqual(await read("/clients"), initial);

    const final = await control("inspect");
    assert.equal(final.state_unchanged, true);
    assert.equal(final.watcher_started, false);
    assert.deepEqual(final.calls, ["clients", "status", "status", ...Array(5).fill("clients")]);
  });
});
