"""Profile edit boundaries, owner-only pages, contact messages and the member directory."""

import os
from datetime import date
from io import BytesIO
from typing import Any

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from files.models import CommunityImpact, PrivateJournalNote
from files.tests.helpers import create_test_media

from .models import ShareCardGradient, User
from .serializers import UserSerializer
from .tests_support import PASSWORD, ProfileMediaRootTestCase, UsersTestCase
from .validators import validate_internal_html
from .views import CONTACT_BODY_MAX_LENGTH, CONTACT_SUBJECT_MAX_LENGTH

PROFILE = "/user/member/"


def _profile_url(name, username):
    return reverse(name, kwargs={"username": username})


class EditProfileFieldTest(ProfileMediaRootTestCase):
    def setUp(self):
        super().setUp()
        self.member = User.objects.create_user(
            username="member", email="member@example.com", password=PASSWORD, name="Member"
        )
        self.client.force_login(self.member)

    def _save(self, files=None, **fields):
        data = {"name": self.member.name, "email": self.member.email, **fields, **(files or {})}
        return self.client.post(
            _profile_url("edit_user", self.member.username), data, headers={"x-requested-with": "XMLHttpRequest"}
        )

    def test_a_background_save_answers_with_the_profile_url(self):
        response: Any = self._save(name="Jane Doe", description="Documentary filmmaker")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual((payload["success"], payload["url"]), (True, PROFILE))
        self.member.refresh_from_db()
        self.assertEqual((self.member.name, self.member.description), ("Jane Doe", "Documentary filmmaker"))

    def test_a_background_save_with_an_invalid_email_reports_the_field(self):
        response: Any = self._save(email="not-an-email")

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload["success"])
        self.assertIn("email", payload["errors"])
        self.member.refresh_from_db()
        self.assertEqual(self.member.email, "member@example.com")

    def test_a_save_without_a_name_is_refused(self):
        response: Any = self._save(name="")

        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.json()["errors"])

    def test_a_website_must_be_a_web_address(self):
        response: Any = self._save(home_page="javascript:alert(1)")

        self.assertEqual(response.status_code, 400)
        self.assertIn("home_page", response.json()["errors"])

    def test_a_photo_over_two_megabytes_is_refused(self):
        image = BytesIO()
        # Random pixels do not compress, so the PNG stays over the limit.
        Image.frombytes("RGB", (1000, 800), os.urandom(1000 * 800 * 3)).save(image, "PNG")
        self.assertGreater(image.tell(), 2 * 1024 * 1024)
        upload = SimpleUploadedFile("big.png", image.getvalue(), content_type="image/png")

        response: Any = self._save(files={"logo": upload})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"]["logo"], ["Image file too large ( > 2mb )"])

    def test_a_save_that_leaves_out_the_share_card_background_keeps_the_stored_one(self):
        User.objects.filter(pk=self.member.pk).update(share_card_gradient=ShareCardGradient.SUNSET)
        self.member.refresh_from_db()

        self._save(name="Renamed")

        self.member.refresh_from_db()
        self.assertEqual((self.member.name, self.member.share_card_gradient), ("Renamed", "sunset"))

    def test_a_member_can_choose_another_share_card_background(self):
        self._save(share_card_gradient="blue")

        self.member.refresh_from_db()
        self.assertEqual(self.member.share_card_gradient, "blue")

    def test_an_unknown_share_card_background_is_refused(self):
        response: Any = self._save(share_card_gradient="neon")

        self.assertEqual(response.status_code, 400)
        self.assertIn("share_card_gradient", response.json()["errors"])

    def test_a_form_post_without_javascript_redirects_to_the_profile(self):
        response = self.client.post(
            _profile_url("edit_user", self.member.username),
            {"name": "Jane", "email": self.member.email, "notification_on_comments": "on"},
        )

        self.assertRedirects(response, PROFILE, fetch_redirect_response=False)

    def test_a_form_post_with_errors_shows_the_form_again(self):
        response: Any = self.client.post(
            _profile_url("edit_user", self.member.username), {"name": "", "email": self.member.email}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("name", response.context["form"].errors)


class OwnerOnlyProfilePageTest(ProfileMediaRootTestCase):
    OWNER_TABS = {
        "get_user_manage_uploads": "manage-uploads",
        "get_user_notes": "notes",
        "get_user_history": "history",
        "get_user_liked": "liked",
    }

    def setUp(self):
        super().setUp()
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)
        self.other = User.objects.create_user(username="other", email="other@example.com", password=PASSWORD)

    def test_the_owner_sees_each_private_tab(self):
        self.client.force_login(self.member)
        for name, tab in self.OWNER_TABS.items():
            with self.subTest(tab=tab):
                response: Any = self.client.get(_profile_url(name, "member"))

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["active_tab"], tab)
                self.assertTrue(response.context["PROFILE_INITIAL_DATA"]["is_owner"])

    def test_another_member_is_sent_to_the_public_profile(self):
        self.client.force_login(self.other)
        for name in self.OWNER_TABS:
            with self.subTest(page=name):
                response = self.client.get(_profile_url(name, "member"))

                self.assertRedirects(response, PROFILE, fetch_redirect_response=False)

    def test_an_anonymous_visitor_is_sent_to_the_public_profile(self):
        response = self.client.get(_profile_url("get_user_notes", "member"))

        self.assertRedirects(response, PROFILE, fetch_redirect_response=False)

    def test_an_unknown_member_sends_the_visitor_to_the_directory(self):
        for name in ("get_user", "get_user_media", "get_user_notes", "get_user_contact"):
            with self.subTest(page=name):
                response = self.client.get(_profile_url(name, "nobody"))

                self.assertRedirects(response, "/members", fetch_redirect_response=False)

    def test_public_tabs_tell_a_visitor_what_they_may_do(self):
        response: Any = self.client.get(_profile_url("get_user_media", "member"))

        data = response.context["PROFILE_INITIAL_DATA"]
        self.assertEqual(response.context["active_tab"], "media")
        self.assertEqual(
            (data["is_owner"], data["can_edit"], data["can_delete"], data["can_contact"]), (False, False, False, False)
        )

    def test_a_manager_may_edit_and_delete_any_profile(self):
        manager = User.objects.create_user(
            username="boss", email="boss@example.com", password=PASSWORD, is_manager=True
        )
        self.client.force_login(manager)

        response: Any = self.client.get(_profile_url("get_user_about", "member"))

        data = response.context["PROFILE_INITIAL_DATA"]
        self.assertEqual((data["can_edit"], data["can_delete"], data["can_contact"]), (True, True, True))

    def test_analytics_on_the_profile_lead_the_owner_to_the_analytics_page(self):
        self.client.force_login(self.member)

        response = self.client.get(_profile_url("get_user_analytics", "member") + "?days=7")

        self.assertRedirects(response, reverse("creator_analytics") + "?days=7", fetch_redirect_response=False)

    def test_another_members_analytics_do_not_exist(self):
        self.client.force_login(self.other)

        response = self.client.get(_profile_url("get_user_analytics", "member"))

        self.assertEqual(response.status_code, 404)

    def test_the_old_settings_link_leads_to_the_signed_in_members_own_preferences(self):
        self.client.force_login(self.other)

        response = self.client.get(_profile_url("user_settings", "member"))

        self.assertRedirects(response, "/notifications/#preferences", fetch_redirect_response=False)


