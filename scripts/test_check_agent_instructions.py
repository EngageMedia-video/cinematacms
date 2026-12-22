import json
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

    def write_skill(self, source: str, name: str, frontmatter: str) -> None:
        owner = source.split("/", 1)[0]
        write(
            self.root / ".agents/skills" / f"SOURCES.{owner}.json",
            json.dumps({"source": source, "skills": {name: {"files": {}}}}),
        )
        write(self.root / ".agents/skills" / name / "SKILL.md", f"---\n{frontmatter}---\n\n# Skill\n")

    def test_rejects_an_opt_in_skill_that_loads_into_every_turn(self):
        self.write_skill("emilkowalski/skills", "animate", "name: animate\ndescription: Animate.\n")
        self.assertEqual(
            check(self.root),
            [".agents/skills/animate/SKILL.md: a skill from emilkowalski/skills needs disable-model-invocation: true"],
        )

    def test_rejects_the_flag_when_it_sits_in_the_body(self):
        self.write_skill("emilkowalski/skills", "gestures", "name: gestures\n")
        skill = self.root / ".agents/skills/gestures/SKILL.md"
        skill.write_text(skill.read_text() + "disable-model-invocation: true\n")
        self.assertEqual(
            check(self.root),
            [".agents/skills/gestures/SKILL.md: a skill from emilkowalski/skills needs disable-model-invocation: true"],
        )

    def test_accepts_an_opt_in_skill_that_waits_to_be_invoked(self):
        self.write_skill(
            "emilkowalski/skills",
            "animate",
            "name: animate\ndescription: Animate.\ndisable-model-invocation: true\n",
        )
        self.assertEqual(check(self.root), [])

    def test_lets_core_skills_load_into_every_turn(self):
        self.write_skill("mattpocock/skills", "grilling", "name: grilling\ndescription: Grill.\n")
        self.assertEqual(check(self.root), [])


if __name__ == "__main__":
    unittest.main()
