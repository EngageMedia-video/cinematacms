import unittest

from scripts.check_media_listed_predicates import is_checked, repository_violations, violations

REPORTED = [
    ("filter", 'Media.objects.filter(state="public")', "state='public' in filter()"),
    ("exclude", 'Media.objects.exclude(encoding_status="success")', "encoding_status='success' in exclude()"),
    ("get", 'Media.objects.get(pk=1, state="public")', "state='public' in get()"),
    ("through a relation", 'Comment.objects.filter(media__state="public")', "media__state='public' in filter()"),
    ("exact lookup", 'Media.objects.filter(state__exact="public")', "state__exact='public' in filter()"),
    ("Q object", 'Media.objects.filter(Q(state="public") | Q(featured=True))', "state='public' in Q()"),
    ("When", 'Case(When(media__encoding_status="success", then=1))', "media__encoding_status='success' in When()"),
    ("get_object_or_404", 'get_object_or_404(Media, state="public")', "state='public' in get_object_or_404()"),
    ("**{...}", 'Media.objects.filter(**{"state": "public"})', "state='public' in filter()"),
    (
        "annotation without a reason",
        'Media.objects.filter(state="public")  # listed-predicate-ok:',
        "without a reason",
    ),
]

NOT_REPORTED = [
    ("the shared rule", "Media.objects.listed()"),
    ("another visibility", 'Media.objects.filter(state="unlisted")'),
    ("another encoding status", 'Media.objects.exclude(encoding_status="fail")'),
    ("a list of visibilities", 'PlaylistMedia.objects.filter(media__state__in=("public", "unlisted"))'),
    ("a write", 'change_listing(media, staff, encoding_status="success")'),
    ("an attribute comparison", 'media.state == "public"'),
    ("a field of another name", 'Encoding.objects.filter(status="success")'),
    (
        "an annotation on the keyword's line",
        'qs.filter(encoding_status="success")  # listed-predicate-ok: backfills every encoded video',
    ),
    (
        "an annotation above the keyword",
        'qs.filter(\n    # listed-predicate-ok: backfills every encoded video\n    encoding_status="success",\n)',
    ),
]


class ViolationsTests(unittest.TestCase):
    def test_reports_inline_listed_predicates(self):
        for label, source, message in REPORTED:
            with self.subTest(label):
                [(_, line, found)] = violations(source)

                self.assertEqual(line, 1)
                self.assertIn(message, found)

    def test_ignores_other_queries_and_annotated_predicates(self):
        for label, source in NOT_REPORTED:
            with self.subTest(label):
                self.assertEqual(violations(source), [])

    def test_an_annotation_covers_only_the_next_line(self):
        source = 'qs.filter(\n    # listed-predicate-ok: backfill\n    pk=1,\n    encoding_status="success",\n)'

        [(_, line, _)] = violations(source)

        self.assertEqual(line, 4)


class ScopeTests(unittest.TestCase):
    def test_checks_production_modules_only(self):
        cases = [
            ("files/views.py", True),
            ("files/management/commands/backfill_video_sprites.py", True),
            ("files/tests/test_views.py", False),
            ("files/tests.py", False),
            ("actions/tests.py", False),
            ("files/migrations/0001_initial.py", False),
            ("scripts/test_check_media_listed_predicates.py", False),
            ("conftest.py", False),
            ("frontend/src/index.ts", False),
        ]
        for path, expected in cases:
            with self.subTest(path):
                self.assertIs(is_checked(path), expected)

    def test_repository_has_no_inline_listed_predicates(self):
        self.assertEqual(repository_violations(), [])


if __name__ == "__main__":
    unittest.main()
