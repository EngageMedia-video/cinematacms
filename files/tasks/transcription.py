"""Whisper transcription task."""

import os
import subprocess
import tempfile

from celery import shared_task as task
from celery.utils.log import get_task_logger
from django.conf import settings
from django.core.files import File
from django.db import transaction

from cms.observability import media_reference, start_span
from events.service import emit

from ..helpers import get_file_name, get_whisper_command
from ..models import Language, Media, Subtitle, TranscriptionRequest, transcription_dispatch_cache

logger = get_task_logger("files.tasks")


WHISPER_SKIPPED_MEDIA_GONE = {"outcome": "skipped", "reason_code": "media_not_found"}
WHISPER_SKIPPED_ALREADY_REQUESTED = {"outcome": "skipped", "reason_code": "lock_held"}


def _claim_transcription_request(media, translate):
    """Record the request for this media and flag, or return None when one is already in place.

    Concurrent tasks queue up on the media row, so the second one sees the first one's request.
    """
    with transaction.atomic():
        if not Media.objects.select_for_update().filter(pk=media.pk).exists():
            return None
        if TranscriptionRequest.objects.filter(media=media, translate_to_english=translate).exists():
            return None
        return TranscriptionRequest.objects.create(media=media, translate_to_english=translate)


@task(name="whisper_transcribe", queue="whisper_tasks")
def whisper_transcribe(friendly_token, translate=False, notify=True):
    """
    Transcribe media using Whisper.cpp
    """
    try:
        return _whisper_transcribe(friendly_token, translate, notify)
    finally:
        transcription_dispatch_cache.delete(Media.transcription_dispatch_key(friendly_token, translate))


