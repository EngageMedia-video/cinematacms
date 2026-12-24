"""HLS packaging task."""

import os
import secrets
import shutil
import subprocess

from celery import shared_task as task
from celery.utils.log import get_task_logger
from django.conf import settings
from django.urls import reverse

from cms.cache_telemetry import owned_cache

from ..helpers import produce_friendly_token
from ..metrics import record_domain_outcome
from ..models import Media

hls_coordination_cache = owned_cache.bind("hls_coordination")


logger = get_task_logger("files.tasks")


# How long mp4hls may remux before the worker discards the partial output.
MP4HLS_SUBPROCESS_TIMEOUT = 600
# Keep the per-media create_hls lock longer than the subprocess timeout so a
# valid near-timeout run can still save and clean up while holding its token.
HLS_LOCK_TIMEOUT = MP4HLS_SUBPROCESS_TIMEOUT + 120
# Outlives the delayed follow-up's countdown plus a long wait in the long_tasks queue. A follow-up that
# starts after the marker expired would skip the rebuild.
HLS_PENDING_RETRY_TIMEOUT = 24 * 60 * 60
# A subprocess timeout is often deterministic (input too large for the ceiling).
# Retry it a bounded number of times with a delay instead of the immediate
# overlap retry used for lock contention, so a bad input cannot loop a worker
# for MP4HLS_SUBPROCESS_TIMEOUT seconds indefinitely.
HLS_TIMEOUT_MAX_RETRIES = 2
HLS_TIMEOUT_RETRY_DELAY = 60
HLS_TIMEOUT_RETRY_KEY_TIMEOUT = HLS_LOCK_TIMEOUT * 2


def h264_renditions(media):
    """The finished MP4 renditions that create_hls packages."""
    return media.encodings.filter(profile__extension="mp4", status="success", chunk=False, profile__codec="h264")


