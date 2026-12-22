"""Visibility, review and encoding change only through files.media_operations (#1147, ADR 0002)."""

import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import AnonymousUser
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from events.models import DomainEvent
from files.media_operations import (
    change_listing,
    change_visibility,
    one_edit,
    prepare_new_media,
    review,
    set_encoding_status,
)
from files.models import Category, EncodeProfile, Encoding, Language, Media
from files.tests.helpers import create_test_media, create_test_user
from files.tests.test_media_forms import _admin_change_form_data

backfill_migration = __import__("files.migrations.0040_backfill_media_published", fromlist=["backfill_published"])

NOT_LISTED_CASES = [
    ("public, encoded, not reviewed", {"is_reviewed": False}, lambda media: change_visibility(media, "public", None)),
    (
        "public, reviewed, encoding",
        {"encoding_status": "running"},
        lambda media: change_visibility(media, "public", None),
    ),
    ("unlisted, reviewed, encoded", {}, lambda media: change_visibility(media, "unlisted", None)),
    ("restricted, reviewed, encoded", {}, lambda media: change_visibility(media, "restricted", None)),
    ("encoded while private", {"encoding_status": "running"}, lambda media: set_encoding_status(media, "success")),
    ("reviewed while private", {"is_reviewed": False}, lambda media: review(media, True, None)),
]


def stored(media):
    return Media.objects.values("state", "is_reviewed", "encoding_status", "published_at", "published_by").get(
        pk=media.pk
    )


