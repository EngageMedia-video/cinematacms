#!/usr/bin/env python3
"""Keep nginx from serving media files, or labelling them for caches, on its own.

Django decides who may open a media file and how long a cache may keep it. nginx
only sends the file, from a location that is marked `internal`.

    nginx-media-policy.py strip-expires FILE    print FILE without the `expires` lines of its media locations
    nginx -T | nginx-media-policy.py check DIR  fail when the running configuration breaks the rules for DIR

The check does not see a symlink that sits inside a served directory.
"""

# Production runs this with the system Python, which can be older than the application's
from __future__ import annotations

import os
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

MEDIA_DIR_NAME = "media_files"
INTERNAL_MEDIA_URL = "/internal/media"
NGINX_PREFIX = "/usr/share/nginx"
DUMPED_FILE = re.compile(r"^# configuration file (.+):$", re.MULTILINE)
# nginx reads a quote only at the start of a word
TOKEN = re.compile(
    r"""(?P<skip>\s+|\#[^\n]*)
      | (?P<mark>[{};])
      | "(?P<double>(?:\\.|[^"\\])*)"
      | '(?P<single>(?:\\.|[^'\\])*)'
      | (?P<bare>(?:\\.|\$\{[^}]*\}|[^\s{};\\])+)""",
    re.VERBOSE | re.DOTALL,
)


class Directive(NamedTuple):
    words: list[str]
    start: int
    end: int
    block: list[Directive] | None

    @property
    def name(self) -> str:
        return self.words[0]


class Inherited(NamedTuple):
    """What a block takes from the blocks around it."""

    internal: bool = False
    media: bool = False
    expires: bool = False
    cache_header: bool = False


def parse(text: str) -> list[Directive]:
    root: list[Directive] = []
    open_blocks = [root]
    words: list[str] = []
    start = position = 0
    while position < len(text):
        token = TOKEN.match(text, position)
        if token is None:
            raise ValueError(f"cannot read the nginx configuration near line {text.count(chr(10), 0, position) + 1}")
        position = token.end()
        kind = token.lastgroup
        if kind in ("double", "single", "bare"):
            if not words:
                start = token.start()
            words.append(token[kind])
        elif token["mark"] == "}":
            if words or len(open_blocks) == 1:
                raise ValueError("unbalanced braces in the nginx configuration")
            open_blocks.pop()
        elif token["mark"] and words:
            block: list[Directive] | None = [] if token["mark"] == "{" else None
            open_blocks[-1].append(Directive(words, start, position, block))
            if block is not None:
                open_blocks.append(block)
            words = []
    if words or len(open_blocks) != 1:
        raise ValueError("unbalanced braces in the nginx configuration")
    return root


def parse_dump(text: str) -> list[Directive]:
    """Parse `nginx -T`, which prints each file once, and put every included file where nginx reads it."""
    parts = DUMPED_FILE.split(text)
    files = {name: parse(content) for name, content in zip(parts[1::2], parts[2::2], strict=True)}
    if not files:
        raise ValueError("nginx -T printed no configuration, so the media locations could not be checked")
    main_file = parts[1]

    def expand(block: list[Directive], depth: int) -> list[Directive]:
        if depth > 50:
            raise ValueError("the nginx configuration includes itself")
        expanded: list[Directive] = []
        for directive in block:
            if directive.name == "include":
                pattern = os.path.join(os.path.dirname(main_file), directive.words[1])
                # A wildcard matches inside one directory, as in nginx
                included = [
                    name for name in files if name.count("/") == pattern.count("/") and fnmatchcase(name, pattern)
                ]
                if not included and not re.search(r"[*?\[]", pattern):
                    raise ValueError(f"nginx -T did not print the included file {pattern}")
                for name in sorted(included):
                    expanded += expand(files[name], depth + 1)
            elif directive.block is None:
                expanded.append(directive)
            else:
                expanded.append(directive._replace(block=expand(directive.block, depth + 1)))
        return expanded

    return expand(files[main_file], 0)


def served_directory(block: list[Directive]) -> str | None:
    return next((directive.words[1] for directive in block if directive.name in ("alias", "root")), None)


