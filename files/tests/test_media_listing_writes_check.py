"""scripts/check_media_listing_writes.py, the CI check for ADR 0002 (#1147)."""

from django.test import SimpleTestCase

from scripts.check_media_listing_writes import ROOT, is_checked, tracked_python_files, violations

REPORTED = [
    ("attribute assignment", 'media.state = "public"', "assigns state"),
    ("augmented assignment", "media.is_reviewed |= approved", "assigns is_reviewed"),
    ("annotated assignment", 'media.encoding_status: str = "fail"', "assigns encoding_status"),
    ("tuple target", 'other, media.state = 1, "private"', "assigns state"),
    ("setattr", 'setattr(media, "is_reviewed", True)', "sets is_reviewed with setattr()"),
    ("queryset update", 'Media.objects.filter(pk=1).update(state="public")', "writes state with update()"),
    ("create", 'Media.objects.create(encoding_status="success")', "writes encoding_status with create()"),
    (
        "update_or_create",
        "Media.objects.update_or_create(is_reviewed=True)",
        "writes is_reviewed with update_or_create()",
    ),
    ("constructor", "Media(user=user, is_reviewed=True)", "writes is_reviewed with Media()"),
    (
        "update(**{...})",
        'Media.objects.filter(pk=1).update(**{"state": "public"})',
        "writes state with update() in **{",
    ),
    (
        "get_or_create defaults",
        'Media.objects.get_or_create(pk=1, defaults={"title": "x", "is_reviewed": True})',
        "writes is_reviewed with get_or_create() in defaults=",
    ),
    (
        "update_or_create create_defaults",
        'Media.objects.update_or_create(pk=1, create_defaults={"encoding_status": "success"})',
        "writes encoding_status with update_or_create() in create_defaults=",
    ),
    ("Media(**{...})", 'Media(**{"user": user, "state": "public"})', "writes state with Media() in **{"),
    ("bulk_update", 'Media.objects.bulk_update(rows, ["title", "state"])', "writes state with bulk_update()"),
    ("bulk_update fields=", 'Media.objects.bulk_update(rows, fields=("state",))', "writes state with bulk_update()"),
]

ALLOWED = [
    ("reading", 'if media.state == "public": pass'),
    ("filter", 'Media.objects.filter(state="public", is_reviewed=True)'),
    ("filter(**{...})", 'Media.objects.filter(**{"state": "public"})'),
    ("other fields in defaults", 'Media.objects.get_or_create(pk=1, defaults={"title": "x"})'),
    ("other fields in **{...}", 'Media.objects.filter(pk=1).update(**{"title": "x"})'),
    ("another field", 'media.visibility_window_state = "public"'),
    ("a local name", 'state = "private"'),
    ("setattr of another field", 'setattr(media, "title", "x")'),
    ("setattr with a computed name", "setattr(media, name, value)"),
    ("bulk_update of other fields", 'Media.objects.bulk_update(rows, ["title"])'),
]

PATHS = [
    ("files/views.py", True),
    ("uploader/views.py", True),
    ("files/media_operations.py", False),
    ("files/migrations/0040_backfill_media_published.py", False),
    ("files/tests/test_media_operations.py", False),
    ("actions/tests.py", False),
    ("uploader/test_tus.py", False),
    ("frontend/src/index.js", False),
]


class MediaListingWritesCheckTests(SimpleTestCase):
    def test_reports_each_kind_of_write(self):
        for label, code, message in REPORTED:
            with self.subTest(label):
                found = violations(f"x = 1\n{code}\n", "files/example.py")
                self.assertEqual(len(found), 1, found)
                path, line, text = found[0]
                self.assertEqual((path, line), ("files/example.py", 2))
                self.assertTrue(text.startswith(message), text)

    def test_allows_code_that_does_not_write_a_listing_field(self):
        for label, code in ALLOWED:
            with self.subTest(label):
                self.assertEqual(violations(code), [])

    def test_skips_the_operations_module_migrations_and_tests(self):
        for path, expected in PATHS:
            with self.subTest(path):
                self.assertIs(is_checked(path), expected)

    def test_the_repository_passes(self):
        found = [
            violation
            for path in tracked_python_files()
            for violation in violations((ROOT / path).read_text(encoding="utf-8"), path)
        ]

        self.assertEqual(found, [])
