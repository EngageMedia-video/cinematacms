import json
from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.test import Client, RequestFactory, TestCase, override_settings

from files.community_impact_validators import GENERIC_TRUSTED_URL_ERROR
from files.methods import can_manage_film_impact
from files.models import CommunityImpact, Playlist, PlaylistMedia
from files.serializers import CommunityImpactSerializer, ManageCommunityImpactSerializer, SingleMediaSerializer
from files.tests.helpers import create_test_media, create_test_user, make_vite_loader_mock

# A screening submission must say when, where, and by whom it was organised.
SCREENING_DETAILS = {
    "year": 2024,
    "city": "Manila",
    "country": "PH",
    "organiser": "Youth Media Collective",
}


class CommunityImpactModelTests(TestCase):
    def test_save_truncates_details_to_80_words(self):
        user = create_test_user()
        media = create_test_media(user)
        details = " ".join(f"word{i}" for i in range(90))

        impact = CommunityImpact.objects.create(
            media=media,
            user=user,
            category=CommunityImpact.SCREENING,
            status=CommunityImpact.APPROVED,
            title="Community screening",
            details=details,
            event_date=date(2026, 5, 29),
        )

        self.assertEqual(len(impact.details.split()), 80)

    def test_orders_year_only_entries_with_their_year(self):
        user = create_test_user()
        media = create_test_media(user)

        def create(title, **dates):
            return CommunityImpact.objects.create(
                media=media,
                user=user,
                category=CommunityImpact.SCREENING,
                status=CommunityImpact.APPROVED,
                title=title,
                **dates,
            )

        legacy_2025 = create("Legacy screening", event_date=date(2025, 3, 1))
        year_only_2025 = create("Screening in 2025", year=2025)
        year_only_2026 = create("Screening in 2026", year=2026)

        # Within a year, an entry with an exact day comes before one with only the year.
        self.assertEqual(
            list(CommunityImpact.objects.filter(media=media)),
            [year_only_2026, legacy_2025, year_only_2025],
        )


