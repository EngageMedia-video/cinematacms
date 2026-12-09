import hashlib
import json
import os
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
        write(
            self.root / ".agents/skills/tdd/SKILL.md",
            "---\nname: tdd\ndescription: Test first.\n---\n\nWrite the test first.\n",
        )
        (self.root / ".claude").mkdir()
        os.symlink("../.agents/skills", self.root / ".claude/skills")

    def tearDown(self):
        self.directory.cleanup()

    def test_accepts_a_consistent_tree(self):
        self.assertEqual(check(self.root), [])

    def test_rejects_rules_added_to_the_claude_adapter(self):
        write(self.root / "CLAUDE.md", "@AGENTS.md\n\nUse tabs.\n")
        self.assertEqual(check(self.root), ["CLAUDE.md must contain only the @AGENTS.md import"])

    def test_rejects_a_copied_skill_directory(self):
        (self.root / ".claude/skills").unlink()
        (self.root / ".claude/skills").mkdir()
        self.assertEqual(check(self.root), [".claude/skills must be a symlink to ../.agents/skills"])

    def test_accepts_a_tree_without_shared_skills(self):
        (self.root / ".claude/skills").unlink()
        (self.root / ".agents/skills/tdd/SKILL.md").unlink()
        (self.root / ".agents/skills/tdd").rmdir()
        (self.root / ".agents/skills").rmdir()
        self.assertEqual(check(self.root), [])

    def test_rejects_a_skill_whose_name_differs_from_its_directory(self):
        write(self.root / ".agents/skills/tdd/SKILL.md", "---\nname: test-first\ndescription: x\n---\n")
        self.assertEqual(check(self.root), [".agents/skills/tdd/SKILL.md: frontmatter name must be 'tdd'"])

    def test_rejects_a_broken_relative_link(self):
        write(self.root / "AGENTS.md", "See [the guide](docs/missing.md#setup).\n")
        self.assertEqual(check(self.root), ["AGENTS.md: link target 'docs/missing.md#setup' does not exist"])

    def test_rejects_an_emphasis_booster_in_authored_text(self):
        write(self.root / "AGENTS.md", "# Rules\n\nYou MUST run the tests.\n")
        self.assertEqual(
            check(self.root),
            ["AGENTS.md:3: state the reason instead of an emphasis word (MUST)"],
        )

    def test_rejects_an_edited_imported_skill_and_ignores_its_wording(self):
        skill = self.root / ".agents/skills/animate/SKILL.md"
        write(skill, "---\nname: animate\ndescription: Motion.\n---\n\nNEVER animate typing.\n")
        manifest = {"skills": {"animate": {"files": {"SKILL.md": hashlib.sha256(skill.read_bytes()).hexdigest()}}}}
        write(self.root / ".agents/skills/SOURCES.upstream.json", json.dumps(manifest))
        self.assertEqual(check(self.root), [])

        write(skill, skill.read_text() + "Local edit.\n")
        self.assertEqual(
            check(self.root),
            [".agents/skills/animate/SKILL.md: differs from the hash its SOURCES manifest pins"],
        )


if __name__ == "__main__":
    unittest.main()
