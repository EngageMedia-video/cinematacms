"""What viewers add to a media: comments, ratings, private journal notes and community impact."""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import F
from django.db.models.functions import Coalesce, ExtractYear
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.urls import reverse
from django.utils.html import strip_tags
from mptt.models import MPTTModel, TreeForeignKey

from .. import lists
from ..query_cache import (
    invalidate_media_cache,
    invalidate_media_list_cache,
)
from .media import Media
from .taxonomy import RatingCategory


class Rating(models.Model):
    """User Rating"""

    user = models.ForeignKey("users.User", on_delete=models.CASCADE)
    add_date = models.DateTimeField(auto_now_add=True)
    rating_category = models.ForeignKey(RatingCategory, on_delete=models.CASCADE)
    score = models.IntegerField()
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="ratings")

    class Meta:
        verbose_name_plural = "Ratings"
        indexes = [
            models.Index(fields=["user", "media"]),
        ]
        unique_together = ("user", "media", "rating_category")

    def __str__(self):
        return f"{self.user.username}, rate for {self.media.title} for category {self.rating_category.title}"


class Comment(MPTTModel):
    uid = models.UUIDField(unique=True, default=uuid.uuid4)
    text = models.TextField(help_text="text")
    add_date = models.DateTimeField(auto_now_add=True)
    parent = TreeForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="children")
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, db_index=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, db_index=True, related_name="comments")

    class Meta:
        indexes = [
            # Optimize comment queries for pagination by media and date
            models.Index(fields=["media", "-add_date"], name="idx_comment_media_date"),
        ]

    class MPTTMeta:
        order_insertion_by = ["add_date"]

    def __str__(self):
        return f"On {self.media.title} by {self.user.username}"

    def save(self, **kwargs):
        strip_text_items = ["text"]
        for item in strip_text_items:
            setattr(self, item, strip_tags(getattr(self, item, None)))
        if self.text:
            self.text = self.text[: settings.MAX_CHARS_FOR_COMMENT]
        adding = self._state.adding
        super(Comment, self).save(**kwargs)
        # Model.save() clears adding once it inserts the row.
        if adding and not self._state.adding:
            _count_new_comment(self)
        if settings.UNLISTED_WORKFLOW_MAKE_PUBLIC_UPON_COMMENTARY_ADD:
            if self.media.state == "unlisted":
                from ..media_operations import change_visibility

                # A rule of the site, not the commenter's choice, so the system made it.
                change_visibility(self.media, "public", None)

    def get_absolute_url(self):
        return reverse("get_media") + f"?m={self.media.friendly_token}"

    @property
    def media_url(self):
        return self.get_absolute_url()


class PrivateJournalNote(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    text = models.TextField(help_text="text")
    timestamp_seconds = models.FloatField(default=0)
    add_date = models.DateTimeField(auto_now_add=True)
    edit_date = models.DateTimeField(auto_now=True)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, db_index=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, db_index=True, related_name="private_journal_notes")

    class Meta:
        ordering = ["-add_date"]
        indexes = [
            models.Index(fields=["media", "user", "-add_date"], name="idx_pjn_media_user_date"),
            models.Index(fields=["user", "-add_date"], name="idx_pjn_user_date"),
        ]

    def __str__(self):
        return f"Private journal note on {self.media.title} by {self.user.username}"

    def save(self, **kwargs):
        self.text = strip_tags(self.text or "")
        if self.text:
            self.text = self.text[: settings.MAX_CHARS_FOR_COMMENT]
        self.timestamp_seconds = max(0, float(self.timestamp_seconds or 0))
        super(PrivateJournalNote, self).save(**kwargs)


def community_impact_date_ordering(descending=True):
    """Order impacts by the year they happened, then by the exact day where one is known.

    Legacy entries have no year, so they sort by their event date's year. Entries
    with neither come last in both directions.
    """
    impact_year = Coalesce("year", ExtractYear("event_date"))
    if descending:
        return [impact_year.desc(nulls_last=True), F("event_date").desc(nulls_last=True), "-add_date"]
    return [impact_year.asc(nulls_last=True), F("event_date").asc(nulls_last=True), "-add_date"]


