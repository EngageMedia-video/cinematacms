#!/usr/bin/env python3
"""Fail when code outside files/media_operations.py changes Media visibility, review or encoding.

ADR 0002: `state`, `is_reviewed` and `encoding_status` change only through the
domain operations in `files/media_operations.py`, which take the Actor and
record Published. This check reports any of these in a Python file other than
that module, a migration or a test:

- an assignment to an attribute with one of those names, such as
  `media.state = "public"`;
- `setattr(obj, "state", ...)` with the name written out;
- one of those names as a keyword argument to `update()`, `create()`,
  `get_or_create()`, `update_or_create()` or `Media(...)`, or as a key of a
  literal dictionary those calls unpack (`update(**{"state": ...})`) or take
  as `defaults` or `create_defaults`;
- one of those names in the field list of `bulk_update()`.

Usage:
    uv run python scripts/check_media_listing_writes.py
"""

import ast
import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
OPERATIONS_MODULE = "files/media_operations.py"
FIELDS = frozenset({"state", "is_reviewed", "encoding_status"})
WRITING_CALLS = frozenset({"update", "create", "get_or_create", "update_or_create", "Media"})
DEFAULTS_ARGUMENTS = frozenset({"defaults", "create_defaults"})
FIX = f"change it through {OPERATIONS_MODULE} (ADR 0002)"


def is_checked(path):
    """Return whether the rule applies to a repository-relative POSIX path."""
    parts = PurePosixPath(path).parts
    name = parts[-1]
    if path == OPERATIONS_MODULE or not name.endswith(".py"):
        return False
    if "migrations" in parts or "tests" in parts:
        return False
    return not (name.startswith("test_") or name in {"tests.py", "conftest.py"})


def _call_name(func):
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _assigned_attributes(target):
    if isinstance(target, ast.Attribute):
        yield target
    elif isinstance(target, ast.Tuple | ast.List):
        for element in target.elts:
            yield from _assigned_attributes(element)
    elif isinstance(target, ast.Starred):
        yield from _assigned_attributes(target.value)


def _written_keywords(call):
    """Yield (name, how) for each field name a write call passes, directly or in a literal dictionary."""
    for keyword in call.keywords:
        if keyword.arg in FIELDS:
            yield keyword.arg, "as a keyword"
        elif (keyword.arg is None or keyword.arg in DEFAULTS_ARGUMENTS) and isinstance(keyword.value, ast.Dict):
            how = "in **{...}" if keyword.arg is None else f"in {keyword.arg}="
            for key in keyword.value.keys:
                if isinstance(key, ast.Constant) and key.value in FIELDS:
                    yield key.value, how


def violations(source, path="<source>"):
    """Return `(path, line, message)` for each write to a listing field in `source`."""
    found = []
    for node in ast.walk(ast.parse(source, filename=path)):
        if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for attribute in _assigned_attributes(target):
                    if attribute.attr in FIELDS:
                        found.append((path, attribute.lineno, f"assigns {attribute.attr}; {FIX}"))
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name == "setattr" and len(node.args) >= 2:
                field = node.args[1]
                if isinstance(field, ast.Constant) and field.value in FIELDS:
                    found.append((path, node.lineno, f"sets {field.value} with setattr(); {FIX}"))
            elif name in WRITING_CALLS:
                for field, how in _written_keywords(node):
                    found.append((path, node.lineno, f"writes {field} with {name}() {how}; {FIX}"))
            elif name == "bulk_update":
                for argument in [*node.args[1:], *(k.value for k in node.keywords if k.arg == "fields")]:
                    if isinstance(argument, ast.List | ast.Tuple | ast.Set):
                        for element in argument.elts:
                            if isinstance(element, ast.Constant) and element.value in FIELDS:
                                found.append((path, node.lineno, f"writes {element.value} with bulk_update(); {FIX}"))
    return sorted(found)


def tracked_python_files():
    output = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted({path for path in output.split("\0") if path and is_checked(path) and (ROOT / path).is_file()})


def main():
    found = []
    for path in tracked_python_files():
        found.extend(violations((ROOT / path).read_text(encoding="utf-8"), path))
    for path, line, message in found:
        print(f"{path}:{line}: {message}")
    if found:
        print(f"\n{len(found)} write(s) to Media state, is_reviewed or encoding_status outside {OPERATIONS_MODULE}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
