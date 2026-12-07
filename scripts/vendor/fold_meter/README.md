# Offline fold meter sources

The runtime uses a subset of gpt-tokenizer 4.1.2 from the [npm release archive](https://registry.npmjs.org/gpt-tokenizer/-/gpt-tokenizer-4.1.2.tgz). The verifier pins the archive SHA-512, checks the inventory, and compares every file byte for byte. The subset includes the upstream MIT license and the Unicode License V3 for the generated Unicode tables.

From the repository root, run `python3 scripts/vendor/fold_meter/verify_vendor.py <archive.tgz> loopx/control_plane/meter_assets`. To populate an absent directory from the same verified archive, run `python3 scripts/vendor/fold_meter/prepare_assets.py <archive.tgz> .`.

Git preserves the archive bytes in every checkout. The upstream rank table ends
with a blank line, so only its end-of-file blank-line check is disabled.