class CommunityImpact(models.Model):
    SCREENING = "screening"
    ARTICLE = "article"
    REFERENCED = "referenced"
    AWARD = "award"
    TEACHING = "teaching"
    FEATURED = "featured"
    SAVES = "saves"
    ACADEMIC = "academic"
    CURATED = "curated"
    WAITING_APPROVAL = "waiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"

    CATEGORY_CHOICES = [
        (SCREENING, "Screened In"),
        (ARTICLE, "Article or Review"),
        (REFERENCED, "Referenced in Another Work"),
        (AWARD, "Award"),
        (TEACHING, "Teaching or Research"),
        # Legacy categories: kept for existing entries, no longer offered by the submission form.
        (FEATURED, "Featured In"),
        (SAVES, "Saves & Playlists"),
        (ACADEMIC, "Academic Usage"),
        (CURATED, "Curated Into"),
    ]
    STATUS_CHOICES = [
        (WAITING_APPROVAL, "Waiting for approval"),
        (APPROVED, "Approved"),
        (REJECTED, "Rejected"),
    ]
    MEDIUM_CHOICES = [
        ("film", "Film"),
        ("artwork", "Artwork"),
        ("music", "Song or Music"),
        ("performance", "Performance"),
        ("writing", "Writing"),
        ("other", "Other"),
    ]
    AWARD_RESULT_CHOICES = [
        ("won", "Won"),
        ("nominated", "Nominated"),
        ("special_mention", "Special Mention"),
    ]
    DETAILS_MAX_WORDS = 80

    uid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="community_impacts")
    user = models.ForeignKey("users.User", on_delete=models.CASCADE)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=WAITING_APPROVAL, db_index=True)
    title = models.CharField(max_length=200)
    details = models.TextField(blank=True, default="")
    # ``year`` is when the impact happened; the submission form asks for nothing
    # finer. ``event_date`` is the exact day when it is known: legacy entries carry
    # one, and moderators can set it. It is never filled in from the submission day.
    event_date = models.DateField(null=True, blank=True)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    is_online = models.BooleanField(default=False)
    city = models.CharField(max_length=100, blank=True, default="")
    country = models.CharField(max_length=5, blank=True, default="", choices=lists.video_countries)
    # Screening organiser, award giver, or the school or university that taught the film.
    organiser = models.CharField(max_length=200, blank=True, default="")
    organiser_private = models.BooleanField(default=False)
    # Article author, maker of a referencing work, or teacher.
    creator = models.CharField(max_length=200, blank=True, default="")
    # Teaching term, such as "1st semester".
    term = models.CharField(max_length=100, blank=True, default="")
    publication = models.CharField(max_length=200, blank=True, default="")
    medium = models.CharField(max_length=20, blank=True, default="", choices=MEDIUM_CHOICES)
    award_result = models.CharField(max_length=20, blank=True, default="", choices=AWARD_RESULT_CHOICES)
    url = models.URLField(blank=True, default="")
    # Set when a moderator changes the entry while it waits for review, so its
    # approval can say it was approved with minor edits.
    edited_by_moderator = models.BooleanField(default=False)
    # When the film's owner thanked the contributor; an entry can be thanked once.
    thanked_at = models.DateTimeField(null=True, blank=True)
    add_date = models.DateTimeField(auto_now_add=True)
    edit_date = models.DateTimeField(auto_now=True)
    # The last person to change the entry from the manage page.
    edited_by = models.ForeignKey("users.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = community_impact_date_ordering()
        indexes = [
            models.Index(fields=["media", "category"]),
            models.Index(fields=["status", "category"]),
        ]

    def __str__(self):
        return f"{self.get_category_display()} for {self.media.title}"

    def save(self, **kwargs):
        self.title = strip_tags(self.title)
        self.details = strip_tags(self.details)
        self.city = strip_tags(self.city)
        self.organiser = strip_tags(self.organiser)
        self.creator = strip_tags(self.creator)
        self.term = strip_tags(self.term)
        self.publication = strip_tags(self.publication)
        words = self.details.split()
        if len(words) > self.DETAILS_MAX_WORDS:
            self.details = " ".join(words[: self.DETAILS_MAX_WORDS])
        super(CommunityImpact, self).save(**kwargs)
        # community_impacts is exposed by SingleMediaSerializer, so the cached
        # media detail must be invalidated when an impact entry changes.
        invalidate_media_cache(self.media.friendly_token)

    def delete(self, *args, **kwargs):
        friendly_token = self.media.friendly_token
        super(CommunityImpact, self).delete(*args, **kwargs)
        invalidate_media_cache(friendly_token)


def _count_new_comment(comment):
    Media.objects.filter(pk=comment.media_id).update(comment_count=models.F("comment_count") + 1)
    invalidate_media_cache(comment.media.friendly_token)
    invalidate_media_list_cache()


# CASCADE from the Media, the author or the parent comment, as for encoding_file_delete in encoding.py.
@receiver(post_delete, sender=Comment)
def comment_delete(sender, instance, **kwargs):
    Media.objects.filter(pk=instance.media_id, comment_count__gt=0).update(comment_count=models.F("comment_count") - 1)
    invalidate_media_cache(instance.media.friendly_token)
    invalidate_media_list_cache()
    if instance.media.state == "public":
        if settings.UNLISTED_WORKFLOW_MAKE_PRIVATE_UPON_COMMENTARY_DELETE:
            if instance.media.comments.exclude(uid=instance.uid).count() == 0:
                from ..media_operations import change_visibility

                change_visibility(instance.media, "unlisted", None)
