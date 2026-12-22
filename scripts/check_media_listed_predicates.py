#!/usr/bin/env python3
"""Fail when production code filters on the Listed condition inline (#1351).

A Media is Listed while it is public, reviewed and fully encoded. Queries that
mean "what a visitor may see listed" go through `Media.objects.listed()` or
`listed_q()` in files/models/media.py, so the three fields stay together. A query
that names `state="public"` or `encoding_status="success"` on its own drops the
other two, as #1234 found in 17 places.

This check reports one of these keywords, also through a relation such as
`media__state` or with `__exact`, passed to `filter()`, `exclude()`, `get()`,
`Q()`, `When()`, `get_object_or_404()` or `get_list_or_404()`, directly or as a
key of a literal dictionary the call unpacks (`filter(**{"state": "public"})`).
Migrations and tests are not checked.

A query that means something other than Listed keeps its predicate with a
`# listed-predicate-ok: <reason>` comment on the keyword's line or the line
above it.

Usage:
    uv run python scripts/check_media_listed_predicates.py
"""

import ast
import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
LISTED_VALUES = {"state": "public", "encoding_status": "success"}
QUERY_CALLS = frozenset({"filter", "exclude", "get", "Q", "When", "get_object_or_404", "get_list_or_404"})
ANNOTATION = re.compile(r"#\s*listed-predicate-ok:(?P<reason>.*)")
FIX = (
    "use Media.objects.listed() or listed_q() from files/models/media.py, or mark it `# listed-predicate-ok: <reason>`"
)


def is_checked(path):
    """Return whether the rule applies to a repository-relative POSIX path."""
    parts = PurePosixPath(path).parts
    name = parts[-1]
    if not name.endswith(".py") or "migrations" in parts or "tests" in parts:
        return False
    return not (name.startswith("test_") or name in {"tests.py", "conftest.py"})


def _call_name(func):
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _listed_field(lookup):
    """Return the Listed field a lookup such as `media__state__exact` compares, or None."""
    parts = lookup.split("__")
    if parts[-1] == "exact":
        parts.pop()
    return parts[-1] if parts and parts[-1] in LISTED_VALUES else None


def _predicates(call):
    """Yield (node, lookup, value) for each Listed predicate the call passes."""
    for keyword in call.keywords:
        if keyword.arg is not None:
            yield keyword, keyword.arg, keyword.value
        elif isinstance(keyword.value, ast.Dict):
            for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    yield key, key.value, value


def _annotations(source):
    """Map each line number to the reason of its `# listed-predicate-ok:` comment."""
    reasons = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            match = ANNOTATION.search(token.string)
            if match:
                reasons[token.start[0]] = match.group("reason").strip()
    return reasons


def violations(source, path="<source>"):
    """Return `(path, line, message)` for each inline Listed predicate in `source`."""
    annotations = _annotations(source)
    found = []
    for node in ast.walk(ast.parse(source, filename=path)):
        if not (isinstance(node, ast.Call) and _call_name(node.func) in QUERY_CALLS):
            continue
        name = _call_name(node.func)
        for where, lookup, value in _predicates(node):
            field = _listed_field(lookup)
            if field is None or not (isinstance(value, ast.Constant) and value.value == LISTED_VALUES[field]):
                continue
            line = where.lineno
            reason = annotations.get(line, annotations.get(line - 1))
            if reason:
                continue
            missing = " has `# listed-predicate-ok:` without a reason" if reason == "" else ""
            found.append((path, line, f"inline {lookup}={value.value!r} in {name}(){missing}; {FIX}"))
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


def repository_violations():
    found = []
    for path in tracked_python_files():
        found.extend(violations((ROOT / path).read_text(encoding="utf-8"), path))
    return found


def main():
    found = repository_violations()
    for path, line, message in found:
        print(f"{path}:{line}: {message}")
    if found:
        print(f"\n{len(found)} inline Listed predicate(s) in production code.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
