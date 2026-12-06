from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from notifications import registry
from notifications.catalog import COMMENTS
from notifications.registry import EMAIL, IN_APP, NotificationCategory, NotificationSpec, Rendered


def _render(**kwargs):
    return Rendered(message="")


class DefineTest(SimpleTestCase):
    def test_rejects_a_spec_that_breaks_a_registry_rule(self):
        cases = [
            ("an existing key", NotificationSpec("comment", "x", COMMENTS, (IN_APP,), _render)),
            ("a key too long for the column", NotificationSpec("x" * 21, "x", COMMENTS, (IN_APP,), _render)),
            ("an unknown channel", NotificationSpec("test_push", "x", COMMENTS, (IN_APP, "push"), _render)),
            ("email without the in-app record", NotificationSpec("test_email", "x", COMMENTS, (EMAIL,), _render)),
            (
                "a type that cannot be disabled but is off by default",
                NotificationSpec("test_forced", "x", COMMENTS, (), _render, user_can_disable=False),
            ),
            (
                "a category with no settings page group",
                NotificationSpec("test_group", "x", "nowhere", (IN_APP,), _render),
            ),
        ]
        for name, spec in cases:
            with self.subTest(name), self.assertRaises(ImproperlyConfigured):
                registry.define(spec)
        self.assertNotIn("test_push", {spec.key for spec in registry.all_specs()})

    def test_rejects_a_category_defined_twice(self):
        with self.assertRaises(ImproperlyConfigured):
            registry.define_category(NotificationCategory(COMMENTS, "Comments again"))

    def test_get_spec_rejects_an_unknown_type(self):
        with self.assertRaises(LookupError):
            registry.get_spec("system_announcement")
