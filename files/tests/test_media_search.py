from datetime import UTC, date, datetime
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.test import Client, TestCase

from files.models import (
    Category,
    CommunityImpact,
    Language,
    License,
    Media,
    MediaCountry,
    Playlist,
    PlaylistMedia,
    Tag,
    Topic,
)
from files.tests.helpers import create_test_media, create_test_user


class MediaSearchAwardFilterTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = create_test_user(username="impact_user")

        self.screened = self._media("Screened Film", duration=500)
        self.featured = self._media("Featured Film", duration=900)
        self.waiting = self._media("Waiting Film", duration=500)
        self.academic = self._media("Academic Film", duration=500)
        self.awarded = self._media("Awarded Film", duration=500)
        self.plain = self._media("Plain Film", duration=500)

        self._impact(self.screened, CommunityImpact.SCREENING, CommunityImpact.APPROVED)
        self._impact(self.featured, CommunityImpact.FEATURED, CommunityImpact.APPROVED)
        self._impact(self.featured, CommunityImpact.SCREENING, CommunityImpact.APPROVED)
        self._impact(self.waiting, CommunityImpact.SCREENING, CommunityImpact.WAITING_APPROVAL)
        self._impact(self.academic, CommunityImpact.ACADEMIC, CommunityImpact.APPROVED)
        self._impact(self.awarded, CommunityImpact.AWARD, CommunityImpact.APPROVED)

    def _media(self, title, **kwargs):
        media = create_test_media(self.user, **kwargs)
        media.title = title
        media.save(update_fields=["title"])
        return media

    def _impact(self, media, category, status):
        return CommunityImpact.objects.create(
            media=media,
            user=self.user,
            category=category,
            status=status,
            title=f"{media.title} impact",
            event_date=date(2025, 1, 1),
        )

    def test_award_filter_returns_approved_screening_featured_and_award_impacts(self):
        response = self.client.get("/api/v1/search?award=yes")

        self.assertEqual(response.status_code, 200)
        tokens = [item["friendly_token"] for item in response.json()["results"]]
        self.assertIn(self.screened.friendly_token, tokens)
        self.assertIn(self.featured.friendly_token, tokens)
        self.assertIn(self.awarded.friendly_token, tokens)
        self.assertNotIn(self.waiting.friendly_token, tokens)
        self.assertNotIn(self.academic.friendly_token, tokens)
        self.assertNotIn(self.plain.friendly_token, tokens)
        self.assertEqual(tokens.count(self.featured.friendly_token), 1)

    def test_award_filter_combines_with_length_filter(self):
        response = self.client.get("/api/v1/search?award=yes&length=less_than_10")

        self.assertEqual(response.status_code, 200)
        tokens = [item["friendly_token"] for item in response.json()["results"]]
        self.assertIn(self.screened.friendly_token, tokens)
        self.assertNotIn(self.featured.friendly_token, tokens)
        self.assertNotIn(self.waiting.friendly_token, tokens)
        self.assertNotIn(self.academic.friendly_token, tokens)
        self.assertNotIn(self.plain.friendly_token, tokens)

    def test_rss_award_filter_returns_approved_screening_featured_and_award_impacts(self):
        response = self.client.get("/rss/search/?award=yes")

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Screened Film", content)
        self.assertIn("Featured Film", content)
        self.assertIn("Awarded Film", content)
        self.assertNotIn("Waiting Film", content)
        self.assertNotIn("Academic Film", content)
        self.assertNotIn("Plain Film", content)

    def test_community_impact_filter_returns_selected_approved_categories_distinct(self):
        response = self.client.get(
            "/api/v1/search",
            {
                "community_impact": [
                    CommunityImpact.SCREENING,
                    CommunityImpact.SAVES,
                ]
            },
        )

        self.assertEqual(response.status_code, 200)
        tokens = [item["friendly_token"] for item in response.json()["results"]]
        self.assertIn(self.screened.friendly_token, tokens)
        self.assertIn(self.featured.friendly_token, tokens)
        self.assertNotIn(self.waiting.friendly_token, tokens)
        self.assertNotIn(self.academic.friendly_token, tokens)
        self.assertNotIn(self.plain.friendly_token, tokens)
        self.assertEqual(tokens.count(self.featured.friendly_token), 1)

    def test_community_impact_filter_restricts_to_each_new_category(self):
        written = self._media("Written Film", duration=500)
        referenced = self._media("Referenced Film", duration=500)
        taught = self._media("Taught Film", duration=500)
        self._impact(written, CommunityImpact.ARTICLE, CommunityImpact.APPROVED)
        self._impact(referenced, CommunityImpact.REFERENCED, CommunityImpact.APPROVED)
        self._impact(taught, CommunityImpact.TEACHING, CommunityImpact.APPROVED)
        expected = {
            CommunityImpact.ARTICLE: written,
            CommunityImpact.REFERENCED: referenced,
            CommunityImpact.AWARD: self.awarded,
            CommunityImpact.TEACHING: taught,
        }

        for category, media in expected.items():
            with self.subTest(category=category):
                response = self.client.get("/api/v1/search", {"community_impact": [category]})

                self.assertEqual(response.status_code, 200)
                tokens = [item["friendly_token"] for item in response.json()["results"]]
                self.assertEqual(tokens, [media.friendly_token])

    def test_rss_community_impact_filter_restricts_to_a_new_category(self):
        response = self.client.get("/rss/search/", {"community_impact": [CommunityImpact.AWARD]})

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Awarded Film", content)
        self.assertNotIn("Screened Film", content)
        self.assertNotIn("Plain Film", content)

    def test_community_impact_filter_combines_with_country_filter(self):
        self.screened.media_country = "PH"
        self.screened.save(update_fields=["media_country"])
        self.featured.media_country = "ID"
        self.featured.save(update_fields=["media_country"])
        self.academic.media_country = "PH"
        self.academic.save(update_fields=["media_country"])
        self.plain.media_country = "AU"
        self.plain.save(update_fields=["media_country"])

        response = self.client.get(
            "/api/v1/search",
            {
                "country": ["Philippines", "Indonesia"],
                "community_impact": [CommunityImpact.SCREENING],
            },
        )

        self.assertEqual(response.status_code, 200)
        tokens = [item["friendly_token"] for item in response.json()["results"]]
        self.assertIn(self.screened.friendly_token, tokens)
        self.assertIn(self.featured.friendly_token, tokens)
        self.assertNotIn(self.academic.friendly_token, tokens)
        self.assertNotIn(self.plain.friendly_token, tokens)

    def test_rss_community_impact_filter_matches_api_membership(self):
        self.screened.media_country = "PH"
        self.screened.save(update_fields=["media_country"])
        self.featured.media_country = "ID"
        self.featured.save(update_fields=["media_country"])
        self.academic.media_country = "PH"
        self.academic.save(update_fields=["media_country"])

        params = {
            "country": ["Philippines", "Indonesia"],
            "community_impact": [CommunityImpact.SCREENING],
        }

        api_response = self.client.get("/api/v1/search", params)
        rss_response = self.client.get("/rss/search/", params)

        self.assertEqual(api_response.status_code, 200)
        self.assertEqual(rss_response.status_code, 200)
        api_titles = {item["title"] for item in api_response.json()["results"]}
        rss_content = rss_response.content.decode()
        self.assertEqual(api_titles, {"Screened Film", "Featured Film"})
        for title in api_titles:
            self.assertIn(title, rss_content)
        self.assertNotIn("Academic Film", rss_content)


