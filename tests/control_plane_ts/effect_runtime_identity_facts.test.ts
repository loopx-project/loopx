/** The Windows helper receipt contract: fixed-width hex in, BigInt identity
 * out, compared at the same caliber as libuv's bigint handle stat. */
import assert from "node:assert/strict";
import {test} from "node:test";
import {
  parseWindowsSnapshotIdentity, verifyWindowsSnapshotHandleIdentity,
} from "../../loopx/control_plane/effect_runtime_snapshot.ts";

// A legal wide low-64 NTFS file reference just above the 2^53 exact-Number
// boundary: sequence bits push real IDs past it, so every identity hop is
// exercised at full width.
const WIDE_LEGAL_FILE_INDEX = 0x0020000000000001n;

test("helper identity facts decode losslessly and compare at handle caliber", () => {
  const identity = parseWindowsSnapshotIdentity(JSON.stringify({
    volume_serial_number: "1a2b3c4d",
    file_index: "0020000000000001",
    file_index_high: "0000000000000000",
  }));
  assert.equal(identity.volumeSerialNumber, 0x1a2b3c4dn);
  assert.equal(identity.fileIndex, WIDE_LEGAL_FILE_INDEX);
  assert.equal(identity.fileIndexHigh, 0n);
  // The matching wide handle opens: equal when every half matches.
  verifyWindowsSnapshotHandleIdentity(identity, {
    isFile: () => true,
    dev: 0x1a2b3c4dn,
    ino: WIDE_LEGAL_FILE_INDEX,
  });
  // The same receipt against this host's ordinary small identity mismatches
  // instead of decoding wrongly.
  assert.throws(() => verifyWindowsSnapshotHandleIdentity(identity, {
    isFile: () => true,
    dev: 0x1a2b3c4dn,
    ino: 0x1234n,
  }), /invalid private snapshot file/);
  // A nonzero high half is unobservable by the 64-bit handle stat and must
  // fail closed instead of silently comparing the low half.
  const wide128 = parseWindowsSnapshotIdentity(JSON.stringify({
    volume_serial_number: "1a2b3c4d",
    file_index: "0020000000000001",
    file_index_high: "0000000000000001",
  }));
  assert.throws(() => verifyWindowsSnapshotHandleIdentity(wide128, {
    isFile: () => true,
    dev: 0x1a2b3c4dn,
    ino: WIDE_LEGAL_FILE_INDEX,
  }), /exceeds the observable handle width/);
});

test("helper identity facts decode-refuse malformed forms before any comparison", () => {
  const facts = (value: string): string => JSON.stringify({
    volume_serial_number: "1a2b3c4d",
    file_index: "0000000000001234",
    file_index_high: "0000000000000000",
    ...JSON.parse(value),
  });
  assert.throws(() => parseWindowsSnapshotIdentity("{not-json"),
    /private snapshot helper facts are not JSON/);
  assert.throws(() => parseWindowsSnapshotIdentity("[1]"),
    /private snapshot helper facts are invalid/);
  for (const bad of [
    facts('{"file_index": 8192}'),                    // Numbers are never identities.
    facts('{"file_index": "1234"}'),                  // Wrong width.
    facts('{"file_index": "002000000000000g"}'),      // Not hex.
    facts('{"file_index": "0020000000000001ff"}'),    // Over-width.
    facts('{"file_index": null}'),
    facts('{"volume_serial_number": "1a2b3c4"}'),     // Volume serial width.
    facts('{"file_index_high": ""}'),
  ]) {
    assert.throws(() => parseWindowsSnapshotIdentity(bad),
      /private snapshot helper facts are invalid/);
  }
});
