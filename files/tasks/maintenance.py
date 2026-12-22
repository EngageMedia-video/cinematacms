"""Periodic and user-activity tasks: sessions, user actions, popular media, listing thumbnails,
newsletter subscription and visibility schedules."""

import json
from datetime import datetime, timedelta

import requests
from celery import shared_task as task
from celery.utils.log import get_task_logger
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from actions.models import USER_MEDIA_ACTIONS, MediaAction, recount_reported_times
from cms.cache_telemetry import owned_cache
from cms.error_tracking import capture_unexpected_exception
from events.service import emit
from users.models import User

from ..media_operations import REPORTS, SCHEDULE, change_visibility
from ..methods import pre_save_action
from ..models import Category, Media, MediaCountry, MediaLanguage, Tag, Topic
from ..query_cache import invalidate_media_cache
from .shared import scheduled_task_lock_cache

popular_media_cache = owned_cache.bind("popular_media")
report_notification_cache = owned_cache.bind("report_notification")


logger = get_task_logger("files.tasks")

POPULAR_MEDIA_CACHE_SECONDS = 60 * 60 * 12


VALID_USER_ACTIONS = [action for action, name in USER_MEDIA_ACTIONS]


def mask_email(email):
    """
    Mask an email address for safe logging (PII protection).

    Returns a deterministic masked representation that allows correlation
    without exposing the full email address.

    Examples:
        "user@example.com" -> "us***@ex***.com"
        "ab@test.org" -> "ab***@te***.org"
        "invalid" -> "inv***@***.***"

    Args:
        email: Email address to mask

    Returns:
        str: Masked email representation
    """
    if not email or not isinstance(email, str):
        return "***@***.***"

    try:
        if "@" not in email:
            # Invalid email format - show first 3 chars only
            prefix = email[:3] if len(email) >= 3 else email
            return f"{prefix}***@***.***"

        local, domain = email.rsplit("@", 1)

        # Mask local part: show first 2 chars
        masked_local = local[:2] + "***" if len(local) >= 2 else local + "***"

        # Mask domain: show first 2 chars of domain name + TLD
        if "." in domain:
            domain_name, tld = domain.rsplit(".", 1)
            masked_domain = domain_name[:2] + "***." + tld if len(domain_name) >= 2 else domain_name + "***." + tld
        else:
            masked_domain = domain[:2] + "***" if len(domain) >= 2 else domain + "***"

        return f"{masked_local}@{masked_domain}"

    except Exception:
        # Fallback for any unexpected format
        return "***@***.***"


@task(name="clear_sessions", queue="short_tasks")
def clear_sessions():
    try:
        from importlib import import_module

        from django.conf import settings

        engine = import_module(settings.SESSION_ENGINE)
        engine.SessionStore.clear_expired()
    except:
        return {"outcome": "failed", "reason_code": "cleanup_failed", "failed": 1}
    return {"outcome": "succeeded"}


def _report_notification_key(user, session_key, media):
    reporter = f"user:{user.pk}" if user else f"session:{session_key}"
    return f"report-notified:{media.friendly_token}:{reporter}"


def _claim_report_notification(key):
    """Return True when this report should notify Staff.

    A viewer can withdraw a report and send it again, and each stored report
    would otherwise notify every staff member. The claim outlives the withdrawal,
    so one viewer triggers one notification per media per window.
    """
    try:
        return report_notification_cache.add(
            key, 1, timeout=settings.REPORT_NOTIFICATION_WINDOW_SECONDS, raise_on_error=True
        )
    except Exception as error:
        # An unreachable cache must not hide a report from moderators.
        logger.warning("Report notification claim failed")
        capture_unexpected_exception(error)
        return True


def _release_report_notification(key):
    """Give back a claim whose report did not commit, so the viewer's retry can notify Staff."""
    try:
        report_notification_cache.delete(key)
    except Exception as error:
        logger.warning("Report notification release failed")
        capture_unexpected_exception(error)


