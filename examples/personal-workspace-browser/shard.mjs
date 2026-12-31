// These journeys open their own compiled app. They take only the browser,
// independent of the runner's URL and its Vite source coverage collector.
export function fixtureHosted(scenario) {
  return {
    ...scenario,
    fixtureHosted: true,
    run({browser}) {
      return scenario.run({
        browser,
        get url() {
          throw new Error(`${scenario.id} needs the workspace URL and must run in both lanes`);
        },
      });
    },
  };
}

// A mixed journey still exercises the selected build in both jobs. Its
// self-hosted part can only use the browser, never the runner URL or collector.
export async function runWithSharedFixture({browser, collectCoverage, url, pairedBundle = false}) {
  const note = pairedBundle ? undefined : await this.runFixture(browser);
  const result = await this.runWorkspace({browser, collectCoverage, url});
  return note ? {...result, note: `${note} ${result.note}`} : result;
}

// Partition first so the remaining journeys never move between shards.
export function selectScenarioShard(catalog, shard, {pairedBundle = false} = {}) {
  if (shard === undefined) return catalog;
  const match = /^([1-9][0-9]*)\/([1-9][0-9]*)$/.exec(shard);
  if (!match) throw new Error("Workspace shard must be index/count with positive integers");
  const [index, count] = match.slice(1).map(Number);
  if (!Number.isSafeInteger(count) || index > count || count > catalog.length) {
    throw new Error("Workspace shard is outside the scenario catalog");
  }
  return catalog.filter((scenario, offset) =>
    offset % count === index - 1 && !(pairedBundle && scenario.fixtureHosted));
}
