import json
import tempfile
import unittest
from pathlib import Path

from scripts.check_ruff_ratchet import CONFIG, compare, current_counts, pruned


class RuffRatchetTests(unittest.TestCase):
    def test_counts_within_the_baseline_pass(self):
        self.assertEqual(compare({"a.py": {"E722": 2}}, {("a.py", "E722"): 2}), [])

    def test_a_new_violation_fails(self):
        errors = compare({"a.py": {"E722": 1}}, {("a.py", "E722"): 2, ("b.py", "DTZ005"): 1})
        self.assertEqual(
            errors,
            [
                "a.py: E722 has 2 violations, the baseline allows 1",
                "b.py: DTZ005 has 1 violations, the baseline allows 0",
            ],
        )

    def test_a_fixed_violation_must_be_pruned(self):
        self.assertEqual(
            compare({"a.py": {"E722": 2}}, {("a.py", "E722"): 1}),
            ["a.py: E722 is below its baseline of 2; run with --prune"],
        )

    def test_prune_lowers_counts_and_drops_fixed_entries(self):
        baseline = {"a.py": {"E722": 2, "T201": 1}, "b.py": {"G004": 3}}
        counts = {("a.py", "E722"): 1, ("b.py", "G004"): 4}
        self.assertEqual(pruned(baseline, counts), {"a.py": {"E722": 1}, "b.py": {"G004": 3}})

    def test_a_new_raise_without_from_inside_except_fails(self):
        rules = json.loads(CONFIG.read_text())["rules"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "new.py").write_text("try:\n    pass\nexcept KeyError:\n    raise ValueError('missing')\n")
            errors = compare({}, current_counts(rules, root))
        self.assertEqual(errors, ["new.py: B904 has 1 violations, the baseline allows 0"])


if __name__ == "__main__":
    unittest.main()
