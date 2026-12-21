import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.check_basedpyright_baseline import BASELINE, check

ERROR = {"code": "reportAttributeAccessIssue", "range": {"startColumn": 1, "endColumn": 5, "lineCount": 1}}


def baseline(errors_per_file):
    return json.dumps({"files": {path: [ERROR] * count for path, count in errors_per_file.items()}})


class BasedpyrightBaselineTests(unittest.TestCase):
    def setUp(self):
        # A git hook exports GIT_DIR and GIT_INDEX_FILE, which would point these
        # git commands at the contributor's repository instead of the temporary one.
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("commit", "--quiet", "--allow-empty", "-m", "start")

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            cwd=self.root,
            check=True,
            capture_output=True,
        )

    def write_baseline(self, errors_per_file):
        path = self.root / BASELINE
        path.parent.mkdir(exist_ok=True)
        path.write_text(baseline(errors_per_file))

    def commit_baseline_on_main(self, errors_per_file):
        self.write_baseline(errors_per_file)
        self.git("add", BASELINE)
        self.git("commit", "--quiet", "-m", "baseline")
        self.git("checkout", "--quiet", "-b", "feature")

    def test_a_baseline_with_more_errors_than_the_base_fails(self):
        self.commit_baseline_on_main({"./a.py": 2, "./b.py": 1})
        self.write_baseline({"./a.py": 2, "./b.py": 1, "./c.py": 1})
        self.assertEqual(
            check("main", self.root),
            [
                f"{BASELINE} holds 4 errors, 1 more than the 3 on main. "
                "Fix the new type errors instead of writing them to the baseline."
            ],
        )

    def test_a_baseline_with_the_same_or_fewer_errors_passes(self):
        self.commit_baseline_on_main({"./a.py": 2, "./b.py": 1})
        self.write_baseline({"./a.py": 1, "./renamed.py": 2})
        self.assertEqual(check("main", self.root), [])
        self.write_baseline({"./a.py": 1})
        self.assertEqual(check("main", self.root), [])

    def test_the_comparison_uses_the_commit_the_branch_started_from(self):
        self.commit_baseline_on_main({"./a.py": 3})
        self.git("checkout", "--quiet", "main")
        self.write_baseline({"./a.py": 1})
        self.git("commit", "--quiet", "-am", "fix two errors")
        self.git("checkout", "--quiet", "feature")
        self.write_baseline({"./a.py": 3})
        self.assertEqual(check("main", self.root), [])

    def test_a_base_without_a_baseline_passes(self):
        self.git("checkout", "--quiet", "-b", "feature")
        self.write_baseline({"./a.py": 5})
        self.assertEqual(check("main", self.root), [])


if __name__ == "__main__":
    unittest.main()
