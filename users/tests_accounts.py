"""Account lifecycle and authentication edge cases: sign-up, sign-in redirects, passwords and deletion."""

from io import StringIO
from typing import Any
from unittest.mock import patch

from allauth.account.models import EmailAddress
from django.contrib.auth.password_validation import validate_password
from django.contrib.sites.models import Site
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from events.models import DomainEvent
from files.models import Media, Tag
from files.tests.helpers import create_test_media

from .models import BlackListedEmail, Channel, User
from .password_validators import (
    CustomCommonPasswordValidator,
    CustomMinimumLengthValidator,
    CustomNumericPasswordValidator,
    CustomUserAttributeSimilarityValidator,
)
from .tests_support import PASSWORD, ProfileMediaRootTestCase, UsersTestCase


class SignupTest(UsersTestCase):
    def _sign_up(self, **overrides):
        data = {
            "username": "newfilmmaker",
            "email": "new@example.org",
            "password1": PASSWORD,
            "name": "New Filmmaker",
            "location_country": "PH",
            **overrides,
        }
        return self.client.post(reverse("account_signup"), data)

    def test_signing_up_creates_the_account_with_its_name_country_channel_and_event(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self._sign_up()

        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="newfilmmaker")
        self.assertEqual((user.name, user.location_country, user.email), ("New Filmmaker", "PH", "new@example.org"))
        self.assertEqual(list(Channel.objects.filter(user=user).values_list("title", flat=True)), ["default"])  # pyright: ignore[reportAttributeAccessIssue]
        [event] = DomainEvent.objects.filter(type="user.registered")  # pyright: ignore[reportAttributeAccessIssue]
        self.assertEqual(event.payload, {"user_id": user.pk})

    def test_signing_up_with_the_newsletter_box_ticked_queues_the_subscription(self):
        with patch("users.forms.subscribe_user") as subscribe_user:
            self._sign_up(subscribe="on")

        subscribe_user.delay.assert_called_once_with(email="new@example.org", name="New Filmmaker", country="PH")

    def test_signing_up_without_the_newsletter_box_subscribes_nobody(self):
        with patch("users.forms.subscribe_user") as subscribe_user:
            self._sign_up()

        subscribe_user.delay.assert_not_called()

    def test_a_newsletter_outage_does_not_block_the_signup(self):
        from kombu.exceptions import OperationalError

        with patch("users.forms.subscribe_user") as subscribe_user:
            subscribe_user.delay.side_effect = OperationalError("broker down")
            response = self._sign_up(subscribe="on")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username="newfilmmaker").exists())

    def test_an_email_on_a_restricted_domain_cannot_sign_up(self):
        response: Any = self._sign_up(email="spammer@xxx.com")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Domain is restricted from registering", response.context["form"].errors["email"])
        self.assertFalse(User.objects.filter(username="newfilmmaker").exists())

    def test_a_blacklisted_email_cannot_sign_up(self):
        BlackListedEmail.objects.create(email="banned@example.org")  # pyright: ignore[reportAttributeAccessIssue]

        response: Any = self._sign_up(email="banned@example.org")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "This email is banned, please check TOS and do not abuse cinemata.org",
            response.context["form"].errors["email"],
        )
        self.assertFalse(User.objects.filter(username="newfilmmaker").exists())

    def test_a_username_outside_plain_letters_digits_and_underscores_is_refused(self):
        response: Any = self._sign_up(username="new-film.maker")

        self.assertEqual(response.status_code, 200)
        self.assertIn("username", response.context["form"].errors)
        self.assertFalse(User.objects.filter(email="new@example.org").exists())

    def test_a_signup_without_a_country_is_refused(self):
        response: Any = self._sign_up(location_country="")

        self.assertEqual(response.status_code, 200)
        self.assertIn("location_country", response.context["form"].errors)

    @override_settings(USERS_CAN_SELF_REGISTER=False)
    def test_a_closed_site_creates_no_account(self):
        response = self._sign_up()

        self.assertTemplateUsed(response, "account/signup_closed.html")
        self.assertFalse(User.objects.filter(username="newfilmmaker").exists())