class ContactTabTest(UsersTestCase):
    def setUp(self):
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)
        self.visitor = User.objects.create_user(username="visitor", email="visitor@example.com", password=PASSWORD)
        self.url = _profile_url("get_user_contact", "member")

    def test_an_anonymous_visitor_signs_in_and_comes_back(self):
        response = self.client.get(self.url)

        self.assertRedirects(response, f"{reverse('account_login')}?next={self.url}", fetch_redirect_response=False)

    def test_a_member_sees_the_contact_tab_of_a_profile_that_accepts_messages(self):
        self.client.force_login(self.visitor)

        response: Any = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_tab"], "contact")

    def test_the_owner_cannot_contact_themselves(self):
        self.client.force_login(self.member)

        response = self.client.get(self.url)

        self.assertRedirects(response, PROFILE, fetch_redirect_response=False)

    def test_a_profile_that_turned_contact_off_sends_members_back(self):
        User.objects.filter(pk=self.member.pk).update(allow_contact=False)
        self.client.force_login(self.visitor)

        response = self.client.get(self.url)

        self.assertRedirects(response, PROFILE, fetch_redirect_response=False)

    def test_an_editor_can_still_reach_a_profile_that_turned_contact_off(self):
        User.objects.filter(pk=self.member.pk).update(allow_contact=False)
        editor = User.objects.create_user(
            username="editor", email="editor@example.com", password=PASSWORD, is_editor=True
        )
        self.client.force_login(editor)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)


