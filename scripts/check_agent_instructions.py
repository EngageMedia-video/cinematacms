"""Fail when the agent instruction files drift from their structural contract.

Checks: CLAUDE.md is only the AGENTS.md import, .claude/skills points at the
canonical skill directory, every skill has valid frontmatter, imported skills
match their pinned hashes, relative links in agent-facing documents resolve,
and repository-authored instructions use no emphasis boosters.
"""

import hashlib
import json
import re
import sys
from pathlib import Path

SKILLS_DIR = Path(".agents/skills")
CLAUDE_SKILLS_LINK = Path(".claude/skills")
LINKED_DOCUMENTS = (
    "AGENTS.md",
    "CONTRIBUTING.md",
    "CODING_STANDARDS.md",
    "docs/technical/agentic-workflow.md",
)
BOOSTER = re.compile(r"\b(IMPORTANT|MUST|CRITICAL|NEVER|ALWAYS)\b")
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frontmatter_fields(text: str) -> dict[str, str] | None:
    match = FRONTMATTER.match(text)
    if match is None:
        return None
    fields = {}
    for line in match.group(1).splitlines():
        key, separator, value = line.partition(":")
        if separator and not line.startswith((" ", "\t")):
            fields[key.strip()] = value.strip()
    return fields


def imported_skill_files(root: Path) -> dict[Path, str]:
    """Map each imported skill file to the hash its manifest pins."""
    pinned = {}
    for manifest in sorted((root / SKILLS_DIR).glob("SOURCES.*.json")):
        for name, skill in json.loads(manifest.read_text())["skills"].items():
            for relative, digest in skill["files"].items():
                pinned[root / SKILLS_DIR / name / relative] = digest
    return pinned


def agent_documents(root: Path) -> list[Path]:
    documents = [root / name for name in LINKED_DOCUMENTS]
    documents += sorted((root / "docs/agents").glob("*.md"))
    documents += sorted((root / SKILLS_DIR).glob("*/**/*.md"))
    return [path for path in documents if path.is_file()]


def check(root: Path) -> list[str]:
    errors = []

    claude = root / "CLAUDE.md"
    if claude.is_file() and claude.read_text().strip() != "@AGENTS.md":
        errors.append("CLAUDE.md must contain only the @AGENTS.md import")

    link = root / CLAUDE_SKILLS_LINK
    has_skills = (root / SKILLS_DIR).is_dir()
    if has_skills and (not link.is_symlink() or Path(link.readlink()) != Path("../.agents/skills")):
        errors.append(".claude/skills must be a symlink to ../.agents/skills")

    for skill in sorted((root / SKILLS_DIR).glob("*/SKILL.md")):
        fields = frontmatter_fields(skill.read_text())
        label = skill.relative_to(root)
        if fields is None:
            errors.append(f"{label}: missing frontmatter")
            continue
        if fields.get("name") != skill.parent.name:
            errors.append(f"{label}: frontmatter name must be {skill.parent.name!r}")
        if not fields.get("description"):
            errors.append(f"{label}: frontmatter description is empty")

    pinned = imported_skill_files(root)
    for path, digest in pinned.items():
        if not path.is_file():
            errors.append(f"{path.relative_to(root)}: pinned in a SOURCES manifest but missing")
        elif sha256(path) != digest:
            errors.append(f"{path.relative_to(root)}: differs from the hash its SOURCES manifest pins")

    for document in agent_documents(root):
        label = document.relative_to(root)
        text = document.read_text()
        for target in MARKDOWN_LINK.findall(text):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            if not (document.parent / target.split("#", 1)[0]).exists():
                errors.append(f"{label}: link target {target!r} does not exist")
        authored = document not in pinned
        if authored:
            for line_number, line in enumerate(text.splitlines(), start=1):
                if BOOSTER.search(line):
                    errors.append(
                        f"{label}:{line_number}: state the reason instead of an emphasis word "
                        f"({BOOSTER.search(line).group(0)})"
                    )

    return errors


def main() -> int:
    errors = check(Path.cwd())
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