class SignInRedirectTest(UsersTestCase):
    def setUp(self):
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)

    def _sign_in(self, login, next_url=None):
        url = reverse("account_login")
        if next_url is not None:
            url = f"{url}?next={next_url}"
        return self.client.post(url, {"login": login, "password": PASSWORD})

    def test_a_member_can_sign_in_with_their_email(self):
        response = self._sign_in("member@example.com")

        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.member.pk)

    def test_a_next_page_on_this_site_is_honoured(self):
        response = self._sign_in("member", next_url="/user/member/notes")

        self.assertRedirects(response, "/user/member/notes", fetch_redirect_response=False)

    def test_a_next_page_on_another_site_is_ignored(self):
        response = self._sign_in("member", next_url="https://evil.example.net/phish")

        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_a_wrong_password_signs_nobody_in(self):
        response = self.client.post(reverse("account_login"), {"login": "member", "password": "not-the-password"})

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_an_inactive_account_cannot_sign_in(self):
        User.objects.filter(pk=self.member.pk).update(is_active=False)

        self._sign_in("member")

        self.assertNotIn("_auth_user_id", self.client.session)

    def test_signing_out_ends_the_session(self):
        self.client.force_login(self.member)

        response = self.client.post(reverse("account_logout"))

        self.assertEqual(response.status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)


class PasswordRulesTest(UsersTestCase):
    def setUp(self):
        self.member = User(username="filmmakerjane", email="jane@example.org")

    def _messages(self, password):
        with self.assertRaises(ValidationError) as raised:
            validate_password(password, self.member)
        return raised.exception.messages

    def test_a_password_shorter_than_fourteen_characters_is_refused(self):
        self.assertIn("At least 14 characters long", self._messages("Xq7!bnmz"))

    def test_an_all_digit_password_is_refused(self):
        self.assertIn("Must include characters other than just numbers", self._messages("83920174659201"))

    def test_a_password_like_the_username_is_refused(self):
        self.assertIn("Cannot be similar to your personal information", self._messages("filmmakerjane1"))

    def test_a_common_password_is_refused(self):
        self.assertIn("Cannot be a commonly used password", self._messages("password"))

    def test_a_long_unusual_password_is_accepted(self):
        validate_password("tidal-orchid-velvet-42", self.member)

    def test_each_rule_explains_itself_in_the_password_help(self):
        self.assertEqual(
            [
                validator.get_help_text()
                for validator in (
                    CustomUserAttributeSimilarityValidator(),
                    CustomMinimumLengthValidator(min_length=14),
                    CustomCommonPasswordValidator(),
                    CustomNumericPasswordValidator(),
                )
            ],
            [
                "Cannot be similar to your personal information",
                "At least 14 characters long",
                "Cannot be a commonly used password",
                "Must include characters other than just numbers",
            ],
        )