class MediaSearchSavesFilterTests(TestCase):
    """The "Saves & Playlists" filter reads playlist membership, as the film page does."""

    def setUp(self):
        self.client = Client()
        self.user = create_test_user(username="saves_user")
        self.other_user = create_test_user(username="saves_other_user")

        self.saved = self._media("Saved Film")
        self.saved_twice = self._media("Twice Saved Film")
        self.screened = self._media("Screened Film")
        self.admin_row_only = self._media("Admin Row Film")
        self.private_saved = self._media("Private Saved Film", state="private")
        self.plain = self._media("Plain Film")

        first_playlist = Playlist.objects.create(title="First playlist", user=self.user)
        second_playlist = Playlist.objects.create(title="Second playlist", user=self.other_user)
        PlaylistMedia.objects.create(playlist=first_playlist, media=self.saved)
        PlaylistMedia.objects.create(playlist=first_playlist, media=self.saved_twice)
        PlaylistMedia.objects.create(playlist=second_playlist, media=self.saved_twice)
        PlaylistMedia.objects.create(playlist=first_playlist, media=self.private_saved)

        self._impact(self.screened, CommunityImpact.SCREENING)
        self._impact(self.saved_twice, CommunityImpact.SCREENING)
        self._impact(self.admin_row_only, CommunityImpact.SAVES)

    def _media(self, title, **kwargs):
        media = create_test_media(self.user, **kwargs)
        media.title = title
        media.save(update_fields=["title"])
        return media

    def _impact(self, media, category):
        return CommunityImpact.objects.create(
            media=media,
            user=self.user,
            category=category,
            status=CommunityImpact.APPROVED,
            title=f"{media.title} impact",
            event_date=date(2025, 1, 1),
        )

    def _api_titles(self, params):
        response = self.client.get("/api/v1/search", params)
        self.assertEqual(response.status_code, 200)
        return sorted(item["title"] for item in response.json()["results"])

    def _rss_titles(self, params):
        response = self.client.get("/rss/search/", params)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        return sorted(media.title for media in Media.objects.all() if f"<title>{media.title}</title>" in content)

    def test_saves_filter_returns_public_films_in_a_playlist(self):
        titles = self._api_titles({"community_impact": [CommunityImpact.SAVES]})

        self.assertEqual(titles, ["Saved Film", "Twice Saved Film"])

    def test_saves_filter_combined_with_another_category_returns_films_matching_either(self):
        titles = self._api_titles({"community_impact": [CommunityImpact.SAVES, CommunityImpact.SCREENING]})

        self.assertEqual(titles, ["Saved Film", "Screened Film", "Twice Saved Film"])

    def test_other_category_alone_does_not_return_films_that_are_only_in_a_playlist(self):
        titles = self._api_titles({"community_impact": [CommunityImpact.SCREENING]})

        self.assertEqual(titles, ["Screened Film", "Twice Saved Film"])

    def test_rss_saves_filter_returns_public_films_in_a_playlist(self):
        titles = self._rss_titles({"community_impact": [CommunityImpact.SAVES]})

        self.assertEqual(titles, ["Saved Film", "Twice Saved Film"])

    def test_rss_saves_filter_combined_with_another_category_returns_films_matching_either(self):
        titles = self._rss_titles({"community_impact": [CommunityImpact.SAVES, CommunityImpact.SCREENING]})

        self.assertEqual(titles, ["Saved Film", "Screened Film", "Twice Saved Film"])


class MediaSearchTaxonomyFilterTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = create_test_user(username="taxonomy_user")
        self.labor = Category.objects.create(title="Labor")
        self.environment = Category.objects.create(title="Environment")
        self.other_category = Category.objects.create(title="Other Category")
        self.justice = Topic.objects.create(title="Justice")
        self.health = Topic.objects.create(title="Health")

        self.ph_labor_justice = self._media("PH Labor Justice", media_country="PH")
        self.ph_labor_justice.category.add(self.labor, self.environment)
        self.ph_labor_justice.topics.add(self.justice)

        self.id_environment_justice = self._media("ID Environment Justice", media_country="ID")
        self.id_environment_justice.category.add(self.environment)
        self.id_environment_justice.topics.add(self.justice)

        self.ph_labor_health = self._media("PH Labor Health", media_country="PH")
        self.ph_labor_health.category.add(self.labor)
        self.ph_labor_health.topics.add(self.health)

        self.au_other_justice = self._media("AU Other Justice", media_country="AU")
        self.au_other_justice.category.add(self.other_category)
        self.au_other_justice.topics.add(self.justice)

    def _media(self, title, **kwargs):
        media = create_test_media(self.user, **kwargs)
        media.title = title
        media.save(update_fields=["title"])
        return media

    def test_multi_value_taxonomy_filters_union_within_dimension_and_combine_across_dimensions(self):
        response = self.client.get(
            "/api/v1/search",
            {
                "category": ["Labor", "Environment"],
                "topic": ["Justice", "Health"],
                "country": ["Philippines", "Indonesia"],
            },
        )

        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in response.json()["results"]]
        self.assertCountEqual(
            titles,
            [
                "PH Labor Justice",
                "ID Environment Justice",
                "PH Labor Health",
            ],
        )
        self.assertEqual(titles.count("PH Labor Justice"), 1)
        self.assertNotIn("AU Other Justice", titles)

    def test_single_value_category_filter_works_with_new_and_legacy_param_names(self):
        new_response = self.client.get("/api/v1/search", {"category": "Labor"})
        legacy_response = self.client.get("/api/v1/search", {"c": "Labor"})

        self.assertEqual(new_response.status_code, 200)
        self.assertEqual(legacy_response.status_code, 200)
        new_titles = {item["title"] for item in new_response.json()["results"]}
        legacy_titles = {item["title"] for item in legacy_response.json()["results"]}

        self.assertEqual(new_titles, legacy_titles)
        self.assertEqual(new_titles, {"PH Labor Justice", "PH Labor Health"})

    def test_rss_taxonomy_filters_match_api_membership(self):
        params = {
            "category": ["Labor", "Environment"],
            "topic": ["Justice"],
            "country": ["Philippines", "Indonesia"],
        }
        api_response = self.client.get("/api/v1/search", params)
        rss_response = self.client.get("/rss/search/", params)

        self.assertEqual(api_response.status_code, 200)
        self.assertEqual(rss_response.status_code, 200)
        api_titles = {item["title"] for item in api_response.json()["results"]}
        rss_content = rss_response.content.decode()
        self.assertEqual(api_titles, {"PH Labor Justice", "ID Environment Justice"})
        for title in api_titles:
            self.assertIn(title, rss_content)
        self.assertNotIn("PH Labor Health", rss_content)
        self.assertNotIn("AU Other Justice", rss_content)


