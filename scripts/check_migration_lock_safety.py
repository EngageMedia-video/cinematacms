"""Fail when a new migration holds a PostgreSQL lock that blocks writes to a table for as long as the table is large.

A migration numbered above its app's cut-off in FROZEN_CUTOFFS is checked for:

- AddIndex, which blocks writes while the index builds. AddIndexConcurrently, in a migration with
  atomic = False, does not. On the busiest tables an AddField or AlterField that brings an index
  (db_index, unique, a foreign key) is flagged too.
- AlterField that changes a column's type or shrinks its length, which rewrites or scans the table
  under an ACCESS EXCLUSIVE lock. Changes to help_text, verbose_name, choices and the like are not.
- AddField of a NOT NULL column whose default Django computes (uuid.uuid4, timezone.now, a function
  call, auto_now_add): every existing row gets the one value computed at migrate time.

An operation on a table known to stay small passes with a `# lock-safety-ok: <reason>` comment on one of
its lines or on the comment lines just above it.

Usage: check_migration_lock_safety.py
"""

import ast
import io
import math
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The highest migration of each app when this check was added. Those migrations already ran in production,
# so only later ones are checked. An app that is not listed is checked from its first migration.
FROZEN_CUTOFFS = {
    "actions": 7,
    "email_delivery": 1,
    "events": 1,
    "files": 45,
    "notifications": 6,
    "uploader": 3,
    "users": 12,
}

# (app, model) of the tables with the most rows, where an index that a field brings is flagged as well.
HIGH_ROW_TABLES = {("files", "media"), ("files", "encoding"), ("files", "comment"), ("events", "domainevent")}

OPT_OUT = re.compile(r"#\s*lock-safety-ok:(.*)$")

# The PostgreSQL column type that each field class creates. A change to or from a class missing here is not
# judged, so add a new custom field class with the type of the field it subclasses.
COLUMN_TYPES = {
    "CharField": "varchar",
    "SlugField": "varchar",
    "EmailField": "varchar",
    "URLField": "varchar",
    "FileField": "varchar",
    "ImageField": "varchar",
    "FilePathField": "varchar",
    "TextField": "text",
    "SmallIntegerField": "smallint",
    "PositiveSmallIntegerField": "smallint",
    "SmallAutoField": "smallint",
    "IntegerField": "integer",
    "PositiveIntegerField": "integer",
    "AutoField": "integer",
    "BigIntegerField": "bigint",
    "PositiveBigIntegerField": "bigint",
    "BigAutoField": "bigint",
    "BooleanField": "boolean",
    "DateTimeField": "timestamptz",
    "DateField": "date",
    "TimeField": "time",
    "DurationField": "interval",
    "FloatField": "double precision",
    "DecimalField": "numeric",
    "UUIDField": "uuid",
    "JSONField": "jsonb",
    "BinaryField": "bytea",
    "GenericIPAddressField": "inet",
    "SearchVectorField": "tsvector",
    "ProcessedImageField": "varchar",
    "ScopedFileField": "varchar",
    "ScopedProcessedImageField": "varchar",
    "MaskedIPField": "varchar",
}
# Django's own max_length for the varchar fields that have one.
DEFAULT_MAX_LENGTHS = {
    "SlugField": 50,
    "EmailField": 254,
    "URLField": 200,
    "FileField": 100,
    "ImageField": 100,
    "FilePathField": 100,
    "ProcessedImageField": 100,
    "ScopedFileField": 100,
    "ScopedProcessedImageField": 100,
}
# Fields that Django indexes unless db_index=False.
INDEXED_BY_DEFAULT = {"ForeignKey", "SlugField"}
# A default that is a call to one of these is a fixed value, such as the one makemigrations asks for.
CONSTANT_CONSTRUCTORS = {"datetime", "date", "time", "timedelta", "Decimal", "UUID"}
# A default that is one of these callables returns the same empty value for every row.
CONSTANT_CALLABLES = {"dict", "list", "set", "tuple", "str", "int", "float", "bool", "frozenset"}

# The position of each argument an operation also takes positionally.
POSITIONS = {
    "CreateModel": ("name", "fields"),
    "DeleteModel": ("name",),
    "RenameModel": ("old_name", "new_name"),
    "AddField": ("model_name", "name", "field"),
    "AlterField": ("model_name", "name", "field"),
    "RemoveField": ("model_name", "name"),
    "RenameField": ("model_name", "old_name", "new_name"),
    "AddIndex": ("model_name", "index"),
    "SeparateDatabaseAndState": ("database_operations", "state_operations"),
}


