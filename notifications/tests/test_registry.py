from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from notifications import registry
from notifications.registry import EMAIL, IN_APP, NotificationSpec, Rendered


def _render(**kwargs):
    return Rendered(message="")


class DefineTest(SimpleTestCase):
    def test_rejects_a_spec_that_breaks_a_registry_rule(self):
        cases = [
            ("an existing key", NotificationSpec("comment", "x", "c", (IN_APP,), _render)),
            ("a key too long for the column", NotificationSpec("x" * 21, "x", "c", (IN_APP,), _render)),
            ("an unknown channel", NotificationSpec("test_push", "x", "c", (IN_APP, "push"), _render)),
            ("email without the in-app record", NotificationSpec("test_email", "x", "c", (EMAIL,), _render)),
            (
                "a type that cannot be disabled but is off by default",
                NotificationSpec("test_forced", "x", "c", (), _render, user_can_disable=False),
            ),
        ]
        for name, spec in cases:
            with self.subTest(name), self.assertRaises(ImproperlyConfigured):
                registry.define(spec)
        self.assertNotIn("test_push", {spec.key for spec in registry.all_specs()})

    def test_get_spec_rejects_an_unknown_type(self):
        with self.assertRaises(LookupError):
            registry.get_spec("system_announcement")
