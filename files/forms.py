from datetime import datetime, time, timedelta

from django import forms
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import CommonPasswordValidator, NumericPasswordValidator
from django.core.exceptions import ValidationError
from django.utils import timezone
from django_recaptcha.fields import ReCaptchaField

from cms.widgets import CSPReCaptchaV2Checkbox

from .helpers import get_default_state
from .media_operations import change_listing
from .methods import is_mediacms_editor
from .models import Language, Media, Subtitle, get_language_choices

MEDIA_STATES = (
    ("private", "Private"),
    ("public", "Public"),
    ("unlisted", "Unlisted"),
)


def media_password_error(password):
    """Return the message of the first password validator that rejects this password, or None."""
    for validator in (CommonPasswordValidator(), NumericPasswordValidator()):
        try:
            validator.validate(password)
        except ValidationError as error:
            return " ".join(str(message) for message in error.messages)
    return None


def _to_local_midnight(value):
    if value is None:
        return None
    dt = value if isinstance(value, datetime) else datetime.combine(value, time.min)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt.astimezone(timezone.get_current_timezone()).replace(hour=0, minute=0, second=0, microsecond=0)


def _to_local_date(value):
    if value is None:
        return None
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    return value.date()


class MultipleSelect(forms.CheckboxSelectMultiple):
    input_type = "checkbox"


