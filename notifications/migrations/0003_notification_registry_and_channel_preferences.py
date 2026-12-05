import json

from django.conf import settings
from django.db import migrations, models

IN_APP, EMAIL = "in_app", "email"

# The per-type columns this migration replaces, with the notification type each one held and its default.
COLUMNS = {
    "on_comment": ("comment", "email"),
    "on_reply": ("reply", "email"),
    "on_like": ("like", "in_app"),
    "on_follow": ("follow", "email"),
    "on_mention": ("mention", "email"),
    "on_new_media_from_following": ("new_media", "in_app"),
    "on_added_to_playlist": ("added_to_playlist", "in_app"),
}
# A column value as a list of Delivery channels. "email" always meant in-app plus email.
CHANNELS = {"none": [], "in_app": [IN_APP], "email": [IN_APP, EMAIL]}
BATCH_SIZE = 1000

# The per-type columns leave the model but stay in the table, like the filter columns in 0002. Processes of the
# previous release select and insert them until the deploy restarts them, and after a rollback. This release no
# longer writes them, so they need database defaults to satisfy NOT NULL. A later release drops them.
SET_COLUMN_DEFAULTS = "ALTER TABLE notifications_notificationpreference\n" + ",\n".join(
    f"    ALTER COLUMN {column} SET DEFAULT '{default}'" for column, (_, default) in COLUMNS.items()
)
DROP_COLUMN_DEFAULTS = "ALTER TABLE notifications_notificationpreference\n" + ",\n".join(
    f"    ALTER COLUMN {column} DROP DEFAULT" for column in COLUMNS
)
# Processes of the previous release insert preference rows without channels_by_type.
SET_CHANNELS_DEFAULT = (
    "ALTER TABLE notifications_notificationpreference ALTER COLUMN channels_by_type SET DEFAULT '{}'::jsonb"
)
DROP_CHANNELS_DEFAULT = "ALTER TABLE notifications_notificationpreference ALTER COLUMN channels_by_type DROP DEFAULT"


def _channels_for_column(column, notification_type, default):
    cases = " ".join(
        f"WHEN '{value}' THEN jsonb_set(channels, '{{{notification_type}}}', '{json.dumps(channels)}'::jsonb)"
        for value, channels in CHANNELS.items()
        if value != default
    )
    return (
        f"    IF NEW.{column} IS DISTINCT FROM previous.{column} THEN\n"
        f"        channels := CASE NEW.{column} {cases} ELSE channels - '{notification_type}' END;\n"
        "    END IF;"
    )


# A process of the previous release writes only the old columns. Until a later release drops them, this trigger
# copies each column such a write changes into channels_by_type, so a choice saved between migrate and restart, or
# after a rollback of the code, is not lost. An unchanged column is left alone: the old columns are stale for any
# choice this release saved. This release never writes the old columns, so it never fires the update trigger, and
# it fires the insert trigger only for a row with no channels, whose old columns hold their defaults.
CREATE_SYNC_TRIGGER = (
    """
CREATE FUNCTION notifications_copy_legacy_preferences() RETURNS trigger AS $$
DECLARE
    channels jsonb := COALESCE(NEW.channels_by_type, '{}'::jsonb);
    previous notifications_notificationpreference%ROWTYPE;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        previous := OLD;
    END IF;
"""
    + "\n".join(_channels_for_column(column, *spec) for column, spec in COLUMNS.items())
    + f"""
    NEW.channels_by_type := channels;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER notifications_copy_legacy_preferences_on_update
    BEFORE UPDATE OF {", ".join(COLUMNS)} ON notifications_notificationpreference
    FOR EACH ROW EXECUTE FUNCTION notifications_copy_legacy_preferences();

CREATE TRIGGER notifications_copy_legacy_preferences_on_insert
    BEFORE INSERT ON notifications_notificationpreference
    FOR EACH ROW WHEN (NEW.channels_by_type = '{{}}'::jsonb)
    EXECUTE FUNCTION notifications_copy_legacy_preferences();
"""
)
DROP_SYNC_TRIGGER = """
DROP TRIGGER notifications_copy_legacy_preferences_on_insert ON notifications_notificationpreference;
DROP TRIGGER notifications_copy_legacy_preferences_on_update ON notifications_notificationpreference;
DROP FUNCTION notifications_copy_legacy_preferences();
"""


