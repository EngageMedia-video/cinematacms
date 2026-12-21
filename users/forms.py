import logging

from django import forms
from django.apps import apps
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.utils.translation import gettext_lazy as _
from kombu.exceptions import OperationalError

from cms.form_fields import HttpURLField
from files.lists import video_countries
from files.tasks import subscribe_user

from .models import Channel, User
from .social_links import PLATFORMS

logger = logging.getLogger(__name__)

if apps.is_installed("allauth.mfa"):
    from allauth.mfa.base.forms import AuthenticateForm
    from allauth.mfa.totp.forms import ActivateTOTPForm
else:
    AuthenticateForm = forms.Form
    ActivateTOTPForm = forms.Form


class CustomAuthenticateForm(AuthenticateForm):
    """This form is fetched for standard authentication,
    and represents both TOTP authenticator code and recovery codes."""

    code = forms.CharField(
        widget=forms.TextInput(
            attrs={"placeholder": _(""), "class": "otp-hidden-input", "inputmode": "numeric"},
        )
    )


class CustomActivateTOTPForm(ActivateTOTPForm):
    """This form is fetched when the user is
    setting up authentication"""

    code = forms.CharField(
        max_length=6,
        widget=forms.TextInput(
            attrs={
                "placeholder": _(""),
                "autocomplete": "one-time-code",
                "class": "otp-hidden-input",
                "inputmode": "numeric",
                "pattern": "[0-9]{6}",
            },
        ),
    )


class CustomReauthenticateTOTPForm(CustomAuthenticateForm):
    pass


class MultipleSelect(forms.CheckboxSelectMultiple):
    input_type = "checkbox"


class SignupForm(forms.Form):
    name = forms.CharField(max_length=100, label="Name")
    location_country = forms.ChoiceField(
        required=True, choices=[("", "-- Select your country --")] + list(video_countries), label="Country/Region"
    )

    def signup(self, request, user):
        user.name = self.cleaned_data["name"]
        user.location_country = self.cleaned_data.get("location_country")
        user.save()

        # Handle newsletter subscription
        if self.data.get("subscribe"):
            try:
                # Get country from form
                country = self.cleaned_data.get("location_country")

                # Trigger async task to subscribe user
                subscribe_user.delay(email=user.email, name=user.name, country=country)
                logger.info(f"Newsletter subscription task queued for {user.email}")
            except ImportError, AttributeError, OperationalError:
                # Don't fail signup if newsletter subscription fails
                logger.exception(
                    "Failed to queue newsletter subscription for %s (country=%s)", user.email, country, exc_info=True
                )


class UserForm(forms.ModelForm):
    class Meta:
        model = User
        field_classes = {"home_page": HttpURLField}
        fields = (
            "name",
            "description",
            "email",
            "location_country",
            "home_page",
            "social_media_links",
            "logo",
            "notification_on_comments",
            "disable_activity_logging",
            "is_featured",
            "advancedUser",
            "is_editor",
            "is_manager",
            "is_curator",
            "allow_contact",
            "allow_mentions",
            "share_card_gradient",
        )

    #        widgets = {
    #           'logo': forms.FileInput(),
    #      }

    def clean_logo(self):
        image = self.cleaned_data.get("logo", False)
        if image:
            if image.size > 2 * 1024 * 1024:
                raise forms.ValidationError("Image file too large ( > 2mb )")
            return image
        else:
            raise forms.ValidationError("Please provide a logo")

    def __init__(self, user, *args, **kwargs):
        super(UserForm, self).__init__(*args, **kwargs)
        self.fields.pop("is_featured")
        if not user.is_superuser:
            self.fields.pop("advancedUser")
            self.fields.pop("is_manager")
            self.fields.pop("is_editor")
            self.fields.pop("is_curator")
        if settings.SOCIAL_MEDIA_LINKS_MAX > 0:
            names = [platform.name for platform in PLATFORMS]
            self.fields["social_media_links"].help_text = (
                f"Up to {settings.SOCIAL_MEDIA_LINKS_MAX} links, separated by commas. "
                f"{', '.join(names[:-1])} and {names[-1]} show as your @handle. "
                "Any other link shows its full address."
            )
        else:
            self.fields.pop("social_media_links")
        # A save that leaves the background out keeps the stored one.
        self.fields["share_card_gradient"].required = False

    def clean_share_card_gradient(self):
        return self.cleaned_data.get("share_card_gradient") or self.instance.share_card_gradient


class ChannelForm(forms.ModelForm):
    class Meta:
        model = Channel
        fields = ("banner_logo",)

    def clean_banner_logo(self):
        image = self.cleaned_data.get("banner_logo", False)
        if image:
            if isinstance(image, UploadedFile) and image.size > 2 * 1024 * 1024:
                raise forms.ValidationError("Image file too large ( > 2mb )")
            return image
        else:
            raise forms.ValidationError("Please provide a banner")
