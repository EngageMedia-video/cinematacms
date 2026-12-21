import tempfile
import unittest
from pathlib import Path

from scripts.check_frontend_api_paths import undocumented_paths

SCHEMA = """
openapi: 3.0.3
paths:
  /api/v1/media:
    get: {}
  /api/v1/media/{friendly_token}:
    get: {}
  /api/v1/media/{friendly_token}/private-journal:
    get: {}
  /api/v1/notifications/:
    get: {}
  /api/v1/notifications/{notification_id}/read/:
    patch: {}
"""


def check(code, name="hooks/useThing.js"):
    with tempfile.TemporaryDirectory() as features:
        file = Path(features) / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(code)
        return undocumented_paths(Path(features), SCHEMA)


class CheckFrontendApiPathsTests(unittest.TestCase):
    def test_accepts_documented_paths_with_query_strings(self):
        code = "fetch('/api/v1/media?show=latest');\nfetch(\"/api/v1/notifications/\");\n"
        self.assertEqual(check(code), [])

    def test_reports_a_fetch_to_a_path_the_schema_does_not_document(self):
        self.assertEqual(
            check("const a = 1;\nfetch('/api/v1/does-not-exist');\n"),
            ["hooks/useThing.js:2: '/api/v1/does-not-exist'"],
        )

    def test_a_template_expression_fills_one_parameter_segment(self):
        code = "fetch(`/api/v1/media/${encodeURIComponent(token)}`);\nfetch(`/api/v1/notifications/${id}/read/`);\n"
        self.assertEqual(check(code), [])

    def test_a_concrete_segment_matches_a_parameter(self):
        self.assertEqual(check("fetch('/api/v1/media/abc123');"), [])

    def test_trailing_slashes_must_match_the_schema(self):
        self.assertEqual(
            check("fetch('/api/v1/media/');\nfetch(`/api/v1/notifications/${id}/read`);\n"),
            ["hooks/useThing.js:1: '/api/v1/media/'", "hooks/useThing.js:2: `/api/v1/notifications/${id}/read`"],
        )

    def test_an_expression_inside_a_segment_checks_only_the_static_start(self):
        code = "const base = `/api/v1/media/${t}/private-journal${\n\tuid ? `/${uid}` : ''\n}`;\n"
        self.assertEqual(check(code), [])
        self.assertEqual(
            check("fetch(`/api/v1/media/${t}/journal${suffix}`);"),
            ["hooks/useThing.js:1: `/api/v1/media/${t}/journal${suffix}`"],
        )

    def test_a_literal_it_cannot_read_fails_the_check(self):
        self.assertEqual(
            check("fetch(`/api/v1/media/${token);\n"),
            ["hooks/useThing.js: cannot read an /api/ literal at line 1: a ${...} expression is not closed"],
        )

    def test_checks_typescript_and_ignores_other_files(self):
        self.assertEqual(check("fetch('/api/v1/nope');", "api.ts"), ["api.ts:1: '/api/v1/nope'"])
        self.assertEqual(check("fetch('/api/v1/nope');", "notes.md"), [])


if __name__ == "__main__":
    unittest.main()
