import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase

from files.admin import PageAdminForm

# First release that fixes GHSA-4pv6-c8h9-q8v6, GHSA-4fq4-f4jg-3vmx and GHSA-hr8p-3p6h-9fw3.
MINIMUM_SAFE_VERSION = (8, 11, 1)


class PageAdminEditorTests(SimpleTestCase):
    def setUp(self):
        script_urls = re.findall(r'src="([^"]+/tinymce\.min\.js)"', str(PageAdminForm().media))
        self.assertEqual(len(script_urls), 1)
        self.editor_script = Path(finders.find(script_urls[0].removeprefix(settings.STATIC_URL)))

    def test_editor_script_has_the_known_xss_fixes(self):
        header = re.search(r"TinyMCE version (\d+)\.(\d+)\.(\d+)", self.editor_script.read_text(encoding="utf-8"))

        self.assertGreaterEqual(tuple(map(int, header.groups())), MINIMUM_SAFE_VERSION)

    def test_every_configured_plugin_ships_with_the_editor_script(self):
        for plugin in settings.TINYMCE_DEFAULT_CONFIG["plugins"].split(","):
            with self.subTest(plugin=plugin):
                self.assertTrue((self.editor_script.parent / "plugins" / plugin / "plugin.min.js").is_file())
