"""Fail when the agent instruction files drift from their structural contract.

Checks: CLAUDE.md is only the AGENTS.md import, relative links in agent-facing
documents resolve, AGENTS.md uses no emphasis boosters, and every skill vendored
from an opt-in source sets disable-model-invocation, so its description stays
out of each agent turn until someone invokes it.

docs/technical/agent-instructions-ablation.md records why AGENTS.md stays short.
Its runs never opened an animation or UI skill, so their descriptions in every
turn bought nothing; the skills in .agents/skills/ stay for anyone who asks.
"""

import json
import re
import sys
from pathlib import Path

LINKED_DOCUMENTS = ("AGENTS.md", "CONTRIBUTING.md", "CODING_STANDARDS.md")
BOOSTER = re.compile(r"\b(IMPORTANT|MUST|CRITICAL|NEVER|ALWAYS)\b")
# A link destination is <any text> or a run without spaces, optionally followed by a "title".
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(\s*(?:<([^>]*)>|([^)\s]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
SKILLS = Path(".agents/skills")
# Skills from these sources build on motion, vaul and sonner, which frontend/package.json does not install.
OPT_IN_SKILL_SOURCES = ("emilkowalski/skills",)
DISABLE_MODEL_INVOCATION = "disable-model-invocation: true"


def frontmatter(skill: Path) -> list[str]:
    lines = skill.read_text().splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        return []
    return lines[1 : lines.index("---", 1)]


def check(root: Path) -> list[str]:
    errors = []

    claude = root / "CLAUDE.md"
    if claude.is_file() and claude.read_text().strip() != "@AGENTS.md":
        errors.append("CLAUDE.md must contain only the @AGENTS.md import")
    elif claude.is_file() and not (root / "AGENTS.md").is_file():
        errors.append("CLAUDE.md imports AGENTS.md, which is missing")

    for name in LINKED_DOCUMENTS:
        document = root / name
        if not document.is_file():
            continue
        text = document.read_text()
        for bracketed, bare in MARKDOWN_LINK.findall(text):
            target = bracketed or bare
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            if not (document.parent / target.split("#", 1)[0]).exists():
                errors.append(f"{name}: link target {target!r} does not exist")

    agents = root / "AGENTS.md"
    if agents.is_file():
        for line_number, line in enumerate(agents.read_text().splitlines(), start=1):
            match = BOOSTER.search(line)
            if match:
                errors.append(
                    f"AGENTS.md:{line_number}: state the reason instead of an emphasis word ({match.group(0)})"
                )

    for manifest in sorted((root / SKILLS).glob("SOURCES.*.json")):
        sources = json.loads(manifest.read_text())
        if sources.get("source") not in OPT_IN_SKILL_SOURCES:
            continue
        for name in sources.get("skills", {}):
            skill = SKILLS / name / "SKILL.md"
            if (root / skill).is_file() and DISABLE_MODEL_INVOCATION not in frontmatter(root / skill):
                errors.append(f"{skill}: a skill from {sources['source']} needs {DISABLE_MODEL_INVOCATION}")

    return errors


def main() -> int:
    errors = check(Path.cwd())
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
