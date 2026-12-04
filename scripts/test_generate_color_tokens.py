import json
import unittest

from scripts.generate_color_tokens import BEGIN, END, TokenError, build

PALETTE = "body {\n\t--cinemata-white: #fff;\n\t--cinemata-pacific-deep-900: #011c34;\n}\n"
CSS = f"/* before */\n{BEGIN}\nstale\n{END}\n/* after */\n"


def color(light, dark=None):
    token = {"$type": "color", "$value": light}
    if dark:
        token["$extensions"] = {"org.cinemata.modes": {"dark": dark}}
    return token


def generate(document):
    return build(json.dumps(document), PALETTE, CSS)


class GenerateColorTokensTests(unittest.TestCase):
    def test_writes_light_dark_and_theme_blocks_between_the_markers(self):
        css = generate(
            {
                "semantic": {
                    "bg": {"surface": {"default": color("{palette.white}", "{palette.pacific-deep-900}")}},
                    "ring": {"focus": color("{palette.pacific-deep-900}")},
                },
            }
        )

        self.assertTrue(css.startswith("/* before */\n"))
        self.assertTrue(css.endswith(f"{END}\n/* after */\n"))
        self.assertNotIn("stale", css)
        light, dark = css.split("body.dark_theme {")
        self.assertIn("--bg-surface: var(--cinemata-white);", light)
        self.assertIn("--bg-surface: var(--cinemata-pacific-deep-900);", dark)
        self.assertNotIn("--ring-focus", dark.split("@theme")[0])
        self.assertIn("--color-bg-surface: var(--bg-surface);", css)

    def test_output_is_stable_when_run_twice(self):
        document = {"semantic": {"text": {"default": color("{palette.white}")}}}
        once = generate(document)
        self.assertEqual(build(json.dumps(document), PALETTE, once), once)

    def test_reads_a_last_palette_declaration_without_a_semicolon(self):
        document = {"semantic": {"text": {"default": color("{palette.white}")}}}
        css = build(json.dumps(document), ":root { --cinemata-white: #fff }", CSS)
        self.assertIn("--text: var(--cinemata-white);", css)

    def test_rejects_a_palette_step_that_does_not_exist(self):
        with self.assertRaisesRegex(TokenError, "no --cinemata-red-500"):
            generate({"semantic": {"bg": {"danger": color("{palette.red-500}")}}})

    def test_rejects_a_value_that_is_not_a_palette_step(self):
        with self.assertRaisesRegex(TokenError, "unsupported value"):
            generate({"semantic": {"bg": {"panel": color("{semantic.bg.surface}")}}})

    def test_rejects_a_group_other_than_semantic(self):
        with self.assertRaisesRegex(TokenError, "found: legacy"):
            generate({"semantic": {}, "legacy": {"bg-panel": color("{palette.white}")}})

    def test_rejects_two_tokens_with_one_css_name(self):
        with self.assertRaisesRegex(TokenError, "text-subtle"):
            generate(
                {
                    "semantic": {
                        "text": {"subtle": color("{palette.white}")},
                        "text-subtle": color("{palette.white}"),
                    }
                }
            )

    def test_rejects_css_without_the_markers(self):
        with self.assertRaisesRegex(TokenError, "markers"):
            build(json.dumps({}), PALETTE, "body {}\n")

    def test_rejects_css_with_two_generated_regions(self):
        with self.assertRaisesRegex(TokenError, "markers"):
            build(json.dumps({}), PALETTE, CSS + CSS)


if __name__ == "__main__":
    unittest.main()