class MediaSearchUnrecognisedFilterValueTests(TestCase):
    """An unrecognised filter value matches no film; recognised values in the same list still filter."""

    API_FILTERS = (
        ("category", "Labor", "does-not-exist"),
        ("tag", "climate", "does-not-exist"),
        ("topic", "Justice", "does-not-exist"),
        ("language", "en", "does-not-exist"),
        ("country", "Philippines", "does-not-exist"),
        ("community_impact", CommunityImpact.SCREENING, "curated"),
        ("subtitle_language", None, "does-not-exist"),
        ("license", None, "does-not-exist"),
    )
    RSS_FILTERS = tuple(f for f in API_FILTERS if f[0] != "license")

    def setUp(self):
        self.client = Client()
        self.user = create_test_user(username="unrecognised_user")
        Language.objects.create(code="en", title="English")
        self.license = License.objects.create(title="Unrecognised Test License")

        self.matching = create_test_media(self.user, media_language="en", media_country="PH")
        self.matching.title = "Matching Film"
        self.matching.license = self.license
        self.matching.save(update_fields=["title", "license"])
        self.matching.category.add(Category.objects.create(title="Labor"))
        self.matching.tags.add(Tag.objects.create(title="climate"))
        self.matching.topics.add(Topic.objects.create(title="Justice"))
        CommunityImpact.objects.create(
            media=self.matching,
            user=self.user,
            category=CommunityImpact.SCREENING,
            status=CommunityImpact.APPROVED,
            title="Matching impact",
            event_date=date(2025, 1, 1),
        )

        self.plain = create_test_media(self.user, media_language=None)
        self.plain.title = "Plain Film"
        self.plain.save(update_fields=["title"])

    def _api_titles(self, params):
        response = self.client.get("/api/v1/search", params)
        self.assertEqual(response.status_code, 200)
        return {item["title"] for item in response.json()["results"]}

    def _rss_titles(self, params):
        response = self.client.get("/rss/search/", params)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        return {title for title in ("Matching Film", "Plain Film") if title in content}

    def test_api_unrecognised_value_returns_no_films(self):
        for key, _known, unknown in self.API_FILTERS:
            with self.subTest(filter=key):
                self.assertEqual(self._api_titles({key: unknown}), set())

    def test_rss_unrecognised_value_returns_no_films(self):
        for key, _known, unknown in self.RSS_FILTERS:
            with self.subTest(filter=key):
                self.assertEqual(self._rss_titles({key: unknown}), set())

    def test_api_mixed_list_filters_by_recognised_values(self):
        filters = [(key, known, unknown) for key, known, unknown in self.API_FILTERS if known]
        filters.append(("license", str(self.license.id), "does-not-exist"))
        for key, known, unknown in filters:
            with self.subTest(filter=key):
                self.assertEqual(self._api_titles({key: [known, unknown]}), {"Matching Film"})

    def test_api_no_license_matches_films_without_a_license(self):
        self.assertEqual(self._api_titles({"license": "no_license"}), {"Plain Film"})
        self.assertEqual(
            self._api_titles({"license": ["no_license", str(self.license.id), "does-not-exist"]}),
            {"Matching Film", "Plain Film"},
        )

    def test_rss_mixed_list_filters_by_recognised_values(self):
        for key, known, unknown in self.RSS_FILTERS:
            if not known:
                continue
            with self.subTest(filter=key):
                self.assertEqual(self._rss_titles({key: [known, unknown]}), {"Matching Film"})


