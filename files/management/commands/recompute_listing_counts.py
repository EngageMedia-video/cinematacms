from django.core.management.base import BaseCommand

from files.models import Category, ContentSensitivity, MediaCountry, MediaLanguage, Tag, Topic

RECOMPUTES = [
    ("categories", Category, "update_category_media"),
    ("tags", Tag, "update_tag_media"),
    ("topics", Topic, "update_tag_media"),
    ("content sensitivities", ContentSensitivity, "update_sensitivity_media"),
    ("languages", MediaLanguage, "update_language_media"),
    ("countries", MediaCountry, "update_country_media"),
]


class Command(BaseCommand):
    help = "Recompute the stored Listed media count of every category, tag, topic, content sensitivity, language and country"

    def handle(self, *args, **options):
        for label, model, update_count in RECOMPUTES:
            recomputed = 0
            for listing in model.objects.iterator():
                getattr(listing, update_count)()
                recomputed += 1
            self.stdout.write(f"Recomputed {recomputed} {label}")
