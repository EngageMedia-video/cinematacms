"""Static pages, top messages, the homepage pop-up, index page listings and TinyMCE uploads."""

from django.db import models
from django.urls import reverse

from users.validators import validate_internal_html

from .. import helpers


class Page(models.Model):
    slug = models.SlugField(max_length=200, unique=True)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    add_date = models.DateTimeField(auto_now_add=True)
    edit_date = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("get_page", args=[str(self.slug)])


class TopMessage(models.Model):
    # messages to appear on top of each page
    add_date = models.DateTimeField(auto_now_add=True)
    text = models.TextField("Text", help_text="add text or html")
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.text

    class Meta:
        ordering = ["-add_date"]


class HomepagePopup(models.Model):
    text = models.TextField("Pop-up name", blank=True, help_text="This will not appear on the pop-up")
    popup = models.FileField(
        "popup",
        upload_to="homepage-popups/",
        help_text="3:4 aspect ratio preferred. WebP under 200 KB recommended (JPEG/PNG accepted). Auto-resized to 540px width.",
        max_length=500,
    )
    url = models.CharField("URL", max_length=300)
    add_date = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-add_date"]
        verbose_name = "Homepage pop-up"
        verbose_name_plural = "Homepage pop-ups"

    def __str__(self):
        return self.text

    @property
    def popup_image_url(self):
        # Use .name to get relative path from MEDIA_ROOT
        return helpers.url_from_path(self.popup.name)


class IndexPageFeatured(models.Model):
    # listings that will appear on index page
    title = models.CharField(max_length=200)
    api_url = models.CharField(
        "API URL",
        help_text="has to be link to API listing here, eg /api/v1/playlists/rwrVixsnW",
        max_length=300,
    )
    url = models.CharField(
        "Link",
        help_text="has to be the url to link on more, eg /view?m=Pz14Nbkc7&pl=rwrVixsnW",
        max_length=300,
    )
    active = models.BooleanField(default=True)
    ordering = models.IntegerField(default=1, help_text="ordering, 1 comes first, 2 follows etc")
    text = models.TextField(
        blank=True,
        help_text="Description text. HTML links allowed for internal URLs only (e.g., /about, /blog-post)",
        validators=[validate_internal_html],
        null=True,
    )

    def __str__(self):
        return f"{self.title} - {self.url} - {self.ordering}"

    class Meta:
        ordering = ["ordering"]
        verbose_name = "Index page featured"
        verbose_name_plural = "Index page featured"


class TinyMCEMedia(models.Model):
    file = models.FileField(upload_to="tinymce_media/")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    file_type = models.CharField(
        max_length=10,
        choices=(
            ("image", "Image"),
            ("media", "Media"),
        ),
    )
    original_filename = models.CharField(max_length=255)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, null=True, blank=True)

    class Meta:
        verbose_name = "TinyMCE Media"
        verbose_name_plural = "TinyMCE Media"
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"{self.original_filename} ({self.file_type})"

    @property
    def url(self):
        return self.file.url
