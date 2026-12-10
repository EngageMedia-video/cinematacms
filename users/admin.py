from django.apps import apps
from django.contrib import admin
from django.contrib.admin.sites import NotRegistered
from django.db import models, transaction
from django.db.models import OuterRef, Subquery

from cms.form_fields import HttpURLField
from events.service import emit

from .models import ROLE_FIELDS, BlackListedEmail, User

if apps.is_installed("allauth.mfa"):
    from allauth.mfa.models import Authenticator
else:
    Authenticator = None


@admin.register(BlackListedEmail)
class BlackListedEmailAdmin(admin.ModelAdmin):
    pass


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    formfield_overrides = {models.URLField: {"form_class": HttpURLField}}
    search_fields = ["email", "username", "name"]
    exclude = (
        "user_permissions",
        "institution",
        "title",
        "password",
        "groups",
        "last_login",
        "is_featured",
        "location",
        "first_name",
        "last_name",
        "media_count",
        "date_joined",
        "is_staff",
        "is_active",
    )
    list_display = [
        "username",
        "advancedUser",
        "name",
        "email",
        "media_count",
        "logo",
        "date_added",
        "is_superuser",
        "is_editor",
        "is_manager",
        "is_curator",
    ]
    if Authenticator:
        list_display += ["has_mfa_enabled", "mfa_created_at"]
    list_filter = ["is_superuser", "is_editor", "is_manager", "is_curator"]
    ordering = ("-date_added",)

    @admin.display(
        description="MFA Enabled",
        boolean=True,
    )
    def has_mfa_enabled(self, obj):
        return Authenticator.objects.filter(user=obj).exists()

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if not Authenticator:
            return queryset
        queryset = queryset.annotate(
            mfa_created=Subquery(
                Authenticator.objects.filter(user=OuterRef("pk")).order_by("created_at").values("created_at")[:1]
            )
        )
        return queryset

    def mfa_created_at(self, obj):
        return obj.mfa_created

    def save_model(self, request, obj, form, change):
        """Save the user, and record ``user.role_changed`` when a role changed. The user hears about an upgrade."""

        with transaction.atomic():
            # The lock makes a concurrent save of the same user wait, then compare against this one's roles.
            stored = User.objects.select_for_update().filter(pk=obj.pk).values(*ROLE_FIELDS).first() if change else None
            super().save_model(request, obj, form, change)
            if stored is None:
                return
            added = [role for role in ROLE_FIELDS if not stored[role] and getattr(obj, role)]
            removed = [role for role in ROLE_FIELDS if stored[role] and not getattr(obj, role)]
            if added or removed:
                emit(
                    "user.role_changed",
                    actor=request.user,
                    payload={"user_id": obj.pk, "added_roles": added, "removed_roles": removed},
                )


if Authenticator:
    # unregister regular authenticator model
    try:
        admin.site.unregister(Authenticator)
    except NotRegistered:
        pass

    @admin.register(Authenticator)
    class CustomAuthenticatorAdmin(admin.ModelAdmin):
        list_display = ("user", "type", "auth_description", "created_at", "last_used_at")
        list_filter = ("type", "created_at", "last_used_at")
        readonly_fields = ("type", "user", "data_masked", "created_at", "last_used_at")
        exclude = ("data",)  # Hide the raw data field

        def get_fields(self, request, obj=None):
            """Ensure 'data' field is not directly editable"""
            fields = super().get_fields(request, obj)
            if "data" in fields:
                fields.remove("data")
            return fields

        @admin.display(description="Authentication Method")
        def auth_description(self, obj):
            """Display a meaningful name for the authenticator without revealing secrets"""
            if obj.type == obj.Type.WEBAUTHN:
                return f"WebAuthn: {obj.wrap().name}"
            elif obj.type == obj.Type.TOTP:
                return "Authenticator App"
            elif obj.type == obj.Type.RECOVERY_CODES:
                # Show count of unused codes without revealing the codes themselves
                unused_count = len(obj.wrap().get_unused_codes())
                return f"Recovery Codes ({unused_count} remaining)"
            return obj.get_type_display()

        @admin.display(description="Protected Data")
        def data_masked(self, obj):
            """Display a masked version of the data"""
            if obj.type == obj.Type.WEBAUTHN:
                # For WebAuthn, only show name and creation data
                name = obj.wrap().name
                has_credential = "credential" in obj.data
                return f"Name: {name}, Has credential data: {'Yes' if has_credential else 'No'}"

            elif obj.type == obj.Type.TOTP:
                # For TOTP, just indicate secret exists but don't show it
                has_secret = "secret" in obj.data
                return f"TOTP secret: {'[ENCRYPTED]' if has_secret else 'None'}"

            elif obj.type == obj.Type.RECOVERY_CODES:
                # For recovery codes, show count and usage status
                seed = obj.data.get("seed", None)
                unused_count = len(obj.wrap().get_unused_codes())
                total_count = 0

                # Try to determine total recovery code count
                from allauth.mfa import app_settings as mfa_settings

                total_count = mfa_settings.RECOVERY_CODE_COUNT

                return f"Unused codes: {unused_count}/{total_count}\nSeed: {'[ENCRYPTED]' if seed else 'None'}"

            # Generic fallback
            data_keys = list(obj.data.keys())
            return f"Keys: {', '.join(data_keys)}"


# is_superuser: global site administrator
# TODO: Show 'is_editor' in the list filter as well
