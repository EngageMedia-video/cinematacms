#!/usr/bin/env python3
"""Write the Cinemata design-system export from the repository's tokens, fonts and shared components.

Usage:
    make design-system                              # build the bundle, then run this script
    uv run python -m scripts.build_design_system    # after: npm --prefix frontend run build:design-system

The export is the file set of the team's Cinemata design-system artifact. It is
written to frontend/build/design-system/project/ and replaced on every run.
Page templates come from scripts/snapshot_design_templates.py; without them the
export has no template cards.
"""

import datetime
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from scripts.generate_color_tokens import TOKENS, TRANSPARENT, TokenError, load_tokens, palette_step, read_palette

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
CSS_DIR = FRONTEND / "src/static/css"
LIB_DIR = FRONTEND / "src/static/lib"
SOURCES = FRONTEND / "design-system"
OUTPUT = FRONTEND / "build/design-system"
BUNDLE_DIR = OUTPUT / "bundle"
SNAPSHOT_DIR = OUTPUT / "templates"
PROJECT = OUTPUT / "project"

PALETTE = CSS_DIR / "config/_light_theme.scss"
SCALES = CSS_DIR / "config/index.scss"
TEXT_STYLES = CSS_DIR / "includes/typography/_text_styles.scss"
TAILWIND = CSS_DIR / "tailwind.css"
FONT_CSS = (
    LIB_DIR / "Inter/inter.css",
    LIB_DIR / "BarlowSemiCondensed/barlow-semi-condensed.css",
    LIB_DIR / "material-icons/material-icons.css",
)
ICONS_CSS = LIB_DIR / "material-icons/material-icons.css"

NAMESPACE = "Cinemata"
REPOSITORY = "EngageMedia-video/cinematacms"
THEMES = ("dark", "light")
CONTRAST_GROUNDS = ("bg-page", "bg-surface")
MIN_TEXT_CONTRAST = 4.5
MIN_LARGE_TEXT_CONTRAST = 3
TEMPLATES = {"PageShell": "page-shell", "FilmPage": "film-page"}
TEMPLATE_CARD_HEIGHT = 780
COVER_CARD = "Cover"

# Caps from the artifact's file format.
MAX_BUNDLE_JS = 6 * 1024 * 1024
MAX_BUNDLE_CSS = 2 * 1024 * 1024
MAX_PREVIEW = 256 * 1024
TOKEN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
COMPONENT_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
CARD_GROUP = re.compile(r"[A-Za-z][A-Za-z0-9 ]*")
INLINE_UNSAFE = re.compile(r"</script|<!--|</style", re.IGNORECASE)


class ExportError(ValueError):
    pass


# ---------- tokens ----------


