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


def _fixed_overrides(overrides):
    """The overrides with in-app written into each list that needs it, or None when none does."""

    fixed = {}
    for notification_type, channels in (overrides or {}).items():
        with_in_app = _with_in_app(channels) if isinstance(channels, list) else None
        if with_in_app is not None:
            fixed[notification_type] = with_in_app
    return {**overrides, **fixed} if fixed else None


def keep_in_app_with_email(apps, schema_editor):
    NotificationPreference = apps.get_model("notifications", "NotificationPreference")
    candidates = [
        pk
        for pk, overrides in NotificationPreference.objects.order_by("pk")
        .values_list("pk", "channels_by_type")
        .iterator(chunk_size=BATCH_SIZE)
        if _fixed_overrides(overrides) is not None
    ]
    # The previous release can save a preference while this runs. Each row is read again under its lock, which
    # the migration's transaction holds until it commits, so a choice saved in between is rewritten, not lost.
    for pk in candidates:
        preference = NotificationPreference.objects.select_for_update().get(pk=pk)
        overrides = _fixed_overrides(preference.channels_by_type)
        if overrides is not None:
            preference.channels_by_type = overrides
            preference.save(update_fields=["channels_by_type"])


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
