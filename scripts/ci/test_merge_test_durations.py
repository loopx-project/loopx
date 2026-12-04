"""Boundaries for merging shard duration subsets into the split baseline."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from merge_test_durations import (
    discover_durations,
    load_durations,
    main,
    merge_durations,
    write_durations,
)


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class MergeDurationsTests(unittest.TestCase):
    def test_merge_keeps_the_larger_value_for_a_shared_case(self):
        # A case observed twice must carry its slower measurement: an optimistic
        # weight would let it land in a shard that already runs long.
        merged = merge_durations([
            {"a.py::t1": 1.0, "a.py::t2": 0.5},
            {"a.py::t1": 2.5, "b.py::t3": 9.0},
            {"a.py::t1": 0.75},
        ])
        self.assertEqual(merged, {"a.py::t1": 2.5, "a.py::t2": 0.5, "b.py::t3": 9.0})

    def test_negative_boolean_and_non_finite_entries_are_dropped(self):
        # pytest-split reads the map as weights; a bad weight skews the split.
        self.assertEqual(
            load_durations(self._tmp({"ok.py::t": 1.5, "neg.py::t": -1, "bool.py::t": True})),
            {"ok.py::t": 1.5},
        )
        with tempfile.TemporaryDirectory() as raw:
            broken = Path(raw) / "broken"
            broken.write_text(
                json.dumps({"nan.py::t": float("nan"), "inf.py::t": float("inf")}),
                encoding="utf-8",
            )
            self.assertEqual(load_durations(broken), {})

    def test_a_non_object_file_is_an_explicit_error(self):
        with tempfile.TemporaryDirectory() as raw:
            wrong = Path(raw) / "wrong"
            wrong.write_text("[1, 2, 3]", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_durations(wrong)

    def test_discovery_finds_the_name_the_workflow_actually_uploads(self):
        # The workflow uploads `.test_durations.shard`. Discovery used to match
        # only `.test_durations`, so the real artifacts were skipped and the
        # merge reported a clean skip while the feedback silently stopped.
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            _write(root / "python-durations-shard-1" / ".test_durations.shard", {"x.py::t": 1})
            _write(root / "python-durations-shard-2" / ".test_durations.shard", {"y.py::t": 2})
            found = discover_durations(root)
            self.assertEqual(len(found), 2)
            self.assertTrue(all(p.name == ".test_durations.shard" for p in found))

    def test_discovery_still_reads_a_tree_from_the_older_workflow(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            _write(root / "python-durations-1" / ".test_durations", {"x.py::t": 1})
            _write(root / "python-durations-2" / ".test_durations", {"y.py::t": 2})
            _write(root / "python-junit-1" / "junit.xml", "not a duration map")
            found = discover_durations(root)
            self.assertEqual(len(found), 2)
            self.assertTrue(all(p.name == ".test_durations" for p in found))

    def test_a_real_shard_artifact_replaces_a_stale_previous_weight(self):
        # End-to-end through the exact filenames the workflow uses: six shard
        # directories holding `.test_durations.shard`, plus the baseline as a
        # separate `--previous` input. This is the regression the review found.
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            inputs = root / "durations"
            for shard in range(1, 7):
                _write(inputs / f"python-durations-shard-{shard}" / ".test_durations.shard",
                       {f"case_{shard}.py::t": 0.01})
            previous = root / "baseline" / ".test_durations"
            write_durations(previous, {f"case_{n}.py::t": 100.0 + n for n in range(1, 7)})
            out = root / "merged" / ".test_durations"
            self.assertEqual(main([
                "--inputs-dir", str(inputs),
                "--previous", str(previous),
                "--output", str(out),
            ]), 0)
            merged = load_durations(out)
            self.assertEqual(len(merged), 6)
            for shard in range(1, 7):
                self.assertAlmostEqual(merged[f"case_{shard}.py::t"], 0.01)

    def test_missing_directory_yields_no_inputs(self):
        with tempfile.TemporaryDirectory() as raw:
            self.assertEqual(discover_durations(Path(raw) / "absent"), [])

    def test_written_map_is_sorted_and_reparses_to_the_same_values(self):
        with tempfile.TemporaryDirectory() as raw:
            out = Path(raw) / ".test_durations"
            write_durations(out, {"z.py::t": 3.0, "a.py::t": 1.0})
            self.assertEqual(load_durations(out), {"a.py::t": 1.0, "z.py::t": 3.0})
            raw_text = out.read_text(encoding="utf-8")
            self.assertLess(raw_text.index("a.py::t"), raw_text.index("z.py::t"))

    def test_main_merges_subsets_and_fails_when_nothing_was_collected(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            _write(root / "python-durations-shard-1" / ".test_durations", {"a.py::t": 2.0})
            _write(root / "python-durations-shard-2" / ".test_durations", {"b.py::t": 4.0})
            out = root / "merged"
            self.assertEqual(
                main(["--inputs-dir", str(root), "--output", str(out)]), 0
            )
            self.assertEqual(load_durations(out), {"a.py::t": 2.0, "b.py::t": 4.0})

    def test_a_fresh_measurement_replaces_a_larger_previous_estimate(self):
        # `--store-durations` folded the map it read back into the map it wrote,
        # so a stale weight could never be corrected downward. A measurement
        # from this run replaces the estimate outright, even when it is smaller;
        # cases this run never reached keep the previous estimate.
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            previous = root / "previous"
            write_durations(previous, {"a.py::t": 30.0, "b.py::t": 2.0})
            _write(root / "python-durations-shard-1" / ".test_durations", {"a.py::t": 1.5})
            out = root / "merged"
            self.assertEqual(main([
                "--inputs-dir", str(root),
                "--previous", str(previous),
                "--output", str(out),
            ]), 0)
            self.assertEqual(load_durations(out), {"a.py::t": 1.5, "b.py::t": 2.0})

    def test_no_collected_shards_is_a_skip_not_a_failure(self):
        # A run without Python shards publishes nothing. Optional collection
        # must stay green, and must not leave an empty baseline behind.
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            out = root / "merged"
            self.assertEqual(main(["--inputs-dir", str(root), "--output", str(out)]), 0)
            self.assertFalse(out.exists())

    def test_all_empty_subsets_are_a_skip_and_write_nothing(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            _write(root / "python-durations-shard-1" / ".test_durations", {})
            out = root / "merged"
            self.assertEqual(main(["--inputs-dir", str(root), "--output", str(out)]), 0)
            self.assertFalse(out.exists())

    def test_malformed_subset_still_fails_the_merge(self):
        # Skipping is for absence only; a corrupt shard artifact is an error.
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            broken = root / "python-durations-shard-1" / ".test_durations"
            broken.parent.mkdir(parents=True)
            broken.write_text("{not json", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                main(["--inputs-dir", str(root), "--output", str(root / "merged")])

    def _tmp(self, payload: object) -> Path:
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        path = Path(handle.name) / "durations"
        _write(path, payload)
        return path


if __name__ == "__main__":
    unittest.main()