DROP_FILTER_COLUMNS = """
ALTER TABLE notifications_notificationpreference
    DROP COLUMN filter_topics,
    DROP COLUMN filter_categories
"""
RESTORE_FILTER_COLUMNS = """
ALTER TABLE notifications_notificationpreference
    ADD COLUMN filter_topics jsonb NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN filter_categories jsonb NOT NULL DEFAULT '[]'::jsonb
"""


def copy_columns_to_channels(apps, schema_editor):
    """Keep each user's choice. A column at its default is left out, so it keeps following the registry."""

    NotificationPreference = apps.get_model("notifications", "NotificationPreference")
    batch = []
    for preference in NotificationPreference.objects.order_by("pk").iterator(chunk_size=BATCH_SIZE):
        overrides = {}
        for column, (notification_type, default) in COLUMNS.items():
            value = getattr(preference, column)
            if value != default:
                overrides[notification_type] = CHANNELS.get(value, CHANNELS[default])
        if overrides:
            preference.channels_by_type = overrides
            batch.append(preference)
        if len(batch) >= BATCH_SIZE:
            NotificationPreference.objects.bulk_update(batch, ["channels_by_type"])
            batch = []
    NotificationPreference.objects.bulk_update(batch, ["channels_by_type"])


def copy_channels_to_columns(apps, schema_editor):
    NotificationPreference = apps.get_model("notifications", "NotificationPreference")
    batch = []
    for preference in NotificationPreference.objects.order_by("pk").iterator(chunk_size=BATCH_SIZE):
        for column, (notification_type, default) in COLUMNS.items():
            channels = preference.channels_by_type.get(notification_type)
            if channels is None:
                value = default
            elif not channels:
                value = "none"
            else:
                value = "email" if EMAIL in channels else "in_app"
            setattr(preference, column, value)
        batch.append(preference)
        if len(batch) >= BATCH_SIZE:
            NotificationPreference.objects.bulk_update(batch, list(COLUMNS))
            batch = []
    NotificationPreference.objects.bulk_update(batch, list(COLUMNS))


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0002_remove_dead_types_and_content_filters"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    # Rolling back past this migration restores the columns from channels_by_type; a choice made with a type the
    # columns cannot hold is lost.
    operations = [
        migrations.AddField(
            model_name="notificationpreference",
            name="channels_by_type",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunSQL(sql=SET_CHANNELS_DEFAULT, reverse_sql=DROP_CHANNELS_DEFAULT),
        migrations.RunPython(copy_columns_to_channels, copy_channels_to_columns),
        migrations.RunSQL(sql=CREATE_SYNC_TRIGGER, reverse_sql=DROP_SYNC_TRIGGER),
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunSQL(sql=SET_COLUMN_DEFAULTS, reverse_sql=DROP_COLUMN_DEFAULTS)],
            state_operations=[
                migrations.RemoveField(model_name="notificationpreference", name=column) for column in COLUMNS
            ],
        ),
        # 0002 took these out of the model and kept the columns for processes of the release before it. That release
        # no longer selects them, so they can go.
        migrations.RunSQL(sql=DROP_FILTER_COLUMNS, reverse_sql=RESTORE_FILTER_COLUMNS),
        migrations.AddField(
            model_name="notification",
            name="source_key",
            field=models.CharField(blank=True, max_length=200, null=True),
        ),
        migrations.AlterField(
            model_name="notification",
            name="notification_type",
            field=models.CharField(
                choices=[
                    ("comment", "New comment on your media"),
                    ("reply", "Reply to your comment"),
                    ("like", "Someone liked your media"),
                    ("follow", "Someone followed you"),
                    ("mention", "You were mentioned in a comment"),
                    ("new_media", "New upload from someone you follow"),
                    ("added_to_playlist", "Your media was added to a playlist"),
                    ("media_uploaded", "New media uploaded"),
                    ("media_reported", "Media was reported"),
                    ("role_upgraded", "Your account role changed"),
                ],
                db_index=True,
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.UniqueConstraint(
                condition=models.Q(("source_key__isnull", False)),
                fields=("recipient", "notification_type", "source_key"),
                name="notif_unique_source",
            ),
        ),
    ]