class AccountLifecycleTest(ProfileMediaRootTestCase):
    def setUp(self):
        super().setUp()
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)

    def test_every_new_account_gets_its_own_default_channel(self):
        other = User.objects.create_user(username="other", email="other@example.com", password=PASSWORD)

        channels = list(Channel.objects.filter(user__in=[self.member, other]))  # pyright: ignore[reportAttributeAccessIssue]
        self.assertEqual(sorted(channel.title for channel in channels), ["default", "default"])
        self.assertEqual(len({channel.friendly_token for channel in channels}), 2)
        self.assertTrue(all(channel.friendly_token for channel in channels))
        own = Channel.objects.get(user=self.member)  # pyright: ignore[reportAttributeAccessIssue]
        self.assertEqual(self.member.default_channel_edit_url(), f"/channel/{own.friendly_token}/edit")

    def test_deleting_an_account_removes_its_media_and_tags(self):
        media = create_test_media(self.member)
        Tag.objects.create(title="documentary", user=self.member)  # pyright: ignore[reportAttributeAccessIssue]
        other = User.objects.create_user(username="other", email="other@example.com", password=PASSWORD)
        other_media = create_test_media(other)

        self.member.delete()

        self.assertFalse(Media.objects.filter(pk=media.pk).exists())
        self.assertFalse(Tag.objects.filter(title="documentary").exists())  # pyright: ignore[reportAttributeAccessIssue]
        self.assertTrue(Media.objects.filter(pk=other_media.pk).exists())

    def test_deleting_an_account_removes_its_share_cards_once_the_deletion_commits(self):
        cards = self.media_root / "profile_cards"
        cards.mkdir()
        own_card = cards / f"{self.member.pk}-abc123.jpg"
        other_card = cards / f"{self.member.pk + 1000}-abc123.jpg"
        own_card.write_bytes(b"jpeg")
        other_card.write_bytes(b"jpeg")

        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.member.delete()
        self.assertTrue(own_card.exists(), "a deletion that has not committed keeps the card")

        for callback in callbacks:
            callback()
        self.assertFalse(own_card.exists())
        self.assertTrue(other_card.exists())

    def test_an_email_counts_as_verified_only_once_confirmed(self):
        self.assertFalse(self.member.email_is_verified)

        address = EmailAddress.objects.create(user=self.member, email=self.member.email, verified=False, primary=True)
        self.assertFalse(User.objects.get(pk=self.member.pk).email_is_verified)

        address.verified = True
        address.save()
        self.assertTrue(User.objects.get(pk=self.member.pk).email_is_verified)

    def test_saving_a_profile_strips_markup_from_its_text(self):
        self.member.name = "<b>Jane</b> <script>alert(1)</script>Doe"
        self.member.description = "<p>Filmmaker</p>"
        self.member.institution = "<i>Film School</i>"
        self.member.title = "<a href='x'>Director</a>"
        self.member.save()

        self.member.refresh_from_db()
        self.assertEqual(
            (self.member.name, self.member.description, self.member.institution, self.member.title),
            ("Jane alert(1)Doe", "Filmmaker", "Film School", "Director"),
        )

    def test_the_media_count_follows_the_members_uploads(self):
        first = create_test_media(self.member)
        latest = create_test_media(self.member)

        self.member.update_user_media()

        self.member.refresh_from_db()
        self.assertEqual(self.member.media_count, 2)
        self.assertEqual(self.member.last_published_video_datetime, latest.add_date)
        self.assertNotEqual(first.pk, latest.pk)

    def test_a_country_links_to_the_members_from_it(self):
        self.member.location_country = "PH"
        self.assertEqual(self.member.location_info, [{"title": "Philippines", "url": "/members?location=Philippines"}])

        self.member.location_country = None
        self.assertEqual(self.member.location_info, [])

    def test_a_photo_shows_only_while_its_file_exists(self):
        self.assertEqual(self.member.thumbnail_url(), "/media/userlogos/user.jpg")

        (self.media_root / "userlogos/user.jpg").unlink()
        self.assertIsNone(self.member.thumbnail_url())
        self.assertIsNone(self.member.banner_thumbnail_url())


class UpdateSiteNameCommandTest(UsersTestCase):
    def _run(self, *args):
        output = StringIO()
        call_command("update_site_name", *args, stdout=output)
        return output.getvalue()

    @override_settings(SITE_ID=4242)
    def test_a_missing_site_is_created_with_the_given_name_and_domain(self):
        output = self._run("--name", "Cinemata Test", "--domain", "cinemata.test")

        site = Site.objects.get(pk=4242)
        self.assertEqual((site.name, site.domain), ("Cinemata Test", "cinemata.test"))
        self.assertIn("Created Django Site with ID 4242", output)

    @override_settings(PORTAL_NAME="Portal From Settings")
    def test_an_existing_site_takes_the_portal_name_and_keeps_its_domain(self):
        site = Site.objects.get_or_create(pk=1, defaults={"domain": "keep.example", "name": "Old"})[0]
        site.domain = "keep.example"
        site.save()

        output = self._run()

        site.refresh_from_db()
        self.assertEqual((site.name, site.domain), ("Portal From Settings", "keep.example"))
        self.assertIn("(unchanged)", output)

    def test_an_existing_site_can_move_to_a_new_domain(self):
        Site.objects.update_or_create(pk=1, defaults={"domain": "old.example", "name": "Old"})

        self._run("--name", "Renamed", "--domain", "new.example")

        site = Site.objects.get(pk=1)
        self.assertEqual((site.name, site.domain), ("Renamed", "new.example"))