def media_dir_in(path: str) -> str | None:
    """Return the media directory that a path names, up to and including its own name."""
    parts = os.path.normpath(path.split("$")[0]).split("/")
    return "/".join(parts[: parts.index(MEDIA_DIR_NAME) + 1]) if MEDIA_DIR_NAME in parts else None


def reaches_media(path: str, media_dirs: set[str]) -> bool:
    """Tell whether a location that serves this directory can send media files.

    Only the part before the first variable is known, so any media directory that
    could complete it counts.
    """
    known, variable, _ = path.partition("$")
    if media_dir_in(known):
        return True
    if known and not known.startswith("/"):
        known = f"{NGINX_PREFIX}/{known}"
    if variable:
        # Keep a half-written last name, such as /srv/med$x, as it is
        directory, _, partial_name = known.rpartition("/")
        prefix = f"{os.path.realpath(directory or '/').rstrip('/')}/{partial_name}" if known else ""
        if any(media.startswith(prefix) or f"{prefix}/".startswith(f"{media}/") for media in media_dirs):
            return True
    # The last name before a variable can also be complete, such as /srv/films$1
    served_paths = {os.path.normpath(known), os.path.realpath(known)}
    return any(
        os.path.commonpath((served, media)) in (served, media) for served in served_paths for media in media_dirs
    )


def strip_expires(text: str) -> str:
    cuts: list[tuple[int, int]] = []

    def visit(block: list[Directive]) -> None:
        directory = served_directory(block)
        if directory and media_dir_in(directory):
            # `expires off` keeps an outer expires away, so it stays
            cuts.extend(
                (item.start, item.end) for item in block if item.name == "expires" and item.words[1:] != ["off"]
            )
        for directive in block:
            visit(directive.block or [])

    visit(parse(text))
    for start, end in sorted(cuts, reverse=True):
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end == -1 else line_end + 1
        # Take the whole line when nothing else is on it
        if not text[line_start:start].strip() and not text[end:line_end].strip():
            start, end = line_start, line_end
        text = text[:start] + text[end:]
    return text


def problems(text: str, media_dir: str) -> list[str]:
    main_block = parse_dump(text)
    # The media directory can be a link to another disk, so both of its paths count
    media_dirs = {os.path.normpath(media_dir), os.path.realpath(media_dir)}
    found: list[str] = []
    servers = 0

    def collect_media_dirs(block: list[Directive]) -> None:
        named = media_dir_in(served_directory(block) or "")
        if named and named.startswith("/"):
            media_dirs.update((named, os.path.realpath(named)))
        for directive in block:
            collect_media_dirs(directive.block or [])

    def visit(block: list[Directive], where: str, outer: Inherited) -> None:
        nonlocal servers
        internal, media, expires, cache_header = outer
        internal = internal or any(directive.name == "internal" for directive in block)
        headers = [directive.words[1].lower() for directive in block if directive.name == "add_header"]
        # nginx inherits add_header only into a block that has none of its own
        if headers:
            cache_header = any(header.endswith("cache-control") for header in headers)
        for directive in block:
            if directive.name == "expires":
                expires = directive.words[1:] != ["off"]
            elif directive.name != "location" and any(INTERNAL_MEDIA_URL in word for word in directive.words[1:]):
                found.append(f"{where} sends requests to {INTERNAL_MEDIA_URL} with `{directive.name}`, unchecked")
        directory = served_directory(block)
        if directory:
            media = reaches_media(directory, media_dirs)
            if media and not internal:
                found.append(f"{where} can serve {directory} without `internal`, so nginx sends media files unchecked")
        if media and internal and (expires or cache_header):
            found.append(f"{where} sets its own cache header, which replaces the one from the application")
        for directive in block:
            if directive.block is not None:
                servers += directive.name == "server"
                visit(directive.block, " ".join(directive.words), Inherited(internal, media, expires, cache_header))

    collect_media_dirs(main_block)
    visit(main_block, "the main configuration", Inherited())
    if not servers:
        found.append("nginx -T printed no server block, so the media locations could not be checked")
    return found


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("strip-expires", "check"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if sys.argv[1] == "strip-expires":
            sys.stdout.write(strip_expires(Path(sys.argv[2]).read_text(encoding="utf-8")))
            return 0
        found = problems(sys.stdin.read(), sys.argv[2])
    except ValueError as error:
        found = [str(error)]
    for problem in found:
        print(f"Error: {problem}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