@task(name="save_user_action", queue="short_tasks")
def save_user_action(user_or_session, friendly_token=None, action="watch", extra_info=None):
    if action not in VALID_USER_ACTIONS:
        return False

    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except:
        return False

    user = user_or_session.get("user_id")
    session_key = user_or_session.get("user_session")
    remote_ip = user_or_session.get("remote_ip_addr")

    if user:
        try:
            user = User.objects.get(id=user)
        except:
            return False

    if (not user) and (not session_key):
        return False

    if not pre_save_action(
        media=media,
        user=user,
        session_key=session_key,
        action=action,
        remote_ip=remote_ip,
    ):
        return False

    if action == "watch":
        if user:
            MediaAction.objects.filter(user=user, media=media, action="watch").delete()
        else:
            MediaAction.objects.filter(session_key=session_key, media=media, action="watch").delete()
    ma = MediaAction(
        user=user,
        session_key=session_key,
        media=media,
        action=action,
        extra_info=extra_info,
        remote_ip=remote_ip,
    )
    # A report, its count and the event that notifies Staff about it commit together.
    claim = None
    try:
        with transaction.atomic():
            ma.save()
            if action == "report":
                recount_reported_times([media.pk])
                key = _report_notification_key(user, session_key, media)
                if _claim_report_notification(key):
                    claim = key
                    emit(
                        "media.reported",
                        actor=user,
                        payload={"media_id": media.pk, "media_action_id": ma.pk, "reason": extra_info or ""},
                    )
    except IntegrityError:
        if claim:
            _release_report_notification(claim)
        # A racing request from the same Reporter already stored the Report.
        return False
    except Exception:
        if claim:
            _release_report_notification(claim)
        raise

    if action == "watch":
        Media.objects.filter(friendly_token=media.friendly_token).update(views=F("views") + 1)
    elif action == "report":
        # The threshold change runs after the report commits. change_visibility locks the media row FOR UPDATE,
        # which waits on the key-share lock of a concurrent report's insert while that report waits on this
        # recount's lock, so inside the report's transaction the two would deadlock.
        media.refresh_from_db()
        if media.reported_times >= settings.REPORTED_TIMES_THRESHOLD:
            change_visibility(media, "private", None, reason=REPORTS)
    elif action == "like":
        Media.objects.filter(friendly_token=media.friendly_token).update(likes=F("likes") + 1)
    elif action == "dislike":
        Media.objects.filter(friendly_token=media.friendly_token).update(dislikes=F("dislikes") + 1)

    # QuerySet.update() bypasses Django signals, so the post_save cache
    # invalidation handler never fires.  Invalidate explicitly so the next
    # API request returns fresh counters.
    invalidate_media_cache(media.friendly_token)

    return True


@task(name="get_list_of_popular_media", queue="long_tasks")
def get_list_of_popular_media():
    # calculate and return the top 50 popular media, based on two rules
    # X = the top 25 videos that have the most views during the last week
    # Y = the most recent 25 videos that have been liked over the last 6 months

    valid_media_x = {}
    valid_media_y = {}
    media_x = Media.objects.listed().values("friendly_token")

    period_x = datetime.now() - timedelta(days=7)
    period_y = datetime.now() - timedelta(days=30 * 6)

    for media in media_x:
        ft = media["friendly_token"]
        num = MediaAction.objects.filter(action_date__gte=period_x, action="watch", media__friendly_token=ft).count()
        if num:
            valid_media_x[ft] = num
        num = MediaAction.objects.filter(action_date__gte=period_y, action="like", media__friendly_token=ft).count()
        if num:
            valid_media_y[ft] = num

    x = sorted(valid_media_x.items(), key=lambda kv: kv[1], reverse=True)[:25]
    y = sorted(valid_media_y.items(), key=lambda kv: kv[1], reverse=True)[:25]

    media_ids = [a[0] for a in x]
    media_ids.extend([a[0] for a in y])
    media_ids = list(set(media_ids))
    if not popular_media_cache.set("popular_media_ids", media_ids, POPULAR_MEDIA_CACHE_SECONDS):
        logger.warning("Could not save the popular media list; recommended pages show the fallback list")
        return {"outcome": "failed", "reason_code": "dependency_unavailable", "processed": len(media_x), "failed": 1}
    logger.info("saved popular media ids")

    return {"outcome": "succeeded", "processed": len(media_x), "changed": len(media_ids)}


