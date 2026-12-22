"""Every page sets the top-level window.MediaCMS keys that frontend/src/features reads on it."""

import re
from functools import reduce
from pathlib import Path

from django.test import TestCase, override_settings
from waffle.models import Switch

from files.models import Playlist
from files.tests.helpers import create_test_media, create_test_user

FRONTEND = Path(__file__).resolve().parents[1] / "frontend" / "src"
FEATURES = FRONTEND / "features"
SOURCE_SUFFIXES = {".js", ".jsx", ".ts", ".tsx"}
NOT_RUNTIME = re.compile(r"\.(test|stories)\.|/(storybook|__tests__|__mocks__)/")

IDENTIFIER = r"[A-Za-z_$][\w$]*"
# window.MediaCMS.key, globalThis.MediaCMS?.key or a bare MediaCMS.key, but not an assignment to it.
FRONTEND_READ = re.compile(
    rf"(?:\b(?:window|globalThis)\s*\??\.\s*|(?<![\w$.]))MediaCMS\s*\??\.\s*({IDENTIFIER})\b(?!\s*=(?!=))"
)
# Features hand the whole window.MediaCMS object to the legacy config(glbl), which reads these keys.
WHOLE_OBJECT_READERS = {FRONTEND / "static" / "js" / "mediacms" / "config.js": re.compile(rf"\bglbl\.({IDENTIFIER})")}

SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.S)
BOOTSTRAP_LITERAL = re.compile(r"\bvar\s+MediaCMS\s*=\s*\{(.*?)\};", re.S)
LITERAL_KEY = re.compile(rf"({IDENTIFIER})\s*:")
BOOTSTRAP_ASSIGNMENT = re.compile(rf"\bMediaCMS\.({IDENTIFIER})\s*=(?!=)")

# templates/config/index.html sets these on every page root.html renders.
GLOBAL_KEYS = frozenset({"api", "contents", "features", "pages", "site", "storage", "url", "user"})

# The keys a page adds for the frontend code it runs.
PAGE_KEYS = {
    "home": frozenset(),
    "search": frozenset(),
    "profile": frozenset({"profileId"}),
    "media": frozenset({"mediaId"}),
    "restricted_media": frozenset(
        {"mediaId", "media_friendly_token", "media_owner_name", "media_owner_url", "media_poster_url"}
    ),
    "upload": frozenset({"addMediaPage"}),
    "edit_media": frozenset({"editMediaPage"}),
    "playlist": frozenset({"playlistId"}),
    "film_impact_review": frozenset({"filmImpactReviewPage"}),
}


def frontend_reads():
    keys = set()
    for file in FEATURES.rglob("*"):
        if file.suffix in SOURCE_SUFFIXES and not NOT_RUNTIME.search(file.as_posix()):
            keys.update(FRONTEND_READ.findall(file.read_text()))
    for file, read in WHOLE_OBJECT_READERS.items():
        keys.update(read.findall(file.read_text()))
    return keys


def bootstrap_keys(html):
    keys = set()
    for script in SCRIPT.findall(html):
        for literal in BOOTSTRAP_LITERAL.findall(script):
            keys.update(LITERAL_KEY.findall(literal))
        keys.update(BOOTSTRAP_ASSIGNMENT.findall(script))
    return keys


# waffle caches switches, so a shared Redis could serve a stale upload switch.
@override_settings(
    MFA_REQUIRED_ROLES=[],
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "bootstrap"}},
)
class MediaCMSBootstrapContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Switch.objects.update_or_create(name="upload_media_allowed", defaults={"active": True})
        cls.owner = create_test_user()
        cls.member = create_test_user()
        cls.curator = create_test_user(is_curator=True)
        cls.media = create_test_media(cls.owner, state="public")
        cls.restricted_media = create_test_media(cls.owner, state="restricted")
        cls.playlist = Playlist.objects.create(title="Bootstrap", user=cls.owner)

    def page_requests(self):
        """Page name to the visitor who opens it and its URL."""
        return {
            "home": (None, "/"),
            "search": (None, "/search?q=film"),
            "profile": (None, f"/user/{self.owner.username}"),
            "media": (None, f"/view?m={self.media.friendly_token}"),
            "restricted_media": (None, f"/view?m={self.restricted_media.friendly_token}"),
            "upload": (self.member, "/upload"),
            "edit_media": (self.owner, f"/edit?m={self.media.friendly_token}"),
            "playlist": (None, f"/playlist/{self.playlist.friendly_token}"),
            "film_impact_review": (self.curator, "/manage/film-impact/00000000-0000-4000-8000-000000000001/review"),
        }

    def test_every_key_the_frontend_reads_belongs_to_the_bootstrap_contract(self):
        contract = reduce(frozenset.union, PAGE_KEYS.values(), GLOBAL_KEYS)
        reads = frontend_reads()

        self.assertEqual(
            reads - contract, set(), "frontend/src/features reads these keys: add each to PAGE_KEYS with its page"
        )
        self.assertEqual(contract - reads, set(), "No frontend code reads these keys any more: remove them")

    def test_each_page_sets_the_keys_its_frontend_reads(self):
        self.assertEqual(self.page_requests().keys(), PAGE_KEYS.keys())

        for page, (visitor, url) in self.page_requests().items():
            with self.subTest(page=page):
                self.client.logout()
                if visitor is not None:
                    self.client.force_login(visitor)
                response = self.client.get(url)

                self.assertEqual(response.status_code, 200)
                missing = (GLOBAL_KEYS | PAGE_KEYS[page]) - bootstrap_keys(response.content.decode())
                self.assertEqual(missing, set(), f"{url} does not set window.MediaCMS keys")
