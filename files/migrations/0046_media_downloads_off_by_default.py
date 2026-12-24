from django.db import migrations, models


def turn_downloads_off_for_limited_films(apps, schema_editor):
    """Restricted and private films take the new default. Public and unlisted films keep their setting."""
    Media = apps.get_model("files", "Media")
    Media.objects.filter(state__in=("restricted", "private"), allow_download=True).update(allow_download=False)


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0045_communityimpact_edited_by"),
    ]

    # Which films had downloads on is not stored, so the reverse leaves the rows as they are.
    operations = [
        migrations.AlterField(
            model_name="media",
            name="allow_download",
            field=models.BooleanField(default=False, help_text="Whether the  original media file can be downloaded"),
        ),
        migrations.RunPython(turn_downloads_off_for_limited_films, migrations.RunPython.noop),
    ]