@task(name="update_listings_thumbnails", queue="long_tasks")
def update_listings_thumbnails():
    """
    Updates thumbnails and media counts for categories, tags, topics, languages, and countries.
    Runs periodically to keep listings fresh.
    """
    from ..lists import video_countries
    from ..models import Language

    total_changed = 0
    # Categories
    used_media = []
    saved = 0
    qs = Category.objects.filter().order_by("-media_count")
    for object in qs:
        listed_media = Media.objects.listed().filter(category=object)
        media = listed_media.exclude(friendly_token__in=used_media).order_by("-views").first()
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
        elif object.listings_thumbnail and not listed_media.exists():
            # No Listed film is left, so drop a cover that could show a film visitors cannot open.
            object.listings_thumbnail = ""
            object.save(update_fields=["listings_thumbnail"])
            saved += 1
    logger.info(f"updated {saved} categories")
    total_changed += saved

    # Tags
    used_media = []
    saved = 0
    qs = Tag.objects.filter().order_by("-media_count")
    for object in qs:
        listed_media = Media.objects.listed().filter(tags=object)
        media = listed_media.exclude(friendly_token__in=used_media).order_by("-views").first()
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
        elif object.listings_thumbnail and not listed_media.exists():
            # No Listed film is left, so drop a cover that could show a film visitors cannot open.
            object.listings_thumbnail = ""
            object.save(update_fields=["listings_thumbnail"])
            saved += 1
    logger.info(f"updated {saved} tags")
    total_changed += saved

    # Topics
    used_media = []
    saved = 0
    qs = Topic.objects.filter().order_by("title")
    for object in qs:
        listed_media = Media.objects.listed().filter(topics=object)
        media = listed_media.exclude(friendly_token__in=used_media).order_by("-views").first()
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
        elif object.listings_thumbnail and not listed_media.exists():
            # No Listed film is left, so drop a cover that could show a film visitors cannot open.
            object.listings_thumbnail = ""
            object.save(update_fields=["listings_thumbnail"])
            saved += 1
    logger.info(f"updated {saved} topics")
    total_changed += saved

    # Language
    used_media = []
    saved = 0
    updated_counts = 0
    # Get language code mapping from Language model
    language_code_dict = dict(
        Language.objects.exclude(code__in=["automatic", "automatic-translation"]).values_list("title", "code")
    )

    qs = MediaLanguage.objects.filter().order_by("-media_count")
    for object in qs:
        # Update media count
        object.update_language_media()
        updated_counts += 1

        # Update thumbnail
        language_code = language_code_dict.get(object.title)
        if not language_code:
            if object.listings_thumbnail:
                # No film can match a language without a code, so drop its old cover.
                object.listings_thumbnail = ""
                object.save(update_fields=["listings_thumbnail"])
                saved += 1
            continue
        listed_media = Media.objects.listed().filter(media_language=language_code)
        media = listed_media.exclude(friendly_token__in=used_media).order_by("-views").first()
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
        elif object.listings_thumbnail and not listed_media.exists():
            # No Listed film is left, so drop a cover that could show a film visitors cannot open.
            object.listings_thumbnail = ""
            object.save(update_fields=["listings_thumbnail"])
            saved += 1
    logger.info(f"updated {saved} language thumbnails and {updated_counts} language counts")
    total_changed += saved + updated_counts

    # Country
    used_media = []
    saved = 0
    updated_counts = 0
    # Get country code mapping from lists
    video_countries_dict = {value: key for (key, value) in video_countries}
    qs = MediaCountry.objects.filter().order_by("-media_count")
    for object in qs:
        # Update media count
        object.update_country_media()
        updated_counts += 1

        # Update thumbnail
        country_code = video_countries_dict.get(object.title)
        if not country_code:
            if object.listings_thumbnail:
                # No film can match a country missing from the list, so drop its old cover.
                object.listings_thumbnail = ""
                object.save(update_fields=["listings_thumbnail"])
                saved += 1
            continue
        listed_media = Media.objects.listed().filter(media_country=country_code)
        media = listed_media.exclude(friendly_token__in=used_media).order_by("-views").first()
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
        elif object.listings_thumbnail and not listed_media.exists():
            # No Listed film is left, so drop a cover that could show a film visitors cannot open.
            object.listings_thumbnail = ""
            object.save(update_fields=["listings_thumbnail"])
            saved += 1
    logger.info(f"updated {saved} country thumbnails and {updated_counts} country counts")
    total_changed += saved + updated_counts

    return {"outcome": "succeeded", "processed": total_changed, "changed": total_changed}


@task(name="sum_two_numbers_two", queue="long_tasks")
def add_two(x, y):
    return x + y


@task(name="subscribe_user", queue="short_tasks")
def subscribe_user(email, name, country=None):
    """
    Subscribe user to Cinemata newsletter via WordPress Newsletter Plugin API

    Args:
        email: User's email address
        name: User's name/username
        country: User's country code (optional, for tracking)

    Returns:
        bool: True if subscription successful, False otherwise
    """
    api_url = getattr(settings, "NEWSLETTER_API_URL", None)

    if not api_url:
        logger.warning("Newsletter subscription skipped for %s: NEWSLETTER_API_URL not configured", mask_email(email))
        return False

    # Build subscriber data for WordPress Newsletter Plugin /subscribe endpoint
    subscriber_data = {
        "email": email,
        "name": name,
        "lists": getattr(settings, "NEWSLETTER_LIST_IDS", [2]),
        "attribute004": country if country else "",
        "send_emails": True,  # Trigger confirmation email
    }

    headers = {
        "Content-Type": "application/json",
    }

    try:
        response = requests.post(api_url, json=subscriber_data, headers=headers, timeout=10)

        if response.status_code == 200:
            try:
                response_data = response.json()
            except json.JSONDecodeError, ValueError:
                logger.error(
                    f"Newsletter subscription for {mask_email(email)}: failed to parse JSON response. "
                    f"Response content: {response.text[:200]}"
                )
                return False
            # Check if this was a new subscription or existing
            if response_data.get("_new"):
                logger.info(f"Newsletter subscription successful for {mask_email(email)} (Country: {country})")
            else:
                logger.info(f"Newsletter subscriber already exists: {mask_email(email)}")
            return True
        else:
            logger.warning(
                f"Newsletter subscription failed for {mask_email(email)}. "
                f"Status: {response.status_code}, Response: {response.text[:200]}"
            )
            return False

    except requests.exceptions.Timeout:
        logger.exception("Newsletter subscription timeout for %s", mask_email(email))
        return False
    except requests.exceptions.RequestException:
        logger.exception("Newsletter subscription error for %s", mask_email(email))
        return False


