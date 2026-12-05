"""A Media is Listed while it is public, reviewed and fully encoded (#1146)."""

from django.test import TestCase

from files.models import Media, Playlist, PlaylistMedia, listed_q
from files.tests.helpers import create_test_media, create_test_user

LISTED_CASES = [
    ("public, reviewed, encoded", {"state": "public", "is_reviewed": True, "encoding_status": "success"}, True),
    ("unlisted", {"state": "unlisted", "is_reviewed": True, "encoding_status": "success"}, False),
    ("restricted", {"state": "restricted", "is_reviewed": True, "encoding_status": "success"}, False),
    ("private", {"state": "private", "is_reviewed": True, "encoding_status": "success"}, False),
    ("not reviewed", {"state": "public", "is_reviewed": False, "encoding_status": "success"}, False),
    ("encoding pending", {"state": "public", "is_reviewed": True, "encoding_status": "pending"}, False),
    ("encoding running", {"state": "public", "is_reviewed": True, "encoding_status": "running"}, False),
    ("encoding failed", {"state": "public", "is_reviewed": True, "encoding_status": "fail"}, False),
]


class ListedConditionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        owner = create_test_user()
        playlist = Playlist.objects.create(title="Archive", user=owner)
        cls.media_by_case = {}
        for ordering, (label, fields, _) in enumerate(LISTED_CASES):
            media = create_test_media(owner, **fields)
            PlaylistMedia.objects.create(playlist=playlist, media=media, ordering=ordering)
            cls.media_by_case[label] = media
        cls.listed_pks = [cls.media_by_case[label].pk for label, _, is_listed in LISTED_CASES if is_listed]

    def test_instance_check_matches_each_case(self):
        for label, _, expected in LISTED_CASES:
            with self.subTest(label):
                self.assertIs(self.media_by_case[label].is_listed, expected)

    def test_queryset_returns_only_listed_media(self):
        self.assertCountEqual(Media.objects.listed().values_list("pk", flat=True), self.listed_pks)

    def test_condition_applies_across_a_relation(self):
        matching = PlaylistMedia.objects.filter(listed_q("media")).values_list("media_id", flat=True)

        self.assertCountEqual(matching, self.listed_pks)
