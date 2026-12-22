"""Keep docs/agents/feature-map.md true: every path, view and verify_flow target it names must exist."""

import re
import tempfile
import unittest
from pathlib import Path

from scripts.verify_flow import FLOWS

REPO = Path(__file__).resolve().parent.parent
FEATURE_MAP = REPO / "docs" / "agents" / "feature-map.md"
REQUIRED_FLOWS = {"home", "video-viewer", "search", "upload", "playlist", "profile", "manage-media"}
NONE = "none"
PATH_COLUMNS = ("Template", "Vite entry", "Feature directory")
VIEW_COLUMN = "View"
VERIFY_COLUMN = "verify_flow.py"
# A repository-relative path in prose: no leading slash, at least one slash, no URL or template syntax.
PROSE_PATH = re.compile(r"`([\w.-]+(?:/[\w.-]+)+/?)`")
RELATIVE_LINK = re.compile(r"\]\((?!https?:|#)([^)#\s]+)")


def table(text):
    rows = [line for line in text.splitlines() if line.startswith("|")]
    cells = [[cell.strip().strip("`") for cell in row.strip("|").split("|")] for row in rows]
    header, body = cells[0], cells[2:]
    return [dict(zip(header, row, strict=True)) for row in body]


def check(text, root, flows):
    problems = []
    rows = table(text)

    names = {row["Flow"] for row in rows}
    if names != REQUIRED_FLOWS:
        problems.append(f"flows {sorted(names)} differ from {sorted(REQUIRED_FLOWS)}")

    for row in rows:
        flow = row["Flow"]
        for column in PATH_COLUMNS:
            value = row[column]
            if value != NONE and not (root / value).exists():
                problems.append(f"{flow}: {column} {value!r} does not exist")

        path, _, symbol = row[VIEW_COLUMN].partition("::")
        view = root / path
        if not view.is_file():
            problems.append(f"{flow}: view file {path!r} does not exist")
        elif not re.search(rf"^(?:def|class) {re.escape(symbol)}\b", view.read_text(), re.MULTILINE):
            problems.append(f"{flow}: {path} defines no {symbol!r}")

        target = row[VERIFY_COLUMN]
        if target != NONE and target not in flows:
            problems.append(f"{flow}: verify_flow.py has no flow {target!r}")

    table_text = "\n".join(line for line in text.splitlines() if line.startswith("|"))
    prose = "\n".join(line for line in text.splitlines() if not line.startswith("|"))
    for path in PROSE_PATH.findall(prose):
        if path not in table_text and not (root / path).exists():
            problems.append(f"prose path {path!r} does not exist")
    for link in RELATIVE_LINK.findall(prose):
        if not (root / "docs" / "agents" / link).exists():
            problems.append(f"link {link!r} does not exist")

    return problems


HEADER = "| Flow | URL | View | Template | Vite entry | Feature directory | verify_flow.py |\n|---|---|---|---|---|---|---|\n"


class FeatureMapTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "app").mkdir()
        (self.root / "app" / "views.py").write_text("def page(request):\n    pass\n")
        (self.root / "page.html").write_text("")
        (self.root / "entry.js").write_text("")
        (self.root / "feature").mkdir()

    def document(self, flow="home", view="app/views.py::page", template="page.html", target="search"):
        rows = [f"| {flow} | `/` | `{view}` | `{template}` | `entry.js` | `feature` | `{target}` |"]
        rows += [
            f"| {name} | `/` | `app/views.py::page` | none | none | none | none |" for name in REQUIRED_FLOWS - {flow}
        ]
        return HEADER + "\n".join(rows) + "\n"

    def test_accepts_a_map_whose_entries_exist(self):
        self.assertEqual(check(self.document(), self.root, {"search"}), [])

    def test_rejects_a_missing_path(self):
        problems = check(self.document(template="missing.html"), self.root, {"search"})
        self.assertEqual(problems, ["home: Template 'missing.html' does not exist"])

    def test_rejects_a_view_symbol_the_file_does_not_define(self):
        problems = check(self.document(view="app/views.py::gone"), self.root, {"search"})
        self.assertEqual(problems, ["home: app/views.py defines no 'gone'"])

    def test_rejects_an_unknown_verify_flow_target(self):
        problems = check(self.document(target="bogus-flow"), self.root, {"search"})
        self.assertEqual(problems, ["home: verify_flow.py has no flow 'bogus-flow'"])

    def test_rejects_a_missing_prose_path(self):
        text = self.document() + "\nSee `docs/missing.md`.\n"
        self.assertEqual(check(text, self.root, {"search"}), ["prose path 'docs/missing.md' does not exist"])

    def test_rejects_a_broken_link(self):
        text = self.document() + "\nSee [the guide](../missing.md#top).\n"
        self.assertEqual(check(text, self.root, {"search"}), ["link '../missing.md' does not exist"])

    def test_rejects_a_map_missing_a_required_flow(self):
        text = "\n".join(line for line in self.document().splitlines() if "| profile |" not in line)
        self.assertEqual(len(check(text, self.root, {"search"})), 1)

    def test_the_repository_feature_map_is_current(self):
        self.assertEqual(check(FEATURE_MAP.read_text(), REPO, FLOWS), [])


if __name__ == "__main__":
    unittest.main()
