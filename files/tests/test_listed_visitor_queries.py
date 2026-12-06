"""Search, browse and other users' profiles show only Listed media (#1146).

A public, reviewed video is Listed only once an MP4 encoding succeeds. Each test
stores one Listed film next to public, reviewed films whose encoding is pending,
running or failed, and checks that only the Listed film reaches visitors.
"""

from io import StringIO
from xml.etree import ElementTree

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase

from files import lists
from files.models import (
    Category,
    ContentSensitivity,
    Language,
    Media,
    MediaCountry,
    MediaLanguage,
    Tag,
    Topic,
)
from files.tasks import update_listings_thumbnails
from files.tests.helpers import create_test_media, create_test_user

COUNTRY_CODE, COUNTRY_TITLE = lists.video_countries[0]
LANGUAGE_CODE, LANGUAGE_TITLE = "xq", "Listed Test Language"

# Unlisted films get more views, so a query that ignores Listed would pick them first.
UNLISTED_ENCODING_CASES = [
    ("encoding pending", {"encoding_status": "pending", "views": 10}),
    ("encoding running", {"encoding_status": "running", "views": 20}),
    ("encoding failed", {"encoding_status": "fail", "views": 30}),
]


class ListedVisitorQueryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_test_user(username="listed_owner")
        Language.objects.create(code=LANGUAGE_CODE, title=LANGUAGE_TITLE)
        cls.category = Category.objects.create(title="Listed category")
        cls.tag = Tag.objects.create(title="listed-tag")
        cls.topic = Topic.objects.create(title="Listed topic")
        cls.sensitivity = ContentSensitivity.objects.create(title="Listed sensitivity")
        cls.media_language = MediaLanguage.objects.create(title=LANGUAGE_TITLE)
        cls.media_country = MediaCountry.objects.create(title=COUNTRY_TITLE)

        cls.listed = cls._film("listed", views=1)
        cls.unlisted = {label: cls._film(label, **fields) for label, fields in UNLISTED_ENCODING_CASES}
        cls.unreviewed = cls._film("unreviewed", is_reviewed=False, views=40)

    @classmethod
    def _film(cls, label, **fields):
        media = create_test_media(cls.owner, media_language=LANGUAGE_CODE, media_country=COUNTRY_CODE, **fields)
        media.category.add(cls.category)
        media.tags.add(cls.tag)
        media.topics.add(cls.topic)
        media.content_sensitivity.add(cls.sensitivity)
        Media.objects.filter(pk=media.pk).update(thumbnail=f"thumbnails/{label.replace(' ', '-')}.jpg")
        media.refresh_from_db()
        return media

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def assertOnlyListed(self, friendly_tokens):
        self.assertEqual(sorted(friendly_tokens), [self.listed.friendly_token])

    def test_search_returns_only_listed_media(self):
        response = self.client.get("/api/v1/search", {"t": self.tag.title})

        self.assertEqual(response.status_code, 200)
        self.assertOnlyListed(item["friendly_token"] for item in response.json()["results"])

    def test_search_feed_lists_only_listed_media(self):
        response = self.client.get("/rss/search", {"t": self.tag.title})

        self.assertEqual(response.status_code, 200)
        # The parsed XML is this application's own test response, not untrusted input.
        links = [item.findtext("link") for item in ElementTree.fromstring(response.content).iter("item")]  # noqa: S314
        self.assertOnlyListed(link.rsplit("?m=", 1)[1] for link in links)

    def test_browse_counts_include_only_listed_media(self):
        counted = [
            ("category", self.category, self.category.update_category_media),
            ("tag", self.tag, self.tag.update_tag_media),
            ("topic", self.topic, self.topic.update_tag_media),
            ("content sensitivity", self.sensitivity, self.sensitivity.update_sensitivity_media),
            ("language", self.media_language, self.media_language.update_language_media),
            ("country", self.media_country, self.media_country.update_country_media),
        ]
        for label, listing, update_count in counted:
            with self.subTest(label):
                update_count()
                listing.refresh_from_db()
                self.assertEqual(listing.media_count, 1)

    def test_country_list_counts_only_listed_media(self):
        response = self.client.get("/api/v1/countries")

        self.assertEqual(response.status_code, 200)
        country = next(item for item in response.json() if item["title"] == COUNTRY_TITLE)
        self.assertEqual(country["media_count"], 1)

    def test_listing_thumbnails_come_only_from_listed_media(self):
        update_listings_thumbnails()

        for listing in (self.category, self.tag, self.topic, self.media_language, self.media_country):
            with self.subTest(type(listing).__name__):
                listing.refresh_from_db()
                self.assertEqual(listing.listings_thumbnail, self.listed.thumbnail_url)

    def test_listing_without_listed_media_loses_its_stored_thumbnail(self):
        country_code, country_title = lists.video_countries[1]
        Language.objects.create(code="xr", title="Unlisted Test Language")
        stale = {"listings_thumbnail": "/media/thumbnails/stale.jpg"}
        listings = [
            Category.objects.create(title="Unlisted category", **stale),
            Tag.objects.create(title="unlisted-tag", **stale),
            Topic.objects.create(title="Unlisted topic", **stale),
            MediaLanguage.objects.create(title="Unlisted Test Language", **stale),
            MediaCountry.objects.create(title=country_title, **stale),
        ]
        film = create_test_media(self.owner, encoding_status="fail", media_language="xr", media_country=country_code)
        film.category.add(listings[0])
        film.tags.add(listings[1])
        film.topics.add(listings[2])

        update_listings_thumbnails()

        for listing in listings:
            with self.subTest(type(listing).__name__):
                listing.refresh_from_db()
                self.assertEqual(listing.listings_thumbnail, "")

    def test_unmapped_language_and_unknown_country_lose_their_stored_thumbnail(self):
        # No Media can match a title without a language code or a known country.
        stale = {"listings_thumbnail": "/media/thumbnails/stale.jpg"}
        listings = [
            MediaLanguage.objects.create(title="Language without a code", **stale),
            MediaCountry.objects.create(title="Country not in the list", **stale),
        ]

        update_listings_thumbnails()

        for listing in listings:
            with self.subTest(type(listing).__name__):
                listing.refresh_from_db()
                self.assertEqual(listing.listings_thumbnail, "")

    def test_listing_keeps_its_thumbnail_when_an_earlier_listing_used_its_listed_film(self):
        shared = Tag.objects.create(title="shared-tag", listings_thumbnail="/media/thumbnails/kept.jpg")
        self.listed.tags.add(shared)
        # Tags are processed by media_count, so the main tag takes the only Listed film first.
        Tag.objects.filter(pk=self.tag.pk).update(media_count=5)
        Tag.objects.filter(pk=shared.pk).update(media_count=0)

        update_listings_thumbnails()

        shared.refresh_from_db()
        self.tag.refresh_from_db()
        self.assertEqual(self.tag.listings_thumbnail, self.listed.thumbnail_url)
        self.assertEqual(shared.listings_thumbnail, "/media/thumbnails/kept.jpg")

    def test_fallback_thumbnails_come_only_from_listed_media(self):
        for listing in (self.category, self.tag):
            with self.subTest(type(listing).__name__):
                type(listing).objects.filter(pk=listing.pk).update(listings_thumbnail="")
                listing.refresh_from_db()
                self.assertEqual(listing.thumbnail_url, self.listed.thumbnail_url)

    def test_recompute_command_resets_every_stored_count_to_listed_media(self):
        listings = (self.category, self.tag, self.topic, self.sensitivity, self.media_language, self.media_country)
        for listing in listings:
            type(listing).objects.filter(pk=listing.pk).update(media_count=99)

        output = StringIO()
        call_command("recompute_listing_counts", stdout=output)

        for listing in listings:
            with self.subTest(type(listing).__name__):
                listing.refresh_from_db()
                self.assertEqual(listing.media_count, 1)
        self.assertIn("Recomputed 1 tags", output.getvalue())

    def test_populate_commands_count_only_listed_media(self):
        commands = [
            ("populate_media_languages", rf"{LANGUAGE_TITLE} \(current count: \d+, actual: 1\)"),
            ("populate_media_countries", rf"{COUNTRY_TITLE} \(code: {COUNTRY_CODE}, current count: \d+, actual: 1\)"),
        ]
        for command, expected in commands:
            with self.subTest(command):
                output = StringIO()
                call_command(command, "--dry-run", stdout=output)
                self.assertRegex(output.getvalue(), expected)

        call_command("populate_media_countries", stdout=StringIO())
        self.media_country.refresh_from_db()
        self.assertEqual(self.media_country.media_count, 1)

    def test_visitor_sees_only_listed_media_on_another_users_profile(self):
        response = self.client.get("/api/v1/media", {"author": self.owner.username})

        self.assertEqual(response.status_code, 200)
        self.assertOnlyListed(item["friendly_token"] for item in response.json()["results"])

    def test_owner_still_sees_all_their_media_on_their_profile(self):
        self.client.force_login(self.owner)

        response = self.client.get("/api/v1/media", {"author": self.owner.username})

        self.assertEqual(response.status_code, 200)
        expected = [self.listed, self.unreviewed, *self.unlisted.values()]
        self.assertCountEqual(
            [item["friendly_token"] for item in response.json()["results"]],
            [media.friendly_token for media in expected],
        )
