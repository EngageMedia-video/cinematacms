import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

SCRIPT_WITH_SRC = re.compile(r"<script\b[^>]*\bsrc=[^>]*>", re.IGNORECASE)
# Attribute names only: "async" inside a file name such as app.async.js does not count.
NON_BLOCKING = re.compile(r"\s(defer|async)(?=[\s>/=])|\stype\s*=\s*[\"']module[\"']", re.IGNORECASE)
VIEWPORT_META = re.compile(r"<meta\b[^>]*name=[\"']viewport[\"'][^>]*>", re.IGNORECASE)
BLOCKED_ZOOM = re.compile(r"user-scalable\s*=\s*(no|0)|maximum-scale\s*=\s*1(\.0*)?\b", re.IGNORECASE)
UNESCAPED_OUTPUT = re.compile(r"\{\{\s*([^}|]+?)\s*(?:\|[^}]*?)?\|\s*safe\b|\{%\s*autoescape\s+off\s*%\}")

# Blocking scripts that predate this check. video.js must load before the inline
# player setup in root.html, and the reCAPTCHA widget expects its callback first.
# Remove an entry when its script gets defer or async.
BLOCKING_SCRIPTS = {
    ("templates/root.html", "https://vjs.zencdn.net/7.20.2/video.min.js"),
    ("templates/root.html", "lib/video-js/7.20.2/video.min.js"),
    ("templates/widgets/recaptcha_checkbox.html", "js/recaptcha-callback.js"),
    ("templates/widgets/recaptcha_checkbox.html", "/recaptcha/api.js"),
}

# Output that skips autoescaping. Each value must be HTML that staff wrote or that
# the server built, never text a visitor typed.
UNESCAPED_VALUES = {
    ("templates/cms/page.html", "page.description"): "flat page body written by staff in the admin",
    ("templates/account/snippets/auth_field.html", "field.help_text"): "help text defined in the form class",
    ("templates/account/signup.html", "UNUSUAL_COUNTRIES_JSON"): "JSON a context processor builds from settings",
}


def template_files(base):
    for path in base.rglob("templates/**/*.html"):
        parts = path.relative_to(base).parts
        if not {".venv", "node_modules", "frontend", "static", "media_files"} & set(parts):
            yield path


class TemplateScriptTests(SimpleTestCase):
    def test_external_scripts_do_not_block_rendering(self):
        """A <script src> without defer, async or type=module stops HTML parsing until it loads."""
        base = Path(settings.BASE_DIR).resolve()
        found = set()
        for path in template_files(base):
            relative = path.relative_to(base).as_posix()
            for tag in SCRIPT_WITH_SRC.findall(path.read_text(encoding="utf-8")):
                if NON_BLOCKING.search(tag):
                    continue
                known = {entry for entry in BLOCKING_SCRIPTS if entry[0] == relative and entry[1] in tag}
                if known:
                    found |= known
                else:
                    self.fail(f"{relative}: add defer or async to {tag}")
        self.assertEqual(BLOCKING_SCRIPTS - found, set(), "remove fixed entries from BLOCKING_SCRIPTS")

    def test_viewport_allows_zoom(self):
        """user-scalable=no or maximum-scale=1 stops low-vision visitors from zooming."""
        base = Path(settings.BASE_DIR).resolve()
        for path in template_files(base):
            for tag in VIEWPORT_META.findall(path.read_text(encoding="utf-8")):
                self.assertIsNone(BLOCKED_ZOOM.search(tag), f"{path.relative_to(base).as_posix()}: allow zoom in {tag}")

    def test_unescaped_output_is_listed(self):
        """|safe and autoescape off print HTML as is, so a visitor's text there becomes script."""
        base = Path(settings.BASE_DIR).resolve()
        found = set()
        for path in template_files(base):
            relative = path.relative_to(base).as_posix()
            for match in UNESCAPED_OUTPUT.finditer(path.read_text(encoding="utf-8")):
                key = (relative, match.group(1) or "autoescape off")
                self.assertIn(key, UNESCAPED_VALUES, f"{relative}: escape {match.group(0)} or list it with a reason")
                found.add(key)
        self.assertEqual(set(UNESCAPED_VALUES) - found, set(), "remove fixed entries from UNESCAPED_VALUES")
