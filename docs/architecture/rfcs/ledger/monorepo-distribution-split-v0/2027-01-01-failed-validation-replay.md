# Failed validation across Core and Standard

[Distribution split](../../monorepo-distribution-split-v0.md), R1/M3, base `5c4007f48b`.

An installed Core host reported completion with an incorrect final square.
Independent validation failed. After replacing the file with the correct values,
a separate Standard installation resumed the same Turn without a host adapter.
Both File and SQLite replayed the original failure. The Todo remained open, the
host ran once in total and no quota slot was spent.

With matching 2.4.10 wheels staged for offline installation, set
`LOOPX_STANDARD_TEST_WHEELHOUSE` and run
`python -m pytest -q tests/test_core_standard_distribution.py`.
All nine cases passed on macOS arm64 with Python 3.12.16 and Node 24.24.0.
This adds a negative control to the existing confirmed recovery cases.
It does not qualify a public release, a fresh repair Turn or native host recovery.
No runtime or stored format changed.
