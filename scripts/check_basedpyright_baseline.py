"""Fail when .basedpyright/baseline.json holds more errors than on the base branch.

basedpyright fails on any error that the baseline does not hold, but
`basedpyright --writebaseline` adds every current error to it. This check keeps
that from hiding new errors: the baseline may shrink, never grow.

Usage: check_basedpyright_baseline.py <base-ref>
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ".basedpyright/baseline.json"


def error_count(baseline_text):
    return sum(len(errors) for errors in json.loads(baseline_text)["files"].values())


def base_baseline(base, root):
    """Return the baseline text where HEAD branched from base, or None if it had none."""
    result = subprocess.run(["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True)
    if result.returncode != 0:
        raise SystemExit(f"Cannot find where HEAD branched from {base}. Fetch it, or pass another ref.")
    merge_base = result.stdout.strip()
    result = subprocess.run(["git", "show", f"{merge_base}:{BASELINE}"], cwd=root, capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


def check(base, root=ROOT):
    current = error_count((root / BASELINE).read_text())
    previous = base_baseline(base, root)
    if previous is None:
        return []
    allowed = error_count(previous)
    if current > allowed:
        return [
            f"{BASELINE} holds {current} errors, {current - allowed} more than the {allowed} on {base}. "
            "Fix the new type errors instead of writing them to the baseline."
        ]
    return []


def main(argv):
    errors = check(argv[0])
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
