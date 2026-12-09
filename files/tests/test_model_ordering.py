from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.db.models import UniqueConstraint
from django.test import SimpleTestCase

# Models whose default ordering can tie. Each one needs a migration to add a
# tiebreaker, so they are listed here until that change lands. Remove a label
# once its ordering ends in a unique field.
ORDERING_WITHOUT_TIEBREAKER = {
    "files.CommunityImpact",
    "files.EncodeProfile",
    "files.FeaturedVideo",
    "files.HomepagePopup",
    "files.IndexPageFeatured",
    "files.Language",
    "files.Media",
    "files.Playlist",
    "files.PlaylistMedia",
    "files.PrivateJournalNote",
    "files.Subtitle",
    "files.TinyMCEMedia",
    "files.TopMessage",
    "notifications.Notification",
    "users.User",
}


def ordering_is_total(model):
    fields = {name.lstrip("-") for name in model._meta.ordering if isinstance(name, str)}
    unique_fields = {field.name for field in model._meta.fields if field.unique} | {"pk"}
    unique_sets = [set(group) for group in model._meta.unique_together]
    unique_sets += [
        set(constraint.fields)
        for constraint in model._meta.constraints
        if isinstance(constraint, UniqueConstraint) and constraint.fields and constraint.condition is None
    ]
    return bool(fields & unique_fields) or any(group <= fields for group in unique_sets)


class ModelOrderingTests(SimpleTestCase):
    def test_default_ordering_ends_in_a_unique_field(self):
        """Rows that tie on the ordering come back in arbitrary order, so .first() can change between queries."""
        base = Path(settings.BASE_DIR).resolve()
        ambiguous = set()
        for model in apps.get_models():
            path = Path(apps.get_app_config(model._meta.app_label).path).resolve()
            if not path.is_relative_to(base) or "site-packages" in path.parts or not model._meta.ordering:
                continue
            if not ordering_is_total(model):
                ambiguous.add(model._meta.label)
        self.assertEqual(sorted(ambiguous - ORDERING_WITHOUT_TIEBREAKER), [], "Add a unique field such as -pk")
        self.assertEqual(sorted(ORDERING_WITHOUT_TIEBREAKER - ambiguous), [], "Remove fixed models from the list")