@task(name="apply_visibility_schedules", queue="short_tasks")
def apply_visibility_schedules():
    """Apply scheduled media visibility windows.

    Uses a singleton cache lock so only one worker updates visibility at a time.
    The lock value is a unique token so the finally block only deletes the lock
    this invocation set, not one a newer worker may have already claimed.
    """
    import uuid

    lock_key = "apply_visibility_schedules_lock"
    lock_timeout = getattr(settings, "VISIBILITY_SCHEDULE_LOCK_TIMEOUT", 120)
    lock_token = str(uuid.uuid4())

    if not scheduled_task_lock_cache.add(lock_key, lock_token, lock_timeout):
        logger.debug("Visibility schedule task skipped: another worker holds the lock")
        return {"outcome": "skipped", "reason_code": "lock_held"}

    try:
        changed, failed = _apply_visibility_schedules_inner()
        return {
            "outcome": "failed" if failed else "succeeded",
            "reason_code": "item_errors" if failed else "none",
            "processed": changed + failed,
            "changed": changed,
            "failed": failed,
        }
    finally:
        # Only release the lock if we still own it — guards against a slow run
        # where the TTL expired and a new worker already claimed the key.
        if scheduled_task_lock_cache.get(lock_key) == lock_token:
            scheduled_task_lock_cache.delete(lock_key)


def _apply_visibility_schedules_inner():
    now = timezone.now()
    # Load full rows (no .only()): the candidate set is small (only scheduled
    # media), and each row is saved. Media.save() reads many columns, and a
    # deferred column costs its own query when read.
    scheduled_media = Media.objects.filter(
        Q(visibility_start_date__isnull=False) | Q(visibility_expires_at__isnull=False)
    ).order_by("id")

    transition_count = 0
    failure_count = 0

    for media in scheduled_media.iterator():
        try:
            with transaction.atomic():
                # Re-fetch under a row lock so a concurrent user edit that arrived
                # between the queryset evaluation and this point isn't overwritten.
                try:
                    media = Media.objects.select_for_update().get(pk=media.pk)
                except Media.DoesNotExist:  # pyright: ignore[reportAttributeAccessIssue]
                    continue

                expected = media.expected_visibility_state(now)
                # Once a schedule has fully settled (past expiry and now in the
                # after-expiry state) clear the datetime fields so this row no
                # longer appears in future scans and accumulates unnecessary locks.
                # This holds even when the state already matches: saving the edit
                # form after the end date applies the after-expiry state itself.
                settled = bool(
                    media.visibility_expires_at
                    and now >= media.visibility_expires_at
                    and expected == (media.visibility_after_expiry or "private")
                )
                if media.state == expected and not settled:
                    continue

                # Keep Media.save() from interpreting this state-only transition as a
                # thumbnail-time edit and dispatching encoding work.
                media.mark_as_stored("thumbnail_time")
                if media.state != expected:
                    logger.info(
                        "Applying visibility schedule for media %s: %s -> %s",
                        media.friendly_token,
                        media.state,
                        expected,
                    )
                    # The owner hears about it through media.visibility_changed or media.published.
                    change_visibility(media, expected, None, reason=SCHEDULE)

                if settled:
                    media.visibility_start_date = None
                    media.visibility_expires_at = None
                    media.visibility_after_expiry = None
                    media.visibility_window_state = None
                    media.save(
                        update_fields=[
                            "visibility_start_date",
                            "visibility_expires_at",
                            "visibility_after_expiry",
                            "visibility_window_state",
                        ]
                    )

            transition_count += 1
        except Exception as error:
            failure_count += 1
            logger.exception("Failed to apply visibility schedule for media %s", getattr(media, "pk", "unknown"))
            capture_unexpected_exception(error)

    if transition_count:
        logger.info("Applied %d visibility schedule transitions", transition_count)
    return transition_count, failure_count