@dataclass(frozen=True)
class Field:
    kind: str
    options: dict[str, ast.expr]

    def literal(self, name, default=None):
        if name not in self.options:
            return default
        try:
            return ast.literal_eval(self.options[name])
        except ValueError:
            return None

    def column(self):
        """The column type and the size that a change of type or length compares, or None when not judged."""
        column = COLUMN_TYPES.get(self.kind)
        if column is None:
            return None
        if column == "varchar":
            return column, self.max_length()
        if column == "numeric":
            return column, (self.literal("max_digits"), self.literal("decimal_places"))
        return column, None

    def max_length(self):
        """The length of a varchar column, infinity when it has no limit, or None when not known."""
        node = self.options.get("max_length")
        unlimited = self.kind == "CharField" if node is None else isinstance(node, ast.Constant) and node.value is None
        return math.inf if unlimited else self.literal("max_length", DEFAULT_MAX_LENGTHS.get(self.kind))

    def index(self):
        """The index that the field brings: "unique", "plain" or None."""
        if self.kind == "OneToOneField" or self.literal("unique") or self.literal("primary_key"):
            return "unique"
        if self.kind in INDEXED_BY_DEFAULT:
            return None if self.literal("db_index", True) is False else "plain"
        return "plain" if self.literal("db_index") else None


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    message: str

    def __str__(self):
        return f"{self.path}:{self.line}: {self.message}"


class Migration:
    def __init__(self, app, path, source):
        self.app = app
        self.path = path
        self.number = int(Path(path).name[:4])
        self.tree = ast.parse(source)
        self.lines = source.splitlines()
        self.opt_outs = {}
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            match = OPT_OUT.search(token.string) if token.type == tokenize.COMMENT else None
            if match:
                self.opt_outs[token.start[0]] = match.group(1).strip()

    def operations(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "operations" for target in node.targets
            ):
                return calls(node.value)
        return []

    def opt_out(self, call):
        """The reason given for the call, "" for a marker without one, or None without a marker."""
        lines = list(range(call.lineno, (call.end_lineno or call.lineno) + 1))
        above = call.lineno - 1
        while above >= 1 and self.lines[above - 1].strip().startswith("#"):
            lines.append(above)
            above -= 1
        reasons = [self.opt_outs[line] for line in lines if line in self.opt_outs]
        return max(reasons, key=len) if reasons else None


def calls(node):
    return [item for item in node.elts if isinstance(item, ast.Call)] if isinstance(node, ast.List) else []


def name_of(call):
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def argument(call, name):
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    positions = POSITIONS.get(name_of(call), ())
    if name in positions and positions.index(name) < len(call.args):
        return call.args[positions.index(name)]
    return None


def text(call, name):
    value = argument(call, name)
    return value.value.lower() if isinstance(value, ast.Constant) and isinstance(value.value, str) else None


def field(node):
    return (
        Field(name_of(node), {k.arg: k.value for k in node.keywords if k.arg}) if isinstance(node, ast.Call) else None
    )


def computed_default(node):
    """Whether a default gives a value that Django computes when the migration runs."""
    if isinstance(node, ast.Lambda):
        return True
    if isinstance(node, ast.Name):
        return node.id not in CONSTANT_CALLABLES
    if isinstance(node, ast.Attribute):
        return True
    if isinstance(node, ast.Call):
        return name_of(node) not in CONSTANT_CONSTRUCTORS
    return False


