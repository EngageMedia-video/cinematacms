"""Fail on new violations of Ruff rules that the codebase does not meet yet.

config/ruff-ratchet.json lists the rules and how many violations each file had
when the rule was adopted. A file may not gain violations, and a fixed one must
be removed from the baseline with --prune, so the baseline only shrinks.
"""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "ruff-ratchet.json"


def current_counts(rules, root=ROOT):
    result = subprocess.run(
        ["ruff", "check", ".", "--select", ",".join(rules), "--output-format", "json", "--exit-zero", "--no-cache"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    counts = Counter()
    for violation in json.loads(result.stdout):
        path = Path(violation["filename"]).resolve().relative_to(root).as_posix()
        counts[(path, violation["code"])] += 1
    return counts


def count_errors(baseline):
    """A count below one, or one that is not an int (json reads true as a bool), would hide violations."""
    return [
        f"{path}: {code} has the count {count!r}; a baseline count is a positive integer"
        for path, codes in sorted(baseline.items())
        for code, count in sorted(codes.items())
        if type(count) is not int or count < 1
    ]


def compare(baseline, counts):
    errors = []
    for (path, code), count in sorted(counts.items()):
        allowed = baseline.get(path, {}).get(code, 0)
        if count > allowed:
            errors.append(f"{path}: {code} has {count} violations, the baseline allows {allowed}")
    for path, codes in sorted(baseline.items()):
        for code, allowed in sorted(codes.items()):
            if counts.get((path, code), 0) < allowed:
                errors.append(f"{path}: {code} is below its baseline of {allowed}; run with --prune")
    return errors


def pruned(baseline, counts):
    result = {}
    for path, codes in baseline.items():
        kept = {code: min(allowed, counts.get((path, code), 0)) for code, allowed in codes.items()}
        kept = {code: count for code, count in kept.items() if count}
        if kept:
            result[path] = kept
    return result


def main(argv):
    config = json.loads(CONFIG.read_text())
    errors = count_errors(config["baseline"])
    if errors:
        for error in errors:
            print(error)
        return 1
    counts = current_counts(config["rules"])
    if "--prune" in argv:
        config["baseline"] = pruned(config["baseline"], counts)
        CONFIG.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n")
    errors = compare(config["baseline"], counts)
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