class SearchFilterOptionListTests(TestCase):
    def setUp(self):
        self.client = Client()

    def test_topic_filter_options_include_zero_count_topics(self):
        Topic.objects.create(title="Zero Count Topic", media_count=0)

        response = self.client.get("/api/v1/topics")

        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in response.json()]
        self.assertIn("Zero Count Topic", titles)

    def test_country_filter_options_include_no_thumbnail_countries(self):
        user = create_test_user(username="country_options_user")
        create_test_media(user, media_country="PH")
        MediaCountry.objects.create(title="No Thumbnail Country", media_count=0, listings_thumbnail="")

        response = self.client.get("/api/v1/countries")

        self.assertEqual(response.status_code, 200)
        countries = {item["title"]: item for item in response.json()}
        titles = countries.keys()
        self.assertIn("No Thumbnail Country", titles)
        self.assertEqual(countries["Philippines"]["media_count"], 1)

    def test_subtitle_language_filter_options_include_languages_and_exclude_automatic(self):
        Language.objects.get_or_create(code="tl", defaults={"title": "Tagalog"})
        Language.objects.get_or_create(code="automatic", defaults={"title": "Automatic"})

        response = self.client.get("/api/v1/subtitle-languages")

        self.assertEqual(response.status_code, 200)
        values = {item["code"]: item["title"] for item in response.json()}
        self.assertEqual(values["tl"], "Tagalog")
        self.assertNotIn("automatic", values)


