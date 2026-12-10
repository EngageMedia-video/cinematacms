import tempfile
import unittest
from pathlib import Path

from scripts.check_agent_instructions import check


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class CheckAgentInstructionsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        write(self.root / "AGENTS.md", "Read [the standards](CODING_STANDARDS.md).\n")
        write(self.root / "CODING_STANDARDS.md", "# Standards\n")
        write(self.root / "CLAUDE.md", "@AGENTS.md\n")

    def tearDown(self):
        self.directory.cleanup()

    def test_accepts_a_consistent_tree(self):
        self.assertEqual(check(self.root), [])

    def test_rejects_a_claude_adapter_whose_import_is_missing(self):
        (self.root / "AGENTS.md").unlink()
        self.assertEqual(check(self.root), ["CLAUDE.md imports AGENTS.md, which is missing"])

    def test_reads_bracketed_destinations_and_ignores_titles(self):
        write(
            self.root / "AGENTS.md",
            'See [standards](<CODING_STANDARDS.md>) and [guide](docs/missing.md "Guide").\n',
        )
        self.assertEqual(check(self.root), ["AGENTS.md: link target 'docs/missing.md' does not exist"])

    def test_rejects_rules_added_to_the_claude_adapter(self):
        write(self.root / "CLAUDE.md", "@AGENTS.md\n\nUse tabs.\n")
        self.assertEqual(check(self.root), ["CLAUDE.md must contain only the @AGENTS.md import"])

    def test_rejects_a_broken_relative_link(self):
        write(self.root / "CODING_STANDARDS.md", "See [the guide](docs/missing.md#setup).\n")
        self.assertEqual(
            check(self.root),
            ["CODING_STANDARDS.md: link target 'docs/missing.md#setup' does not exist"],
        )

    def test_rejects_an_emphasis_booster_in_agents_md(self):
        write(self.root / "AGENTS.md", "# Rules\n\nYou MUST run the tests.\n")
        self.assertEqual(
            check(self.root),
            ["AGENTS.md:3: state the reason instead of an emphasis word (MUST)"],
        )


if __name__ == "__main__":
    unittest.main()
