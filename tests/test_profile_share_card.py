import math
import tempfile
from copy import deepcopy
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from PIL import Image

from files.models import CommunityImpact
from files.tests.helpers import create_test_media
from users.models import User
from users.share_card import initials, joined_label, profile_share_image, visual_order, wrap_text

HERMETIC_DJANGO_VITE = deepcopy(settings.DJANGO_VITE)
HERMETIC_DJANGO_VITE["default"]["dev_mode"] = True
HOST = "https://cinemata.example"


class _MetaTagParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = {}

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        key = attributes.get("property") or attributes.get("name")
        if tag == "meta" and key:
            self.tags[key] = attributes.get("content")


def meta_tags(response):
    parser = _MetaTagParser()
    parser.feed(response.content.decode())
    return parser.tags


@override_settings(DJANGO_VITE=HERMETIC_DJANGO_VITE, FRONTEND_HOST=HOST)
class ProfileShareCardTestCase(TestCase):
    def setUp(self):
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        self.media_root = Path(media_root.name)
        media_settings = override_settings(MEDIA_ROOT=f"{media_root.name}/")
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        self.member = User.objects.create_user(username="jen", password="sample-password-849", name="Jen Tarnate")

    def add_impact(self, media, *, status=CommunityImpact.APPROVED, category=CommunityImpact.SCREENING):
        submitter, _ = User.objects.get_or_create(username="impact-submitter")
        CommunityImpact.objects.create(
            media=media,
            user=submitter,
            category=category,
            status=status,
            title="Screening",
            event_date=date(2026, 6, 30),
        )

    def shared_tags(self):
        return meta_tags(self.client.get(self.member.get_absolute_url()))

    def card_file(self, tags):
        prefix = f"{HOST}{settings.MEDIA_URL}profile_cards/"
        self.assertTrue(tags["og:image"].startswith(prefix), tags["og:image"])
        return self.media_root / "profile_cards" / tags["og:image"].removeprefix(prefix).split("?")[0]