class ContactMessageTest(UsersTestCase):
    def setUp(self):
        self.recipient = User.objects.create_user(
            username="recipient", email="recipient@example.com", password=PASSWORD, name="Rita Recipient"
        )
        self.sender = User.objects.create_user(
            username="sender", email="sender@example.com", password=PASSWORD, name="Sam Sender"
        )
        self.url = _profile_url("api_contact_user", "recipient")

    def _send(self, subject="Screening request", body="Could we screen your film?", username="recipient"):
        return self.client.post(
            _profile_url("api_contact_user", username),
            {"subject": subject, "body": body},
            content_type="application/json",
        )

    def test_a_message_reaches_the_recipient_and_a_copy_reaches_the_sender(self):
        self.client.force_login(self.sender)

        response = self._send()

        self.assertEqual(response.status_code, 204)
        to_recipient, copy = mail.outbox
        self.assertEqual(to_recipient.to, ["recipient@example.com"])
        self.assertEqual(to_recipient.reply_to, ["sender@example.com"])
        self.assertIn("Message from sender: Screening request", to_recipient.subject)
        self.assertIn("Could we screen your film?", to_recipient.body)
        self.assertEqual(copy.to, ["sender@example.com"])
        self.assertIn("Copy of your message to Rita Recipient", copy.subject)

    def test_an_anonymous_visitor_cannot_send(self):
        response: Any = self._send()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(mail.outbox, [])

    def test_a_message_to_an_unknown_member_says_so(self):
        self.client.force_login(self.sender)

        response: Any = self._send(username="nobody")

        self.assertEqual(response.status_code, 404)

    def test_a_member_cannot_message_themselves(self):
        self.client.force_login(self.recipient)

        response = self._send()

        self.assertEqual(response.status_code, 403)
        self.assertEqual(mail.outbox, [])

    def test_a_member_who_turned_contact_off_receives_nothing(self):
        User.objects.filter(pk=self.recipient.pk).update(allow_contact=False)
        self.client.force_login(self.sender)

        response = self._send()

        self.assertEqual(response.status_code, 403)
        self.assertEqual(mail.outbox, [])

    def test_an_editor_may_message_a_member_who_turned_contact_off(self):
        User.objects.filter(pk=self.recipient.pk).update(allow_contact=False)
        User.objects.filter(pk=self.sender.pk).update(is_editor=True)
        self.client.force_login(self.sender)

        response = self._send()

        self.assertEqual(response.status_code, 204)
        self.assertEqual(len(mail.outbox), 2)

    def test_a_message_needs_a_subject_and_a_body(self):
        self.client.force_login(self.sender)
        for subject, body in (("", "Body"), ("Subject", "   "), ("Subject", "")):
            with self.subTest(subject=subject, body=body):
                response: Any = self._send(subject=subject, body=body)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"detail": "Subject and body are required"})
        self.assertEqual(mail.outbox, [])

    def test_a_subject_or_body_that_is_not_text_is_refused(self):
        self.client.force_login(self.sender)

        response = self.client.post(self.url, {"subject": ["a"], "body": 5}, content_type="application/json")

        self.assertEqual(response.status_code, 400)

    def test_a_subject_with_a_line_break_is_refused_instead_of_injecting_a_header(self):
        self.client.force_login(self.sender)

        response: Any = self._send(subject="Hello\r\nBcc: victim@example.com")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "Subject may not contain line breaks"})
        self.assertEqual(mail.outbox, [])

    def test_a_subject_or_body_over_its_limit_is_refused_and_at_its_limit_is_sent(self):
        self.client.force_login(self.sender)

        self.assertEqual(self._send(subject="s" * (CONTACT_SUBJECT_MAX_LENGTH + 1)).status_code, 400)
        self.assertEqual(self._send(body="b" * (CONTACT_BODY_MAX_LENGTH + 1)).status_code, 400)
        self.assertEqual(mail.outbox, [])

        response = self._send(subject="s" * CONTACT_SUBJECT_MAX_LENGTH, body="b" * CONTACT_BODY_MAX_LENGTH)
        self.assertEqual(response.status_code, 204)


