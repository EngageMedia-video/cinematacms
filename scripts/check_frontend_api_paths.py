"""Every static /api/ path in frontend/src/features is a path config/contracts/openapi.yaml documents.

A path is a string or template literal that starts with ``/api/``. The query string is
ignored. A ``${...}`` that fills a whole path segment matches one ``{parameter}``
segment. A ``${...}`` inside a segment hides the rest of the path, so only the static
text before it must start a documented path.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

REPOSITORY = Path(__file__).resolve().parents[1]
SCHEMA = REPOSITORY / "config" / "contracts" / "openapi.yaml"
FEATURES = REPOSITORY / "frontend" / "src" / "features"
SOURCE_SUFFIXES = {".js", ".jsx", ".ts", ".tsx"}

LITERAL_START = re.compile(r"""(['"`])/api/""")
# Stands for one ${...} expression in a template literal's text.
SLOT = "\0"
PARAMETER = "{parameter}"


class UnreadableLiteral(ValueError):
    pass


@dataclass(frozen=True)
class ApiPath:
    line: int
    literal: str
    segments: tuple[str, ...]
    # The last segment is only the static start of a segment the code completes at runtime.
    open_ended: bool


def _read_literal(source, start):
    """Return the text of the literal opened at ``source[start]``, with SLOT for each ``${...}``, and its end."""
    quote = source[start]
    text, index = [], start + 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            text.append(source[index : index + 2])
            index += 2
        elif char == quote:
            return "".join(text), index + 1
        elif char == "\n" and quote != "`":
            break
        elif quote == "`" and source.startswith("${", index):
            text.append(SLOT)
            index = _skip_expression(source, index + 2)
        else:
            text.append(char)
            index += 1
    raise UnreadableLiteral("the literal is not closed")


def _skip_expression(source, index):
    depth = 1
    while index < len(source):
        char = source[index]
        if char in "'\"`":
            index = _read_literal(source, index)[1]
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise UnreadableLiteral("a ${...} expression is not closed")


def _segments(text):
    path = re.split(r"[?#]", text, maxsplit=1)[0]
    segments = []
    for segment in path.split("/")[1:]:
        if segment == SLOT:
            segments.append(PARAMETER)
        elif SLOT in segment:
            segments.append(segment.split(SLOT, 1)[0])
            return tuple(segments), True
        else:
            segments.append(segment)
    return tuple(segments), False


def extract_api_paths(source):
    """Return the static /api/ paths in a JavaScript or TypeScript source text."""
    paths = []
    for match in LITERAL_START.finditer(source):
        line = source.count("\n", 0, match.start()) + 1
        try:
            text, end = _read_literal(source, match.start())
        except UnreadableLiteral as error:
            raise UnreadableLiteral(f"line {line}: {error}") from None
        paths.append(ApiPath(line, source[match.start() : end], *_segments(text)))
    return paths


def documented_paths(schema_text):
    """Return each OpenAPI path template as segments, with PARAMETER for each ``{name}``."""
    return [
        tuple(PARAMETER if re.fullmatch(r"\{\w+\}", segment) else segment for segment in template.split("/")[1:])
        for template in yaml.safe_load(schema_text)["paths"]
    ]


def _segment_matches(used, documented):
    if documented == PARAMETER:
        return used != ""
    return used == documented


def _matches(path, template):
    if not path.open_ended:
        return len(path.segments) == len(template) and all(map(_segment_matches, path.segments, template, strict=True))
    if len(path.segments) > len(template):
        return False
    *whole, start = path.segments
    completed = template[len(whole)]
    if completed != PARAMETER and not completed.startswith(start):
        return False
    return all(map(_segment_matches, whole, template[: len(whole)], strict=True))


def is_documented(path, templates):
    return any(_matches(path, template) for template in templates)


def undocumented_paths(features, schema_text):
    """Return ``file:line: literal`` for each path that no OpenAPI path template matches."""
    templates = documented_paths(schema_text)
    problems = []
    for file in sorted(features.rglob("*")):
        if file.suffix not in SOURCE_SUFFIXES or not file.is_file():
            continue
        name = file.relative_to(features).as_posix()
        try:
            paths = extract_api_paths(file.read_text())
        except UnreadableLiteral as error:
            problems.append(f"{name}: cannot read an /api/ literal at {error}")
            continue
        problems.extend(f"{name}:{path.line}: {path.literal}" for path in paths if not is_documented(path, templates))
    return problems


def main():
    problems = undocumented_paths(FEATURES, SCHEMA.read_text())
    if not problems:
        return 0
    print(f"These paths under frontend/src/features are not in {SCHEMA.relative_to(REPOSITORY)}:")
    for problem in problems:
        print(f"  {problem}")
    print("Fix the path, or add the endpoint and run `make openapi-schema`.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
