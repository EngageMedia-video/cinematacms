"""Languages, licenses, categories, topics, tags, content sensitivities, media languages and countries,
rating categories, and the media counts each keeps."""

import logging
import uuid
from urllib.parse import quote

from django.conf import settings
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.template.defaultfilters import slugify
from django.urls import reverse
from django.utils.html import strip_tags
from imagekit.models import ProcessedImageField
from imagekit.processors import ResizeToFit

from .. import helpers, lists
from .media import Media

logger = logging.getLogger("files.models")


def category_thumb_path(instance, filename):
    file_name = f"{instance.uid.hex}.{helpers.get_file_name(filename)}"
    return settings.MEDIA_UPLOAD_DIR + f"categories/{file_name}"


def _generate_unique_slug(model_class, title, pk, prefix):
    """Generate a unique slug for a model instance, appending -N suffixes on collision."""
    base = (slugify(title) or f"{prefix}-{pk or 'new'}")[:100]
    slug = base
    n = 1
    while model_class.objects.filter(slug=slug).exclude(pk=pk).exists():
        suffix = f"-{n}"
        slug = f"{base[: 100 - len(suffix)]}{suffix}"
        n += 1
    return slug


def topic_thumb_path(instance, filename):
    friendly_token = helpers.produce_friendly_token()
    file_name = f"{friendly_token}.{helpers.get_file_name(filename)}"
    return settings.MEDIA_UPLOAD_DIR + f"topics/{file_name}"


def get_language_choices():
    """Get language choices dynamically to avoid database access during model import"""
    from django.core.exceptions import AppRegistryNotReady
    from django.db.utils import OperationalError, ProgrammingError

    try:
        return Language.objects.exclude(code__in=["automatic", "automatic-translation"]).values_list("code", "title")
    except OperationalError, ProgrammingError, AppRegistryNotReady:
        # Return empty choices if database is not ready (during migrations)
        return []


class Language(models.Model):
    code = models.CharField(max_length=100, unique=True, help_text="language code")
    title = models.CharField(max_length=100, help_text="language title")

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class License(models.Model):
    # License for media
    title = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    allow_commercial = models.CharField(max_length=10, blank=True, null=True, choices=lists.license_options)
    allow_modifications = models.CharField(max_length=10, blank=True, null=True, choices=lists.license_options)
    url = models.CharField("Url", max_length=300, blank=True, null=True)
    thumbnail_path = models.CharField("Path for thumbnail", max_length=200, null=True, blank=True)

    def __str__(self):
        return self.title


class Category(models.Model):
    uid = models.UUIDField(unique=True, default=uuid.uuid4)
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    color = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text="Badge color as a design token (e.g. cinemata-pacific-deep-600p) or hex (#1a3f61)",
    )
    description = models.TextField(blank=True)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, blank=True, null=True)
    is_global = models.BooleanField(default=False)
    media_count = models.IntegerField(default=0)  # save number of videos
    thumbnail = ProcessedImageField(
        upload_to=category_thumb_path,
        processors=[ResizeToFit(width=344, height=None)],
        format="JPEG",
        options={"quality": 85},
        blank=True,
    )
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]
        verbose_name_plural = "Categories"

    def get_absolute_url(self):
        # The same escaping as encodeURIComponent, which the category links use.
        return reverse("search") + "?c=" + quote(self.title, safe="!*'()")

    def update_category_media(self):
        self.media_count = Media.objects.listed().filter(category=self).count()
        self.save(update_fields=["media_count"])
        return True

    @property
    def thumbnail_url(self):
        if self.thumbnail:
            # Use .name to get relative path from MEDIA_ROOT
            return helpers.url_from_path(self.thumbnail.name)
        if self.listings_thumbnail:
            return self.listings_thumbnail
        media = Media.objects.listed().filter(category=self).order_by("-views").first()
        if media:
            return media.thumbnail_url

        return None

    def save(self, **kwargs):
        strip_text_items = ["title", "description"]
        for item in strip_text_items:
            setattr(self, item, strip_tags(getattr(self, item, None)))
        if not self.slug:
            self.slug = _generate_unique_slug(Category, self.title, self.pk, "category")
        super(Category, self).save(**kwargs)


class Topic(models.Model):
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )
    media_count = models.IntegerField(default=0)  # save number of videos
    thumbnail = ProcessedImageField(
        upload_to=topic_thumb_path,
        processors=[ResizeToFit(width=344, height=None)],
        format="JPEG",
        options={"quality": 85},
        blank=True,
    )

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?topic={self.title}"

    @property
    def thumbnail_url(self):
        if self.thumbnail:
            # Use .name to get relative path from MEDIA_ROOT
            return helpers.url_from_path(self.thumbnail.name)
        if self.listings_thumbnail:
            return self.listings_thumbnail
        return None

    def save(self, **kwargs):
        if not self.slug:
            self.slug = _generate_unique_slug(Topic, self.title, self.pk, "topic")
        super().save(**kwargs)

    def update_tag_media(self):
        self.media_count = Media.objects.listed().filter(topics=self).count()
        self.save(update_fields=["media_count"])
        return True