def relative_luminance(hex_color):
    digits = hex_color.lstrip("#")
    if len(digits) in (3, 4):
        digits = "".join(c * 2 for c in digits)
    if not re.fullmatch(r"[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", digits):
        raise ExportError(f"cannot measure the contrast of {hex_color!r}: use a hex palette step")
    channels = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(first, second):
    lighter, darker = sorted((relative_luminance(first), relative_luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def is_text_on_ground(name):
    """Text tokens meant for the page and surfaces, not for a coloured fill."""
    return name.startswith("text") and not name.startswith(("text-on-", "text-inverse"))


def contrast_note(name, values):
    ratios = [
        (ratio, f"{ratio:.1f}:1 on {ground} ({theme})")
        for theme in THEMES
        for ground in CONTRAST_GROUNDS
        if (ratio := contrast_ratio(values[name][theme], values[ground][theme])) < MIN_TEXT_CONTRAST
    ]
    if not ratios:
        return ""
    failures = ", ".join(label for _, label in ratios)
    fails_large_text = min(ratio for ratio, _ in ratios) < MIN_LARGE_TEXT_CONTRAST
    advice = (
        f"below {MIN_LARGE_TEXT_CONTRAST}:1 even large text fails, so use another token for text there."
        if fails_large_text
        else "use 24px+ or bold 19px+, or another token, there."
    )
    return f" Contrast below {MIN_TEXT_CONTRAST}:1: {failures}; {advice}"


def color_tokens(tokens_text, palette_text, usage_notes):
    """Semantic tokens as palette aliases per theme, dark first, then the palette steps."""
    tokens = load_tokens(json.loads(tokens_text))
    palette = read_palette(palette_text)
    names = {token.css_name for token in tokens}
    unknown = sorted(set(usage_notes) - names)
    if unknown:
        raise ExportError(f"usage notes for tokens that do not exist: {', '.join(unknown)}")

    def alias(value):
        return "#00000000" if value == TRANSPARENT else "{cinemata-" + palette_step(value, palette) + "}"

    def resolved(value):
        return "#00000000" if value == TRANSPARENT else palette[palette_step(value, palette)]

    values = {token.css_name: {"dark": resolved(token.dark), "light": resolved(token.light)} for token in tokens}
    semantic = []
    for token in tokens:
        name = token.css_name
        if token.description and name in usage_notes:
            raise ExportError(f"{name} has a $description in tokens.json and a usage note; keep one")
        usage = token.description or usage_notes.get(name)
        if not usage:
            raise ExportError(f"{name} has no $description in tokens.json and no usage note")
        if is_text_on_ground(name):
            usage += contrast_note(name, values)
        semantic.append(
            {"name": name, "value": {"dark": alias(token.dark), "light": alias(token.light)}, "usage": usage}
        )
    steps = [
        {
            "name": f"cinemata-{step}",
            "value": value.lower() if value.startswith("#") else value,
            "usage": "Palette step (--cinemata-*). UI code uses the semantic tokens, never a palette step directly.",
        }
        for step, value in palette.items()
    ]
    return semantic + steps


def scale_tokens(scss_text, prefix, usage_notes, fallback):
    tokens = [
        {"name": name, "value": value, "usage": usage_notes.get(name, fallback.format(name=name))}
        for name, value in re.findall(rf"--({prefix}-[a-z0-9]+):\s*([^;]+);", scss_text)
    ]
    unknown = sorted(set(usage_notes) - {token["name"] for token in tokens})
    if unknown:
        raise ExportError(f"usage notes for tokens that do not exist: {', '.join(unknown)}")
    return tokens


def first_font(stack):
    return stack.split(",")[0].strip().strip("'\"")


def font_families(tailwind_text, icons_css_text):
    """The site's `--font-*` stacks, plus the icon font."""
    families = {key: stack.strip() for key, stack in re.findall(r"--font-([a-z]+):\s*([^;]+);", tailwind_text)}
    icons = re.search(r"\.material-icons\s*\{[^}]*font-family:\s*([^;]+);", icons_css_text)
    if not families or not icons:
        raise ExportError("no --font-* stacks in tailwind.css or no .material-icons font-family")
    families["icons"] = icons[1].strip()
    return families


def text_style_groups(scss_text, families):
    """The text-style classes, grouped by their prefix (title, heading, body, caption)."""
    stacks = dict(re.findall(r"\$text-style-font-family-([a-z]+):\s*([^;]+);", scss_text))
    family_of = {}
    for variable, stack in stacks.items():
        key = next((key for key, value in families.items() if first_font(value) == first_font(stack)), None)
        if key is None:
            raise ExportError(f"$text-style-font-family-{variable} ({first_font(stack)}) has no --font-* stack")
        family_of[variable] = key
    pattern = (
        r"\.([a-z0-9-]+)\s*\{\s*@include app-text-style\("
        r"(\d+)px, \$text-style-font-family-([a-z]+), (\d+), (-?[\d.]+)(?:px)?, (\d+)px\)"
    )
    groups = {}
    for name, size, variable, weight, spacing, line_height in re.findall(pattern, scss_text):
        style = {"name": name, "fontSize": f"{size}px", "lineHeight": f"{line_height}px", "fontWeight": int(weight)}
        if float(spacing):
            style["letterSpacing"] = f"{spacing}px"
        style["family"] = family_of[variable]
        groups.setdefault(name.split("-")[0].capitalize(), []).append(style)
    if not groups:
        raise ExportError("no app-text-style classes found")
    return [{"name": name, "family": styles[0]["family"], "styles": styles} for name, styles in groups.items()]


def font_faces(css_path):
    """Each @font-face in a font stylesheet, with the font file it loads."""
    faces = []
    for block in re.findall(r"@font-face\s*\{([^}]*)\}", css_path.read_text()):
        declarations = dict(re.findall(r"([a-z-]+):\s*([^;]+);", block))
        source = re.search(r"url\(['\"]?([^'\")]+)['\"]?\)", declarations["src"])[1]
        face = {
            "family": declarations["font-family"].strip().strip("'\""),
            "file": f"fonts/{Path(source).name}",
            "weight": declarations.get("font-weight", "400").strip(),
            "style": declarations.get("font-style", "normal").strip(),
        }
        if "unicode-range" in declarations:
            face["unicodeRange"] = declarations["unicode-range"].strip()
        faces.append((face, (css_path.parent / source).resolve()))
    return faces


def check_tokens(tokens):
    color_names = [token["name"] for token in tokens["color"]["tokens"]]
    names = color_names + [token["name"] for family in ("spacing", "radius") for token in tokens[family]["tokens"]]
    invalid = [name for name in names if not TOKEN_NAME.fullmatch(name)]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if invalid or duplicates:
        raise ExportError(f"invalid token names {invalid}, duplicate token names {duplicates}")
    for token in tokens["color"]["tokens"]:
        values = token["value"].values() if isinstance(token["value"], dict) else [token["value"]]
        for value in values:
            if value.startswith("{") and value[1:-1] not in color_names:
                raise ExportError(f"{token['name']}: alias {value} names no color token")


def build_tokens(sources, usage_notes, fonts, ref, synced):
    tokens = {
        "name": NAMESPACE,
        "meta": {
            "source": "github",
            "repo": REPOSITORY,
            "ref": ref,
            "package": "frontend",
            "paths": {
                "tokens": [str(path.relative_to(ROOT)) for path in (TOKENS, PALETTE, SCALES, TEXT_STYLES, TAILWIND)],
                "fonts": [str(path.relative_to(ROOT)) for path in FONT_CSS],
            },
            "synced": synced,
        },
        "color": {
            "themes": [{"id": theme, "name": theme.capitalize()} for theme in THEMES],
            "tokens": color_tokens(sources["tokens"], sources["palette"], usage_notes["color"]),
        },
        "type": {
            "fonts": fonts,
            "families": sources["families"],
            "groups": text_style_groups(sources["text_styles"], sources["families"]),
        },
        "spacing": {
            "tokens": scale_tokens(sources["scales"], "space", usage_notes["spacing"], "Spacing scale (--{name}).")
            + scale_tokens(
                sources["scales"], "size", {}, "Size scale (--{name}): control heights, icon sizes, padding."
            ),
        },
        "radius": {
            "tokens": scale_tokens(sources["scales"], "radius", usage_notes["radius"], "Radius scale (--{name}).")
        },
    }
    check_tokens(tokens)
    return tokens


# ---------- components ----------


def check_catalog(catalog):
    components = catalog["components"]
    names = [entry["name"] for entry in components]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    invalid = [name for name in names if not COMPONENT_NAME.fullmatch(name) or name == COVER_CARD or name in TEMPLATES]
    bad_groups = [entry["group"] for entry in components if not CARD_GROUP.fullmatch(entry["group"])]
    if duplicates or invalid or bad_groups:
        raise ExportError(
            f"catalog: duplicate names {duplicates}, invalid names {invalid}, invalid groups {bad_groups}"
        )
    catalogued = {Path(entry["story"]).relative_to("src/features/shared/components").as_posix() for entry in components}
    story_files = set(catalog["storyFiles"])
    missing = sorted(story_files - catalogued)
    if missing:
        raise ExportError(
            f"story files missing from frontend/design-system/catalog.js: {', '.join(missing)}. "
            "Add each to the catalog so the design system shows it."
        )
    unknown = sorted(catalogued - story_files)
    if unknown:
        raise ExportError(f"catalog entries without a story file: {', '.join(unknown)}")


def card_marker(group, height):
    group_attribute = f'group="{group}" ' if group else ""
    return f"<!-- @dsCard {group_attribute}height={height} -->\n"


def component_preview(entry):
    return (
        card_marker(entry["group"], entry["height"])
        + "<!doctype html>\n"
        + f'<html lang="en"><head><meta charset="utf-8"><title>{entry["name"]}</title></head>\n'
        + '<body><div id="root"></div>\n'
        + f"<script>window.{NAMESPACE}.renderStories(document.getElementById('root'), {json.dumps(entry['name'])});"
        + "</script>\n</body></html>\n"
    )


def table_cell(text):
    return " ".join(str(text).split()).replace("|", "\\|") or " "


def first_sentence_fallback(entry):
    words = entry["title"].split("/")[-1].strip() or entry["name"]
    return f"The site's shared {words} component."


def component_readme(entry):
    story_dir = Path(entry["story"]).parent.as_posix()
    lines = [f"# {entry['name']}", "", entry["description"] or first_sentence_fallback(entry), ""]
    lines += [f"Source: `frontend/{story_dir}/`, stories in `frontend/{entry['story']}`.", ""]
    if entry["hasComponent"]:
        lines += [
            f"Mount the component with "
            f"`{NAMESPACE}.mount(element, {NAMESPACE}.React.createElement({NAMESPACE}.{entry['name']}, props))`.",
            "",
        ]
    lines += [
        f"Render the stories on this card with `{NAMESPACE}.renderStories(element, {json.dumps(entry['name'])})`.",
        f"Access an individual story with `{NAMESPACE}.stories.{entry['name']}.<Story>`.",
        "",
        "## Stories",
        "",
    ]
    lines += [
        f"- {story['name']}" + (f": {story['description']}" if story["description"] else "")
        for story in entry["stories"]
    ]
    if entry["props"]:
        lines += ["", "## Props", "", "| Prop | Type | Default | Description |", "|---|---|---|---|"]
        lines += [
            f"| `{prop['name']}` | {table_cell(prop['type'])} | {table_cell(prop['defaultValue'])} "
            f"| {table_cell(prop['description'])} |"
            for prop in entry["props"]
        ]
    return "\n".join(lines) + "\n"


def template_preview(slug, caption):
    return (
        card_marker("Templates", TEMPLATE_CARD_HEIGHT)
        + "<!doctype html>\n"
        + '<html lang="en"><head><meta charset="utf-8"><style>'
        + ".frame{width:1008px;height:717px;overflow:hidden;border-radius:var(--radius-8)}"
        + ".frame>div{width:1440px;height:1024px;transform:scale(.7);transform-origin:0 0}"
        + "</style></head>\n"
        + '<body class="p-6"><div class="frame"><div id="template"></div></div>\n'
        + f'<p class="body-body-12-regular text-text-muted">{caption}</p>\n'
        + f"<script>fetch('../../templates/{slug}.html').then((response) => response.text()).then((html) => {{"
        + "document.getElementById('template').innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;"
        + "});</script>\n</body></html>\n"
    )


def fonts_css(fonts):
    rules = []
    for face in fonts:
        declarations = [
            f"font-family: '{face['family']}'",
            f"font-style: {face['style']}",
            f"font-weight: {face['weight']}",
            "font-display: swap",
            f"src: url('../{face['file']}') format('woff2')",
        ]
        if "unicodeRange" in face:
            declarations.append(f"unicode-range: {face['unicodeRange']}")
        rules.append("@font-face {\n\t" + ";\n\t".join(declarations) + ";\n}\n")
    return "\n".join(rules)


# ---------- bundle ----------


def check_inline_safe(text, label):
    match = INLINE_UNSAFE.search(text)
    if match:
        raise ExportError(f"{label} contains {match[0]!r}, which ends or escapes an inline <script> or <style>")


def check_size(text, limit, label):
    size = len(text.encode())
    if size > limit:
        raise ExportError(f"{label} is {size} bytes; the artifact allows {limit}")


def bundle_js(code, component_names):
    header = {"format": 4, "namespace": NAMESPACE, "components": [{"name": name} for name in component_names]}
    text = f"/* @ds-bundle: {json.dumps(header, separators=(',', ':'))} */\n{code}"
    check_inline_safe(text, "components/bundle.js")
    check_size(text, MAX_BUNDLE_JS, "components/bundle.js")
    return text


# ---------- export ----------


def git_ref():
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()

    ref = f"{git('rev-parse', '--abbrev-ref', 'HEAD')}@{git('rev-parse', '--short', 'HEAD')}"
    return f"{ref}+uncommitted" if git("status", "--porcelain") else ref


def read_sources():
    return {
        "tokens": TOKENS.read_text(),
        "palette": PALETTE.read_text(),
        "scales": SCALES.read_text(),
        "text_styles": TEXT_STYLES.read_text(),
        "families": font_families(TAILWIND.read_text(), ICONS_CSS.read_text()),
    }


def collect_fonts():
    faces = [face for css_path in FONT_CSS for face in font_faces(css_path)]
    files = {}
    for face, source in faces:
        if files.setdefault(face["file"], source) != source:
            raise ExportError(f"two font files publish as {face['file']}: {files[face['file']]} and {source}")
    return [face for face, _ in faces], files


def export_files(catalog, bundle_code, bundle_css, tokens, snapshots):
    """Every text file of the export, by its path in the artifact."""
    check_catalog(catalog)
    components = catalog["components"]
    files = {
        "README.md": (SOURCES / "README.md").read_text(),
        "tokens.json": json.dumps(tokens, indent=1, ensure_ascii=False) + "\n",
        "components/bundle.js": bundle_js(bundle_code, [entry["name"] for entry in components]),
        "components/bundle.css": bundle_css,
        f"components/{COVER_CARD}/preview.html": (SOURCES / "cover.html").read_text(),
    }
    check_size(bundle_css, MAX_BUNDLE_CSS, "components/bundle.css")
    check_inline_safe(bundle_css, "components/bundle.css")
    for entry in components:
        files[f"components/{entry['name']}/preview.html"] = component_preview(entry)
        files[f"components/{entry['name']}/README.md"] = component_readme(entry)
    for card, slug in TEMPLATES.items():
        if slug not in snapshots:
            continue
        files[f"templates/{slug}.html"] = snapshots[slug]
        readme = (SOURCES / f"templates/{card}.md").read_text()
        files[f"components/{card}/README.md"] = readme
        caption = f"templates/{slug}.html, a 1440×1024 snapshot of cinemata.org shown at 70%."
        files[f"components/{card}/preview.html"] = template_preview(slug, caption)
    if snapshots:
        files["templates/fonts.css"] = fonts_css(tokens["type"]["fonts"])
    for path, text in files.items():
        if path.endswith("preview.html"):
            check_size(text, MAX_PREVIEW, path)
            if not text.startswith("<!-- @dsCard "):
                raise ExportError(f"{path} must start with the @dsCard marker line")
    return files


def main():
    try:
        catalog = json.loads((BUNDLE_DIR / "catalog.json").read_text())
        bundle_code = (BUNDLE_DIR / "bundle.js").read_text()
        bundle_css = (BUNDLE_DIR / "bundle.css").read_text()
    except FileNotFoundError as error:
        print(f"{error.filename} is missing. Run: npm --prefix frontend run build:design-system", file=sys.stderr)
        return 1
    snapshots = {
        slug: path.read_text() for slug in TEMPLATES.values() if (path := SNAPSHOT_DIR / f"{slug}.html").exists()
    }
    try:
        fonts, font_files = collect_fonts()
        usage_notes = json.loads((SOURCES / "token-usage.json").read_text())
        synced = datetime.datetime.now(datetime.UTC).date().isoformat()
        tokens = build_tokens(read_sources(), usage_notes, fonts, git_ref(), synced)
        files = export_files(catalog, bundle_code, bundle_css, tokens, snapshots)
    except (ExportError, TokenError) as error:
        print(f"design-system export: {error}", file=sys.stderr)
        return 1

    if PROJECT.exists():
        shutil.rmtree(PROJECT)
    for path, text in files.items():
        target = PROJECT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    for path, source in font_files.items():
        (PROJECT / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, PROJECT / path)

    print(
        f"wrote {PROJECT.relative_to(ROOT)}: {len(tokens['color']['tokens'])} colors, "
        f"{len(catalog['components'])} components, {len(font_files)} font files"
    )
    missing = [slug for slug in TEMPLATES.values() if slug not in snapshots]
    if missing:
        print(
            f"no template snapshots for {', '.join(missing)}: the export has no template cards. "
            "Run scripts/snapshot_design_templates.py to add them."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
