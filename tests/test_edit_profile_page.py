import tempfile
from copy import deepcopy
from pathlib import Path

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from waffle.models import Flag

from users.models import User

V2_FLAG = "ui_v2_edit_profile"
HERMETIC_DJANGO_VITE = deepcopy(settings.DJANGO_VITE)
HERMETIC_DJANGO_VITE["default"]["dev_mode"] = True


@override_settings(DJANGO_VITE=HERMETIC_DJANGO_VITE)
class EditProfilePageTestCase(TestCase):
    def setUp(self):
        # Waffle clears its cache on commit, which never runs inside TestCase.
        cached_flag = Flag(name=V2_FLAG)
        cached_flag.flush()
        self.addCleanup(cached_flag.flush)
        self.user = User.objects.create_user(
            username="rivers",
            email="rivers@example.org",
            password="sample-password-875",
            name="Rivers Collective",
        )
        self.client.force_login(self.user)
        self.url = reverse("edit_user", kwargs={"username": self.user.username})

    def turn_on_v2(self):
        Flag.objects.create(name=V2_FLAG, everyone=True)


class EditProfileRolloutTests(EditProfilePageTestCase):
    def test_the_page_keeps_the_v1_form_until_the_flag_is_on(self):
        response = self.client.get(self.url)

        self.assertTemplateUsed(response, "cms/user_edit.html")

    def test_the_page_uses_the_v2_shell_when_the_flag_is_on(self):
        self.turn_on_v2()

        response = self.client.get(self.url)

        self.assertTemplateUsed(response, "cms/user_edit_revamp.html")
        self.assertContains(response, 'data-ui-variant="v2"')
        self.assertContains(response, 'id="edit-profile-page-config"')

    def test_the_v2_page_sets_the_csrf_cookie_it_sends_back(self):
        self.turn_on_v2()

        response = self.client.get(self.url)

        self.assertIn(settings.CSRF_COOKIE_NAME, response.cookies)


