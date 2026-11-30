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

    def test_discovery_finds_each_shard_subset_under_an_artifact_tree(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            _write(root / "python-durations-1" / ".test_durations", {"x.py::t": 1})
            _write(root / "python-durations-2" / ".test_durations", {"y.py::t": 2})
            _write(root / "python-junit-1" / "junit.xml", "not a duration map")
            found = discover_durations(root)
            self.assertEqual(len(found), 2)
            self.assertTrue(all(p.name == ".test_durations" for p in found))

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
            _write(root / "python-durations-1" / ".test_durations", {"a.py::t": 2.0})
            _write(root / "python-durations-2" / ".test_durations", {"b.py::t": 4.0})
            out = root / "merged"
            self.assertEqual(
                main(["--inputs-dir", str(root), "--output", str(out)]), 0
            )
            self.assertEqual(load_durations(out), {"a.py::t": 2.0, "b.py::t": 4.0})
        with tempfile.TemporaryDirectory() as raw:
            empty = Path(raw)
            self.assertEqual(
                main(["--inputs-dir", str(empty), "--output", str(empty / "merged")]), 1
            )

    def test_main_rejects_inputs_that_are_all_empty(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            _write(root / "python-durations-1" / ".test_durations", {})
            self.assertEqual(
                main(["--inputs-dir", str(root), "--output", str(root / "merged")]), 1
            )

    def _tmp(self, payload: object) -> Path:
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        path = Path(handle.name) / "durations"
        _write(path, payload)
        return path


if __name__ == "__main__":
    unittest.main()