class CommunityImpactSerializerTests(TestCase):
    def test_rejects_details_over_80_words(self):
        details = " ".join(f"word{i}" for i in range(81))
        serializer = CommunityImpactSerializer(
            data={
                **SCREENING_DETAILS,
                "category": CommunityImpact.SCREENING,
                "title": "Community screening",
                "details": details,
                "event_date": "2026-05-29",
                "url": "",
            }
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("details", serializer.errors)

    def test_rejects_unsafe_urls(self):
        for bad_url in ("http://drive.google.com/x", "https://192.168.1.1/x"):
            serializer = CommunityImpactSerializer(
                data={
                    **SCREENING_DETAILS,
                    "category": CommunityImpact.SCREENING,
                    "title": "Community screening",
                    "event_date": "2026-05-29",
                    "url": bad_url,
                }
            )
            self.assertFalse(serializer.is_valid(), msg=f"Expected {bad_url!r} to be rejected")
            self.assertIn("url", serializer.errors)
            self.assertEqual(str(serializer.errors["url"][0]), GENERIC_TRUSTED_URL_ERROR)

    def test_rejects_non_writable_categories_on_write(self):
        for category in (CommunityImpact.SAVES, CommunityImpact.CURATED):
            serializer = CommunityImpactSerializer(
                data={
                    "category": category,
                    "title": "Non-writable category",
                    "event_date": "2026-05-29",
                    "url": "",
                }
            )
            self.assertFalse(serializer.is_valid(), msg=f"Expected {category!r} to be rejected")
            self.assertIn("category", serializer.errors)

    def test_does_not_fill_event_date_from_submission_date(self):
        serializer = CommunityImpactSerializer(
            data={
                **SCREENING_DETAILS,
                "category": CommunityImpact.SCREENING,
                "title": "Community screening",
                "url": "",
            }
        )

        self.assertTrue(serializer.is_valid(), msg=serializer.errors)
        self.assertNotIn("event_date", serializer.validated_data)

    def test_accepts_https_urls(self):
        for good_url in ("https://drive.google.com/file/d/abc/view", "https://example.com/path"):
            serializer = CommunityImpactSerializer(
                data={
                    **SCREENING_DETAILS,
                    "category": CommunityImpact.SCREENING,
                    "title": "Community screening",
                    "event_date": "2026-05-29",
                    "url": good_url,
                }
            )
            self.assertTrue(serializer.is_valid(), msg=serializer.errors)

    def test_single_media_serializer_groups_community_impacts(self):
        user = create_test_user()
        media = create_test_media(user)
        CommunityImpact.objects.create(
            media=media,
            user=user,
            category=CommunityImpact.SCREENING,
            status=CommunityImpact.APPROVED,
            title="Community screening",
            event_date=date(2026, 5, 29),
        )
        CommunityImpact.objects.create(
            media=media,
            user=user,
            category=CommunityImpact.CURATED,
            status=CommunityImpact.APPROVED,
            title="Climate playlist",
            event_date=date(2026, 5, 30),
        )
        CommunityImpact.objects.create(
            media=media,
            user=user,
            category=CommunityImpact.FEATURED,
            status=CommunityImpact.WAITING_APPROVAL,
            title="Pending feature",
            event_date=date(2026, 5, 31),
        )
        CommunityImpact.objects.create(
            media=media,
            user=user,
            category=CommunityImpact.ACADEMIC,
            status=CommunityImpact.REJECTED,
            title="Hidden classroom use",
            event_date=date(2026, 6, 1),
        )
        request = RequestFactory().get(f"/api/v1/media/{media.friendly_token}")
        request.user = AnonymousUser()

        data = SingleMediaSerializer(media, context={"request": request}).data

        self.assertEqual(data["community_impacts"]["screening"][0]["title"], "Community screening")
        self.assertEqual(data["community_impacts"]["curated"][0]["title"], "Climate playlist")
        self.assertEqual(data["community_impacts"]["featured"], [])
        self.assertEqual(data["community_impacts"]["academic"], [])

    def test_single_media_serializer_counts_playlist_save_without_like(self):
        user = create_test_user()
        media = create_test_media(user)
        playlist = Playlist.objects.create(user=user, title="Community playlist")
        PlaylistMedia.objects.create(media=media, playlist=playlist)
        CommunityImpact.objects.create(
            media=media,
            user=user,
            category=CommunityImpact.SAVES,
            status=CommunityImpact.APPROVED,
            title="Manual save should be ignored",
            event_date=date(2026, 5, 29),
        )
        request = RequestFactory().get(f"/api/v1/media/{media.friendly_token}")
        request.user = AnonymousUser()

        data = SingleMediaSerializer(media, context={"request": request}).data

        saves = data["community_impacts"]["saves"]
        self.assertEqual(saves["entries"], [])
        self.assertEqual(saves["totalCount"], {"saves": 1, "playlists": 1})
        self.assertTrue(saves["lastEventAt"])

    def test_single_media_serializer_counts_one_saver_across_multiple_playlists(self):
        user = create_test_user()
        media = create_test_media(user)
        PlaylistMedia.objects.create(
            media=media,
            playlist=Playlist.objects.create(user=user, title="Community playlist"),
        )
        PlaylistMedia.objects.create(
            media=media,
            playlist=Playlist.objects.create(user=user, title="Second community playlist"),
        )
        request = RequestFactory().get(f"/api/v1/media/{media.friendly_token}")
        request.user = AnonymousUser()

        data = SingleMediaSerializer(media, context={"request": request}).data

        saves = data["community_impacts"]["saves"]
        self.assertEqual(saves["totalCount"], {"saves": 1, "playlists": 2})

    def test_single_media_serializer_counts_distinct_playlist_owners_as_savers(self):
        user = create_test_user()
        other_user = create_test_user()
        media = create_test_media(user)
        PlaylistMedia.objects.create(
            media=media,
            playlist=Playlist.objects.create(user=user, title="Community playlist"),
        )
        PlaylistMedia.objects.create(
            media=media,
            playlist=Playlist.objects.create(user=other_user, title="Another community playlist"),
        )
        request = RequestFactory().get(f"/api/v1/media/{media.friendly_token}")
        request.user = AnonymousUser()

        data = SingleMediaSerializer(media, context={"request": request}).data

        saves = data["community_impacts"]["saves"]
        self.assertEqual(saves["totalCount"], {"saves": 2, "playlists": 2})


class CommunityImpactEndpointTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = create_test_user(username="impactuser", password="testpass123")
        self.media = create_test_media(self.user)
        self.url = f"/api/v1/media/{self.media.friendly_token}/community-impacts"

    def test_public_can_list_community_impacts(self):
        CommunityImpact.objects.create(
            media=self.media,
            user=self.user,
            category=CommunityImpact.FEATURED,
            status=CommunityImpact.APPROVED,
            title="Regional feature",
            event_date=date(2026, 5, 29),
        )
        CommunityImpact.objects.create(
            media=self.media,
            user=self.user,
            category=CommunityImpact.SCREENING,
            status=CommunityImpact.WAITING_APPROVAL,
            title="Pending screening",
            event_date=date(2026, 5, 30),
        )
        CommunityImpact.objects.create(
            media=self.media,
            user=self.user,
            category=CommunityImpact.ACADEMIC,
            status=CommunityImpact.REJECTED,
            title="Inactive classroom use",
            event_date=date(2026, 5, 31),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        results = response.json()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Regional feature")
        self.assertEqual(results[0]["status"], CommunityImpact.APPROVED)

    def test_authenticated_user_can_create_community_impact(self):
        self.client.login(username="impactuser", password="testpass123")

        with patch("files.views.comments.invalidate_media_cache") as invalidate_media_cache:
            response = self.client.post(
                self.url,
                data={
                    **SCREENING_DETAILS,
                    "category": CommunityImpact.SCREENING,
                    "title": "Community screening",
                    "details": "Screened with a youth media collective.",
                    "url": "https://drive.google.com/file/d/screening/view",
                },
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 201)
        impact = CommunityImpact.objects.get(media=self.media)
        self.assertEqual(impact.status, CommunityImpact.WAITING_APPROVAL)
        self.assertEqual(response.json()["status"], CommunityImpact.WAITING_APPROVAL)
        self.assertEqual(impact.year, 2024)
        self.assertIsNone(impact.event_date)
        self.assertIsNone(response.json()["event_date"])
        invalidate_media_cache.assert_called_once_with(self.media.friendly_token)

    def test_submission_defaults_to_waiting_approval(self):
        self.client.login(username="impactuser", password="testpass123")

        response = self.client.post(
            self.url,
            data={
                **SCREENING_DETAILS,
                "category": CommunityImpact.SCREENING,
                "title": "Community screening",
                "url": "",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        impact = CommunityImpact.objects.get(media=self.media)
        self.assertEqual(impact.status, CommunityImpact.WAITING_APPROVAL)
        self.assertEqual(response.json()["status"], CommunityImpact.WAITING_APPROVAL)

    def test_regular_user_submission_waits_for_approval_even_on_own_media(self):
        other_user = create_test_user(username="regularotherimpact", password="testpass123")
        cases = [
            ("film owner", "impactuser"),
            ("another member", other_user.username),
        ]

        for label, username in cases:
            with self.subTest(label):
                self.client.logout()
                self.client.login(username=username, password="testpass123")
                response = self.client.post(
                    self.url,
                    data={
                        **SCREENING_DETAILS,
                        "category": CommunityImpact.SCREENING,
                        "title": f"Community screening by {label}",
                        "url": "",
                    },
                    content_type="application/json",
                )

                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()["status"], CommunityImpact.WAITING_APPROVAL)
                impact = CommunityImpact.objects.get(media=self.media, title=f"Community screening by {label}")
                self.assertEqual(impact.status, CommunityImpact.WAITING_APPROVAL)

    def test_trusted_user_auto_approves_own_media_submission(self):
        trusted_user = create_test_user(username="trustedownerimpact", password="testpass123", advancedUser=True)
        trusted_media = create_test_media(trusted_user)
        self.client.login(username="trustedownerimpact", password="testpass123")

        response = self.client.post(
            f"/api/v1/media/{trusted_media.friendly_token}/community-impacts",
            data={
                **SCREENING_DETAILS,
                "category": CommunityImpact.SCREENING,
                "title": "Community screening by owner",
                "url": "",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        impact = CommunityImpact.objects.get(media=trusted_media, user=trusted_user)
        self.assertEqual(impact.status, CommunityImpact.APPROVED)
        self.assertEqual(response.json()["status"], CommunityImpact.APPROVED)

    def test_trusted_user_submission_on_other_media_waits_for_approval(self):
        trusted_user = create_test_user(username="trustedotherimpact", password="testpass123", advancedUser=True)
        self.client.login(username="trustedotherimpact", password="testpass123")

        response = self.client.post(
            self.url,
            data={
                **SCREENING_DETAILS,
                "category": CommunityImpact.SCREENING,
                "title": "Community screening by trusted user",
                "url": "",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        impact = CommunityImpact.objects.get(media=self.media, user=trusted_user)
        self.assertEqual(impact.status, CommunityImpact.WAITING_APPROVAL)
        self.assertEqual(response.json()["status"], CommunityImpact.WAITING_APPROVAL)

    def test_elevated_roles_auto_approve_any_media_submission(self):
        role_users = [
            create_test_user(username="curatorimpact", password="testpass123", is_curator=True),
            create_test_user(username="editorimpact", password="testpass123", is_editor=True),
            create_test_user(username="managerimpact", password="testpass123", is_manager=True),
            create_test_user(username="superimpact", password="testpass123", is_superuser=True),
        ]

        for role_user in role_users:
            with self.subTest(username=role_user.username):
                self.client.logout()
                self.client.login(username=role_user.username, password="testpass123")
                response = self.client.post(
                    self.url,
                    data={
                        **SCREENING_DETAILS,
                        "category": CommunityImpact.SCREENING,
                        "title": f"Community screening by {role_user.username}",
                        "url": "",
                    },
                    content_type="application/json",
                )

                self.assertEqual(response.status_code, 201)
                impact = CommunityImpact.objects.get(media=self.media, user=role_user)
                self.assertEqual(impact.status, CommunityImpact.APPROVED)
                self.assertEqual(response.json()["status"], CommunityImpact.APPROVED)

    def test_rejects_unsafe_submission_url(self):
        self.client.login(username="impactuser", password="testpass123")

        response = self.client.post(
            self.url,
            data={
                **SCREENING_DETAILS,
                "category": CommunityImpact.SCREENING,
                "title": "Unsafe screening",
                "url": "https://192.168.1.1/x",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["url"][0], GENERIC_TRUSTED_URL_ERROR)
        self.assertFalse(CommunityImpact.objects.filter(media=self.media, title="Unsafe screening").exists())

    def test_authenticated_user_cannot_create_saves_impact(self):
        self.client.login(username="impactuser", password="testpass123")

        response = self.client.post(
            self.url,
            data={
                "category": CommunityImpact.SAVES,
                "title": "Manual save",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("category", response.json())
        self.assertFalse(CommunityImpact.objects.filter(media=self.media).exists())

    def test_anonymous_user_cannot_create_community_impact(self):
        response = self.client.post(
            self.url,
            data={
                "category": CommunityImpact.CURATED,
                "title": "Climate playlist",
                "event_date": "2026-05-29",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)


class ManageCommunityImpactTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.regular_user = create_test_user(username="regularimpact", password="testpass123")
        self.advanced_user = create_test_user(
            username="advancedimpact",
            password="testpass123",
            advancedUser=True,
        )
        self.curator_user = create_test_user(
            username="curatorimpactmanager",
            password="testpass123",
            is_curator=True,
        )
        self.editor_user = create_test_user(
            username="editorimpactmanager",
            password="testpass123",
            is_editor=True,
        )
        self.manager_user = create_test_user(
            username="managerimpactmanager",
            password="testpass123",
            is_manager=True,
        )
        self.superuser = create_test_user(
            username="impactadmin",
            password="testpass123",
            is_superuser=True,
            is_staff=True,
        )
        self.media = create_test_media(self.regular_user)
        type(self.media).objects.filter(pk=self.media.pk).update(title="Climate Film")
        self.media.refresh_from_db()
        self.impact = CommunityImpact.objects.create(
            media=self.media,
            user=self.regular_user,
            category=CommunityImpact.SCREENING,
            status=CommunityImpact.WAITING_APPROVAL,
            title="Community screening",
            details="Screened with a youth media collective.",
            event_date=date(2026, 5, 29),
        )
        CommunityImpact.objects.create(
            media=self.media,
            user=self.superuser,
            category=CommunityImpact.CURATED,
            status=CommunityImpact.APPROVED,
            title="Regional playlist",
            event_date=date(2026, 5, 30),
        )

    def test_can_manage_film_impact_helper(self):
        self.assertFalse(can_manage_film_impact(self.regular_user))
        self.assertFalse(can_manage_film_impact(self.advanced_user))
        self.assertTrue(can_manage_film_impact(self.curator_user))
        self.assertTrue(can_manage_film_impact(self.editor_user))
        self.assertTrue(can_manage_film_impact(self.manager_user))
        self.assertTrue(can_manage_film_impact(self.superuser))

    def test_manage_serializer_uses_cinemata_edit_url(self):
        request = RequestFactory().get("/api/v1/manage_film_impact")

        data = ManageCommunityImpactSerializer(self.impact, context={"request": request}).data

        self.assertNotIn("admin_url", data)
        self.assertIn(f"/manage/film-impact/{self.impact.uid}/edit", data["edit_url"])
        self.assertEqual(data["media"]["friendly_token"], self.media.friendly_token)
        self.assertEqual(data["user"]["username"], self.regular_user.username)
        self.assertEqual(data["status"], CommunityImpact.WAITING_APPROVAL)
        self.assertEqual(data["status_label"], "Waiting for approval")

    def test_api_regular_user_forbidden(self):
        self.client.login(username="regularimpact", password="testpass123")

        response = self.client.get("/api/v1/manage_film_impact")

        self.assertEqual(response.status_code, 403)

    def test_api_advanced_user_forbidden(self):
        self.client.login(username="advancedimpact", password="testpass123")

        response = self.client.get("/api/v1/manage_film_impact")

        self.assertEqual(response.status_code, 403)

    def test_api_moderation_roles_allowed(self):
        role_users = (self.curator_user, self.editor_user, self.manager_user)

        for role_user in role_users:
            with self.subTest(username=role_user.username):
                self.client.logout()
                self.client.login(username=role_user.username, password="testpass123")

                response = self.client.get("/api/v1/manage_film_impact")

                self.assertEqual(response.status_code, 200)

    def test_api_superuser_can_filter_by_search_and_category(self):
        self.client.login(username="impactadmin", password="testpass123")

        response = self.client.get("/api/v1/manage_film_impact?search=youth&category=screening")

        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["uid"], str(self.impact.uid))

    def test_api_superuser_can_filter_by_status(self):
        self.client.login(username="impactadmin", password="testpass123")

        response = self.client.get(f"/api/v1/manage_film_impact?status={CommunityImpact.WAITING_APPROVAL}")

        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertIn(str(self.impact.uid), {result["uid"] for result in results})
        self.assertTrue(all(result["status"] == CommunityImpact.WAITING_APPROVAL for result in results))

    @patch(
        "django_vite.core.asset_loader.DjangoViteAssetLoader.instance",
        return_value=make_vite_loader_mock(),
    )
    @override_settings(MFA_REQUIRED_ROLES=[])
    def test_manage_page_superuser_allowed(self, _mock_vite):
        self.client.login(username="impactadmin", password="testpass123")

        response = self.client.get("/manage/film-impact")

        self.assertEqual(response.status_code, 200)

    @patch(
        "django_vite.core.asset_loader.DjangoViteAssetLoader.instance",
        return_value=make_vite_loader_mock(),
    )
    def test_manage_page_advanced_user_redirected(self, _mock_vite):
        self.client.login(username="advancedimpact", password="testpass123")

        response = self.client.get("/manage/film-impact")

        self.assertEqual(response.status_code, 302)

    @patch(
        "django_vite.core.asset_loader.DjangoViteAssetLoader.instance",
        return_value=make_vite_loader_mock(),
    )
    @override_settings(MFA_REQUIRED_ROLES=[])
    def test_manage_page_moderation_roles_allowed(self, _mock_vite):
        role_users = (self.curator_user, self.editor_user, self.manager_user)

        for role_user in role_users:
            with self.subTest(username=role_user.username):
                self.client.logout()
                self.client.login(username=role_user.username, password="testpass123")

                response = self.client.get("/manage/film-impact")

                self.assertEqual(response.status_code, 200)

    @patch(
        "django_vite.core.asset_loader.DjangoViteAssetLoader.instance",
        return_value=make_vite_loader_mock(),
    )
    def test_edit_page_advanced_user_redirected(self, _mock_vite):
        self.client.login(username="advancedimpact", password="testpass123")

        response = self.client.get(f"/manage/film-impact/{self.impact.uid}/edit")

        self.assertEqual(response.status_code, 302)

    @patch(
        "django_vite.core.asset_loader.DjangoViteAssetLoader.instance",
        return_value=make_vite_loader_mock(),
    )
    @override_settings(MFA_REQUIRED_ROLES=[])
    def test_edit_page_moderation_roles_allowed(self, _mock_vite):
        role_users = (self.curator_user, self.editor_user, self.manager_user)

        for role_user in role_users:
            with self.subTest(username=role_user.username):
                self.client.logout()
                self.client.login(username=role_user.username, password="testpass123")

                response = self.client.get(f"/manage/film-impact/{self.impact.uid}/edit")

                self.assertEqual(response.status_code, 200)

    def test_api_manager_can_update_impact(self):
        self.client.login(username="managerimpactmanager", password="testpass123")

        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps(
                {
                    "title": "Updated screening",
                    "category": CommunityImpact.ACADEMIC,
                    "status": CommunityImpact.APPROVED,
                    "details": "Used in a classroom discussion.",
                    "event_date": "2026-06-02",
                    "url": "https://drive.google.com/file/d/updated/view",
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.impact.refresh_from_db()
        self.assertEqual(self.impact.title, "Updated screening")
        self.assertEqual(self.impact.category, CommunityImpact.ACADEMIC)
        self.assertEqual(self.impact.status, CommunityImpact.APPROVED)
        self.assertEqual(self.impact.event_date, date(2026, 6, 2))

    def test_api_manager_can_clear_event_date_of_entry_with_year(self):
        CommunityImpact.objects.filter(pk=self.impact.pk).update(year=2026)
        self.client.login(username="managerimpactmanager", password="testpass123")

        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"event_date": None}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.impact.refresh_from_db()
        self.assertIsNone(self.impact.event_date)
        self.assertEqual(self.impact.year, 2026)

    def test_api_manager_cannot_clear_event_date_of_entry_without_year(self):
        self.client.login(username="managerimpactmanager", password="testpass123")

        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"event_date": None}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("event_date", response.json())
        self.impact.refresh_from_db()
        self.assertEqual(self.impact.event_date, date(2026, 5, 29))

    def test_api_sorts_year_only_entries_by_their_year(self):
        curated = CommunityImpact.objects.get(category=CommunityImpact.CURATED)
        year_only_2026 = CommunityImpact.objects.create(
            media=self.media, user=self.regular_user, category=CommunityImpact.SCREENING, title="2026", year=2026
        )
        year_only_2025 = CommunityImpact.objects.create(
            media=self.media, user=self.regular_user, category=CommunityImpact.SCREENING, title="2025", year=2025
        )
        self.client.login(username="impactadmin", password="testpass123")

        newest_first = self.client.get("/api/v1/manage_film_impact").json()["results"]
        oldest_first = self.client.get("/api/v1/manage_film_impact?ordering=asc").json()["results"]

        self.assertEqual(
            [result["uid"] for result in newest_first],
            [str(item.uid) for item in (curated, self.impact, year_only_2026, year_only_2025)],
        )
        self.assertEqual(
            [result["uid"] for result in oldest_first],
            [str(item.uid) for item in (year_only_2025, self.impact, curated, year_only_2026)],
        )

    def test_api_date_range_matches_year_only_entries_in_that_year(self):
        year_only_2026 = CommunityImpact.objects.create(
            media=self.media, user=self.regular_user, category=CommunityImpact.SCREENING, title="2026", year=2026
        )
        CommunityImpact.objects.create(
            media=self.media, user=self.regular_user, category=CommunityImpact.SCREENING, title="2024", year=2024
        )
        curated = CommunityImpact.objects.get(category=CommunityImpact.CURATED)
        self.client.login(username="impactadmin", password="testpass123")

        response = self.client.get("/api/v1/manage_film_impact?event_date_from=2026-05-30&event_date_to=2026-12-31")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {result["uid"] for result in response.json()["results"]},
            {str(curated.uid), str(year_only_2026.uid)},
        )

    def test_api_manager_can_reject_impact(self):
        self.client.login(username="managerimpactmanager", password="testpass123")
        CommunityImpact.objects.filter(pk=self.impact.pk).update(status=CommunityImpact.APPROVED)

        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"status": CommunityImpact.REJECTED}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.impact.refresh_from_db()
        self.assertEqual(self.impact.status, CommunityImpact.REJECTED)

    def test_api_manager_can_reject_waiting_approval_impact(self):
        self.client.login(username="managerimpactmanager", password="testpass123")
        CommunityImpact.objects.filter(pk=self.impact.pk).update(status=CommunityImpact.WAITING_APPROVAL)

        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"status": CommunityImpact.REJECTED}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.impact.refresh_from_db()
        self.assertEqual(self.impact.status, CommunityImpact.REJECTED)

    def test_api_rejects_invalid_status(self):
        self.client.login(username="managerimpactmanager", password="testpass123")

        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"status": "active"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("status", response.json())

    def test_api_manager_cannot_update_to_system_category(self):
        self.client.login(username="managerimpactmanager", password="testpass123")

        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"category": CommunityImpact.SAVES}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("category", response.json())

    def test_api_manager_can_delete_impact(self):
        self.client.login(username="managerimpactmanager", password="testpass123")

        response = self.client.delete(f"/api/v1/manage_film_impact/{self.impact.uid}")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(CommunityImpact.objects.filter(pk=self.impact.pk).exists())

    def test_api_regular_user_cannot_delete_impact(self):
        self.client.login(username="regularimpact", password="testpass123")

        response = self.client.delete(f"/api/v1/manage_film_impact/{self.impact.uid}")

        self.assertEqual(response.status_code, 403)
        self.assertTrue(CommunityImpact.objects.filter(pk=self.impact.pk).exists())

    def test_manage_page_regular_user_redirected(self):
        self.client.login(username="regularimpact", password="testpass123")

        response = self.client.get("/manage/film-impact")

        self.assertEqual(response.status_code, 302)

    def test_edit_page_regular_user_redirected(self):
        self.client.login(username="regularimpact", password="testpass123")

        response = self.client.get(f"/manage/film-impact/{self.impact.uid}/edit")

        self.assertEqual(response.status_code, 302)


class ManageCommunityImpactCountsTests(TestCase):
    """The status tabs show how many entries each status holds under the current filters."""

    def setUp(self):
        self.manager = create_test_user(username="impactcounts", password="testpass123", is_manager=True)
        submitter = create_test_user(username="lintangdocs", password="testpass123")
        rivers = create_test_media(submitter)
        delta = create_test_media(submitter)
        type(rivers).objects.filter(pk=rivers.pk).update(title="Rivers Remember")
        type(delta).objects.filter(pk=delta.pk).update(title="Voices from the Delta")
        rivers.refresh_from_db()
        delta.refresh_from_db()
        entries = [
            (
                rivers,
                CommunityImpact.SCREENING,
                CommunityImpact.WAITING_APPROVAL,
                "Youth climate forum",
                date(2026, 11, 20),
            ),
            (
                delta,
                CommunityImpact.ACADEMIC,
                CommunityImpact.WAITING_APPROVAL,
                "Journalism seminar",
                date(2026, 11, 10),
            ),
            (
                rivers,
                CommunityImpact.SCREENING,
                CommunityImpact.WAITING_APPROVAL,
                "Fishing cooperative",
                date(2026, 11, 24),
            ),
            (delta, CommunityImpact.FEATURED, CommunityImpact.APPROVED, "Documentary newsletter", date(2026, 10, 30)),
            (rivers, CommunityImpact.ACADEMIC, CommunityImpact.APPROVED, "University reading list", date(2026, 9, 1)),
            (rivers, CommunityImpact.SCREENING, CommunityImpact.REJECTED, "Duplicate screening", date(2026, 11, 19)),
        ]
        for media, category, impact_status, title, event_date in entries:
            CommunityImpact.objects.create(
                media=media,
                user=submitter,
                category=category,
                status=impact_status,
                title=title,
                event_date=event_date,
            )
        self.client.force_login(self.manager)

    def counts(self, query=""):
        response = self.client.get(f"/api/v1/manage_film_impact{query}")
        self.assertEqual(response.status_code, 200)
        return response.json()["counts"]

    def test_counts_every_status_without_filters(self):
        self.assertEqual(self.counts(), {"waiting_approval": 3, "approved": 2, "rejected": 1, "all": 6})

    def test_counts_ignore_the_selected_status_tab(self):
        response = self.client.get(f"/api/v1/manage_film_impact?status={CommunityImpact.APPROVED}")

        self.assertEqual(response.json()["count"], 2)
        self.assertEqual(response.json()["counts"], {"waiting_approval": 3, "approved": 2, "rejected": 1, "all": 6})

    def test_counts_follow_each_filter(self):
        cases = {
            "?search=rivers": {"waiting_approval": 2, "approved": 1, "rejected": 1, "all": 4},
            "?search=lintang": {"waiting_approval": 3, "approved": 2, "rejected": 1, "all": 6},
            "?search=seminar": {"waiting_approval": 1, "approved": 0, "rejected": 0, "all": 1},
            "?category=screening": {"waiting_approval": 2, "approved": 0, "rejected": 1, "all": 3},
            "?category=academic": {"waiting_approval": 1, "approved": 1, "rejected": 0, "all": 2},
            "?event_date_from=2026-11-01": {"waiting_approval": 3, "approved": 0, "rejected": 1, "all": 4},
            "?event_date_to=2026-10-31": {"waiting_approval": 0, "approved": 2, "rejected": 0, "all": 2},
            "?event_date_from=2026-11-15&event_date_to=2026-11-22": {
                "waiting_approval": 1,
                "approved": 0,
                "rejected": 1,
                "all": 2,
            },
            "?category=screening&search=forum&status=rejected": {
                "waiting_approval": 1,
                "approved": 0,
                "rejected": 0,
                "all": 1,
            },
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(self.counts(query), expected)


class ManageCommunityImpactLastEditorTests(TestCase):
    """The review drawer names whoever last edited an entry from the manage page."""

    def setUp(self):
        self.manager = create_test_user(username="maimanager", password="testpass123", is_manager=True, name="Mai N")
        submitter = create_test_user(username="talastudio", password="testpass123")
        self.impact = CommunityImpact.objects.create(
            media=create_test_media(submitter),
            user=submitter,
            category=CommunityImpact.SCREENING,
            title="Open-air screening",
            event_date=date(2026, 11, 24),
        )
        self.client.force_login(self.manager)

    def entry_from_list(self):
        results = self.client.get("/api/v1/manage_film_impact").json()["results"]
        return next(result for result in results if result["uid"] == str(self.impact.uid))

    def test_a_new_entry_has_no_last_editor(self):
        self.assertIsNone(self.entry_from_list()["edited_by"])

    def test_saving_from_the_manage_page_records_the_editor(self):
        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"title": "Open-air screening at the harbour"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["edited_by"], {"username": "maimanager", "name": "Mai N"})
        self.assertEqual(self.entry_from_list()["edited_by"], {"username": "maimanager", "name": "Mai N"})

    def test_changing_the_status_records_the_editor(self):
        self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"status": CommunityImpact.APPROVED}),
            content_type="application/json",
        )

        self.impact.refresh_from_db()
        self.assertEqual(self.impact.edited_by, self.manager)

    def test_a_rejected_edit_does_not_record_the_editor(self):
        response = self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"title": ""}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.impact.refresh_from_db()
        self.assertIsNone(self.impact.edited_by)

    def test_deleting_the_editor_keeps_the_entry(self):
        self.client.patch(
            f"/api/v1/manage_film_impact/{self.impact.uid}",
            data=json.dumps({"status": CommunityImpact.APPROVED}),
            content_type="application/json",
        )

        self.manager.delete()

        self.impact.refresh_from_db()
        self.assertIsNone(self.impact.edited_by)