class ProfileShareCardTests(ProfileShareCardTestCase):
    def test_a_shared_profile_link_previews_the_members_card(self):
        tags = self.shared_tags()

        with Image.open(self.card_file(tags)) as card:
            self.assertEqual((card.format, card.size), ("JPEG", (1200, 630)))
        self.assertEqual(tags["og:image:width"], "1200")
        self.assertEqual(tags["og:image:height"], "630")
        self.assertEqual(tags["og:url"], f"{HOST}{self.member.get_absolute_url()}")
        self.assertEqual(tags["og:site_name"], settings.PORTAL_NAME)
        self.assertEqual(tags["twitter:card"], "summary_large_image")
        self.assertEqual(tags["twitter:image"], tags["og:image"])
        self.assertEqual(tags["og:image:alt"], f"Jen Tarnate's profile on {settings.PORTAL_NAME}")
        self.assertEqual(tags["twitter:image:alt"], tags["og:image:alt"])

    def test_a_new_listed_film_redraws_the_card_and_drops_the_old_one(self):
        before = self.card_file(self.shared_tags())

        create_test_media(self.member)
        after = self.card_file(self.shared_tags())

        self.assertNotEqual(after, before)
        self.assertTrue(after.exists())
        self.assertFalse(before.exists())

    def test_a_request_that_read_the_member_before_a_change_keeps_the_new_card(self):
        read_before_the_change = User.objects.get(pk=self.member.pk)
        User.objects.filter(pk=self.member.pk).update(name="Jen Tarnate Collective")
        new_card_url = self.shared_tags()["og:image"]

        share_image = profile_share_image(read_before_the_change)

        self.assertTrue(self.card_file({"og:image": new_card_url}).exists())
        self.assertEqual(f"{HOST}{share_image.url}", new_card_url)

    def test_an_older_card_that_could_not_be_removed_is_removed_by_the_next_view(self):
        older = self.card_file(self.shared_tags())
        create_test_media(self.member)
        unlink = Path.unlink

        def fail_for_the_older_card(path, *args, **kwargs):
            if path == older:
                raise PermissionError
            return unlink(path, *args, **kwargs)

        with (
            mock.patch("pathlib.Path.unlink", autospec=True, side_effect=fail_for_the_older_card),
            self.assertLogs("users.share_card", "WARNING"),
        ):
            self.shared_tags()
        current = self.card_file(self.shared_tags())

        self.assertTrue(current.exists())
        self.assertFalse(older.exists())

    def test_films_visitors_cannot_open_leave_the_card_unchanged(self):
        before = self.shared_tags()["og:image"]

        create_test_media(self.member, state="private")
        create_test_media(self.member, state="unlisted")
        create_test_media(self.member, is_reviewed=False)
        create_test_media(self.member, encoding_status="fail")

        self.assertEqual(self.shared_tags()["og:image"], before)

    def test_an_approved_impact_entry_redraws_the_card(self):
        film = create_test_media(self.member)
        before = self.shared_tags()["og:image"]

        self.add_impact(film)

        self.assertNotEqual(self.shared_tags()["og:image"], before)

    def test_impact_entries_the_impact_tab_hides_leave_the_card_unchanged(self):
        film = create_test_media(self.member)
        before = self.shared_tags()["og:image"]

        self.add_impact(film, status=CommunityImpact.WAITING_APPROVAL)
        self.add_impact(create_test_media(self.member, state="private"))
        self.add_impact(film, category=CommunityImpact.SAVES)
        self.add_impact(film, category=CommunityImpact.CURATED)

        self.assertEqual(self.shared_tags()["og:image"], before)

    def test_a_name_no_bundled_font_covers_shares_the_generic_banner(self):
        User.objects.filter(pk=self.member.pk).update(name="አበበ በቀለ")

        with self.assertLogs("users.share_card", "WARNING") as logs:
            tags = self.shared_tags()

        self.assertEqual(tags["og:image"], f"{HOST}{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png")
        self.assertNotIn("og:image:width", tags)
        self.assertFalse((self.media_root / "profile_cards").exists())
        self.assertIn("no bundled font covers a character", logs.output[0])
        self.assertNotIn("አበበ", logs.output[0])

    def test_a_name_no_bundled_font_covers_removes_the_card_of_the_earlier_name(self):
        earlier_card = self.card_file(self.shared_tags())
        User.objects.filter(pk=self.member.pk).update(name="አበበ በቀለ")

        with self.assertLogs("users.share_card", "WARNING"):
            tags = self.shared_tags()

        self.assertEqual(tags["og:image"], f"{HOST}{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png")
        self.assertFalse(earlier_card.exists())

    def test_an_earlier_card_that_could_not_be_removed_is_removed_by_the_next_view_of_the_banner(self):
        earlier_card = self.card_file(self.shared_tags())
        User.objects.filter(pk=self.member.pk).update(name="አበበ በቀለ")

        with (
            mock.patch("pathlib.Path.unlink", autospec=True, side_effect=PermissionError),
            self.assertLogs("users.share_card", "WARNING") as logs,
        ):
            response = self.client.get(self.member.get_absolute_url())
        self.assertTrue(earlier_card.exists())
        with self.assertLogs("users.share_card", "WARNING"):
            self.shared_tags()

        self.assertEqual(response.status_code, 200)
        self.assertIn("Profile share cards could not be removed: PermissionError", logs.output[-1])
        self.assertFalse(earlier_card.exists())

    def test_a_request_that_read_an_undrawable_name_keeps_the_card_of_the_name_that_replaced_it(self):
        User.objects.filter(pk=self.member.pk).update(name="አበበ በቀለ")
        read_before_the_change = User.objects.get(pk=self.member.pk)
        User.objects.filter(pk=self.member.pk).update(name="Abebe Bekele")
        new_card = self.card_file(self.shared_tags())

        with self.assertLogs("users.share_card", "WARNING"):
            profile_share_image(read_before_the_change)

        self.assertTrue(new_card.exists())

    def test_names_in_the_scripts_of_the_sites_languages_get_a_card(self):
        # The scripts of the languages files.management.commands.load_apac_languages puts on the site.
        names = {
            "Thai": "สมชาย ใจดี",
            "Khmer": "សុខ ចាន់",
            "Lao": "ສົມພອນ",
            "Burmese": "မောင်မောင်",
            "Hindi": "प्रिया शर्मा",
            "Bengali": "সুমন দাস",
            "Punjabi": "ਗੁਰਪ੍ਰੀਤ ਸਿੰਘ",
            "Gujarati": "કિરણ પટેલ",
            "Tamil": "முருகன்",
            "Telugu": "లక్ష్మి",
            "Kannada": "ರಮೇಶ್",
            "Malayalam": "അനിൽ കുമാർ",
            "Sinhala": "නිමල් පෙරේරා",
            "Tibetan": "བཀྲ་ཤིས",
            "Arabic": "أحمد حسن",
            "Urdu": "عائشہ خان",
            "Dhivehi": "އަހުމަދު",
            "Chinese": "王小明",
            "Japanese": "山田 さくら",
            "Korean": "김민준",
            "Latin and Thai": "Somchai สมชาย",
            "Arabic and Latin": "أحمد Ali",
        }
        for script, name in names.items():
            with self.subTest(script):
                User.objects.filter(pk=self.member.pk).update(name=name)

                tags = self.shared_tags()

                self.assertTrue(self.card_file(tags).exists())

    def test_without_raqm_a_name_that_needs_shaping_shares_the_generic_banner(self):
        User.objects.filter(pk=self.member.pk).update(name="สมชาย ใจดี")

        with (
            mock.patch("PIL.features.check_feature", return_value=False),
            self.assertLogs("users.share_card", "WARNING") as logs,
        ):
            tags = self.shared_tags()

        self.assertEqual(tags["og:image"], f"{HOST}{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png")
        self.assertIn("Raqm text layout is not available", logs.output[0])

    def test_without_raqm_latin_chinese_and_korean_names_still_get_a_card(self):
        for name in ("Jen Tarnate", "王小明", "김민준"):
            with self.subTest(name), mock.patch("PIL.features.check_feature", return_value=False):
                User.objects.filter(pk=self.member.pk).update(name=name)

                tags = self.shared_tags()

                self.assertTrue(self.card_file(tags).exists())

    def test_emoji_in_a_name_are_left_out_of_the_card(self):
        card_without_emoji = self.shared_tags()["og:image"]
        # A ZWJ sequence with a skin tone, and a flag.
        User.objects.filter(pk=self.member.pk).update(name="Jen 👩🏽‍🎤 Tarnate 🇵🇭")

        self.assertEqual(self.shared_tags()["og:image"], card_without_emoji)

    def test_a_name_of_only_emoji_shows_the_username(self):
        User.objects.filter(pk=self.member.pk).update(name="")
        card_without_a_name = self.shared_tags()["og:image"]
        User.objects.filter(pk=self.member.pk).update(name="🎬🎥")

        self.assertEqual(self.shared_tags()["og:image"], card_without_a_name)

    def test_a_keycap_emoji_is_left_out_with_its_digit(self):
        card_without_emoji = self.shared_tags()["og:image"]
        User.objects.filter(pk=self.member.pk).update(name="Jen Tarnate 1️⃣")
        card_with_a_keycap = self.shared_tags()["og:image"]
        # A digit that is not part of a keycap stays.
        User.objects.filter(pk=self.member.pk).update(name="Jen Tarnate 1")
        card_with_a_digit = self.shared_tags()["og:image"]

        self.assertEqual(card_with_a_keycap, card_without_emoji)
        self.assertNotEqual(card_with_a_digit, card_without_emoji)

    def test_a_location_in_another_script_is_on_the_card(self):
        User.objects.filter(pk=self.member.pk).update(location="เชียงใหม่")
        card_in_chiang_mai = self.shared_tags()["og:image"]
        User.objects.filter(pk=self.member.pk).update(location="กรุงเทพ")

        self.assertNotEqual(self.shared_tags()["og:image"], card_in_chiang_mai)

    def test_wide_initials_stay_inside_the_avatar(self):
        # Malayalam letters are wide: two of them at the size Latin initials use would run past the circle.
        User.objects.filter(pk=self.member.pk).update(name="അനിൽ കുമാർ")
        scale = 1200 / 420
        # The avatar circle of the Figma frame: 110 px wide at (277, 38).
        radius = 110 * scale / 2
        center_x, center_y = 277 * scale + radius, 38 * scale + radius

        with Image.open(self.card_file(self.shared_tags())) as card:
            ink_near_the_rim = [
                (x, y)
                for x in range(round(center_x - radius), round(center_x + radius))
                for y in range(round(center_y - 50), round(center_y + 50))
                if radius - 16 < math.hypot(x - center_x, y - center_y) < radius - 4
                and sum(card.getpixel((x, y))) < 3 * 128
            ]

        self.assertEqual(ink_near_the_rim, [])

    def test_a_name_of_only_zero_width_characters_gets_a_card(self):
        # Its initials have no width, which the avatar sizing used to divide by.
        User.objects.filter(pk=self.member.pk).update(name="​")

        response = self.client.get(self.member.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.card_file(meta_tags(response)).exists())

    def test_letters_an_inter_subset_lacks_are_drawn_from_the_subset_that_has_them(self):
        # inter.css gives Ґ (Ukrainian) and Ұ (Kazakh) to its cyrillic-ext subset, which draws neither, so both showed
        # the same missing-glyph box. The rest of each name is the same, so the cards differ only by that letter.
        cards = []
        for name in ("Ґалина", "Ұалина"):
            User.objects.filter(pk=self.member.pk).update(name=name)
            with Image.open(self.card_file(self.shared_tags())) as card:
                cards.append(card.tobytes())

        self.assertTrue(cards[0] != cards[1], "both cards draw the same missing-glyph box")

    def test_a_vietnamese_name_gets_its_own_card(self):
        User.objects.filter(pk=self.member.pk).update(name="Nguyễn Thị Ánh")

        tags = self.shared_tags()

        self.assertTrue(self.card_file(tags).exists())

    def test_a_name_that_is_blank_once_its_tags_are_removed_shows_the_username(self):
        User.objects.filter(pk=self.member.pk).update(name="")
        card_without_a_name = self.shared_tags()["og:image"]
        # User.save removes the tags and keeps the space between them.
        self.member.name = "<b> </b>"
        self.member.save()

        self.assertEqual(self.shared_tags()["og:image"], card_without_a_name)

    def test_a_deactivated_account_shares_the_generic_banner(self):
        User.objects.filter(pk=self.member.pk).update(is_active=False)

        tags = self.shared_tags()

        self.assertEqual(tags["og:image"], f"{HOST}{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png")
        self.assertFalse((self.media_root / "profile_cards").exists())

    def test_an_account_deactivated_after_the_profile_was_read_shares_the_generic_banner(self):
        read_before_deactivation = User.objects.get(pk=self.member.pk)
        User.objects.filter(pk=self.member.pk).update(is_active=False)

        share_image = profile_share_image(read_before_deactivation)

        self.assertEqual(share_image.url, f"{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png")
        self.assertFalse((self.media_root / "profile_cards").exists())

    def test_an_account_deleted_after_the_profile_was_read_shares_the_generic_banner(self):
        read_before_deletion = User.objects.get(pk=self.member.pk)
        User.objects.filter(pk=self.member.pk).delete()

        share_image = profile_share_image(read_before_deletion)

        self.assertEqual(share_image.url, f"{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png")
        self.assertFalse((self.media_root / "profile_cards").exists())

    def test_deleting_an_account_removes_its_card(self):
        card = self.card_file(self.shared_tags())
        other_member = User.objects.create_user(username="ana", password="sample-password-849", name="Ana Reyes")
        other_card = self.media_root / profile_share_image(other_member).url.removeprefix(settings.MEDIA_URL)

        with self.captureOnCommitCallbacks(execute=True):
            self.member.delete()

        self.assertFalse(card.exists())
        self.assertTrue(other_card.exists())

    def test_an_account_whose_card_cannot_be_removed_is_still_deleted(self):
        self.shared_tags()
        member_id = self.member.pk

        with (
            mock.patch("pathlib.Path.unlink", autospec=True, side_effect=PermissionError),
            self.assertLogs("django.test", "ERROR") as logs,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.member.delete()

        self.assertFalse(User.objects.filter(pk=member_id).exists())
        self.assertIn("PermissionError", logs.output[0])

    @override_settings(USE_X_ACCEL_REDIRECT=False)
    def test_a_card_left_behind_by_a_failed_cleanup_is_not_served_once_the_account_is_deleted(self):
        card_url = self.shared_tags()["og:image"].removeprefix(HOST)

        with (
            mock.patch("pathlib.Path.unlink", autospec=True, side_effect=PermissionError),
            self.assertLogs("django.test", "ERROR"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.member.delete()
        response = self.client.get(card_url)

        self.assertTrue(self.card_file({"og:image": f"{HOST}{card_url}"}).exists())
        self.assertEqual(response.status_code, 404)

    def test_the_card_shows_an_uploaded_photo_in_the_avatar_circle(self):
        photo = self.media_root / "userlogos" / "jen-photo.jpg"
        photo.parent.mkdir(parents=True)
        Image.new("RGB", (400, 400), (220, 20, 60)).save(photo)
        User.objects.filter(pk=self.member.pk).update(logo="userlogos/jen-photo.jpg")

        with Image.open(self.card_file(self.shared_tags())) as card:
            # The avatar circle is 314px wide at (791, 109) on the 1200x630 card.
            red, green, blue = card.convert("RGB").getpixel((948, 266))

        self.assertGreater(red, 200)
        self.assertLess(max(green, blue), 70)

    def test_a_photo_removed_while_the_card_is_checked_shares_the_generic_banner(self):
        photo = self.media_root / "userlogos" / "jen-photo.jpg"
        photo.parent.mkdir(parents=True)
        Image.new("RGB", (400, 400), (220, 20, 60)).save(photo)
        User.objects.filter(pk=self.member.pk).update(logo="userlogos/jen-photo.jpg")
        member = User.objects.get(pk=self.member.pk)

        # The photo is deleted after the card finds it and before it reads the file's date.
        with (
            mock.patch("users.share_card.os.path.getmtime", side_effect=FileNotFoundError),
            self.assertLogs("users.share_card", level="WARNING"),
        ):
            share_image = profile_share_image(member)

        self.assertEqual(share_image.url, f"{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png")

    def test_the_default_logo_counts_as_no_photo(self):
        without_logo_file = self.shared_tags()["og:image"]
        default_logo = self.media_root / self.member.logo.name
        default_logo.parent.mkdir(parents=True)
        Image.new("RGB", (64, 64), (220, 20, 60)).save(default_logo)

        self.assertEqual(self.shared_tags()["og:image"], without_logo_file)

    def test_the_card_uses_the_background_the_member_picks_on_edit_profile(self):
        # UserForm.clean_logo reads the size of the default logo, which a deployment ships.
        default_logo = self.media_root / self.member.logo.name
        default_logo.parent.mkdir(parents=True)
        default_logo.write_bytes(b"logo")
        self.client.force_login(self.member)

        response = self.client.post(
            self.member.edit_url(),
            {"name": "Jen Tarnate", "email": "jen@example.org", "share_card_gradient": "sunset"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )

        self.assertEqual(response.status_code, 200)
        with Image.open(self.card_file(self.shared_tags())) as card:
            # Above the name, the sunset background is orange where the default teal is navy.
            red, _, blue = card.convert("RGB").getpixel((450, 12))
        self.assertGreater(red, blue)

    @override_settings(USE_X_ACCEL_REDIRECT=False)
    def test_a_crawler_that_is_not_signed_in_can_fetch_the_card(self):
        card_url = self.shared_tags()["og:image"].removeprefix(HOST)

        response = self.client.get(card_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")

    def test_a_card_that_cannot_be_saved_falls_back_to_the_generic_banner(self):
        # A file where the card folder belongs makes every save fail.
        (self.media_root / "profile_cards").write_bytes(b"")

        with self.assertLogs("users.share_card", level="WARNING"):
            response = self.client.get(self.member.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            meta_tags(response)["og:image"], f"{HOST}{settings.MEDIA_URL}userlogos/cinemata_share_banner-01.png"
        )


class ShareCardSiteLogoTests(ProfileShareCardTestCase):
    """The card draws the logo the topbar shows, PORTAL_LOGO_DESKTOP, so each site shares its own brand."""

    # The logo slot is 60px high at (58, 59) on the 1200x630 card.
    SLOT = (58, 59, 298, 119)
    RED = (220, 20, 60)

    def setUp(self):
        super().setUp()
        static_dir = tempfile.TemporaryDirectory()
        self.addCleanup(static_dir.cleanup)
        self.brand = Path(static_dir.name) / "brand"
        self.brand.mkdir()
        static_settings = override_settings(STATICFILES_DIRS=[static_dir.name])
        static_settings.enable()
        self.addCleanup(static_settings.disable)

    def logo_slot(self):
        with Image.open(self.card_file(self.shared_tags())) as card:
            return card.convert("RGB").crop(self.SLOT)

    def assertNoLogo(self, slot):
        # No channel of the teal background passes 120 in the slot. A red, blue or white logo reaches 220 in one.
        self.assertLess(max(max(pixel) for pixel in slot.get_flattened_data()), 150)

    def assertRed(self, pixel):
        red, green, blue = pixel
        self.assertGreater(red, 200)
        self.assertLess(max(green, blue), 70)

    @override_settings(PORTAL_LOGO_DESKTOP="brand/logo.png")
    def test_the_card_draws_the_site_logo(self):
        Image.new("RGB", (240, 60), self.RED).save(self.brand / "logo.png")

        self.assertRed(self.logo_slot().getpixel((120, 30)))

    @override_settings(PORTAL_LOGO_DESKTOP="brand/logo.svg")
    def test_the_card_draws_an_svg_site_logo(self):
        (self.brand / "logo.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="6">'
            '<rect width="24" height="6" fill="#dc143c"/></svg>'
        )

        # Drawn to the slot's height, the 24x6 logo fills 240x60.
        slot = self.logo_slot()
        self.assertRed(slot.getpixel((10, 30)))
        self.assertRed(slot.getpixel((230, 30)))

    @override_settings(PORTAL_LOGO_DESKTOP="brand/logo.png")
    def test_a_new_site_logo_redraws_the_card(self):
        Image.new("RGB", (240, 60), self.RED).save(self.brand / "logo.png")
        before = self.card_file(self.shared_tags())

        Image.new("RGB", (240, 60), (20, 60, 220)).save(self.brand / "logo.png")
        after = self.card_file(self.shared_tags())

        self.assertNotEqual(after, before)
        self.assertTrue(after.exists())

    def test_a_site_without_a_logo_gets_cards_without_one(self):
        for setting in ("", "brand/missing.svg"):
            with self.subTest(PORTAL_LOGO_DESKTOP=setting), override_settings(PORTAL_LOGO_DESKTOP=setting):
                self.assertNoLogo(self.logo_slot())

    @override_settings(PORTAL_LOGO_DESKTOP="brand/logo.svg")
    def test_a_logo_that_cannot_be_drawn_leaves_the_card_without_one(self):
        (self.brand / "logo.svg").write_text("not an svg")

        with self.assertLogs("users.share_card", "WARNING") as logs:
            slot = self.logo_slot()

        self.assertNoLogo(slot)
        self.assertIn("site logo", logs.output[0])


def noon(year, month, day):
    return timezone.make_aware(datetime(year, month, day, 12))


class JoinedLabelTests(SimpleTestCase):
    # Worked examples of the profile header label (frontend/src/features/profile/utils/joinedDate.js).
    def test_whole_years_count_from_the_day_the_member_joined(self):
        today = noon(2026, 12, 5)

        self.assertEqual(joined_label(noon(2020, 12, 5), today), "Member for 6 years")
        self.assertEqual(joined_label(noon(2020, 12, 6), today), "Member for 5 years")
        self.assertEqual(joined_label(noon(2025, 12, 5), today), "Member for 1 year")

    def test_a_member_in_their_first_year_shows_the_month_they_joined(self):
        self.assertEqual(joined_label(noon(2026, 3, 10), noon(2026, 12, 5)), "Joined Mar 2026")


class WrapTextTests(SimpleTestCase):
    # Each example measures text by its number of code points.
    def test_a_long_word_breaks_only_where_no_mark_or_conjunct_is_split(self):
        # Thai: the tone mark and SARA AM stay on NO NU, and SARA I on DO DEK.
        self.assertEqual(wrap_text("น้ำใจดี", len, 2, max_lines=4), ["น้ำ", "ใจ", "ดี"])
        # Devanagari: a virama joins the next consonant into a conjunct, and the vowel sign stays on it.
        self.assertEqual(wrap_text("क्षत्रिय", len, 3, max_lines=4), ["क्ष", "त्रि", "य"])

    def test_a_cut_line_ends_after_a_whole_conjunct(self):
        self.assertEqual(wrap_text("कक्ष क", len, 4, max_lines=1), ["क…"])


class InitialsTests(SimpleTestCase):
    def test_the_first_and_last_words_give_the_initials(self):
        self.assertEqual(initials("JEN TARNATE"), "JT")
        self.assertEqual(initials("JEN MARIE TARNATE"), "JT")
        self.assertEqual(initials("MADONNA"), "M")

    def test_an_initial_skips_the_thai_and_lao_vowels_written_before_their_consonant(self):
        self.assertEqual(initials("เกศินี วงศ์ดี"), "กว")
        self.assertEqual(initials("ແກ້ວ ໄຊ"), "ກຊ")

    def test_an_initial_keeps_its_accent_but_not_a_vowel_sign(self):
        self.assertEqual(initials("E\u0301MILE ZOLA"), "E\u0301Z")
        self.assertEqual(initials("प्रिया शर्मा"), "पश")
        self.assertEqual(initials("សុខ ចាន់"), "សច")

    def test_arabic_initials_stay_apart(self):
        # A zero width non-joiner, so MEEM does not join HAH as it would in a word.
        self.assertEqual(initials("محمد حسن"), "م\u200cح")


class VisualOrderTests(SimpleTestCase):
    # Each run is the text one font draws.
    def test_a_right_to_left_line_places_its_runs_from_right_to_left(self):
        self.assertEqual(visual_order(["أحمد ", "ALI ", "حسن"]), ["حسن", "ALI ", "أحمد "])

    def test_a_left_to_right_span_in_a_right_to_left_line_keeps_its_order(self):
        # The Latin and Thai runs read left to right, so they stay in that order, to the left of the Arabic run.
        self.assertEqual(visual_order(["أحمد ", "SOMCHAI ", "สมชาย"]), ["SOMCHAI ", "สมชาย", "أحمد "])

    def test_a_right_to_left_span_in_a_left_to_right_line_reads_from_right_to_left(self):
        self.assertEqual(visual_order(["ALI ", "أحمد ", "އަހުމަދު"]), ["ALI ", "އަހުމަދު", "أحمد "])

    def test_a_run_without_letters_follows_the_runs_around_it(self):
        # The digits sit between two Latin runs, so they stay between them.
        self.assertEqual(visual_order(["أحمد ", "JEN ", "2 ", "สมชาย"]), ["JEN ", "2 ", "สมชาย", "أحمد "])