def _whisper_transcribe(friendly_token, translate, notify):
    logger.info(f"Starting whisper_transcribe for {friendly_token}, translate={translate}")

    logger.info(f"Whisper command path: {settings.WHISPER_CPP_COMMAND}")
    logger.info(f"Whisper model path: {settings.WHISPER_CPP_MODEL}")

    if not os.path.exists(settings.WHISPER_CPP_COMMAND):
        logger.error(f"Whisper command not found at: {settings.WHISPER_CPP_COMMAND}")
        return False

    if not os.path.exists(settings.WHISPER_CPP_MODEL):
        logger.error(f"Whisper model not found at: {settings.WHISPER_CPP_MODEL}")
        return False

    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except Media.DoesNotExist:
        logger.info(f"Skipping whisper_transcribe, media is gone: {friendly_token}")
        return WHISPER_SKIPPED_MEDIA_GONE

    if not os.path.exists(media.media_file.path):
        logger.error(f"Media file not found at: {media.media_file.path}")
        return False

    language_code = "automatic-translation" if translate else "automatic"
    language = Language.objects.filter(code=language_code).first()

    if not language:
        logger.error(f"Language '{language_code}' not found in database")
        return False

    # Keep the request for cleanup on failure
    transcription_request = _claim_transcription_request(media, translate)
    if transcription_request is None:
        logger.info(f"Transcription request (translate={translate}) already exists or media is gone: {friendly_token}")
        return WHISPER_SKIPPED_ALREADY_REQUESTED
    logger.info(f"Created transcription request for {friendly_token}")

    try:
        with tempfile.TemporaryDirectory(dir=settings.TEMP_DIRECTORY) as tmpdirname:
            video_file_path = get_file_name(media.media_file.name)
            video_file_path = ".".join(video_file_path.split(".")[:-1])  # needed by whisper without the extension
            subtitle_name = f"{video_file_path}"
            output_name = f"{tmpdirname}/{subtitle_name}"  # whisper.cpp will add the .vtt
            output_name_with_vtt_ending = f"{output_name}.vtt"
            wav_file = f"{tmpdirname}/{subtitle_name}.wav"

            logger.info(f"Video file path: {video_file_path}")
            logger.info(f"Output name: {output_name}")
            logger.info(f"WAV file: {wav_file}")

            # Build ffmpeg command as list to avoid shell injection and handle spaces
            ffmpeg_cmd = [
                settings.FFMPEG_COMMAND,
                "-threads",
                "1",
                "-i",
                media.media_file.path,
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                wav_file,
            ]
            logger.info(f"Running ffmpeg command: {' '.join(ffmpeg_cmd)}")

            with start_span(
                "media.whisper.ffmpeg_extract",
                {
                    "media.type": media.media_type,
                    "cinematacms.media_ref": media_reference(media.friendly_token),
                },
            ):
                try:
                    ret = subprocess.run(ffmpeg_cmd, capture_output=True, shell=False)
                    logger.info(f"ffmpeg return code: {ret.returncode}")

                    if ret.returncode != 0:
                        stderr = ret.stderr.decode("utf-8")
                        logger.error(f"ffmpeg error: {stderr}")
                        transcription_request.delete()
                        return False

                    if not os.path.exists(wav_file):
                        logger.error(f"WAV file not created at: {wav_file}")
                        transcription_request.delete()
                        return False

                    logger.info(f"WAV file created successfully: {os.path.getsize(wav_file)} bytes")
                except Exception as e:
                    logger.error(f"Exception running ffmpeg: {str(e)}")
                    transcription_request.delete()
                    return False

            whisper_cmd = get_whisper_command(wav_file, output_name, translate=translate)

            cmd_str = " ".join(whisper_cmd)
            logger.info(f"Running whisper command: {cmd_str}")

            with start_span(
                "media.whisper.transcribe",
                {
                    "media.type": media.media_type,
                    "translate": translate,
                    "cinematacms.media_ref": media_reference(media.friendly_token),
                },
            ):
                try:
                    ret = subprocess.run(whisper_cmd, capture_output=True)
                    logger.info(f"Whisper return code: {ret.returncode}")

                    stdout = ret.stdout.decode("utf-8")
                    stderr = ret.stderr.decode("utf-8")

                    if stdout:
                        logger.info(f"Whisper stdout: {stdout}")

                    if stderr:
                        logger.error(f"Whisper stderr: {stderr}")

                    if ret.returncode != 0:
                        logger.error(f"Whisper command failed with return code {ret.returncode}")
                        transcription_request.delete()
                        return False

                    if not os.path.exists(output_name_with_vtt_ending):
                        logger.error(f"Output VTT file not created at: {output_name_with_vtt_ending}")
                        transcription_request.delete()
                        return False

                    logger.info(f"VTT file created successfully: {os.path.getsize(output_name_with_vtt_ending)} bytes")
                except Exception as e:
                    logger.error(f"Exception running whisper: {str(e)}")
                    transcription_request.delete()
                    return False

            # Create the subtitle entry in the database. The row and the event that tells the owner commit together.
            subtitle = None
            try:
                with transaction.atomic():
                    subtitle = Subtitle.objects.create(media=media, user=media.user, language=language)

                    with open(output_name_with_vtt_ending, "rb") as f:
                        subtitle.subtitle_file.save(subtitle_name, File(f))

                    if notify:
                        emit(
                            "subtitle.generated",
                            actor=None,
                            payload={"subtitle_id": subtitle.pk, "media_id": media.pk, "translated": bool(translate)},
                        )

                logger.info("Subtitle created and saved to database")

                # Success! Keep the transcription request
                return True
            except Exception as e:
                logger.error(f"Exception saving subtitle: {str(e)}")

                # Clean up orphaned subtitle if it was created
                if subtitle is not None:
                    try:
                        # Delete the subtitle file from storage if it exists
                        if subtitle.subtitle_file:
                            subtitle.subtitle_file.delete(save=False)
                        # Delete the subtitle database record
                        subtitle.delete()
                        logger.info("Cleaned up orphaned subtitle record and file")
                    except Exception as cleanup_error:
                        logger.error(f"Error cleaning up subtitle: {str(cleanup_error)}")

                transcription_request.delete()
                return False
    except Exception as e:
        # Catch any unexpected errors in the entire pipeline
        logger.error(f"Unexpected error in transcription pipeline: {str(e)}")
        transcription_request.delete()
        return False