@task(name="create_hls", queue="long_tasks")
def create_hls(friendly_token, follow_up=False, encrypt=False):
    """Package a film's H.264 renditions as HLS.

    encrypt=True also turns encryption on for the film. The setting is saved together with the
    encrypted output, so a run that fails leaves the film unencrypted with its previous stream.
    """
    if not hasattr(settings, "MP4HLS_COMMAND"):
        logger.error("Bento4 mp4hls command is missing from configuration")
        record_domain_outcome("hls", "failed", "configuration_error")
        return False

    mp4hls_path = settings.MP4HLS_COMMAND
    if not os.path.exists(mp4hls_path):
        logger.error(f"Bento4 mp4hls command not found at: {mp4hls_path}")
        record_domain_outcome("hls", "failed", "configuration_error")
        return False

    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except:
        logger.info("failed to get media with friendly_token %s" % friendly_token)
        record_domain_outcome("hls", "failed", "media_not_found")
        return False

    p = media.uid.hex
    uid_dir = os.path.join(settings.HLS_DIR, p)
    encodings = h264_renditions(media)
    if not encodings:
        record_domain_outcome("hls", "skipped", "no_h264_encoding")
        return True

    # Serialize regeneration per media: create_hls.delay fires once per
    # successful h264 profile and again on encryption toggle, so overlapping
    # runs for the same media are routine, not rare. Only the lock holder
    # writes output, updates hls_file, and runs cleanup.
    lock_key = f"create_hls_lock_{p}"
    pending_key = f"create_hls_pending_{p}"
    timeout_retry_key = f"create_hls_timeout_retries_{p}"
    if follow_up and not hls_coordination_cache.get(pending_key):
        return True  # a lock holder ran the follow-up when it released the lock
    lock_token = produce_friendly_token()
    if not hls_coordination_cache.add(lock_key, lock_token, timeout=HLS_LOCK_TIMEOUT):
        hls_coordination_cache.set(pending_key, "1", timeout=HLS_PENDING_RETRY_TIMEOUT)
        # The holder runs the follow-up when it releases the lock, but misses this request when it
        # lands after the holder's last look at the pending flag, or when the holder dies. This
        # check runs once the holder's lock has released or expired, and catches both.
        create_hls.apply_async(  # pyright: ignore[reportCallIssue]
            args=[friendly_token], kwargs={"follow_up": True}, countdown=HLS_LOCK_TIMEOUT
        )
        logger.info("create_hls already running for media %s, queued follow-up run", friendly_token)
        record_domain_outcome("hls", "retried", "lock_held")
        return True

    try:
        # When running as a delayed follow-up, clear the pending marker before reading state
        # so this run satisfies prior requests without scheduling a duplicate pass, while
        # requests arriving after this point still set pending_key and trigger one follow-up.
        if follow_up:
            hls_coordination_cache.delete(pending_key)
        try:
            media.refresh_from_db()
        except Media.DoesNotExist:  # pyright: ignore[reportAttributeAccessIssue]
            logger.info("media %s deleted before create_hls started", friendly_token)
            record_domain_outcome("hls", "failed", "media_not_found")
            return False
        if encrypt:
            media.is_encrypted = True

        version = produce_friendly_token()
        output_dir = os.path.join(uid_dir, version)
        # mp4hls creates output_dir itself with os.mkdir and exits 1 if it
        # already exists (unless --force), so only the parent may be created here.
        os.makedirs(uid_dir, exist_ok=True)

        # Query again under the lock, so a run whose first query predates an overlapping run's
        # commit cannot publish the older set of renditions after it.
        files = [f.media_file.path for f in encodings.all() if f.media_file]
        encryption_flags = []
        new_encryption_key = None
        if media.is_encrypted:
            key_hex = media.encryption_key
            if not key_hex:
                # The encrypted HLS output must be usable before its new key is
                # published. If this task is interrupted, leave the row eligible
                # for a later regeneration instead of persisting an unusable key.
                key_hex = secrets.token_hex(16)
                new_encryption_key = key_hex
            # Root-relative URI so the key resolves against whatever origin
            # served the playlist (works in dev, prod, and copied artifacts).
            key_uri = reverse("api_get_media_key", kwargs={"friendly_token": media.friendly_token})
            # mp4hls accepts the key only as an argument, so it is in the process list while this runs
            encryption_flags = [
                f"--encryption-key={key_hex}",
                f"--encryption-key-uri={key_uri}",
                "--encryption-mode=AES-128",
            ]
        cmd = [
            settings.MP4HLS_COMMAND,
            "--segment-duration=4",
            f"--output-dir={output_dir}",
            *encryption_flags,
            *files,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=MP4HLS_SUBPROCESS_TIMEOUT)
        except subprocess.TimeoutExpired:
            logger.error("mp4hls timed out for media %s, discarding partial output", friendly_token)
            shutil.rmtree(output_dir, ignore_errors=True)
            # Timeouts are usually deterministic, so bound the retries and delay
            # them instead of the immediate overlap retry used for lock
            # contention. This avoids looping a worker for
            # MP4HLS_SUBPROCESS_TIMEOUT seconds on an input that never fits.
            attempts = (hls_coordination_cache.get(timeout_retry_key) or 0) + 1
            if attempts <= HLS_TIMEOUT_MAX_RETRIES:
                hls_coordination_cache.set(timeout_retry_key, attempts, timeout=HLS_TIMEOUT_RETRY_KEY_TIMEOUT)
                logger.info(
                    "scheduling bounded timeout retry %s/%s for media %s in %ss",
                    attempts,
                    HLS_TIMEOUT_MAX_RETRIES,
                    friendly_token,
                    HLS_TIMEOUT_RETRY_DELAY,
                )
                retry_kwargs = {"kwargs": {"encrypt": True}} if encrypt else {}
                create_hls.apply_async(  # pyright: ignore[reportCallIssue]
                    args=[friendly_token], countdown=HLS_TIMEOUT_RETRY_DELAY, **retry_kwargs
                )
                record_domain_outcome("hls", "retried", "subprocess_timeout")
            else:
                hls_coordination_cache.delete(timeout_retry_key)
                logger.error(
                    "mp4hls timed out %s times for media %s, giving up and preserving last known-good hls_file",
                    HLS_TIMEOUT_MAX_RETRIES,
                    friendly_token,
                )
                record_domain_outcome("hls", "failed", "subprocess_timeout")
            return True

        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace") if result.stderr else ""
            logger.error(
                "mp4hls failed for media %s with return code %s, discarding partial output: %s",
                friendly_token,
                result.returncode,
                stderr,
            )
            shutil.rmtree(output_dir, ignore_errors=True)
            record_domain_outcome("hls", "failed", "subprocess_failed")
            return True

        pp = os.path.join(output_dir, "master.m3u8")
        if not os.path.exists(pp):
            logger.error("mp4hls produced no master.m3u8 for media %s, discarding partial output", friendly_token)
            shutil.rmtree(output_dir, ignore_errors=True)
            record_domain_outcome("hls", "failed", "missing_playlist")
            return True

        if media.is_encrypted:
            playlists = [
                os.path.join(root, filename)
                for root, _directories, filenames in os.walk(output_dir)
                for filename in filenames
                if filename.endswith(".m3u8")
            ]
            encrypted = False
            for playlist in playlists:
                try:
                    with open(playlist, encoding="utf-8") as stream:
                        if "#EXT-X-KEY" in stream.read():
                            encrypted = True
                            break
                except OSError:
                    continue
            if not encrypted:
                logger.error("mp4hls produced an unencrypted playlist for encrypted media %s", friendly_token)
                shutil.rmtree(output_dir, ignore_errors=True)
                record_domain_outcome("hls", "failed", "encryption_bypass")
                return True

        if hls_coordination_cache.get(lock_key) != lock_token:
            logger.warning("create_hls lock expired for media %s, discarding stale output", friendly_token)
            shutil.rmtree(output_dir, ignore_errors=True)
            hls_coordination_cache.set(pending_key, "1", timeout=HLS_PENDING_RETRY_TIMEOUT)
            record_domain_outcome("hls", "cancelled", "lock_expired")
            return True

        # New URLs every regeneration: hls_file always changes, so the
        # post_save signal on Media always fires the storage usage refresh.
        # Stored MEDIA_ROOT-relative so the row survives a MEDIA_ROOT move (#789).
        media.hls_file = os.path.relpath(pp, settings.MEDIA_ROOT)
        update_fields = ["hls_file"]
        if new_encryption_key:
            media.encryption_key = new_encryption_key
            update_fields.append("encryption_key")
        if encrypt:
            update_fields.append("is_encrypted")
            # save() repackages a film whose encryption setting changed, which this run just did.
            media.mark_as_stored("is_encrypted")
        media.save(update_fields=update_fields)

        # Remove stale output: never delete the directory hls_file currently
        # references (guards against a concurrently-committed newer run),
        # but clear every other version directory plus legacy flat siblings.
        current_dir = os.path.dirname(pp)
        if os.path.isdir(uid_dir):
            for entry in os.listdir(uid_dir):
                entry_path = os.path.join(uid_dir, entry)
                if entry_path == current_dir:
                    continue
                if os.path.isdir(entry_path):
                    shutil.rmtree(entry_path, ignore_errors=True)
                else:
                    try:
                        os.remove(entry_path)
                    except OSError:
                        pass

        # A successful regeneration clears any prior timeout backoff so a media
        # that once timed out (e.g. transient load) starts fresh next time.
        hls_coordination_cache.delete(timeout_retry_key)
        record_domain_outcome("hls", "succeeded", "none")
    except Exception:
        record_domain_outcome("hls", "failed", "task_exception")
        raise
    finally:
        released_lock = False
        if hls_coordination_cache.get(lock_key) == lock_token:
            hls_coordination_cache.delete(lock_key)
            released_lock = True
        if hls_coordination_cache.get(pending_key) and (released_lock or hls_coordination_cache.get(lock_key) is None):
            hls_coordination_cache.delete(pending_key)
            create_hls.apply_async(args=[friendly_token])

    return True
