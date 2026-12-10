from itertools import product

from django.test import SimpleTestCase
from django.urls import NoReverseMatch, URLPattern, resolve, reverse

from files import urls

SAMPLE_VALUES = ("sample", "1", "e4a1f6c2-8d3b-4f5a-9c7e-2b1d0a9f8e7c")


class SinglePatternConf:
    """A URLconf holding one pattern, so a shared route name reverses to that pattern."""

    def __init__(self, pattern):
        self.urlpatterns = [pattern]


def sample_urls(pattern):
    names = list(pattern.pattern.regex.groupindex)
    conf = SinglePatternConf(pattern)
    for values in product(SAMPLE_VALUES, repeat=len(names)):
        try:
            yield reverse(pattern.name, urlconf=conf, kwargs=dict(zip(names, values, strict=True)))
        except NoReverseMatch:
            continue


class FilesUrlOrderTests(SimpleTestCase):
    def test_no_route_is_shadowed_by_an_earlier_pattern(self):
        """A route placed below the catch-all slug pattern never matches."""
        checked = 0
        for pattern in urls.urlpatterns:
            if not isinstance(pattern, URLPattern) or pattern.name is None:
                continue
            urls_tried = list(sample_urls(pattern))
            self.assertTrue(urls_tried, f"add a value matching {pattern.pattern} to SAMPLE_VALUES")
            # A catch-all may share one sample with an earlier route; it only needs one URL of its own.
            routes = [resolve(url, urlconf=urls).route for url in urls_tried]
            self.assertIn(
                str(pattern.pattern),
                routes,
                f"{urls_tried[0]} is meant for {pattern.pattern} but resolves to {routes[0]}",
            )
            checked += 1
        self.assertGreater(checked, 40)