class AppState:
    """The fields of an app's models, as its migrations so far leave them."""

    def __init__(self, app):
        self.app = app
        self.models = {}
        # The models that existed before the current migration. A table it creates is empty, so it locks nothing.
        self.existing = set()

    def begin(self):
        self.existing = set(self.models)

    def copy(self):
        state = AppState(self.app)
        state.models = {model: dict(fields) for model, fields in self.models.items()}
        state.existing = set(self.existing)
        return state

    def field(self, model, name):
        return self.models.get(model, {}).get(name)

    def apply(self, call):
        operation = name_of(call)
        model = text(call, "model_name")
        if operation == "SeparateDatabaseAndState":
            for inner in calls(argument(call, "state_operations")):
                self.apply(inner)
        elif operation == "CreateModel" and text(call, "name"):
            fields = self.models.setdefault(text(call, "name"), {})
            listed = argument(call, "fields")
            for pair in listed.elts if isinstance(listed, ast.List) else []:
                if (
                    isinstance(pair, ast.Tuple)
                    and len(pair.elts) == 2
                    and isinstance(pair.elts[0], ast.Constant)
                    and isinstance(pair.elts[0].value, str)
                ):
                    fields[pair.elts[0].value.lower()] = field(pair.elts[1])
        elif operation == "DeleteModel":
            self.models.pop(text(call, "name"), None)
            self.existing.discard(text(call, "name"))
        elif operation == "RenameModel" and text(call, "old_name") in self.models:
            old, new = text(call, "old_name"), text(call, "new_name")
            self.models[new] = self.models.pop(old)
            if old in self.existing:
                self.existing.remove(old)
                self.existing.add(new)
        elif operation in ("AddField", "AlterField") and model:
            self.models.setdefault(model, {})[text(call, "name")] = field(argument(call, "field"))
        elif operation == "RemoveField" and model:
            self.models.get(model, {}).pop(text(call, "name"), None)
        elif operation == "RenameField" and model:
            fields = self.models.get(model, {})
            if text(call, "old_name") in fields:
                fields[text(call, "new_name")] = fields.pop(text(call, "old_name"))

    def problems(self, call):
        """The (operation, reason) pairs that make a database operation lock-unsafe, given the state before it."""
        operation = name_of(call)
        if operation == "SeparateDatabaseAndState":
            # Each database operation sees the ones before it. Only state_operations change the state after it.
            state, found = self.copy(), []
            for inner in calls(argument(call, "database_operations")):
                found.extend(state.problems(inner))
                state.apply(inner)
            return found
        model = text(call, "model_name")
        if model not in self.existing:
            return []
        target = f"{self.app}.{model}"
        busy = (self.app, model) in HIGH_ROW_TABLES
        if operation == "AddIndex":
            table = " one of the largest tables," if busy else ""
            return [
                (
                    call,
                    f"AddIndex on{table} {target} blocks writes while the index builds. Use django.contrib.postgres."
                    "operations.AddIndexConcurrently in a migration with atomic = False.",
                )
            ]
        new = field(argument(call, "field")) if operation in ("AddField", "AlterField") else None
        if new is None:
            return []
        name = text(call, "name")
        old = self.field(model, name) if operation == "AlterField" else None
        reasons = []
        index = new.index()
        if busy and index and (operation == "AddField" or (old is not None and old.index() != index)):
            reasons.append(
                f"{operation} {target}.{name} builds an index that blocks writes to one of the largest tables. "
                "Add the field without it, then build the index with AddIndexConcurrently."
            )
        change = column_change(old, new) if old is not None else None
        if change:
            reasons.append(
                f"AlterField {target}.{name} {change}, which rewrites or scans the table under an ACCESS EXCLUSIVE "
                "lock. Add a new column, backfill it, and switch to it instead."
            )
        computed = computed_option(new) if operation == "AddField" else None
        if computed:
            reasons.append(
                f"AddField {target}.{name} adds a NOT NULL column with {computed}, which Django computes once, so "
                "every existing row gets the same value. Add it with null=True, backfill it in batches, then make "
                "it NOT NULL."
            )
        return [(call, reason) for reason in reasons]


def computed_option(new):
    """The option that gives a NOT NULL field a value Django computes when the migration runs, or None."""
    if new.literal("null") is True or new.kind == "ManyToManyField":
        return None
    for option in ("auto_now", "auto_now_add"):
        if new.literal(option) is True:
            return f"{option}=True"
    default = new.options.get("default")
    if default is not None and computed_default(default):
        return f"default={ast.unparse(default)}"
    return None


def column_change(old, new):
    before, after = old.column(), new.column()
    if before is None or after is None:
        return None
    (old_type, old_size), (new_type, new_size) = before, after
    if old_type != new_type:
        # varchar to text needs no rewrite in PostgreSQL.
        return (
            None if (old_type, new_type) == ("varchar", "text") else f"changes the column from {old_type} to {new_type}"
        )
    if old_type == "varchar" and old_size is not None and new_size is not None and new_size < old_size:
        return f"shrinks max_length from {'unlimited' if old_size == math.inf else old_size} to {new_size}"
    if old_type == "numeric" and old_size != new_size:
        return f"changes the precision from {old_size} to {new_size}"
    return None


def check_app(app, migrations, cutoff):
    """Return the findings for an app's migrations numbered above ``cutoff``. ``migrations`` are in order."""
    state = AppState(app)
    findings = []
    for migration in migrations:
        state.begin()
        for call in migration.operations():
            if migration.number > cutoff:
                findings.extend(check_operation(migration, state, call))
            state.apply(call)
    return findings


def check_operation(migration, state, call):
    findings = []
    problems = state.problems(call)
    for node in dict.fromkeys(node for node, _ in problems):
        reason = migration.opt_out(node)
        if reason:
            continue
        if reason == "":
            findings.append(Finding(migration.path, node.lineno, "lock-safety-ok needs a reason after the colon."))
        findings.extend(Finding(migration.path, node.lineno, problem) for owner, problem in problems if owner is node)
    return findings


def migrations_by_app(root):
    found = {}
    for path in sorted(root.glob("*/migrations/[0-9][0-9][0-9][0-9]_*.py")):
        app = path.parent.parent.name
        found.setdefault(app, []).append(Migration(app, str(path.relative_to(root)), path.read_text()))
    return found


def check(root=ROOT, cutoffs=FROZEN_CUTOFFS):
    return [
        finding
        for app, migrations in migrations_by_app(root).items()
        for finding in check_app(app, migrations, cutoffs.get(app, 0))
    ]


def main():
    findings = check()
    for finding in findings:
        print(finding, file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