class EditProfilePageConfigTests(EditProfilePageTestCase):
    def page_config(self):
        self.turn_on_v2()
        return self.client.get(self.url).context["edit_profile_page_config"]

    def test_the_page_receives_the_profile_values_and_where_to_go(self):
        config = self.page_config()

        self.assertEqual(config["values"]["name"], "Rivers Collective")
        self.assertEqual(config["values"]["email"], "rivers@example.org")
        self.assertEqual(config["action"], self.url)
        self.assertEqual(config["profileUrl"], self.user.get_absolute_url())
        self.assertEqual(config["changePasswordUrl"], reverse("account_change_password"))
        self.assertIn({"value": "KH", "label": "Cambodia"}, config["countries"])
        self.assertNotIn("", [country["value"] for country in config["countries"]])

    def test_a_member_on_the_default_logo_shows_their_initial(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            # A deployment ships the default logo, so the profile has a photo address for it.
            default_logo = Path(media_root, self.user.logo.name)
            default_logo.parent.mkdir(parents=True)
            default_logo.write_bytes(b"logo")
            config = self.page_config()

        self.assertIsNone(config["logo"]["url"])

    def test_the_page_offers_each_share_card_background_with_its_gradient(self):
        User.objects.filter(pk=self.user.pk).update(share_card_gradient="blue")

        share_card = self.page_config()["shareCard"]

        self.assertEqual(share_card["value"], "blue")
        # The gradients of the Figma "OG CARDS" frame and "Gradients and Values" section.
        self.assertEqual(
            share_card["options"],
            [
                {
                    "value": "teal",
                    "label": "Teal",
                    "background": "linear-gradient(10.49deg, #28979b 2.35%, #1a3f61 99.71%)",
                },
                {
                    "value": "blue",
                    "label": "Blue",
                    "background": "linear-gradient(10.49deg, #1a3f61 0.7%, #026690 100%)",
                },
                {
                    "value": "sunset",
                    "label": "Sunset",
                    "background": "linear-gradient(10.49deg, #0f1a25 8.94%, #026690 48.83%, #ed7c30 96.7%)",
                },
            ],
        )

    def test_each_saved_link_comes_with_the_rule_it_breaks(self):
        User.objects.filter(pk=self.user.pk).update(
            social_media_links="https://www.instagram.com/rivers.sample/, https://www.instagram.com/"
        )

        social = self.page_config()["socialLinks"]

        self.assertEqual(
            social["rows"],
            [
                {"url": "https://www.instagram.com/rivers.sample/", "error": None},
                {
                    "url": "https://www.instagram.com/",
                    "error": "Link to your Instagram profile, not the Instagram home page.",
                },
            ],
        )
        self.assertEqual(social["max"], 5)
        self.assertEqual(
            [platform["id"] for platform in social["platforms"]],
            ["instagram", "facebook", "youtube", "vimeo", "tiktok", "x", "threads", "bluesky", "linkedin"],
        )

    @override_settings(SOCIAL_MEDIA_LINKS_MAX=0)
    def test_no_link_rows_are_sent_when_social_links_are_off(self):
        # The page hides the field, so a stored link must not block the save.
        User.objects.filter(pk=self.user.pk).update(social_media_links="https://www.instagram.com/")

        self.assertEqual(self.page_config()["socialLinks"]["rows"], [])

    def test_only_an_administrator_receives_the_roles(self):
        member_roles = self.page_config()["values"].get("roles")
        admin = User.objects.create_superuser(
            username="admin", email="admin@example.org", password="sample-password-875"
        )
        self.client.force_login(admin)
        admin_roles = self.client.get(self.url).context["edit_profile_page_config"]["values"]["roles"]

        self.assertIsNone(member_roles)
        self.assertEqual(
            admin_roles, {"advancedUser": False, "is_curator": False, "is_editor": False, "is_manager": False}
        )


class EditProfileBackgroundSaveTests(EditProfilePageTestCase):
    def save(self, **fields):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            # UserForm.clean_logo reads the size of the default logo, which a deployment ships.
            default_logo = Path(media_root, self.user.logo.name)
            default_logo.parent.mkdir(parents=True)
            default_logo.write_bytes(b"logo")
            return self.client.post(
                self.url,
                {"name": "Rivers Collective", "email": "rivers@example.org", **fields},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )

    def test_a_background_save_returns_the_profile_address(self):
        response = self.save(name="Rivers Collective Film")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["success"], True)
        self.assertEqual(response.json()["url"], self.user.get_absolute_url())
        self.user.refresh_from_db()
        self.assertEqual(self.user.name, "Rivers Collective Film")

    def test_a_home_page_typed_without_a_scheme_is_saved_as_http(self):
        response = self.save(home_page="example.org")

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.home_page, "http://example.org")

    def test_a_background_save_returns_each_field_error(self):
        response = self.save(social_media_links="https://www.instagram.com/")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"]["social_media_links"],
            ["https://www.instagram.com/: Link to your Instagram profile, not the Instagram home page."],
        )

    def test_a_background_save_leaves_comment_notifications_to_the_preferences_page(self):
        # The v2 page has no comment-notification checkbox, so a save must not switch it off.
        User.objects.filter(pk=self.user.pk).update(notification_on_comments=True)

        response = self.save()

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.notification_on_comments)

    def test_a_save_without_a_share_card_background_keeps_the_stored_one(self):
        User.objects.filter(pk=self.user.pk).update(share_card_gradient="sunset")

        response = self.save()

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.share_card_gradient, "sunset")

    def test_a_save_refuses_a_share_card_background_that_is_not_offered(self):
        response = self.save(share_card_gradient="neon")

        self.assertEqual(response.status_code, 400)
        self.assertIn("share_card_gradient", response.json()["errors"])

    def test_a_form_post_with_errors_shows_them_on_the_v1_form_while_the_flag_is_on(self):
        # A v1 form opened before the flag changed still posts without fetch.
        self.turn_on_v2()
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            default_logo = Path(media_root, self.user.logo.name)
            default_logo.parent.mkdir(parents=True)
            default_logo.write_bytes(b"logo")
            response = self.client.post(
                self.url,
                {
                    "name": "Rivers Collective",
                    "email": "rivers@example.org",
                    "social_media_links": "https://www.instagram.com/",
                },
            )

        self.assertTemplateUsed(response, "cms/user_edit.html")
        self.assertContains(response, "Link to your Instagram profile, not the Instagram home page.")

    @override_settings(ANALYTICS_ENABLED=True)
    def test_a_background_save_reports_the_profile_update(self):
        response = self.save()

        self.assertEqual([event["name"] for event in response.json()["analytics_events"]], ["profile_update"])