class MemberDirectoryTest(UsersTestCase):
    def setUp(self):
        self.philippine = self._member("ana", "Ana Reyes", "PH", media_count=3, location="Manila")
        self.malaysian = self._member("budi", "Budi Rahman", "MY", media_count=9)
        self.free_text = self._member("chen", "Chen Li", None, media_count=1, location="Somewhere Hills")
        self._member("noupload", "No Uploads", "PH", media_count=0)
        self._member("gone", "Inactive Member", "PH", media_count=5, is_active=False)
        self._member("emnews", "EM News", "PH", media_count=50)

    def _member(self, username, name, country, **fields):
        user = User.objects.create_user(username=username, email=f"{username}@example.com", password=PASSWORD)
        User.objects.filter(pk=user.pk).update(name=name, location_country=country, **fields)
        user.refresh_from_db()
        return user

    def _usernames(self, query=""):
        response: Any = self.client.get(reverse("api_users") + query)
        self.assertEqual(response.status_code, 200)
        return [row["username"] for row in response.json()["results"]]

    def test_only_active_members_with_uploads_are_listed(self):
        self.assertEqual(sorted(self._usernames()), ["ana", "budi", "chen"])

    def test_a_country_code_or_name_filters_by_country(self):
        self.assertEqual(self._usernames("?location=ph"), ["ana"])
        self.assertEqual(self._usernames("?location=Malaysia"), ["budi"])

    def test_any_other_location_matches_the_free_text_location(self):
        self.assertEqual(self._usernames("?location=hills"), ["chen"])

    def test_search_matches_name_handle_or_location(self):
        self.assertEqual(self._usernames("?search=rahman"), ["budi"])
        self.assertEqual(self._usernames("?search=chen"), ["chen"])
        self.assertEqual(self._usernames("?search=manila"), ["ana"])

    def test_members_can_be_sorted_by_uploads(self):
        self.assertEqual(self._usernames("?sort=videos"), ["budi", "ana", "chen"])

    def test_a_signed_in_member_sees_their_own_country_first(self):
        viewer = self._member("viewer", "Viewer", "PH", media_count=0)
        self.client.force_login(viewer)

        self.assertEqual(self._usernames(), ["ana", "budi", "chen"])

    def test_a_preview_asks_for_a_few_rows_and_gets_at_most_ten(self):
        response: Any = self.client.get(reverse("api_users") + "?page_size=2&sort=videos")

        payload = response.json()
        self.assertEqual(payload["count"], 3)
        self.assertEqual([row["username"] for row in payload["results"]], ["budi", "ana"])

    def test_each_row_names_the_location_to_show(self):
        rows = {row["username"]: row for row in self.client.get(reverse("api_users")).json()["results"]}

        self.assertEqual(rows["ana"]["location"], "Manila")
        self.assertEqual(rows["budi"]["location"], "Malaysia")
        self.assertEqual(rows["chen"]["location"], "Somewhere Hills")


