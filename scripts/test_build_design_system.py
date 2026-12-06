import json
import unittest

from scripts.build_design_system import ExportError, build_tokens, export_files
from scripts.generate_color_tokens import TokenError

PALETTE = "body {\n\t--cinemata-white: #FFF;\n\t--cinemata-grey-400: #9aa5b1;\n\t--cinemata-grey-500: #888888;\n\t--cinemata-pacific-deep-900: #011c34;\n}\n"
SCALES = ":root {\n\t--space-xs: 4px;\n\t--size-8: 8px;\n\t--radius-4: 4px;\n}\n"
TEXT_STYLES = (
    "$text-style-font-family-inter: 'Inter', sans-serif;\n"
    ".body-body-14-regular { @include app-text-style(14px, $text-style-font-family-inter, 400, 0, 20px); }\n"
)
FAMILIES = {"sans": "'Inter', sans-serif", "icons": "'Material Icons'"}
NO_NOTES = {"color": {}, "spacing": {}, "radius": {}}
STORY = "src/features/shared/components/Button/Button.stories.jsx"


def color(light, dark, description="Described."):
    token = {"$type": "color", "$value": light, "$extensions": {"org.cinemata.modes": {"dark": dark}}}
    if description:
        token["$description"] = description
    return token


def semantic(**extra):
    return {
        "semantic": {
            "bg": {
                "page": {"default": color("{palette.white}", "{palette.pacific-deep-900}")},
                "surface": {"default": color("{palette.white}", "{palette.pacific-deep-900}")},
            },
            "text": {
                "primary": {"default": color("{palette.pacific-deep-900}", "{palette.white}")},
                "muted": {"default": color("{palette.grey-400}", "{palette.grey-400}")},
            },
            **extra,
        }
    }


def tokens_for(document, notes=NO_NOTES, scales=SCALES):
    sources = {
        "tokens": json.dumps(document),
        "palette": PALETTE,
        "scales": scales,
        "text_styles": TEXT_STYLES,
        "families": FAMILIES,
    }
    return build_tokens(sources, notes, [], "main@abc1234", "2026-01-01")


def by_name(tokens):
    return {token["name"]: token for token in tokens["color"]["tokens"]}


def catalog_entry(name="Button", story=STORY):
    return {
        "name": name,
        "group": "Actions",
        "height": 320,
        "story": story,
        "hasComponent": True,
        "title": "Shared/Button",
        "description": "",
        "props": [{"name": "variant", "description": "Look | role", "type": "string", "defaultValue": "'primary'"}],
        "stories": [{"name": "Primary", "description": ""}],
    }


def export(components, story_files, bundle_code="window.Cinemata = {};", snapshots=None):
    catalog = {"components": components, "storyFiles": story_files}
    return export_files(catalog, bundle_code, "body{}", tokens_for(semantic()), snapshots or {})


class TokenExportTests(unittest.TestCase):
    def test_color_tokens_are_a_list_of_palette_aliases_with_dark_first(self):
        tokens = tokens_for(semantic())

        self.assertEqual([theme["id"] for theme in tokens["color"]["themes"]], ["dark", "light"])
        self.assertIsInstance(tokens["color"]["tokens"], list)
        colors = by_name(tokens)
        self.assertEqual(list(colors["bg-page"]["value"]), ["dark", "light"])
        self.assertEqual(
            colors["bg-page"]["value"], {"dark": "{cinemata-pacific-deep-900}", "light": "{cinemata-white}"}
        )
        self.assertEqual(colors["cinemata-white"]["value"], "#fff")

    def test_every_alias_names_a_color_token(self):
        colors = by_name(tokens_for(semantic()))

        aliases = {
            value[1:-1]
            for token in colors.values()
            if isinstance(token["value"], dict)
            for value in token["value"].values()
        }
        self.assertTrue(aliases)
        self.assertLessEqual(aliases, set(colors))

    def test_token_names_are_unique_across_families(self):
        tokens = tokens_for(semantic())
        names = [token["name"] for family in ("color", "spacing", "radius") for token in tokens[family]["tokens"]]

        self.assertEqual(len(names), len(set(names)))
        with self.assertRaisesRegex(ExportError, "duplicate token names \\['space-xs'\\]"):
            tokens_for(semantic(), scales=SCALES + ":root { --space-xs: 8px; }\n")

    def test_text_below_contrast_carries_a_note_and_readable_text_does_not(self):
        colors = by_name(tokens_for(semantic()))

        self.assertIn("Contrast below 4.5:1", colors["text-muted"]["usage"])
        self.assertIn("(light)", colors["text-muted"]["usage"])
        self.assertEqual(colors["text-primary"]["usage"], "Described.")

    def test_text_below_large_text_contrast_is_not_advised_for_large_text(self):
        document = semantic()
        document["semantic"]["text"]["subtle"] = {"default": color("{palette.grey-500}", "{palette.white}")}
        document["semantic"]["text"]["required"] = {"default": color("{palette.grey-400}", "{palette.white}")}
        colors = by_name(tokens_for(document))

        self.assertIn("use 24px+ or bold 19px+", colors["text-subtle"]["usage"])
        self.assertNotIn("24px+", colors["text-muted"]["usage"])
        self.assertIn("below 3:1 even large text fails", colors["text-muted"]["usage"])
        self.assertIn("Contrast below 4.5:1", colors["text-required"]["usage"])

    def test_unknown_palette_step_fails(self):
        document = semantic(ring={"focus": color("{palette.nope-100}", "{palette.white}")})

        with self.assertRaisesRegex(TokenError, "nope-100"):
            tokens_for(document)

    def test_token_needs_exactly_one_usage(self):
        undescribed = semantic(ring={"focus": color("{palette.white}", "{palette.white}", description="")})

        with self.assertRaisesRegex(ExportError, "ring-focus has no \\$description"):
            tokens_for(undescribed)
        with self.assertRaisesRegex(ExportError, "ring-focus has a \\$description"):
            tokens_for(
                semantic(ring={"focus": color("{palette.white}", "{palette.white}")}),
                {**NO_NOTES, "color": {"ring-focus": "Note."}},
            )
        with self.assertRaisesRegex(ExportError, "usage notes for tokens that do not exist: ring-gone"):
            tokens_for(semantic(), {**NO_NOTES, "color": {"ring-gone": "Note."}})


