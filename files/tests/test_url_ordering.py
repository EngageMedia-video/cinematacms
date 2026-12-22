from django.test import SimpleTestCase
from django.urls import path, re_path, resolve

from files import views
from files.feeds import IndexRSSFeed
from files.urls import urlpatterns

PAGE_CATCH_ALL = r"^(?P<slug>[\w.-]*)$"


def single_segment_routes_below_the_page_catch_all(patterns):
    """The page catch-all takes every path without a slash, so a route below it with no slash is never reached."""
    routes = [str(pattern.pattern) for pattern in patterns]
    return [route for route in routes[routes.index(PAGE_CATCH_ALL) + 1 :] if "/" not in route.replace("/?", "")]


class PageCatchAllOrderingTests(SimpleTestCase):
    def test_the_page_catch_all_serves_pages(self):
        (catch_all,) = [pattern for pattern in urlpatterns if str(pattern.pattern) == PAGE_CATCH_ALL]

        self.assertIs(catch_all.callback, views.view_page)
        self.assertEqual(catch_all.name, "get_page")

    def test_no_single_segment_route_follows_the_page_catch_all(self):
        self.assertEqual(single_segment_routes_below_the_page_catch_all(urlpatterns), [])

    def test_a_single_segment_route_added_below_the_page_catch_all_is_reported(self):
        patterns = [
            path("", views.index),
            re_path(PAGE_CATCH_ALL, views.view_page),
            path("about-us", views.index),
            re_path(r"^(?P<code>[a-z]{2})$", views.index),
            re_path(r"^press/?$", views.index),
            path("press/kit", views.index),
        ]

        self.assertEqual(
            single_segment_routes_below_the_page_catch_all(patterns),
            ["about-us", r"^(?P<code>[a-z]{2})$", r"^press/?$"],
        )

    def test_single_segment_routes_reach_their_own_views(self):
        for url, view in (
            ("/", views.index),
            ("/latest", views.latest_media),
            ("/featured", views.featured_media),
            ("/recommended", views.recommended_media),
            ("/popular", views.recommended_media),
            ("/tos", views.tos),
            ("/creative-commons", views.creative_commons),
            ("/categories", views.categories),
            ("/members", views.members),
            ("/tags", views.tags),
            ("/contact", views.contact),
            ("/countries", views.countries),
            ("/languages", views.languages),
            ("/topics", views.topics),
            ("/history", views.history),
            ("/liked", views.liked_media),
            ("/view", views.view_media),
            ("/edit", views.edit_media),
            ("/add_subtitle", views.add_subtitle),
            ("/edit_subtitle", views.edit_subtitle),
            ("/embed", views.embed_media),
            ("/upload", views.upload_media),
            ("/scpublisher", views.upload_media),
            ("/search", views.search),
            ("/modern-demo", views.modern_demo_page),
        ):
            with self.subTest(url=url):
                self.assertIs(resolve(url).func, view)

        self.assertIsInstance(resolve("/rss").func, IndexRSSFeed)

    def test_any_other_single_segment_path_is_a_page(self):
        for url in ("/about", "/privacy.policy", "/how-to-upload"):
            with self.subTest(url=url):
                match = resolve(url)
                self.assertIs(match.func, views.view_page)
                self.assertEqual(match.kwargs, {"slug": url[1:]})
