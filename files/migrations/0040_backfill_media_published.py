from django.db import migrations
from django.db.models import F
from django.db.models.functions import Coalesce, Now


def backfill_published(apps, schema_editor):
    """Record Published for every Media Listed at release.

    The moment each one first became Listed was never stored. add_date, the
    "Publication Date" the edit form shows, stands in for it, or the time of this
    migration when add_date is blank. No Actor is known.
    """
    Media = apps.get_model("files", "Media")
    # The Listed condition as of this release. A migration must not import the live one.
    count = Media.objects.filter(
        state="public",
        is_reviewed=True,
        encoding_status="success",
        published_at__isnull=True,
    ).update(published_at=Coalesce(F("add_date"), Now()))
    print(f"\n  Recorded Published for {count} Listed media")


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0039_media_published"),
    ]

    # The reverse of 0039 drops both columns, so there is nothing to undo here.
    operations = [migrations.RunPython(backfill_published, migrations.RunPython.noop)]