class MediaForm(forms.ModelForm):
    new_tags = forms.CharField(label="Tags", help_text="Use a comma to separate multiple tags.", required=False)
    no_license = forms.BooleanField(required=False, label="All Rights Reserved")
    custom_license = forms.CharField(required=False, label="Just a placeholder")
    visibility_start = forms.DateField(
        required=False,
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    visibility_end = forms.DateField(
        required=False,
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )

    # Declared rather than listed in Meta.fields, so the form never writes them to
    # the instance: save() changes them through files.media_operations.
    state = Media._meta.get_field("state").formfield()
    is_reviewed = Media._meta.get_field("is_reviewed").formfield()

    # Add New Field Declarations to MediaForm
    # Override year_produced to handle dropdown + custom input
    year_produced = forms.CharField(required=True, label="Year Produced", widget=forms.Select())

    # Add hidden field for custom year input
    year_produced_custom = forms.IntegerField(
        required=False,
        label="Specify Year",
        widget=forms.NumberInput(
            attrs={
                "class": "year-custom-input",
                "placeholder": "Enter year (e.g. 1895)",
                "min": "1",
                "style": "display: none;",
            }
        ),
    )

    class Meta:
        model = Media
        fields = [
            "title",
            "summary",
            "description",
            "year_produced",
            "year_produced_custom",
            "media_file",
            "uploaded_poster",
            "thumbnail_time",
            "allow_whisper_transcribe_and_translate",
            "add_date",
            "company",
            "website",
            "media_language",
            "media_country",
            "category",
            "topics",
            "content_sensitivity",
            "new_tags",
            "custom_license",
            "no_license",
            "enable_comments",
            "featured",
            "password",
            "allow_download",
            "is_encrypted",
        ]

        widgets = {
            "tags": MultipleSelect(),
            "content_sensitivity": forms.CheckboxSelectMultiple(),
        }

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super(MediaForm, self).__init__(*args, **kwargs)
        for name in ("state", "is_reviewed"):
            self.initial.setdefault(name, getattr(self.instance, name))
        # Update Year Choices Generation
        # Generate year choices with "other" option
        current_year = datetime.now().year
        self.fields["year_produced_custom"].widget.attrs["max"] = str(current_year)
        year_choices = [("", "-- Select Year --")]

        # Add years from current down to 2000
        for year in range(current_year, 1999, -1):
            year_choices.append((str(year), str(year)))

        # Add "Other" option at the end
        year_choices.append(("other", "Other (specify year)"))

        # Apply choices to the dropdown
        self.fields["year_produced"].widget.choices = year_choices

        # Set initial values if editing existing media
        if self.instance and self.instance.year_produced:
            instance_year = str(self.instance.year_produced)
            available_years = [choice[0] for choice in year_choices if choice[0] not in ("", "other")]
            if instance_year in available_years:
                self.fields["year_produced"].initial = instance_year
            else:
                self.fields["year_produced"].initial = "other"
                self.fields["year_produced_custom"].initial = self.instance.year_produced

        self.fields["state"].label = "Status"
        self.fields["visibility_start"].label = "Enter Start Date"
        self.fields["visibility_end"].label = "Enter End Date"
        if self.instance and self.instance.pk:
            self.fields["visibility_start"].initial = _to_local_date(self.instance.visibility_start_date)
            if self.instance.visibility_expires_at:
                self.fields["visibility_end"].initial = _to_local_date(
                    self.instance.visibility_expires_at - timedelta(days=1)
                )
        self.fields["allow_download"].label = "Allow Download"
        self.fields["is_encrypted"].label = "Enable HLS Encryption"
        self.fields["enable_comments"].label = "Enable Comments"
        self.fields["new_tags"].label = "Tags"
        self.fields["category"].help_text = "Hold the Shift or Command key to select multiple categories."
        self.fields["topics"].help_text = "Hold the Shift or Command key to select multiple topics."
        self.fields["topics"].label = "Topic"
        self.fields["content_sensitivity"].help_text = "Select all that apply."
        self.fields["content_sensitivity"].label = "Content Sensitivity"
        self.fields["content_sensitivity"].required = False

        self.fields["media_country"].label = "Media Country"

        self.fields["add_date"].label = "Publication Date"
        self.fields["uploaded_poster"].label = "Thumbnail Image Upload"

        self.fields["media_file"].label = "Media Upload"
        self.fields[
            "media_file"
        ].required = False  # Made optional: the file is uploaded separately through the tus endpoints

        self.fields["category"].required = True
        self.fields["media_country"].required = True

        # Set dynamic language choices as dropdown
        self.fields["media_language"] = forms.ChoiceField(
            choices=get_language_choices(), required=True, label="Media Language", widget=forms.Select()
        )

        self.fields[
            "password"
        ].help_text = (
            "Set a password to protect Restricted Media. Limited to Trusted Users. Contact Cinemata to become one."
        )
        self.fields["password"].widget = forms.PasswordInput(attrs={"render_value": False})
        # Never display the stored hash in the form; show an empty field instead.
        self.fields["password"].initial = ""
        if self.instance and self.instance.pk:
            self.initial["password"] = ""

        if self.instance.media_type != "video":
            self.fields.pop("thumbnail_time", None)
        if not is_mediacms_editor(user):
            self.fields.pop("featured")
            self.fields.pop("is_reviewed")
            self.fields.pop("add_date")

        if self.instance.media_type != "video":
            self.fields.pop("is_encrypted", None)

        if not is_mediacms_editor(user):
            if not user.advancedUser:
                self.fields.pop("media_file")
                self.fields.pop("password")
                self.fields.pop("is_encrypted", None)
                self.fields["state"]
                self.fields["state"] = forms.ChoiceField(
                    choices=MEDIA_STATES,
                    help_text=self.fields["state"].help_text,
                    required=True,
                    label=self.fields["state"].label,
                )

        self.fields["new_tags"].initial = ", ".join([tag.title for tag in self.instance.tags.all()])
        if not self.instance.license:
            self.fields["no_license"].initial = True
        else:
            self.fields["no_license"].initial = False
            self.fields["custom_license"].initial = self.instance.license_id
        if not is_mediacms_editor(user):
            if not user.advancedUser:
                self.fields.pop("allow_whisper_transcribe_and_translate")
                # self.fields.pop('allow_whisper_transcribe')

    def clean_website(self):
        website = self.cleaned_data.get("website", "")
        if website and not website.startswith("https://"):
            raise forms.ValidationError("Website should start with https://")
        return website

    def clean_summary(self):
        summary = self.cleaned_data.get("summary", "")
        num_words = len(summary.split())
        if num_words > 80:
            raise forms.ValidationError("Short description should have 80 words maximum")
        return summary

    def clean_uploaded_poster(self):
        image = self.cleaned_data.get("uploaded_poster", False)
        if image:
            if image.size > 5 * 1024 * 1024:
                raise forms.ValidationError("Image file too large ( > 5mb )")
            return image

    def clean(self):
        """
        Custom validation to handle the dropdown + custom year input,
        and validation for the 'restricted' media state.
        """
        cleaned_data = super().clean()

        # --- Year Validation Logic ---
        current_year = datetime.now().year

        # Check if year_produced exists and is not empty
        if "year_produced" in self.cleaned_data and self.cleaned_data.get("year_produced"):
            year_produced = self.cleaned_data.get("year_produced")

            if year_produced == "other":
                year_produced_custom = self.cleaned_data.get("year_produced_custom")
                if year_produced_custom is None:
                    if not self.has_error("year_produced_custom"):
                        self.add_error("year_produced_custom", "Please specify a year.")
                else:
                    if not (1 <= year_produced_custom <= current_year):
                        self.add_error("year_produced_custom", f"Please enter a year up to {current_year}.")
                    else:
                        cleaned_data["year_produced"] = year_produced_custom
            elif year_produced:
                try:
                    year_int = int(year_produced)
                    if not (2000 <= year_int <= current_year):
                        self.add_error("year_produced", "Please select a valid year.")
                    else:
                        cleaned_data["year_produced"] = year_int
                except ValueError, TypeError:
                    self.add_error("year_produced", "Please select a valid year.")
        else:
            if not self.has_error("year_produced"):
                self.add_error("year_produced", "Please select a year.")

        # --- Validation for 'Restricted' media state ---
        state = cleaned_data.get("state", False)
        password = cleaned_data.get("password", False)
        featured = cleaned_data.get("featured", False)

        # If editing an existing restricted media and the password field was left
        # blank, keep the existing hashed password (don't require re-entry).
        if state == "restricted" and not password:
            if self.instance and self.instance.pk and self.instance.password:
                cleaned_data["password"] = self.instance.password
            else:
                error = "Password has to be set when state is Restricted"
                self.add_error("password", error)
        elif state == "restricted" and password:
            min_length = getattr(settings, "MEDIA_PASSWORD_MIN_LENGTH", 8)
            if len(password) < min_length:
                self.add_error("password", f"Password must be at least {min_length} characters.")
            elif error_message := media_password_error(password):
                self.add_error("password", error_message)
            else:
                # Hash the plaintext password at the form level so it is never
                # stored verbatim. This also avoids treating hash-looking user
                # input (e.g. "pbkdf2_sha256$...") as an already-hashed value.
                cleaned_data["password"] = make_password(password)

        if state == "restricted" and featured:
            error = "This video cannot be featured as it is Restricted."
            self.add_error("featured", error)

        visibility_start_date = _to_local_midnight(cleaned_data.get("visibility_start"))
        visibility_expires_at = _to_local_midnight(cleaned_data.get("visibility_end"))
        if visibility_expires_at:
            visibility_expires_at += timedelta(days=1)

        cleaned_data["visibility_start_date"] = visibility_start_date
        cleaned_data["visibility_expires_at"] = visibility_expires_at

        if visibility_start_date and visibility_expires_at and visibility_expires_at <= visibility_start_date:
            self.add_error("visibility_end", "End date must be after the start date.")

        # Always return the full cleaned_data dictionary
        return cleaned_data

    def save(self, *args, **kwargs):
        data = self.cleaned_data
        # take care of state changes, only interested if a transition private to public is not allowed
        state = data.get("state")
        stored_state = self.initial["state"]
        if self.instance.pk and self.instance.metadata_saved_at is None:
            # An upload stays private only until its details are first saved, so
            # judge the first choice against the state the upload would default to.
            stored_state = get_default_state(user=self.instance.user)
        visibility = state
        if state != stored_state:
            if not is_mediacms_editor(self.user):
                if settings.PORTAL_WORKFLOW == "private":
                    visibility = "private"
                if settings.PORTAL_WORKFLOW == "unlisted":
                    if state == "public":
                        visibility = stored_state
                if settings.PORTAL_WORKFLOW == "private_verified":
                    # only for advanced users, allow from public/private to unlisted but not
                    # from private/unlisted to public
                    if not self.user.advancedUser:
                        visibility = "private"

        has_visibility_schedule = bool(data.get("visibility_start_date") or data.get("visibility_expires_at"))
        visibility_fields_submitted = "visibility_start" in self.data or "visibility_end" in self.data
        if has_visibility_schedule:
            self.instance.visibility_start_date = data.get("visibility_start_date")
            self.instance.visibility_expires_at = data.get("visibility_expires_at")
            # Preserve an existing after-expiry preference; default to "private" only when absent.
            if not self.instance.visibility_after_expiry:
                self.instance.visibility_after_expiry = "private"
            self.instance.visibility_window_state = visibility
            visibility = self.instance.expected_visibility_state(timezone.now())
        elif visibility_fields_submitted:
            self.instance.visibility_start_date = None
            self.instance.visibility_expires_at = None
            self.instance.visibility_after_expiry = None
            self.instance.visibility_window_state = None

        if data.get("custom_license", "") and data.get("custom_license", "") not in ["None"]:
            self.instance.license_id = data.get("custom_license")
            self.instance.save()
        if data.get("no_license"):
            self.instance.license = None
            self.instance.save()

        # Password is hashed in clean() via make_password() before it reaches
        # the model. Media.save() retains a structural hash guard as
        # defense-in-depth only.

        # Completing a media item through any MediaForm save path (the edit page
        # or bulk submit) clears the draft flag, so a finished item re-enters
        # the normal pipeline and stops being excluded from the admin review
        # queue. Partial draft actions bypass this save() entirely, so drafts
        # that are still in progress stay flagged.
        if getattr(self.instance, "is_draft", False):
            self.instance.is_draft = False
        self.instance.metadata_saved_at = timezone.now()

        media = super(MediaForm, self).save(*args, **kwargs)

        # After the row exists: inserting a new media resets its state to the default.
        change_listing(
            media,
            self.user,
            visibility=visibility,
            approved=data.get("is_reviewed") if "is_reviewed" in self.fields else None,
        )

        return media


class SubtitleForm(forms.ModelForm):
    class Meta:
        model = Subtitle
        fields = ["language", "subtitle_file"]

    def __init__(self, media_item, *args, **kwargs):
        super(SubtitleForm, self).__init__(*args, **kwargs)
        self.instance.media = media_item
        self.fields["subtitle_file"].help_text = "SubRip (.srt) and WebVTT (.vtt) are supported file formats."
        self.fields["subtitle_file"].label = "Subtitle or Closed Caption File"

        self.fields["language"] = forms.ModelChoiceField(
            queryset=Language.objects.filter().exclude(code__contains="automatic"),
            # help_text=self.fields["subtitle_file"].help_text,
            required=True,
            label="Language",
        )

    def save(self, *args, **kwargs):
        self.instance.user = self.instance.media.user
        media = super(SubtitleForm, self).save(*args, **kwargs)
        return media


class EditSubtitleForm(forms.Form):
    subtitle = forms.CharField(widget=forms.Textarea, required=True)

    def __init__(self, subtitle, *args, **kwargs):
        super(EditSubtitleForm, self).__init__(*args, **kwargs)
        self.fields["subtitle"].initial = subtitle.subtitle_file.read().decode("utf-8")


class ContactForm(forms.Form):
    from_email = forms.EmailField(required=True)
    # The Contact design (#681) asks every visitor for a name; members send under their account's name.
    name = forms.CharField(required=True)
    message = forms.CharField(widget=forms.Textarea, required=True)

    def __init__(self, user, *args, **kwargs):
        super(ContactForm, self).__init__(*args, **kwargs)
        self.fields["name"].label = "Your name:"
        self.fields["from_email"].label = "Your email:"
        self.fields["message"].label = "Please add your message here and submit:"
        self.user = user

        # Only add reCAPTCHA field if keys are configured
        if getattr(settings, "RECAPTCHA_PUBLIC_KEY", "") and getattr(settings, "RECAPTCHA_PRIVATE_KEY", ""):
            self.fields["captcha"] = ReCaptchaField(widget=CSPReCaptchaV2Checkbox)

        if user.is_authenticated:
            self.fields.pop("name")
            self.fields.pop("from_email")