class PublishedRecordTests(TestCase):
    def setUp(self):
        self.owner = create_test_user()
        self.staff = create_test_user(is_editor=True)

    def test_each_operation_records_published_with_its_actor_when_it_completes_listed(self):
        cases = [
            (
                "visibility",
                {"state": "private"},
                lambda media: change_visibility(media, "public", self.owner),
                self.owner,
            ),
            ("review", {"is_reviewed": False}, lambda media: review(media, True, self.staff), self.staff),
            ("encoding", {"encoding_status": "running"}, lambda media: set_encoding_status(media, "success"), None),
        ]
        for label, fields, operation, actor in cases:
            with self.subTest(label):
                media = create_test_media(self.owner, **{"state": "public", **fields})
                before = timezone.now()

                self.assertTrue(operation(media))

                row = stored(media)
                self.assertGreaterEqual(row["published_at"], before)
                self.assertEqual(row["published_by"], actor.pk if actor else None)
                self.assertEqual((media.published_at, media.published_by), (row["published_at"], actor))

    def test_a_change_that_leaves_the_media_unlisted_records_nothing(self):
        for label, fields, operation in NOT_LISTED_CASES:
            with self.subTest(label):
                media = create_test_media(self.owner, **{"state": "private", **fields})

                operation(media)

                self.assertIsNone(stored(media)["published_at"])

    def test_leaving_and_reentering_the_listings_keeps_the_first_record(self):
        media = create_test_media(self.owner, state="private")
        change_visibility(media, "public", self.owner)
        first = stored(media)

        change_visibility(media, "private", self.staff)
        change_visibility(media, "public", self.staff)
        review(media, False, self.staff)
        review(media, True, self.staff)

        self.assertEqual(stored(media), first)

    def test_an_anonymous_actor_counts_as_the_system(self):
        media = create_test_media(self.owner, state="private")

        change_visibility(media, "public", AnonymousUser())

        self.assertIsNone(stored(media)["published_by"])
        self.assertIsNotNone(stored(media)["published_at"])

    def test_setting_the_stored_value_again_writes_nothing(self):
        media = create_test_media(self.owner, state="public")
        media.state = "private"  # stale in memory; the row holds public

        with patch.object(Media, "save") as save:
            changed = change_visibility(media, "public", self.owner)

        self.assertFalse(changed)
        save.assert_not_called()
        self.assertEqual(media.state, "public")
        self.assertIsNone(stored(media)["published_at"])

    def test_a_failure_later_in_the_transaction_rolls_back_the_change_and_its_record(self):
        media = create_test_media(self.owner, state="private")

        with self.assertRaises(RuntimeError), transaction.atomic():
            change_visibility(media, "public", self.owner)
            raise RuntimeError("the caller's next write failed")

        self.assertEqual(stored(media)["state"], "private")
        self.assertIsNone(stored(media)["published_at"])

    def test_a_deleted_media_raises(self):
        media = create_test_media(self.owner, state="private")
        Media.objects.filter(pk=media.pk).delete()

        with self.assertRaises(Media.DoesNotExist):
            change_visibility(media, "public", self.owner)

    def test_a_full_save_from_a_stale_instance_keeps_the_published_record(self):
        media = create_test_media(self.owner, state="private")
        stale = Media.objects.get(pk=media.pk)
        change_visibility(media, "public", self.owner)
        first = stored(media)

        stale.title = "Edited elsewhere"
        stale.save()
        change_visibility(media, "private", self.staff)
        change_visibility(media, "public", self.staff)

        self.assertEqual(Media.objects.get(pk=media.pk).title, "Edited elsewhere")
        self.assertEqual(
            (stored(media)["published_at"], stored(media)["published_by"]),
            (first["published_at"], self.owner.pk),
        )

    def test_a_copy_of_a_published_media_starts_unpublished(self):
        media = create_test_media(self.owner, state="private")
        change_visibility(media, "public", self.owner)
        copy = Media.objects.get(pk=media.pk)
        copy.pk = None
        copy._state.adding = True
        copy.uid = uuid.uuid4()
        copy.friendly_token = ""

        with patch.object(Media, "media_init", return_value=None):
            copy.save()

        self.assertIsNotNone(stored(media)["published_at"])
        self.assertEqual((stored(copy)["published_at"], stored(copy)["published_by"]), (None, None))

    def test_one_edit_records_published_only_if_it_ends_listed(self):
        cases = [
            (
                "public and review cleared",
                {"state": "private"},
                {"visibility": "public", "approved": False},
                False,
            ),
            (
                "public and encoding failed",
                {"state": "private"},
                {"visibility": "public", "encoding_status": "fail"},
                False,
            ),
            (
                "approved and made private",
                {"state": "public", "is_reviewed": False},
                {"visibility": "private", "approved": True},
                False,
            ),
            (
                "public and approved",
                {"state": "private", "is_reviewed": False},
                {"visibility": "public", "approved": True},
                True,
            ),
        ]
        for label, fields, changes, published in cases:
            with self.subTest(label):
                media = create_test_media(self.owner, **fields)

                change_listing(media, self.staff, **changes)

                row = stored(media)
                expected = (True, self.staff.pk) if published else (False, None)
                self.assertEqual((row["published_at"] is not None, row["published_by"]), expected)

    def test_inside_one_edit_published_waits_for_the_end_and_names_the_last_actor_to_list_it(self):
        cases = [
            # (case, steps, Actor recorded or None for no record)
            ("approved, then the encoding failed", [("approve", self.owner), ("fail", None)], None),
            ("approved by staff", [("approve", self.staff)], self.staff),
            (
                "approved by the owner, cleared, approved by staff",
                [("approve", self.owner), ("clear", self.owner), ("approve", self.staff)],
                self.staff,
            ),
        ]
        steps = {
            "approve": lambda media, actor: review(media, True, actor),
            "clear": lambda media, actor: review(media, False, actor),
            "fail": lambda media, actor: set_encoding_status(media, "fail"),
        }
        for label, edit, recorded_by in cases:
            with self.subTest(label):
                media = create_test_media(self.owner, state="public", is_reviewed=False)

                with one_edit():
                    for step, actor in edit:
                        steps[step](media, actor)
                        self.assertIsNone(stored(media)["published_at"])

                row = stored(media)
                self.assertEqual(row["published_at"] is not None, recorded_by is not None)
                self.assertEqual(row["published_by"], recorded_by and recorded_by.pk)

    def test_each_operation_clears_the_media_caches_again_after_commit(self):
        cases = [
            ("visibility", {"state": "private"}, lambda media: change_visibility(media, "unlisted", None)),
            ("review", {"is_reviewed": False}, lambda media: review(media, True, None)),
            ("encoding", {"encoding_status": "running"}, lambda media: set_encoding_status(media, "success")),
        ]
        for label, fields, operation in cases:
            with self.subTest(label):
                media = create_test_media(self.owner, **fields)

                with (
                    patch("files.media_operations.invalidate_media_cache") as detail,
                    patch("files.media_operations.invalidate_media_list_cache") as listing,
                ):
                    with self.captureOnCommitCallbacks() as callbacks:
                        operation(media)
                    self.assertEqual((detail.call_count, listing.call_count), (0, 0))

                    for callback in callbacks:
                        callback()

                detail.assert_called_once_with(media.friendly_token)
                listing.assert_called_once_with()

    def test_prepare_new_media_refuses_a_stored_media(self):
        media = create_test_media(self.owner, state="private")

        with self.assertRaises(ValueError):
            prepare_new_media(media, visibility="public")


