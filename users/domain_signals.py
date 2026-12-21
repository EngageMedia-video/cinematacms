"""Record Domain events for account changes that allauth makes."""

from allauth.account.signals import user_signed_up
from django.db import transaction
from django.dispatch import receiver

from events.service import emit


@receiver(user_signed_up, dispatch_uid="events.user_registered")
def record_user_registered(sender, request, user, **kwargs):
    # allauth sends this once the account is saved, for a form or a social signup. An account that an admin
    # or a management command creates is not a signup, so it records nothing.
    with transaction.atomic():
        emit("user.registered", actor=user, payload={"user_id": user.pk})
