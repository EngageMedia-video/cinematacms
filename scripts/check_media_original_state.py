#!/usr/bin/env python3
"""Fail when Python code tracks Media's stored values through name-mangled attributes.

Media.save() compares some columns with their stored values. It reads them
through Media._original() and records them through Media.mark_as_stored().
A private `__original_<field>` attribute bypasses both: Python prefixes it with
the class name, so code outside the class has to spell that mangled name, and
a typo or a missed write fails silently (#1352). This check reports, in any
tracked Python file:

- an attribute, name or string that contains the mangled prefix;
- inside `class Media`, an attribute or name that Python mangles to it,
  such as `self.__original_state`.

Usage:
    uv run python scripts/check_media_original_state.py
"""

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Built in two parts, so this file does not contain the name it forbids.
MANGLED_PREFIX = "_Media" + "__original_"
FIX = "use Media._original() and Media.mark_as_stored()"


def _mangled(name, class_name):
    """Return the name Python gives `name` inside `class_name`."""
    if class_name and name.startswith("__") and not name.endswith("__"):
        return f"_{class_name.lstrip('_')}{name}"
    return name


def _names(node):
    if isinstance(node, ast.Attribute):
        yield node.attr
    elif isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value


def violations(source, path="<source>"):
    """Return (path, line, message) for each use of the mangled prefix in `source`."""
    found = []

    def visit(node, class_name):
        for name in _names(node):
            if MANGLED_PREFIX in _mangled(name, class_name):
                found.append((path, node.lineno, f"{name!r} is Media's mangled private state; {FIX}"))
        for child in ast.iter_child_nodes(node):
            visit(child, node.name if isinstance(node, ast.ClassDef) else class_name)

    visit(ast.parse(source, filename=path), None)
    return found


def tracked_python_files():
    output = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted({path for path in output.split("\0") if path and (ROOT / path).is_file()})


def main():
    found = []
    for path in tracked_python_files():
        found.extend(violations((ROOT / path).read_text(encoding="utf-8"), path))
    for path, line, message in found:
        print(f"{path}:{line}: {message}")
    if found:
        print(f"\n{len(found)} use(s) of {MANGLED_PREFIX}*.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