def recorded(media):
    """The listing events recorded for a Media, oldest first: (type, actor id, the payload fields that vary)."""
    events = DomainEvent.objects.filter(payload__media_id=media.pk).order_by("occurred_at")
    fields = ("old_state", "new_state", "reason", "published")
    return [
        (event.type, event.actor_id, {key: event.payload[key] for key in fields if key in event.payload})
        for event in events
    ]


def changed(old, new, *, reason="", published=False):
    return {"old_state": old, "new_state": new, "reason": reason, "published": published}


class ListingEventTests(TestCase):
    """Each operation records media.published and media.visibility_changed in its own transaction (#1149)."""

    def setUp(self):
        self.owner = create_test_user()
        self.staff = create_test_user(is_editor=True)

    def test_each_change_records_its_events(self):
        def visibility(state, reason=""):
            return lambda media, actor: change_visibility(media, state, actor, reason=reason)

        def approve(media, actor):
            return review(media, True, actor)

        first_publish = [
            ("media.published", {}),
            ("media.visibility_changed", changed("private", "public", published=True)),
        ]
        cases = [
            # (case, starting fields, change, events as (type, payload fields that vary))
            ("the first publish", {"state": "private"}, visibility("public"), first_publish),
            (
                "public again after a first publish",
                {"state": "private", "published_at": timezone.now()},
                visibility("public"),
                [("media.visibility_changed", changed("private", "public"))],
            ),
            (
                "public while not reviewed",
                {"state": "private", "is_reviewed": False},
                visibility("public"),
                [("media.visibility_changed", changed("private", "public"))],
            ),
            (
                "made private by the schedule",
                {"state": "public"},
                visibility("private", reason="schedule"),
                [("media.visibility_changed", changed("public", "private", reason="schedule"))],
            ),
            ("the stored value again", {"state": "public"}, visibility("public"), []),
            ("a review that completes Listed", {"is_reviewed": False}, approve, [("media.published", {})]),
            ("a review that leaves it private", {"state": "private", "is_reviewed": False}, approve, []),
            (
                "one edit: public and approved",
                {"state": "private", "is_reviewed": False},
                lambda media, actor: change_listing(media, actor, visibility="public", approved=True),
                first_publish,
            ),
            (
                "one edit: public and review cleared",
                {"state": "private"},
                lambda media, actor: change_listing(media, actor, visibility="public", approved=False),
                [("media.visibility_changed", changed("private", "public"))],
            ),
        ]
        for label, fields, change, expected in cases:
            with self.subTest(label):
                fields = dict(fields)
                published_at = fields.pop("published_at", None)
                media = create_test_media(self.owner, **{"state": "public", **fields})
                Media.objects.filter(pk=media.pk).update(published_at=published_at)

                change(media, self.staff)

                self.assertEqual(recorded(media), [(kind, self.staff.pk, payload) for kind, payload in expected])

    def test_one_edit_records_one_visibility_change_from_the_first_state_to_the_last(self):
        media = create_test_media(self.owner, state="private", is_reviewed=False)

        with one_edit():
            change_visibility(media, "unlisted", self.owner)
            change_visibility(media, "public", self.staff)

        self.assertEqual(recorded(media), [("media.visibility_changed", self.staff.pk, changed("private", "public"))])

    def test_an_edit_that_ends_where_it_started_records_no_visibility_change(self):
        media = create_test_media(self.owner, state="private", is_reviewed=False)

        with one_edit():
            change_visibility(media, "public", self.staff)
            change_visibility(media, "private", self.staff)

        self.assertEqual(recorded(media), [])

    def test_a_change_that_rolls_back_records_no_event(self):
        media = create_test_media(self.owner, state="private")

        with self.assertRaises(RuntimeError), transaction.atomic():
            change_visibility(media, "public", self.owner)
            raise RuntimeError("the caller's next write failed")

        self.assertEqual(recorded(media), [])