class PrivateJournalListTest(UsersTestCase):
    def setUp(self):
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)
        self.other = User.objects.create_user(username="other", email="other@example.com", password=PASSWORD)
        self.url = _profile_url("api_user_private_journal", "member")

    def test_notes_are_private_to_their_author(self):
        self.client.force_login(self.other)

        response: Any = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    def test_an_anonymous_visitor_cannot_list_notes(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    def test_notes_are_grouped_by_film_with_the_latest_note_and_a_count(self):
        film_a = create_test_media(self.member)
        film_b = create_test_media(self.member)
        PrivateJournalNote.objects.create(user=self.member, media=film_a, text="first on A")  # pyright: ignore[reportAttributeAccessIssue]
        PrivateJournalNote.objects.create(user=self.member, media=film_b, text="only on B")  # pyright: ignore[reportAttributeAccessIssue]
        PrivateJournalNote.objects.create(user=self.member, media=film_a, text="latest on A")  # pyright: ignore[reportAttributeAccessIssue]
        PrivateJournalNote.objects.create(user=self.other, media=film_a, text="someone else's note")  # pyright: ignore[reportAttributeAccessIssue]
        self.client.force_login(self.member)

        response: Any = self.client.get(self.url)

        rows = response.json()["results"]
        self.assertEqual(
            [(row["text"], row["note_count"], row["media"]["friendly_token"]) for row in rows],
            [("latest on A", 2, film_a.friendly_token), ("only on B", 1, film_b.friendly_token)],
        )


class CommunityImpactListTest(UsersTestCase):
    def setUp(self):
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)
        self.film = create_test_media(self.member)

    def _impact(self, category, status, media=None):
        return CommunityImpact.objects.create(  # pyright: ignore[reportAttributeAccessIssue]
            media=media or self.film,
            user=self.member,
            category=category,
            status=status,
            title=f"{category} {status}",
            event_date=date(2025, 1, 1),
        )

    def test_an_unknown_member_has_no_impact_list(self):
        response = self.client.get(_profile_url("api_user_community_impacts", "nobody"))

        self.assertEqual(response.status_code, 404)

    def test_only_approved_impact_in_a_shown_category_on_a_listed_film_appears(self):
        self._impact(CommunityImpact.SCREENING, CommunityImpact.APPROVED)
        self._impact(CommunityImpact.AWARD, CommunityImpact.WAITING_APPROVAL)
        self._impact(CommunityImpact.CURATED, CommunityImpact.APPROVED)
        self._impact(
            CommunityImpact.ARTICLE, CommunityImpact.APPROVED, media=create_test_media(self.member, state="private")
        )

        response: Any = self.client.get(_profile_url("api_user_community_impacts", "member"))

        payload = response.json()
        self.assertFalse(payload["has_more"])
        [film] = payload["films"]
        self.assertEqual(film["media"]["friendly_token"], self.film.friendly_token)
        entries = {
            category: [entry["title"] for entry in group["entries"]] for category, group in film["impact"].items()
        }
        self.assertEqual(entries["screening"], ["screening approved"])
        self.assertEqual(entries["award"], [])
        self.assertNotIn("curated", entries)
        self.assertNotIn("saves", entries)


def _location(user):
    serializer: Any = UserSerializer()
    return serializer.get_location(user)


class UserSerializerLocationTest(UsersTestCase):
    def test_free_text_location_wins_over_the_country(self):
        user = User(username="a", location="Kuala Lumpur", location_country="MY")
        self.assertEqual(_location(user), "Kuala Lumpur")

    def test_the_country_name_shows_when_there_is_no_free_text(self):
        user = User(username="b", location="  ", location_country="ID")
        self.assertEqual(_location(user), "Indonesia")

    def test_no_location_shows_nothing(self):
        user = User(username="c", location="", location_country=None)
        self.assertEqual(_location(user), "")


class InternalHtmlValidatorTest(UsersTestCase):
    def test_safe_formatting_and_links_pass(self):
        html = '<p>See <a href="/featured">featured</a>, <a href="#top">top</a> and <a href="https://x.org">x</a></p>'
        self.assertEqual(validate_internal_html(html), html)
        self.assertEqual(validate_internal_html(""), "")

    def test_unsafe_markup_is_refused_with_its_reason(self):
        cases = {
            "<script>alert(1)</script>": "Dangerous tag not allowed: <script>",
            '<iframe src="https://x.org"></iframe>': "Dangerous tag not allowed: <iframe>",
            '<a href="javascript:alert(1)">x</a>': "Invalid URL detected",
            "<a>no link</a>": "All <a> tags must have an href attribute",
            '<p onclick="x()">x</p>': "Event handler not allowed: onclick",
            '<p style="color:red">x</p>': "Dangerous attribute not allowed: style",
            "<p>unfinished <b": "Incomplete HTML tag detected",
            "x" * 10001: "Content too large",
        }
        for html, reason in cases.items():
            with self.subTest(reason=reason), self.assertRaises(ValidationError) as raised:
                validate_internal_html(html)
            self.assertIn(reason, " ".join(map(str, raised.exception.messages)))