class MediaSearchRelevanceRankingTests(TestCase):
    """A film must be findable by its title.

    A title match must outrank media that merely mention the word in a
    description, however much newer that media is.
    """

    def setUp(self):
        self.client = Client()
        self.user = create_test_user(username="ranking_user")

    def _media(self, title, add_date, description=""):
        media = create_test_media(self.user)
        media.title = title
        media.description = description
        media.add_date = add_date
        media.save(update_fields=["title", "description", "add_date"])
        return media

    def _tokens(self, query):
        response = self.client.get(f"/api/v1/search?q={query}")
        self.assertEqual(response.status_code, 200)
        return [item["friendly_token"] for item in response.json()["results"]]

    def test_title_match_outranks_newer_description_only_match(self):
        title_match = self._media(
            "The Train",
            datetime(2011, 3, 23, tzinfo=UTC),
            description="A short film about a journey.",
        )
        description_match = self._media(
            "Harvest Season",
            datetime(2026, 3, 23, tzinfo=UTC),
            description="Filmed near the train station at dawn.",
        )

        tokens = self._tokens("the+train")

        self.assertIn(title_match.friendly_token, tokens)
        self.assertIn(description_match.friendly_token, tokens)
        self.assertLess(
            tokens.index(title_match.friendly_token),
            tokens.index(description_match.friendly_token),
        )

    def test_exact_title_match_outranks_newer_prefix_matches(self):
        """A whole-word title match must outrank newer prefix-only matches.

        The query term is a prefix query, so every title that merely starts with
        it matches and carries the same title weight. Without an exact-term
        boost the older title loses the recency tie-break to all of them and
        never reaches the four-row global-search dropdown.
        """
        the_train = self._media(
            "The Train",
            datetime(2011, 3, 23, tzinfo=UTC),
        )
        for index in range(6):
            self._media(
                f"Training Session {index}",
                datetime(2026, 3, index + 1, tzinfo=UTC),
            )

        response = self.client.get("/api/v1/search?q=the+train&page_size=4")
        self.assertEqual(response.status_code, 200)
        tokens = [item["friendly_token"] for item in response.json()["results"]]

        self.assertEqual(tokens[0], the_train.friendly_token)

    def test_explicit_sort_by_still_overrides_relevance(self):
        """Relevance is the default for a text query, not an override.

        A visitor who asks for newest-first must still get newest-first.
        """
        older = self._media("The Train", datetime(2011, 3, 23, tzinfo=UTC))
        newer = self._media("Training Session", datetime(2026, 3, 23, tzinfo=UTC))

        response = self.client.get("/api/v1/search?q=the+train&sort_by=add_date")
        self.assertEqual(response.status_code, 200)
        tokens = [item["friendly_token"] for item in response.json()["results"]]

        self.assertLess(tokens.index(newer.friendly_token), tokens.index(older.friendly_token))

    def test_relevance_ordering_survives_a_tag_filter(self):
        """The tag filter adds .distinct(); ranked ordering must still apply."""
        tagged = self._media("The Train", datetime(2011, 3, 23, tzinfo=UTC))
        tagged.tags.add(Tag.objects.create(title="rail", user=self.user))
        other = self._media("Training Session", datetime(2026, 3, 23, tzinfo=UTC))
        other.tags.add(Tag.objects.get(title="rail"))

        response = self.client.get("/api/v1/search?q=the+train&tag=rail")
        self.assertEqual(response.status_code, 200)
        tokens = [item["friendly_token"] for item in response.json()["results"]]

        self.assertEqual(tokens[0], tagged.friendly_token)


