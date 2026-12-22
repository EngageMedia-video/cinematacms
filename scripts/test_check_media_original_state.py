import unittest

from scripts.check_media_original_state import ROOT, tracked_python_files, violations

# The forbidden prefix, written in parts so this file does not contain it.
MANGLED = "_Media" + "__original_"

REPORTED = [
    ("assignment from outside the class", f"media.{MANGLED}state = 'public'"),
    ("read from outside the class", f"original = media.{MANGLED}thumbnail_time"),
    ("getattr", f'getattr(instance, "{MANGLED}state", None)'),
    ("f-string setattr", 'setattr(self, f"' + MANGLED + '{name}", value)'),
    ("class attribute", "class Media:\n    __original_state = None"),
    ("method body", "class Media:\n    def save(self):\n        self.__original_password = self.password"),
]

NOT_REPORTED = [
    ("the accessors", 'media.mark_as_stored("state")\nmedia._original("state")'),
    ("a private name of another class", "class Encoding:\n    __original_state = None"),
    ("an unmangled name outside a class", "instance.__original_state = None"),
    ("a dunder inside Media", "class Media:\n    def __init__(self):\n        pass"),
    ("a class nested in Media", "class Media:\n    class Meta:\n        __original_state = None"),
]


class ViolationsTests(unittest.TestCase):
    def test_reports_mangled_private_state(self):
        for name, source in REPORTED:
            with self.subTest(name):
                found = violations(source)
                self.assertEqual(len(found), 1, found)
                self.assertIn("Media._original()", found[0][2])

    def test_allows_other_names(self):
        for name, source in NOT_REPORTED:
            with self.subTest(name):
                self.assertEqual(violations(source), [])


class RepositoryTests(unittest.TestCase):
    def test_repository_has_no_mangled_media_state(self):
        found = []
        for path in tracked_python_files():
            found.extend(violations((ROOT / path).read_text(encoding="utf-8"), path))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
