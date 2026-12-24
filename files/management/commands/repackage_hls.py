"""Repackage existing films as AES-128 encrypted HLS."""

import logging
import math
import os
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cms.error_tracking import capture_unexpected_exception
from files.models import Media
from files.tasks import create_hls
from files.tasks.hls import h264_renditions

logger = logging.getLogger(__name__)


def is_encrypted_playlist(master_path):
    """Whether every rendition that a master playlist names is encrypted.

    Only named renditions count: an interrupted run can leave other output beside a published stream.
    """
    try:
        with open(master_path, encoding="utf-8") as master:
            renditions = [line.strip() for line in master if line.strip() and not line.startswith("#")]
        for rendition in renditions:
            with open(os.path.join(os.path.dirname(master_path), rendition), encoding="utf-8") as playlist:
                if "#EXT-X-KEY" not in playlist.read():
                    return False
    except OSError, UnicodeDecodeError:
        return False
    return bool(renditions)


def has_encrypted_stream(film):
    """Whether the film's published stream is encrypted and its key is available to the player.

    The playlist is read because the setting alone can be on while the stream is still clear.
    """
    return bool(
        film.is_encrypted and film.encryption_key and film.hls_file and is_encrypted_playlist(film.hls_file_path)
    )


class Command(BaseCommand):
    help = "List or repackage existing films as AES-128 encrypted HLS"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Repackage the films. Without it, the command only lists them"
        )
        parser.add_argument(
            "--token", action="append", dest="tokens", metavar="TOKEN", help="Only this film. Repeat it for more films"
        )
        parser.add_argument("--limit", type=int, metavar="N", help="Stop after N films are repackaged")
        parser.add_argument(
            "--sleep", type=float, default=0, metavar="SECONDS", help="Wait between films to leave the disk free"
        )

    def handle(self, *args, **options):
        if not math.isfinite(options["sleep"]) or options["sleep"] < 0:
            raise CommandError("--sleep must be zero or a positive number of seconds")
        if options["apply"] and not os.path.exists(settings.MP4HLS_COMMAND):
            raise CommandError(f"mp4hls was not found at {settings.MP4HLS_COMMAND}. Check MP4HLS_COMMAND.")
        films = Media.objects.filter(media_type="video").order_by("pk")
        if options["tokens"]:
            films = films.filter(friendly_token__in=options["tokens"])
        # A run can take days, so it holds the tokens and reads each film when its turn comes.
        tokens = list(films.values_list("friendly_token", flat=True))
        unknown = sorted(set(options["tokens"] or ()) - set(tokens))
        if unknown:
            raise CommandError(f"No film has the token {', '.join(unknown)}")

        counts = dict.fromkeys(("repackaged", "already_done", "no_h264", "failed", "remaining"), 0)
        for position, token in enumerate(tokens, start=1):
            progress = f"[{position}/{len(tokens)}] token={token}"
            film = Media.objects.filter(friendly_token=token).first()
            if film is None:
                continue  # deleted since the run started
            if has_encrypted_stream(film):
                counts["already_done"] += 1
                continue
            if not h264_renditions(film).exists():
                counts["no_h264"] += 1
                self.stdout.write(f"{progress} action=skip reason=no_h264")
                continue
            limit_reached = options["limit"] is not None and counts["repackaged"] >= options["limit"]
            if limit_reached:
                counts["remaining"] += 1
                continue
            if not options["apply"]:
                counts["remaining"] += 1
                self.stdout.write(f"{progress} action=would_repackage")
                continue
            if options["sleep"] and counts["repackaged"] + counts["failed"]:
                time.sleep(options["sleep"])
            try:
                create_hls(token, encrypt=True)
                film.refresh_from_db()
                # create_hls reports most failures only in its log, so check what it published.
                succeeded = has_encrypted_stream(film)
            except Exception as error:
                logger.exception("Could not repackage media %s", token)
                capture_unexpected_exception(error)
                succeeded = False
            if succeeded:
                counts["repackaged"] += 1
                self.stdout.write(f"{progress} action=repackage result=succeeded")
            else:
                counts["failed"] += 1
                self.stderr.write(f"{progress} action=repackage result=failed")
        summary = " ".join(f"{name}={count}" for name, count in counts.items())
        self.stdout.write(f"films={len(tokens)} {summary} mode={'apply' if options['apply'] else 'dry_run'}")
        if counts["failed"]:
            films = "1 film was" if counts["failed"] == 1 else f"{counts['failed']} films were"
            raise CommandError(f"{films} not repackaged. The log has the reasons; run the command again to retry.")
