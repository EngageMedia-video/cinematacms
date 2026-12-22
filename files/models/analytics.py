"""Anonymous playback summaries and daily segment counts, which hold no visitor or account key."""

from django.db import models

from .media import Media


class PlaybackSummary(models.Model):
    """Anonymous, replaceable snapshot for one play. No visitor or account key."""

    id = models.UUIDField(primary_key=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="playback_summaries")
    revision = models.UUIDField()
    context = models.CharField(max_length=8)
    initiation = models.CharField(max_length=12)
    started_at = models.DateTimeField(db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    duration_ms = models.PositiveIntegerField()
    # Union of observed content positions, in milliseconds; replays never enlarge it.
    coverage = models.JSONField(default=list)
    # Cumulative qualified viewing milliseconds by UTC day; repeat snapshots use max().
    watch_days = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(fields=["media", "started_at"])]


class DailySegmentMetric(models.Model):
    """Daily counts by broad visitor role, without a visitor or session key."""

    day = models.DateField()
    segment = models.CharField(max_length=12)
    scope = models.CharField(max_length=32)
    event = models.CharField(max_length=50)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["day", "segment", "scope", "event"], name="daily_segment_metric_unique")
        ]