class MediaSearchBackslashTests(TestCase):
    def setUp(self):
        self.user = create_test_user(username="backslash_user")
        self.exact = create_test_media(self.user, media_country="PH")
        self.exact.title = "Aeta"
        self.exact.add_date = datetime(2011, 3, 23, tzinfo=UTC)
        self.exact.save(update_fields=["title", "add_date"])
        self.prefix = create_test_media(self.user, media_country="PH")
        self.prefix.title = "Aetaland"
        self.prefix.add_date = datetime(2026, 3, 23, tzinfo=UTC)
        self.prefix.save(update_fields=["title", "add_date"])

    def test_backslashes_preserve_prefix_matching_and_exact_ranking(self):
        for query in ("aeta", "aeta\\", "aeta\\\\", "aeta\\\\\\", "\\aeta", "ae\\ta"):
            with self.subTest(query=query):
                response = self.client.get("/api/v1/search", {"q": query})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [item["friendly_token"] for item in response.json()["results"]],
                    [self.exact.friendly_token, self.prefix.friendly_token],
                )

    def test_backslash_only_query_uses_existing_empty_term_behavior(self):
        for query in ("\\", "\\\\", "\\ \\"):
            with self.subTest(query=query):
                response = self.client.get("/api/v1/search", {"q": query})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["count"], 2)
                self.assertCountEqual(
                    [item["friendly_token"] for item in response.json()["results"]],
                    [self.exact.friendly_token, self.prefix.friendly_token],
                )

    def test_backslashes_in_multiple_terms_preserve_and_matching(self):
        response = self.client.get("/api/v1/search", {"q": "ae\\ta aetaland\\"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["friendly_token"] for item in response.json()["results"]],
            [self.prefix.friendly_token],
        )

    def test_backslash_search_preserves_country_filtering_and_pagination(self):
        other_country = create_test_media(self.user, media_country="ID")
        other_country.title = "Aeta Other Country"
        other_country.save(update_fields=["title"])

        response = self.client.get("/api/v1/search", {"q": "aeta\\", "country": "Philippines", "page_size": 1})

        self.assertEqual(response.status_code, 200)
        page = response.json()
        self.assertEqual(page["count"], 2)
        self.assertEqual([item["friendly_token"] for item in page["results"]], [self.exact.friendly_token])
        self.assertIsNone(page["previous"])
        self.assertIsNotNone(page["next"])

        response = self.client.get(page["next"])

        self.assertEqual(response.status_code, 200)
        page = response.json()
        self.assertEqual(page["count"], 2)
        self.assertEqual([item["friendly_token"] for item in page["results"]], [self.prefix.friendly_token])
        self.assertIsNotNone(page["previous"])
        self.assertIsNone(page["next"])

    def test_rss_search_handles_backslashes(self):
        for query in ("aeta\\", "aeta\\\\", "\\", "ae\\ta"):
            with self.subTest(query=query):
                response = self.client.get("/rss/search/", {"q": query})

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "<title>Aeta</title>")
                self.assertContains(response, "<title>Aetaland</title>")

    def test_backslashes_in_media_title_are_normalized_for_search(self):
        self.exact.title = "Ae\\ta"
        self.exact.save(update_fields=["title"])

        response = self.client.get("/api/v1/search", {"q": "aeta"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["friendly_token"] for item in response.json()["results"]],
            [self.exact.friendly_token, self.prefix.friendly_token],
        )


class ReindexMediaSearchCommandTests(TestCase):
    """Issue #879: weighting only reaches a row when that row is saved.

    update_search_vector runs from the post_save receiver and nowhere else, so
    every pre-existing row keeps the unweighted vector it was written with.
    Without a reindex the ranking fix does not reach the existing corpus.
    """

    def setUp(self):
        self.user = create_test_user(username="reindex_user")

    def _vector(self, media):
        with connection.cursor() as cursor:
            cursor.execute("SELECT search FROM files_media WHERE id = %s", [media.id])
            return cursor.fetchone()[0]

    def test_reindex_rebuilds_weighted_vectors_for_existing_rows(self):
        media = create_test_media(self.user)
        media.title = "The Train"
        media.save(update_fields=["title"])

        # Rewrite the row the way the old unweighted implementation did.
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE files_media SET search = to_tsvector('simple', %s) WHERE id = %s",
                ["the train", media.id],
            )
        self.assertNotIn("A", self._vector(media))

        call_command("reindex_media_search")

        # Postgres renders a title lexeme carrying weight A as 'train':1A.
        self.assertIn("'train':1A", self._vector(media))

    def test_reindex_rejects_a_batch_size_below_one(self):
        create_test_media(self.user)

        for value in ("0", "-5"):
            with self.subTest(batch_size=value):
                with self.assertRaisesMessage(CommandError, "--batch-size must be at least 1"):
                    call_command("reindex_media_search", f"--batch-size={value}", stdout=StringIO())

    def test_reindex_fails_loudly_when_a_vector_update_fails(self):
        create_test_media(self.user)

        # Simulate the database rejecting the UPDATE, e.g. a dropped connection.
        with patch("files.models.media.connection") as broken_connection:
            broken_connection.cursor.return_value.__enter__.return_value.execute.side_effect = DatabaseError(
                "simulated outage"
            )
            with self.assertRaisesMessage(CommandError, "could not be reindexed"):
                call_command("reindex_media_search", stdout=StringIO())