class ContentSensitivity(models.Model):
    title = models.CharField(max_length=100, unique=True, db_index=True)
    media_count = models.IntegerField(default=0)

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]
        verbose_name_plural = "content sensitivities"

    def update_sensitivity_media(self):
        self.media_count = Media.objects.listed().filter(content_sensitivity=self).count()
        self.save(update_fields=["media_count"])
        return True


class Tag(models.Model):
    title = models.CharField(max_length=100, unique=True, db_index=True)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, blank=True, null=True)
    media_count = models.IntegerField(default=0)  # save number of videos
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?t={self.title}"

    def update_tag_media(self):
        self.media_count = Media.objects.listed().filter(tags=self).count()
        self.save(update_fields=["media_count"])
        return True

    def save(self, **kwargs):
        self.title = slugify(self.title[:99])
        strip_text_items = ["title"]
        for item in strip_text_items:
            setattr(self, item, strip_tags(getattr(self, item, None)))
        super(Tag, self).save(**kwargs)

    @property
    def thumbnail_url(self):
        if self.listings_thumbnail:
            return self.listings_thumbnail
        media = Media.objects.listed().filter(tags=self).order_by("-views").first()
        if media:
            return media.thumbnail_url
        return None


class MediaLanguage(models.Model):
    # TODO: to replace lists.media_language!
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )
    media_count = models.IntegerField(default=0)  # save number of videos

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?language={self.title}"

    @property
    def thumbnail_url(self):
        if self.listings_thumbnail:
            return self.listings_thumbnail
        return None

    def update_language_media(self):
        try:
            language = Language.objects.values("code", "title").get(title=self.title)
            media_language = language["code"]
            self.media_count = Media.objects.listed().filter(media_language=media_language).count()
        except Language.DoesNotExist:
            # MediaLanguage exists but corresponding Language doesn't exist
            # Set count to 0 and log warning
            self.media_count = 0
            logger.warning(f"MediaLanguage '{self.title}' has no corresponding Language record. Media count set to 0.")
        self.save(update_fields=["media_count"])
        return True


class MediaCountry(models.Model):
    # TODO: to replace lists.media_country!
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )
    media_count = models.IntegerField(default=0)  # save number of videos

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?country={self.title}"

    @property
    def thumbnail_url(self):
        if self.listings_thumbnail:
            return self.listings_thumbnail
        return None

    def update_country_media(self):
        country = {value: key for key, value in dict(lists.video_countries).items()}.get(self.title)
        if country:
            self.media_count = Media.objects.listed().filter(media_country=country).count()
        else:
            # MediaCountry exists but not found in video_countries list
            # Set count to 0 and log warning
            self.media_count = 0
            logger.warning(
                f"MediaCountry '{self.title}' has no corresponding entry in video_countries list. Media count set to 0."
            )
        self.save(update_fields=["media_count"])
        return True


class RatingCategory(models.Model):
    """Rating Category
    Facilitate user ratings.
    One or more rating categories per Category can exist
    will be shown to the media if they are enabled
    """

    title = models.CharField(max_length=200, unique=True, db_index=True)
    description = models.TextField(blank=True)
    enabled = models.BooleanField(default=True)
    category = models.ForeignKey(Category, on_delete=models.CASCADE)

    class Meta:
        verbose_name_plural = "Rating Categories"

    def __str__(self):
        return f"{self.title}, for category {self.category.title}"


# A change to a many-to-many relation calls no model method, so the counts
# that depend on one follow m2m_changed.
@receiver(m2m_changed, sender=Media.category.through)
def media_m2m(sender, instance, **kwargs):
    if instance.category.all():
        for category in instance.category.all():
            category.update_category_media()
    if instance.tags.all():
        for tag in instance.tags.all():
            tag.update_tag_media()


# m2m_changed, as above media_m2m.
@receiver(m2m_changed, sender=Media.topics.through)
def media_topics_m2m(sender, instance, action, pk_set, **kwargs):
    # Update topic media counts when topics are added or removed
    if action in ["post_add", "post_remove", "post_clear"]:
        if pk_set:
            # Update specific topics that were added/removed
            topics = Topic.objects.filter(pk__in=pk_set)
            for topic in topics:
                topic.update_tag_media()
        elif action == "post_clear":
            # Update all topics that were associated with this media
            topics = Topic.objects.filter(media=instance)
            for topic in topics:
                topic.update_tag_media()


# m2m_changed, as above media_m2m.
@receiver(m2m_changed, sender=Media.content_sensitivity.through)
def media_content_sensitivity_m2m(sender, instance, action, pk_set, **kwargs):
    if action == "pre_clear":
        instance._cleared_cs_pks = list(
            Media.content_sensitivity.through.objects.filter(media_id=instance.pk).values_list(
                "contentsensitivity_id", flat=True
            )
        )
    elif action in ["post_add", "post_remove", "post_clear"]:
        if pk_set:
            sensitivities = ContentSensitivity.objects.filter(pk__in=pk_set)
            for cs in sensitivities:
                cs.update_sensitivity_media()
        elif action == "post_clear":
            cleared_pks = getattr(instance, "_cleared_cs_pks", [])
            if cleared_pks:
                for cs in ContentSensitivity.objects.filter(pk__in=cleared_pks):
                    cs.update_sensitivity_media()
                del instance._cleared_cs_pks
