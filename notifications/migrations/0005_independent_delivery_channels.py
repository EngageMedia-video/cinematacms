"""Issue #1150 follow-up: each Delivery channel is chosen on its own.

Before this, a stored choice with email but no in-app still delivered in-app as well. Such a choice now means
email only, so the data step writes the in-app channel into it and every user keeps what they got before.
"""

from django.db import migrations, models

IN_APP, EMAIL = "in_app", "email"
DELIVERY_CHANNELS = (IN_APP, EMAIL)
BATCH_SIZE = 500


def _with_in_app(channels):
    """The channels the old rule delivered for a stored list: in-app first whenever any channel was chosen."""

    known = [channel for channel in DELIVERY_CHANNELS if channel in channels]
    if known and IN_APP not in known:
        return [IN_APP, *known]
    return None


def keep_in_app_with_email(apps, schema_editor):
    NotificationPreference = apps.get_model("notifications", "NotificationPreference")
    batch = []
    for preference in NotificationPreference.objects.order_by("pk").iterator(chunk_size=BATCH_SIZE):
        overrides = dict(preference.channels_by_type or {})
        changed = False
        for notification_type, channels in overrides.items():
            fixed = _with_in_app(channels) if isinstance(channels, list) else None
            if fixed is not None:
                overrides[notification_type] = fixed
                changed = True
        if changed:
            preference.channels_by_type = overrides
            batch.append(preference)
        if len(batch) >= BATCH_SIZE:
            NotificationPreference.objects.bulk_update(batch, ["channels_by_type"])
            batch = []
    NotificationPreference.objects.bulk_update(batch, ["channels_by_type"])


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0004_add_legacy_email_types"),
    ]

    operations = [
        # The database default lets the previous release, which does not know the column, keep inserting rows.
        migrations.AddField(
            model_name="notification",
            name="in_app",
            field=models.BooleanField(default=True, db_default=True),
        ),
        # Going back needs no data step: the old rule reads an in-app plus email list the same way.
        migrations.RunPython(keep_in_app_with_email, migrations.RunPython.noop),
    ]
