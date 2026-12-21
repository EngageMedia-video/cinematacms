from copy import deepcopy
from datetime import date

from django.conf import settings
from django.test import TestCase, override_settings
from waffle.models import Flag

from files.models import CommunityImpact
from files.tests.helpers import create_test_media, create_test_user

V2_FLAG = "ui_v2_manage_film_impact"
HERMETIC_DJANGO_VITE = deepcopy(settings.DJANGO_VITE)
HERMETIC_DJANGO_VITE["default"]["dev_mode"] = True


@override_settings(DJANGO_VITE=HERMETIC_DJANGO_VITE, MFA_REQUIRED_ROLES=[])
class ManageFilmImpactPageTestCase(TestCase):
    def setUp(self):
        # Waffle clears its cache on commit, which never runs inside TestCase.
        cached_flag = Flag(name=V2_FLAG)
        cached_flag.flush()
        self.addCleanup(cached_flag.flush)
        self.curator = create_test_user(username="impactcurator", password="testpass123", is_curator=True)
        submitter = create_test_user(username="impactsubmitter", password="testpass123")
        self.impact = CommunityImpact.objects.create(
            media=create_test_media(submitter),
            user=submitter,
            category=CommunityImpact.SCREENING,
            title="Youth climate forum",
            event_date=date(2026, 11, 20),
        )
        self.edit_url = f"/manage/film-impact/{self.impact.uid}/edit"

    def turn_on_v2(self):
        Flag.objects.create(name=V2_FLAG, everyone=True)


class ManageFilmImpactRolloutTests(ManageFilmImpactPageTestCase):
    def test_the_list_keeps_the_v1_page_until_the_flag_is_on(self):
        self.client.force_login(self.curator)

        for url in ("/manage/film-impact", self.edit_url):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertTemplateUsed(response, "cms/manage_film_impact.html")

    def test_the_list_uses_the_v2_shell_when_the_flag_is_on(self):
        self.turn_on_v2()
        self.client.force_login(self.curator)

        response = self.client.get("/manage/film-impact")

        self.assertTemplateUsed(response, "cms/manage_film_impact_revamp.html")
        self.assertContains(response, 'data-ui-variant="v2"')
        self.assertContains(response, 'id="manage-film-impact-page-config"')

    def test_an_old_edit_link_opens_the_v2_list(self):
        self.turn_on_v2()
        self.client.force_login(self.curator)

        response = self.client.get(self.edit_url)

        self.assertTemplateUsed(response, "cms/manage_film_impact_revamp.html")

    def test_the_v2_page_keeps_the_access_check(self):
        self.turn_on_v2()
        self.client.force_login(create_test_user(username="impactmember", password="testpass123"))

        for url in ("/manage/film-impact", self.edit_url):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)


class ManageFilmImpactPageConfigTests(ManageFilmImpactPageTestCase):
    def page_config(self, url="/manage/film-impact"):
        self.turn_on_v2()
        self.client.force_login(self.curator)
        return self.client.get(url).context["manage_film_impact_page_config"]

    def test_the_list_opens_no_entry(self):
        config = self.page_config()

        self.assertEqual(config["apiUrl"], "/api/v1/manage_film_impact")
        self.assertEqual(config["pageUrl"], "/manage/film-impact")
        self.assertIsNone(config["openUid"])
        self.assertEqual(config["pageSize"], 50)

    def test_an_edit_link_opens_its_entry(self):
        self.assertEqual(self.page_config(self.edit_url)["openUid"], str(self.impact.uid))

    def test_the_page_lists_every_category_for_the_filter(self):
        # The drawer keeps an entry's category, so the page only names each one.
        self.assertEqual(
            self.page_config()["categories"],
            [
                {"value": "screening", "label": "Screened In"},
                {"value": "article", "label": "Article or Review"},
                {"value": "referenced", "label": "Referenced in Another Work"},
                {"value": "award", "label": "Award"},
                {"value": "teaching", "label": "Teaching or Research"},
                {"value": "featured", "label": "Featured In"},
                {"value": "saves", "label": "Saves & Playlists"},
                {"value": "academic", "label": "Academic Usage"},
                {"value": "curated", "label": "Curated Into"},
            ],
        )

    def test_the_page_names_each_status(self):
        self.assertEqual(
            self.page_config()["statuses"],
            [
                {"value": "waiting_approval", "label": "Waiting for approval"},
                {"value": "approved", "label": "Approved"},
                {"value": "rejected", "label": "Rejected"},
            ],
        )

    def test_the_field_limits_match_the_server_validators(self):
        self.assertEqual(self.page_config()["limits"], {"titleMaxLength": 200, "detailsMaxWords": 80})
