"""Fail when the agent instruction files drift from their structural contract.

Checks: CLAUDE.md is only the AGENTS.md import, relative links in agent-facing
documents resolve, and AGENTS.md uses no emphasis boosters.

docs/technical/agent-instructions-ablation.md records why the repository keeps
only a short AGENTS.md and no shared skills.
"""

import re
import sys
from pathlib import Path

LINKED_DOCUMENTS = ("AGENTS.md", "CONTRIBUTING.md", "CODING_STANDARDS.md")
BOOSTER = re.compile(r"\b(IMPORTANT|MUST|CRITICAL|NEVER|ALWAYS)\b")
# A link destination is <any text> or a run without spaces, optionally followed by a "title".
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(\s*(?:<([^>]*)>|([^)\s]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")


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

    return errors


def main() -> int:
    errors = check(Path.cwd())
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
