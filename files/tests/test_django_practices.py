"""Mechanical checks for the Django rules in CODING_STANDARDS.md."""

import ast
import os
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

SKIPPED_PARTS = {".venv", "node_modules", "frontend", "static", "media_files", ".git", "tests"}

# Each exemption needs its own authentication check; see "Protect Django request boundaries".
CSRF_EXEMPT_VIEWS = {
    ("cms/playback_analytics.py", "record_playback"): "beacon authenticated by a signed page-load grant",
    ("cms/analytics.py", "record_segment_event"): "anonymous beacon that stores no visitor key",
    ("cms/urls.py", "error_tracking_diagnostic"): "staging-only diagnostic behind a source allowlist and a token",
    ("cms/urls.py", "observability_reference_lookup"): "operator lookup behind a source allowlist and a bearer token",
    ("users/views.py", "contact_user"): "predates this check; DRF session auth enforces CSRF anyway",
    (
        "files/tinymce_handlers.py",
        "upload_image",
    ): "TinyMCE images_upload_url posts without a CSRF token; staff with change_page only",
}

# Task calls inside transaction.atomic() that predate this check.
TASKS_INSIDE_ATOMIC = {("files/views/media.py", "media_init.apply_async")}

NETWORK_CALL = re.compile(r"^(requests|httpx|smtplib|urllib\.request)\.|(^|\.)(urlopen|send_mail|send_mass_mail)$")
DATABASE_ERROR = re.compile(r"\b(IntegrityError|DatabaseError)\b")


def dotted_name(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def called_name(call):
    return dotted_name(call.func)


def is_atomic_block(node):
    if not isinstance(node, ast.With):
        return False
    for item in node.items:
        expression = item.context_expr
        target = expression.func if isinstance(expression, ast.Call) else expression
        if dotted_name(target).split(".")[-1] == "atomic":
            return True
    return False


def immediate_nodes(statements):
    """Walk statements without entering a lambda or function body, which runs later if at all.

    Defaults and decorators still run when the lambda or function is created.
    """
    pending = list(statements)
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend(node.args.defaults)
            pending.extend(default for default in node.args.kw_defaults if default is not None)
            pending.extend(getattr(node, "decorator_list", []))
            continue
        pending.extend(ast.iter_child_nodes(node))


def python_modules(base):
    for directory, subdirectories, filenames in os.walk(base):
        subdirectories[:] = [name for name in subdirectories if name not in SKIPPED_PARTS]
        for filename in filenames:
            if filename.endswith(".py") and not filename.startswith("test"):
                path = Path(directory, filename)
                yield path.relative_to(base).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


class DjangoPracticeTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.modules = list(python_modules(Path(settings.BASE_DIR).resolve()))

    def test_data_migrations_can_be_reversed(self):
        """RunPython without reverse_code makes the migration irreversible."""
        for path, tree in self.modules:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and called_name(node).endswith("RunPython"):
                    keywords = {keyword.arg for keyword in node.keywords}
                    reversible = len(node.args) > 1 or "reverse_code" in keywords
                    self.assertTrue(reversible, f"{path}:{node.lineno}: pass reverse_code (RunPython.noop if none)")

    def test_csrf_exemptions_are_listed_with_a_reason(self):
        found = set()
        for path, tree in self.modules:
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    for decorator in node.decorator_list:
                        # @csrf_exempt, or @method_decorator(csrf_exempt, ...) on a class view
                        targets = [decorator]
                        if isinstance(decorator, ast.Call):
                            targets = [decorator.func, *decorator.args]
                        if any(dotted_name(target).endswith("csrf_exempt") for target in targets):
                            key = (path, node.name)
                            self.assertIn(
                                key, CSRF_EXEMPT_VIEWS, f"{path}:{node.lineno}: CSRF exemption needs a reason"
                            )
                            found.add(key)
                elif isinstance(node, ast.Call) and called_name(node).endswith("csrf_exempt"):
                    self.fail(f"{path}:{node.lineno}: decorate the view with @csrf_exempt so this test can list it")
        self.assertEqual(set(CSRF_EXEMPT_VIEWS) - found, set(), "remove views that are no longer exempt")

    def test_side_effects_wait_for_the_commit(self):
        """A task or network call inside atomic() runs even when the transaction rolls back."""
        found = set()
        for path, tree in self.modules:
            for block in filter(is_atomic_block, ast.walk(tree)):
                for node in immediate_nodes(block.body):
                    if not isinstance(node, ast.Call):
                        continue
                    name = called_name(node)
                    if name.split(".")[-1] in ("delay", "apply_async"):
                        key = (path, ".".join(name.split(".")[-2:]))
                        self.assertIn(key, TASKS_INSIDE_ATOMIC, f"{path}:{node.lineno}: queue {name} with on_commit()")
                        found.add(key)
                    self.assertIsNone(
                        NETWORK_CALL.search(name), f"{path}:{node.lineno}: move {name} out of the transaction"
                    )
        self.assertEqual(TASKS_INSIDE_ATOMIC - found, set(), "remove fixed entries from TASKS_INSIDE_ATOMIC")

    def test_database_errors_are_caught_outside_the_failing_block(self):
        """After an IntegrityError inside atomic(), every later query in that block fails."""
        for path, tree in self.modules:
            for block in filter(is_atomic_block, ast.walk(tree)):
                for node in immediate_nodes(block.body):
                    # A try whose whole body is an inner atomic() rolls back to a savepoint.
                    if not isinstance(node, ast.Try) or all(map(is_atomic_block, node.body)):
                        continue
                    for handler in node.handlers:
                        if handler.type is not None and DATABASE_ERROR.search(ast.unparse(handler.type)):
                            self.fail(f"{path}:{handler.lineno}: wrap the try body in its own atomic() block")

    def test_sql_is_not_built_by_string_formatting(self):
        for path, tree in self.modules:
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and called_name(node).split(".")[-1] in ("raw", "execute", "extra")
                    and node.args
                    and isinstance(node.args[0], (ast.JoinedStr, ast.BinOp))
                ):
                    self.fail(f"{path}:{node.lineno}: pass query values as parameters, not inside the SQL string")