@override_settings(MFA_REQUIRED_ROLES=[])
class PublishedThroughTheSitesTests(TestCase):
    def setUp(self):
        self.owner = create_test_user(advancedUser=True)
        self.category = Category.objects.first() or Category.objects.create(
            title="Test Category", user=self.owner, is_global=True
        )
        Language.objects.get_or_create(code="en", defaults={"title": "English"})

    def _edit_page_post(self, media, **overrides):
        data = {
            "title": "Film",
            "state": "public",
            "summary": "summary",
            "description": "description",
            "media_language": "en",
            "media_country": "AU",
            "category": [self.category.id],
            "new_tags": "",
            "year_produced": "2025",
            **overrides,
        }
        return self.client.post(f"{reverse('edit_media')}?m={media.friendly_token}", data)

    def test_owner_sets_public_while_encoding_runs_then_encoding_publishes_with_no_actor(self):
        media = create_test_media(self.owner, state="private", encoding_status="running")
        self.client.force_login(self.owner)

        response = self._edit_page_post(media)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(stored(media)["state"], "public")
        self.assertIsNone(stored(media)["published_at"])

        profile, _ = EncodeProfile.objects.get_or_create(
            name="720p", defaults={"extension": "mp4", "codec": "h264", "resolution": 720}
        )
        with (
            patch("files.tasks.create_hls.delay"),
            patch("files.models.encoding._schedule_storage_usage_refresh_for_media"),
        ):
            Encoding.objects.create(media=media, profile=profile, status="success", chunk=False)

        row = stored(media)
        self.assertEqual(row["encoding_status"], "success")
        self.assertIsNotNone(row["published_at"])
        self.assertIsNone(row["published_by"])

    def test_edit_page_applies_visibility_and_review_together_or_not_at_all(self):
        editor = create_test_user(is_editor=True)
        media = create_test_media(self.owner, state="private", is_reviewed=False)
        self.client.force_login(editor)

        with (
            patch("files.media_operations.review", side_effect=RuntimeError("review failed")),
            self.assertRaises(RuntimeError),
        ):
            self._edit_page_post(media, is_reviewed="on")

        row = stored(media)
        self.assertEqual((row["state"], row["is_reviewed"], row["published_at"]), ("private", False, None))

    def test_edit_page_setting_public_and_clearing_review_records_nothing(self):
        editor = create_test_user(is_editor=True)
        media = create_test_media(self.owner, state="private")
        self.client.force_login(editor)

        response = self._edit_page_post(media)

        self.assertEqual(response.status_code, 302)
        row = stored(media)
        self.assertEqual((row["state"], row["is_reviewed"]), ("public", False))
        self.assertEqual((row["published_at"], row["published_by"]), (None, None))

    def test_owner_publishing_an_encoded_media_records_the_owner(self):
        media = create_test_media(self.owner, state="private")
        self.client.force_login(self.owner)

        self._edit_page_post(media)

        self.assertEqual(stored(media)["published_by"], self.owner.pk)
        published = DomainEvent.objects.get(type="media.published")
        self.assertEqual((published.actor, published.payload["media_id"]), (self.owner, media.pk))

    def test_bulk_state_change_records_each_media_with_the_owner_as_actor(self):
        medias = [create_test_media(self.owner, state="private") for _ in range(2)]
        already_public = create_test_media(self.owner, state="public")
        self.client.force_login(self.owner)

        response = self.client.post(
            "/api/v1/my_uploads/bulk_state",
            data=json.dumps({"tokens": [m.friendly_token for m in [*medias, already_public]], "state": "public"}),
            content_type="application/json",
        )

        self.assertEqual(response.json(), {"updated": 3})
        for media in medias:
            row = stored(media)
            self.assertEqual((row["state"], row["published_by"]), ("public", self.owner.pk))
            self.assertIsNotNone(row["published_at"])
        self.assertIsNone(stored(already_public)["published_at"])
        published = DomainEvent.objects.filter(type="media.published")
        self.assertEqual(sorted(event.payload["media_id"] for event in published), [media.pk for media in medias])
        self.assertEqual({event.actor_id for event in published}, {self.owner.pk})

    def test_staff_approving_the_review_records_the_staff_member(self):
        staff = create_test_user(is_editor=True)
        media = create_test_media(self.owner, state="public", is_reviewed=False)
        self.client.force_login(staff)

        response = self.client.post(
            f"/api/v1/media/{media.friendly_token}",
            data=json.dumps({"type": "review", "result": True}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        row = stored(media)
        self.assertEqual((row["is_reviewed"], row["published_by"]), (True, staff.pk))

    def test_admin_review_change_records_the_admin(self):
        superuser = create_test_user(is_superuser=True, is_staff=True)
        media = create_test_media(self.owner, state="public", is_reviewed=False, summary="summary")
        Media.objects.filter(pk=media.pk).update(media_file="original/test.mp4")
        self.client.force_login(superuser)
        change_url = reverse("admin:files_media_change", args=[media.pk])
        data = _admin_change_form_data(self.client.get(change_url))
        self.assertEqual((data["state"], data.get("is_reviewed"), data["encoding_status"]), ("public", None, "success"))
        data["is_reviewed"] = "on"

        with patch.object(Media, "media_init", return_value=None):
            response = self.client.post(change_url, data)

        self.assertRedirects(response, reverse("admin:files_media_changelist"), fetch_redirect_response=False)
        row = stored(media)
        self.assertEqual((row["state"], row["is_reviewed"], row["published_by"]), ("public", True, superuser.pk))

    def test_admin_setting_public_and_clearing_review_records_nothing(self):
        superuser = create_test_user(is_superuser=True, is_staff=True)
        media = create_test_media(self.owner, state="private", summary="summary")
        Media.objects.filter(pk=media.pk).update(media_file="original/test.mp4")
        self.client.force_login(superuser)
        change_url = reverse("admin:files_media_change", args=[media.pk])
        data = _admin_change_form_data(self.client.get(change_url))
        data["state"] = "public"
        del data["is_reviewed"]

        with patch.object(Media, "media_init", return_value=None):
            response = self.client.post(change_url, data)

        self.assertRedirects(response, reverse("admin:files_media_changelist"), fetch_redirect_response=False)
        row = stored(media)
        self.assertEqual((row["state"], row["is_reviewed"]), ("public", False))
        self.assertEqual((row["published_at"], row["published_by"]), (None, None))

    def _admin_add_image(self, superuser, **choices):
        """Add an image in the admin. media_init settles its encoding while the media is new, as for any image."""
        self.client.force_login(superuser)
        add_url = reverse("admin:files_media_add")
        data = _admin_change_form_data(self.client.get(add_url))
        self.assertEqual((data.get("is_reviewed"), data["encoding_status"]), ("on", "pending"))
        data.update(
            user=self.owner.pk,
            title="Film",
            summary="summary",
            search="film",
            media_file=SimpleUploadedFile("film.jpg", b"image"),
            **choices,
        )
        data = {name: value for name, value in data.items() if value is not None}
        seen_by_media_init = []

        def media_init(media):
            seen_by_media_init.append(media.is_reviewed)
            set_encoding_status(media, "success")

        with patch.object(Media, "media_init", media_init):
            response = self.client.post(add_url, data)

        self.assertRedirects(response, reverse("admin:files_media_changelist"), fetch_redirect_response=False)
        row = Media.objects.values("state", "is_reviewed", "encoding_status", "published_at", "published_by").get(
            title="Film"
        )
        return row, seen_by_media_init

    @override_settings(PORTAL_WORKFLOW="public")
    def test_admin_adding_an_unreviewed_media_stores_it_unreviewed_before_media_init(self):
        superuser = create_test_user(is_superuser=True, is_staff=True)

        row, seen_by_media_init = self._admin_add_image(superuser, is_reviewed=None)

        self.assertEqual(seen_by_media_init, [False])
        self.assertEqual((row["state"], row["is_reviewed"], row["encoding_status"]), ("public", False, "success"))
        self.assertEqual((row["published_at"], row["published_by"]), (None, None))

    @override_settings(PORTAL_WORKFLOW="public")
    def test_admin_adding_an_image_records_published_only_if_the_add_ends_listed(self):
        cases = [
            # (case, encoding status the editor chose, stored status, recorded)
            ("no status chosen: media_init's success stands", {}, "success", True),
            ("failed chosen", {"encoding_status": "fail"}, "fail", False),
            ("running chosen", {"encoding_status": "running"}, "running", False),
        ]
        for case, choices, encoding_status, recorded in cases:
            with self.subTest(case), transaction.atomic():
                superuser = create_test_user(is_superuser=True, is_staff=True)

                row, _ = self._admin_add_image(superuser, **choices)

                self.assertEqual(
                    (row["state"], row["is_reviewed"], row["encoding_status"]), ("public", True, encoding_status)
                )
                self.assertEqual(row["published_at"] is not None, recorded)
                # media_init made it Listed, so the system is the Actor.
                self.assertIsNone(row["published_by"])
                transaction.set_rollback(True)


class BackfillPublishedTests(TestCase):
    def test_backfill_records_every_listed_media_and_no_other(self):
        owner = create_test_user()
        add_date = timezone.now() - timedelta(days=30)
        listed = create_test_media(owner, state="public", add_date=add_date)
        listed_without_date = create_test_media(owner, state="public")
        Media.objects.filter(pk=listed_without_date.pk).update(add_date=None)
        earlier = timezone.now() - timedelta(days=3)
        already_recorded = create_test_media(owner, state="public")
        Media.objects.filter(pk=already_recorded.pk).update(published_at=earlier)
        not_listed = [
            create_test_media(owner, state="private"),
            create_test_media(owner, state="unlisted"),
            create_test_media(owner, state="public", is_reviewed=False),
            create_test_media(owner, state="public", encoding_status="pending"),
        ]

        with patch("builtins.print"):
            backfill_migration.backfill_published(apps, None)

        self.assertEqual(stored(listed)["published_at"], add_date)
        self.assertIsNotNone(stored(listed_without_date)["published_at"])
        self.assertEqual(stored(already_recorded)["published_at"], earlier)
        for media in not_listed:
            self.assertIsNone(stored(media)["published_at"])
        self.assertFalse(Media.objects.listed().filter(published_at__isnull=True).exists())
        self.assertFalse(Media.objects.exclude(pk__in=Media.objects.listed()).exclude(published_at=None).exists())
