const { parentPort } = require("node:worker_threads");
const { encode, setMergeCacheSize } = require("./meter_assets/cjs/encoding/o200k_base.js");

// Retain the vocabulary between requests without caching user-provided text.
setMergeCacheSize(0);
const ordinaryTokens = { allowedSpecial: new Set(), disallowedSpecial: new Set() };
parentPort.on("message", (text) => {
  parentPort.postMessage({ count: encode(text, ordinaryTokens).length });
});
