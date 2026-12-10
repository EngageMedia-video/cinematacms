"""Fail when a branch edits, renames or deletes a migration that exists on its base.

A migration on the base branch may already have run in a shared database, where
an edit never takes effect. Add a new migration instead.

Usage: check_migrations_append_only.py <base-ref>
"""

import subprocess
import sys
from pathlib import PurePosixPath

ROOT = PurePosixPath(__file__).parent.parent


def changed_migrations(name_status):
    """Return the existing migrations that a `git diff --name-status` output modifies."""
    changed = []
    for line in name_status.splitlines():
        status, *paths = line.split("\t")
        path = PurePosixPath(paths[0]) if paths else None
        if (
            status[:1] in "MDR"
            and path is not None
            and path.parent.name == "migrations"
            and path.suffix == ".py"
            and path.name != "__init__.py"
        ):
            changed.append(f"{path}: {'renamed' if status[0] == 'R' else {'M': 'edited', 'D': 'deleted'}[status[0]]}")
    return changed


def main(base):
    result = subprocess.run(
        ["git", "diff", "--name-status", "--find-renames", f"{base}...HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    changed = changed_migrations(result.stdout)
    for line in changed:
        print(f"{line}. Add a new migration instead of changing one on the base branch.", file=sys.stderr)
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