class ComponentExportTests(unittest.TestCase):
    def test_each_component_gets_a_marked_preview_and_a_readme(self):
        files = export([catalog_entry()], ["Button/Button.stories.jsx"])

        preview = files["components/Button/preview.html"]
        self.assertTrue(preview.startswith('<!-- @dsCard group="Actions" height=320 -->\n'))
        self.assertIn("window.Cinemata.renderStories(document.getElementById('root'), \"Button\")", preview)
        readme = files["components/Button/README.md"]
        self.assertIn("The site's shared Button component.", readme)
        self.assertIn("Cinemata.React.createElement(Cinemata.Button, props)", readme)
        self.assertIn("| `variant` | string | 'primary' | Look \\| role |", readme)
        self.assertIn("- Primary", readme)

    def test_story_group_only_documents_supported_story_rendering(self):
        entry = catalog_entry("UploadMedia", "src/features/shared/components/UploadMedia/UploadMedia.stories.jsx")
        entry["hasComponent"] = False
        files = export([entry], ["UploadMedia/UploadMedia.stories.jsx"])

        readme = files["components/UploadMedia/README.md"]
        self.assertIn('Cinemata.renderStories(element, "UploadMedia")', readme)
        self.assertNotIn("React.createElement(Cinemata.UploadMedia", readme)

    def test_bundle_header_lists_the_components(self):
        bundle = export([catalog_entry()], ["Button/Button.stories.jsx"])["components/bundle.js"]

        header, code = bundle.split("\n", 1)
        self.assertEqual(
            json.loads(header.removeprefix("/* @ds-bundle: ").removesuffix(" */")),
            {"format": 4, "namespace": "Cinemata", "components": [{"name": "Button"}]},
        )
        self.assertEqual(code, "window.Cinemata = {};")

    def test_bundle_that_would_break_an_inline_script_fails(self):
        for unsafe in ("'<!--'", "'</script>'"):
            with self.subTest(unsafe=unsafe), self.assertRaisesRegex(ExportError, "inline <script>"):
                export([catalog_entry()], ["Button/Button.stories.jsx"], bundle_code=f"console.log({unsafe});")

    def test_story_file_missing_from_the_catalog_fails(self):
        with self.assertRaisesRegex(
            ExportError, "missing from frontend/design-system/catalog.js: Tooltip/Tooltip.stories.jsx"
        ):
            export([catalog_entry()], ["Button/Button.stories.jsx", "Tooltip/Tooltip.stories.jsx"])

    def test_catalog_entry_without_a_story_file_fails(self):
        with self.assertRaisesRegex(ExportError, "without a story file: Button/Button.stories.jsx"):
            export([catalog_entry()], [])

    def test_reserved_and_duplicate_names_fail(self):
        for components in ([catalog_entry("Cover")], [catalog_entry(), catalog_entry()]):
            with self.subTest(names=[entry["name"] for entry in components]), self.assertRaises(ExportError):
                export(components, ["Button/Button.stories.jsx"])

    def test_template_cards_appear_only_with_snapshots(self):
        without = export([catalog_entry()], ["Button/Button.stories.jsx"])
        with_shell = export([catalog_entry()], ["Button/Button.stories.jsx"], snapshots={"page-shell": "<html></html>"})

        self.assertFalse([path for path in without if path.startswith("templates/") or "PageShell" in path])
        self.assertEqual(with_shell["templates/page-shell.html"], "<html></html>")
        self.assertTrue(with_shell["components/PageShell/preview.html"].startswith('<!-- @dsCard group="Templates" '))
        self.assertIn("templates/fonts.css", with_shell)
        self.assertNotIn("components/FilmPage/preview.html", with_shell)


if __name__ == "__main__":
    unittest.main()
