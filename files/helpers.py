# Kudos to Werner Robitza, AVEQ GmbH
import hashlib
import hmac
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
from fractions import Fraction

import filetype
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from cms.request_utils import client_network

logger = logging.getLogger(__name__)

# Text subtitle descriptors in FFmpeg's libavcodec/codec_desc.c. WebM's
# default subtitle encoder accepts text, not bitmap subtitles.
TEXT_SUBTITLE_CODECS = {
    "text",
    "ssa",
    "mov_text",
    "srt",
    "microdvd",
    "eia_608",
    "jacosub",
    "sami",
    "realtext",
    "stl",
    "subviewer1",
    "subviewer",
    "subrip",
    "webvtt",
    "mpl2",
    "vplayer",
    "pjs",
    "ass",
    "hdmv_text_subtitle",
    "ttml",
}

CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"

CRF_ENCODING_NUM_SECONDS = 2  # 0 * 60 # videos with greater duration will get
# CRF encoding and not two-pass
# Encoding individual chunks may yield quality variations if you use a
# too low bitrate, so if you go for the chunk-based variant
# you should use CRF encoding.

MAX_RATE_MULTIPLIER = 1.5
BUF_SIZE_MULTIPLIER = 1.5

# in seconds, anything between 2 and 6 makes sense
KEYFRAME_DISTANCE = 4

# speed presets
# see https://trac.ffmpeg.org/wiki/Encode/H.264
X26x_PRESET = "medium"  # "medium"
X265_PRESET = "medium"
X26x_PRESET_BIG_HEIGHT = "faster"

# VP9_SPEED = 1  # between 0 and 4, lower is slower
VP9_SPEED = 2


VIDEO_CRFS = {
    "h264_baseline": 23,
    "h264": 23,
    "h265": 28,
    "vp9": 32,
}

# video rates for 25 or 60 fps input, for different codecs, in kbps
VIDEO_BITRATES = {
    "h264": {
        25: {
            240: 300,
            360: 500,
            480: 1000,
            720: 2500,
            1080: 4500,
            1440: 9000,
            2160: 18000,
        },
        60: {720: 3500, 1080: 7500, 1440: 18000, 2160: 40000},
    },
    "h265": {
        25: {
            240: 150,
            360: 275,
            480: 500,
            720: 1024,
            1080: 1800,
            1440: 4500,
            2160: 10000,
        },
        60: {720: 1800, 1080: 3000, 1440: 8000, 2160: 18000},
    },
    "vp9": {
        25: {
            240: 150,
            360: 275,
            480: 500,
            720: 1024,
            1080: 1800,
            1440: 4500,
            2160: 10000,
        },
        60: {720: 1800, 1080: 3000, 1440: 8000, 2160: 18000},
    },
}


AUDIO_ENCODERS = {"h264": "aac", "h265": "aac", "vp9": "libopus"}

AUDIO_BITRATES = {"h264": 128, "h265": 128, "vp9": 96}


VIDEO_PROFILES = {"h264": "main", "h265": "main"}


def get_portal_workflow():
    """
    Get the portal workflow setting and ensure it's a valid state.

    If PORTAL_WORKFLOW is set to 'private_verified' (legacy value),
    return 'private' instead to maintain compatibility with MEDIA_STATES choices.
    """
    workflow = settings.PORTAL_WORKFLOW

    # Map legacy 'private_verified' to 'private'
    if workflow == "private_verified":
        return "private"

    return workflow


def get_default_state(user=None):
    """
    Get the default state for a media object based on portal workflow and user.

    Legacy 'private_verified' workflow is mapped to 'private' for regular users
    and 'unlisted' for advanced users to maintain backward compatibility.
    """
    # Possible states given the portal workflow setting
    state = "private"

    if settings.PORTAL_WORKFLOW == "public":
        state = "public"
    elif settings.PORTAL_WORKFLOW == "unlisted":
        state = "unlisted"
    elif settings.PORTAL_WORKFLOW == "private_verified":
        # Legacy workflow: advanced users get 'unlisted', others get 'private'
        state = "unlisted" if is_advanced_user(user) else "private"

    return state


def get_file_name(filename):
    return filename.split("/")[-1]


def get_file_type(filename):
    if not os.path.exists(filename):
        return None
    file_type = None
    kind = filetype.guess(filename)
    if kind is not None:
        if kind.mime.startswith("video"):
            file_type = "video"
        elif kind.mime.startswith("image"):
            file_type = "image"
        elif kind.mime.startswith("audio"):
            file_type = "audio"
        elif "pdf" in kind.mime:
            file_type = "pdf"
    else:
        # TODO: do something for files not supported by filetype lib
        pass
    return file_type


def rm_file(filename):
    """Remove a file and return whether it removed one. A file that is there and cannot be removed is logged."""
    if not os.path.isfile(filename):
        return False
    try:
        os.remove(filename)
    except FileNotFoundError:
        return False
    except OSError:
        logger.exception("file=%s operation=remove_file result=failed", filename)
        return False
    return True


def rm_dir(directory):
    if os.path.isdir(directory):
        # refuse to delete a dir inside project BASE_DIR
        if directory.startswith(settings.BASE_DIR):
            try:
                shutil.rmtree(directory)
                return True
            except FileNotFoundError, PermissionError:
                pass
    return False


def url_from_path(filename):
    # TODO: find a way to preserver http - https ...
    # Accepts MEDIA_ROOT-relative names (the storage convention) and absolute
    # paths; absolute prefixes are stripped even when the stored value and the
    # current MEDIA_ROOT disagree about a trailing slash. Foreign-root
    # absolutes fall back to the last "/hls/" marker, mirroring migration
    # 0034's _to_relative, so a row that escaped the backfill can never leak
    # the server filesystem path into a URL (#789).
    name = str(filename or "")
    media_root = settings.MEDIA_ROOT.rstrip("/")
    if name.startswith(media_root + "/"):
        name = name[len(media_root) + 1 :]
    elif os.path.isabs(name):
        idx = name.rfind("/hls/")
        if idx != -1:
            name = name[idx + 1 :]
    return f"{settings.MEDIA_URL}{name.lstrip('/')}"


def build_versioned_url(base_url, version):
    """Build a versioned URL with proper query parameter handling"""
    if not base_url:
        return None

    separator = "&" if "?" in base_url else "?"
    return f"{base_url}{separator}v={version}"


def create_temp_file(suffix=None, dir=settings.TEMP_DIRECTORY):
    tf = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=dir)
    return tf.name


def produce_friendly_token(token_len=settings.FRIENDLY_TOKEN_LEN):
    token = ""
    while len(token) != token_len:
        token += CHARS[random.randint(0, len(CHARS) - 1)]
    return token


def clean_friendly_token(token):
    # cleans token
    for char in token:
        if char not in CHARS:
            token.replace(char, "")
    return token


MASKED_IP_PATTERN = r"[0-9a-f]{64}"


def mask_ip(ip_address):
    """Pseudonymize a client's network (IPv4 address or IPv6 /64) with a dedicated HMAC key.

    Existing masks pass through unchanged.
    """
    if not ip_address or re.fullmatch(MASKED_IP_PATTERN, ip_address):
        return ip_address
    key = settings.MEDIA_ACTION_IP_HMAC_KEY
    if not key:
        raise ImproperlyConfigured("MEDIA_ACTION_IP_HMAC_KEY is required when masking action IPs")
    try:
        network = client_network(ip_address)
    except ValueError:
        raise ValueError("remote_ip must be an IPv4 or IPv6 address or an existing mask") from None
    return hmac.new(key.encode("utf-8"), network.encode("utf-8"), hashlib.sha256).hexdigest()


def run_command(cmd, cwd=None):
    """
    Run a command directly
    """
    if isinstance(cmd, str):
        cmd = cmd.split()
    ret = {}
    if cwd:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
    else:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stdout, stderr = process.communicate()
    # TODO: catch unicodedecodeerrors here...
    if process.returncode == 0:
        try:
            ret["out"] = stdout.decode("utf-8")
        except:
            ret["out"] = ""
        try:
            ret["error"] = stderr.decode("utf-8")
        except:
            ret["error"] = ""
    else:
        try:
            ret["error"] = stderr.decode("utf-8")
        except:
            ret["error"] = ""
    ret["returncode"] = process.returncode
    return ret


def media_file_info(input_file):
    """
    Get the info about an input file, as determined by ffprobe

    Returns a dict, with the keys:
    - `filename`: Filename
    - `file_size`: Size of the file in bytes
    - `video_duration`: Duration of the video in `s.msec`
    - `video_frame_rate`: Framerate in Hz
    - `video_bitrate`: Bitrate of the video stream in kBit/s
    - `video_width`: Width in pixels
    - `video_height`: Height in pixels
    - `video_codec`: Video codec
    - `audio_duration`: Duration of the audio in `s.msec`
    - `audio_sample_rate`: Audio sample rate in Hz
    - `audio_codec`: Audio codec name (`aac`)
    - `audio_bitrate`: Bitrate of the video stream in kBit/s

    Also returns the selected video, audio, and text subtitle info from ffprobe. Encoding
    maps these streams explicitly. Incomplete stream metadata returns `fail`
    and a bounded `error` reason, and logs that reason without the filename.
    """
    ret = {}

    if not os.path.isfile(input_file):
        ret["fail"] = True
        return ret

    video_info = {}
    video_streams = []
    audio_info = {}
    subtitle_info = {}
    cmd = ["stat", "-c", "%s", input_file]

    stdout = run_command(cmd).get("out")
    file_size = int(stdout.strip()) if stdout else 800000
    # ret['fail'] = True
    # return ret
    # MAC os issue...

    cmd = ["md5sum", input_file]
    stdout = run_command(cmd).get("out")
    md5sum = stdout.split()[0] if stdout else ""

    cmd = [
        settings.FFPROBE_COMMAND,
        "-loglevel",
        "error",
        "-show_streams",
        "-show_entries",
        "format=format_name",
        "-of",
        "json",
        input_file,
    ]
    stdout = run_command(cmd).get("out")
    try:
        info = json.loads(stdout)
    except TypeError:
        ret["fail"] = True
        return ret

    has_video = False
    has_audio = False
    for stream_info in info["streams"]:
        if stream_info.get("codec_type") == "video":
            if not stream_info.get("disposition", {}).get("attached_pic"):
                video_streams.append(stream_info)
                has_video = True
            if info.get("format") and info["format"].get("format_name", "") in [
                "tty",
                "image2",
                "image2pipe",
                "bin",
                "png_pipe",
                "gif",
            ]:
                ret["fail"] = True
                return ret
        elif stream_info.get("codec_type") == "audio":
            if not audio_info and all(stream_info.get(key) for key in ("codec_name", "sample_rate", "channels")):
                audio_info = stream_info
            has_audio = True
        elif stream_info.get("codec_type") == "subtitle":
            if not subtitle_info and stream_info.get("codec_name") in TEXT_SUBTITLE_CODECS:
                subtitle_info = stream_info

    video_info = max(
        video_streams,
        key=lambda stream: (
            (stream.get("width") or 0) * (stream.get("height") or 0),
            -stream.get("index", 0),
        ),
        default={},
    )

    if has_audio and not audio_info:
        logger.warning("Media inspection failed: incomplete_audio_metadata")
        return {"fail": True, "error": "incomplete_audio_metadata"}

    if has_video and not all(video_info.get(key) for key in ("codec_name", "width", "height", "r_frame_rate")):
        logger.warning("Media inspection failed: incomplete_video_metadata")
        return {"fail": True, "error": "incomplete_video_metadata"}

    if has_video:
        try:
            video_frame_rate = float(Fraction(video_info["r_frame_rate"]))
        except TypeError, ValueError, ZeroDivisionError, OverflowError:
            video_frame_rate = 0
        if video_frame_rate <= 0:
            logger.warning("Media inspection failed: incomplete_video_metadata")
            return {"fail": True, "error": "incomplete_video_metadata"}

    if not has_video:
        ret["is_video"] = False
        ret["is_audio"] = has_audio
        ret["audio_info"] = audio_info
        return ret

    if "duration" in video_info:
        video_duration = float(video_info["duration"])
    elif "tags" in video_info and "DURATION" in video_info["tags"]:
        duration_str = video_info["tags"]["DURATION"]
        try:
            hms, msec = duration_str.split(".")
        except ValueError:
            hms, msec = duration_str.split(",")

        total_dur = sum(int(x) * 60**i for i, x in enumerate(reversed(hms.split(":"))))
        video_duration = total_dur + float("0." + msec)
    else:
        # fallback to format, eg for webm
        cmd = [
            settings.FFPROBE_COMMAND,
            "-loglevel",
            "error",
            "-show_format",
            "-of",
            "json",
            input_file,
        ]
        stdout = run_command(cmd).get("out")
        format_info = json.loads(stdout)["format"]
        try:
            video_duration = float(format_info["duration"])
        except KeyError:
            ret["fail"] = True
            return ret

    if "bit_rate" in video_info:
        video_bitrate = round(float(video_info["bit_rate"]) / 1024.0, 2)
    else:
        cmd = [
            settings.FFPROBE_COMMAND,
            "-loglevel",
            "error",
            "-select_streams",
            str(video_info["index"]) if "index" in video_info else "v:0",
            "-show_entries",
            "packet=size",
            "-of",
            "compact=p=0:nk=1",
            input_file,
        ]
        stdout = run_command(cmd).get("out")
        stream_size = sum([int(l) for l in stdout.split("\n") if l != ""])
        video_bitrate = round((stream_size * 8 / 1024.0) / video_duration, 2)

    ret = {
        "filename": input_file,
        "file_size": file_size,
        "video_duration": video_duration,
        "video_frame_rate": video_frame_rate,
        "video_bitrate": video_bitrate,
        "video_width": video_info["width"],
        "video_height": video_info["height"],
        "video_codec": video_info["codec_name"],
        "has_video": has_video,
        "has_audio": has_audio,
    }

    if has_audio:
        audio_duration = 1
        if "duration" in audio_info:
            audio_duration = float(audio_info["duration"])
        elif "tags" in audio_info and "DURATION" in audio_info["tags"]:
            duration_str = audio_info["tags"]["DURATION"]
            try:
                hms, msec = duration_str.split(".")
            except ValueError:
                hms, msec = duration_str.split(",")
            total_dur = sum(int(x) * 60**i for i, x in enumerate(reversed(hms.split(":"))))
            audio_duration = total_dur + float("0." + msec)
        else:
            # fallback to format, eg for webm
            cmd = [
                settings.FFPROBE_COMMAND,
                "-loglevel",
                "error",
                "-show_format",
                "-of",
                "json",
                input_file,
            ]
            stdout = run_command(cmd).get("out")
            format_info = json.loads(stdout)["format"]
            audio_duration = float(format_info["duration"])

        if "bit_rate" in audio_info:
            audio_bitrate = round(float(audio_info["bit_rate"]) / 1024.0, 2)
        else:
            # fall back to calculating from accumulated frame duration
            cmd = [
                settings.FFPROBE_COMMAND,
                "-loglevel",
                "error",
                "-select_streams",
                str(audio_info["index"]) if "index" in audio_info else "a:0",
                "-show_entries",
                "packet=size",
                "-of",
                "compact=p=0:nk=1",
                input_file,
            ]
            stdout = run_command(cmd).get("out")
            # Parse packet sizes from ffprobe compact format
            # Note: compact format adds trailing pipe separator (|) by default
            # even with nk=1 (no key), so we need to strip it
            # Example output: "3|" or "1024|"
            packet_sizes = []
            for line in stdout.split("\n"):
                if line:
                    # Remove trailing pipe separator (compact format default)
                    line = line.rstrip("|")
                    try:
                        packet_sizes.append(int(line))
                    except ValueError:
                        # Skip non-numeric lines (empty, headers, errors)
                        continue
            stream_size = sum(packet_sizes)
            audio_bitrate = round((stream_size * 8 / 1024.0) / audio_duration, 2)

        ret.update(
            {
                "audio_duration": audio_duration,
                "audio_sample_rate": audio_info["sample_rate"],
                "audio_codec": audio_info["codec_name"],
                "audio_bitrate": audio_bitrate,
                "audio_channels": audio_info["channels"],
            }
        )

    ret["video_info"] = video_info
    ret["audio_info"] = audio_info
    ret["subtitle_info"] = subtitle_info
    ret["is_video"] = True
    ret["md5sum"] = md5sum
    return ret


def calculate_seconds(output_str):
    # Handle both string and bytes input from FFmpeg
    if isinstance(output_str, bytes):
        output_str = output_str.decode("utf-8", errors="ignore")
    elif not isinstance(output_str, str):
        return None

    # Use regex to find time=HH:MM:SS.ms format
    match = re.search(r"time=(\d{2}):(\d{2}):(\d{2})\.(\d+)", output_str)
    if match:
        hours, minutes, seconds, _ = map(int, match.groups())
        return hours * 3600 + minutes * 60 + seconds

    # Fallback for formats without milliseconds
    match = re.search(r"time=(\d{2}):(\d{2}):(\d{2})", output_str)
    if match:
        hours, minutes, seconds = map(int, match.groups())
        return hours * 3600 + minutes * 60 + seconds

    return None


def show_file_size(size):
    if size:
        size = size / 1000000
        size = round(size, 1)
        size = f"{str(size)}MB"
    return size


def get_whisper_command(wav_file, output_name, translate=False):
    """Build the whisper.cpp transcription command.

    Arguments:
        wav_file {str} -- 16 kHz mono WAV to transcribe
        output_name {str} -- output path without the .vtt suffix
        translate {bool} -- translate the result to English
    """
    cmd = [
        settings.WHISPER_CPP_COMMAND,
        "-m",
        settings.WHISPER_CPP_MODEL,
        # whisper-cli opens 4 threads unless told otherwise.
        "-t",
        str(settings.WHISPER_CPP_THREADS),
        # NOTE: any configurations for running the whisper transcription task
        # should be added/removed here!
        "--entropy-thold",
        "2.8",
        "--max-context",
        "0",
        "--language",
        "auto",
        "-f",
        wav_file,
    ]

    if translate:
        cmd.append("--translate")

    cmd.extend(["--output-vtt", "--output-file", output_name])
    return cmd


def get_base_ffmpeg_command(
    input_file,
    output_file,
    has_audio,
    codec,
    encoder,
    audio_encoder,
    target_fps,
    target_height,
    target_rate,
    target_rate_audio,
    pass_file,
    pass_number,
    enc_type,
    chunk,
    stream_maps=(),
):
    """Get the base command for a specific codec, height/rate, and pass

    Arguments:
        input_file {str} -- input file name
        output_file {str} -- output file name
        has_audio {bool} -- does the input have audio?
        codec {str} -- video codec
        encoder {str} -- video encoder
        audio_encoder {str} -- audio encoder
        target_fps {int} -- target FPS
        target_height {int} -- height
        target_rate {int} -- target bitrate in kbps
        target_rate_audio {int} -- audio target bitrate
        pass_file {str} -- path to temp pass file
        pass_number {int} -- number of passes
        enc_type {str} -- encoding type (twopass or crf)
        stream_maps {sequence} -- explicit input stream mapping arguments
    """

    target_fps = int(target_fps)
    # avoid Frame rate very high for a muxer not efficiently supporting it.
    if target_fps > 90:
        target_fps = 90

    encoder_threads = str(settings.FFMPEG_ENCODER_THREADS)

    base_cmd = [
        settings.FFMPEG_COMMAND,
        "-y",
        # FFmpegBackend.encode finds the error lines by their level tag.
        "-loglevel",
        "level+info",
        # Before -i this bounds the decoder only. The encoder ignores it and
        # opens one thread per core, so it needs its own limit after the input.
        "-threads",
        "1",
        "-i",
        input_file,
        "-threads",
        encoder_threads,
        "-c:v",
        encoder,
        "-filter:v",
        "scale=-2:" + str(target_height) + ",fps=fps=" + str(target_fps),
        # always convert to 4:2:0 -- FIXME: this could be also 4:2:2
        # but compatibility will suffer
        "-pix_fmt",
        "yuv420p",
    ]

    base_cmd.extend(stream_maps)

    if enc_type == "twopass":
        base_cmd.extend(["-b:v", str(target_rate) + "k"])
    elif enc_type == "crf":
        base_cmd.extend(["-crf", str(VIDEO_CRFS[codec])])
        if encoder == "libvpx-vp9":
            base_cmd.extend(["-b:v", str(target_rate) + "k"])

    if has_audio:
        base_cmd.extend(
            [
                "-c:a",
                audio_encoder,
                "-b:a",
                str(target_rate_audio) + "k",
                # stereo audio only, see https://trac.ffmpeg.org/ticket/5718
                "-ac",
                "2",
            ]
        )

    # get keyframe distance in frames
    keyframe_distance = int(target_fps * KEYFRAME_DISTANCE)

    # start building the command
    cmd = base_cmd[:]

    # preset settings
    if encoder == "libvpx-vp9":
        speed = 4 if pass_number == 1 else VP9_SPEED
    elif encoder in ["libx264"]:
        preset = X26x_PRESET
    elif encoder in ["libx265"]:
        preset = X265_PRESET
    if target_height >= 720:
        preset = X26x_PRESET_BIG_HEIGHT

    if encoder == "libx264":
        level = "4.2" if target_height <= 1080 else "5.2"

        x264_params = [
            "keyint=" + str(keyframe_distance * 2),
            "keyint_min=" + str(keyframe_distance),
        ]

        cmd.extend(
            [
                "-maxrate",
                str(int(int(target_rate) * MAX_RATE_MULTIPLIER)) + "k",
                "-bufsize",
                str(int(int(target_rate) * BUF_SIZE_MULTIPLIER)) + "k",
                "-force_key_frames",
                "expr:gte(t,n_forced*" + str(KEYFRAME_DISTANCE) + ")",
                "-x264-params",
                ":".join(x264_params),
                "-preset",
                preset,
                "-profile:v",
                VIDEO_PROFILES[codec],
                "-level",
                level,
            ]
        )

        if enc_type == "twopass":
            cmd.extend(["-passlogfile", pass_file, "-pass", pass_number])

    elif encoder == "libx265":
        x265_params = [
            # ffmpeg's -threads reaches x265 as frame threads only; its worker
            # pool is sized separately and defaults to one thread per core.
            # The two add, so h265 runs somewhat above the budget h264 keeps to.
            "pools=" + encoder_threads,
            "vbv-maxrate=" + str(int(int(target_rate) * MAX_RATE_MULTIPLIER)),
            "vbv-bufsize=" + str(int(int(target_rate) * BUF_SIZE_MULTIPLIER)),
            "keyint=" + str(keyframe_distance * 2),
            "keyint_min=" + str(keyframe_distance),
        ]

        if enc_type == "twopass":
            x265_params.extend(["stats=" + str(pass_file), "pass=" + str(pass_number)])

        cmd.extend(
            [
                "-force_key_frames",
                "expr:gte(t,n_forced*" + str(KEYFRAME_DISTANCE) + ")",
                "-x265-params",
                ":".join(x265_params),
                "-preset",
                preset,
                "-profile:v",
                VIDEO_PROFILES[codec],
            ]
        )
    elif encoder == "libvpx-vp9":
        cmd.extend(
            [
                "-g",
                str(keyframe_distance),
                "-keyint_min",
                str(keyframe_distance),
                "-maxrate",
                str(int(int(target_rate) * MAX_RATE_MULTIPLIER)) + "k",
                "-bufsize",
                str(int(int(target_rate) * BUF_SIZE_MULTIPLIER)) + "k",
                "-speed",
                speed,
                #            '-deadline', 'realtime',
            ]
        )

        if enc_type == "twopass":
            cmd.extend(["-passlogfile", pass_file, "-pass", pass_number])

    cmd.extend(
        [
            "-strict",
            "-2",
        ]
    )

    # end of the command
    if pass_number == 1:
        cmd.extend(["-an", "-f", "null", "/dev/null"])
    elif pass_number == 2:
        if output_file.endswith("mp4") and chunk:
            cmd.extend(["-movflags", "+faststart"])
        cmd.extend([output_file])

    return cmd


def get_media_stream_maps(media_info, *, chunk=False, include_audio=True, include_subtitles=True):
    """Map inspected streams, or retain automatic selection for legacy metadata.

    Segmentation writes the selected video, audio, and text subtitle streams,
    so chunk stream indices differ from the original file. The first encoding
    pass intentionally excludes audio and subtitles.
    """
    video_index = media_info.get("video_info", {}).get("index")
    if video_index is None:
        return []
    maps = ["-map", "0:v:0" if chunk else f"0:{video_index}"]
    if include_audio and media_info.get("has_audio"):
        audio_index = media_info.get("audio_info", {}).get("index")
        maps.extend(["-map", "0:a:0" if chunk or audio_index is None else f"0:{audio_index}"])
    subtitle_index = media_info.get("subtitle_info", {}).get("index")
    if include_subtitles and subtitle_index is not None:
        maps.extend(["-map", "0:s:0" if chunk else f"0:{subtitle_index}"])
    return maps


def produce_ffmpeg_commands(media_file, media_info, resolution, codec, output_filename, pass_file, chunk=False):
    try:
        media_info = json.loads(media_info)
    except:
        media_info = {}

    if codec == "h264":
        encoder = "libx264"
    elif codec in ["h265", "hevc"]:
        encoder = "libx265"
    elif codec == "vp9":
        encoder = "libvpx-vp9"
    else:
        return False

    src_framerate = media_info.get("video_frame_rate", 30)
    if src_framerate <= 30:
        target_rate = VIDEO_BITRATES[codec][25].get(resolution)
    else:
        target_rate = VIDEO_BITRATES[codec][60].get(resolution)
    if not target_rate:  # INVESTIGATE MORE!
        target_rate = VIDEO_BITRATES[codec][25].get(resolution)
    if not target_rate:
        return False

    if media_info.get("video_height") < resolution:
        if resolution not in [240, 360]:  # always get these two
            return False

    #    if codec == "h264_baseline":
    #        target_fps = 25
    #    else:

    # adjust the target frame rate if the input is fractional
    target_fps = src_framerate if isinstance(src_framerate, int) else math.ceil(src_framerate)

    enc_type = "crf" if media_info.get("video_duration") > CRF_ENCODING_NUM_SECONDS else "twopass"

    if enc_type == "twopass":
        passes = [1, 2]
    elif enc_type == "crf":
        passes = [2]

    cmds = []
    for pass_number in passes:
        cmds.append(
            get_base_ffmpeg_command(
                media_file,
                output_file=output_filename,
                has_audio=media_info.get("has_audio"),
                codec=codec,
                encoder=encoder,
                audio_encoder=AUDIO_ENCODERS[codec],
                target_fps=target_fps,
                target_height=resolution,
                target_rate=target_rate,
                target_rate_audio=AUDIO_BITRATES[codec],
                pass_file=pass_file,
                pass_number=pass_number,
                enc_type=enc_type,
                chunk=chunk,
                stream_maps=get_media_stream_maps(
                    media_info,
                    chunk=chunk,
                    include_audio=pass_number != 1,
                    include_subtitles=pass_number != 1 and output_filename.endswith(".webm"),
                ),
            )
        )
    return cmds


def clean_query(query):
    """
        This is used to clear text in order to comply with SearchQuery
        known exception cases
    :param query: str - the query text that we want to clean
    :return:
    """
    if not query:
        return ""

    chars = ["^", "{", "}", "&", "|", "<", ">", '"', ")", "(", "!", ":", ";", "'", "#", "\\"]
    for char in chars:
        query = query.replace(char, "")
    return query.lower()


def is_advanced_user(user):
    """
    Check if user has advanced playlist privileges.
    Advanced users: Trusted Users, Curators, Editors, Managers, Superusers
    """
    if not user.is_authenticated:
        return False

    from .methods import is_curator, is_mediacms_editor, is_mediacms_manager

    # Check if user is superuser
    if user.is_superuser:
        return True

    # Check if user is editor or manager or curator
    if is_mediacms_editor(user) or is_mediacms_manager(user) or is_curator(user):
        return True

    # Check if user is trusted user (advancedUser attribute)
    try:
        if hasattr(user, "advancedUser") and user.advancedUser:
            return True
    except:
        pass

    return False


def can_user_see_video_in_playlist(user, media):
    """
    Check if user can see a video thumbnail/metadata in a playlist.
    This is different from video playback access.
    """
    if not media:
        return False

    # Public videos - everyone can see
    if media.state == "public":
        return True

    # Private videos - excluded from all playlists
    if media.state == "private":
        return False

    # Unlisted and Restricted videos - authenticated users can see thumbnails
    if media.state in ["unlisted", "restricted"]:
        return user.is_authenticated

    return False


def get_allowed_video_extensions():
    """
    Returns a list of allowed video file extensions based on ALLOWED_MEDIA_UPLOAD_TYPES setting.

    Returns:
        list: List of allowed video extensions (e.g., ['mp4', 'avi', 'mkv', ...])
              Empty list if 'video' is not in ALLOWED_MEDIA_UPLOAD_TYPES.
    """
    if "video" not in settings.ALLOWED_MEDIA_UPLOAD_TYPES:
        return []

    return [
        "mp4",
        "avi",
        "mkv",
        "mov",
        "wmv",
        "flv",
        "webm",
        "m4v",
        "3gp",
        "ogv",
        "asf",
        "rm",
        "rmvb",
        "vob",
        "mpg",
        "mpeg",
        "mp2",
        "mpe",
        "mpv",
        "m2v",
        "m4p",
        "f4v",
        "ts",
    ]


def cleanup_temp_upload_files(temp_file_path, upload_file_path, media_friendly_token, logger):
    """
    Safely clean up temporary upload files with directory traversal protection.

    Args:
        temp_file_path (str): Path to the temporary file
        upload_file_path (str): Path to the upload directory
        media_friendly_token (str): Media token for logging
        logger: Logger instance for error reporting

    This function:
    - Resolves MEDIA_ROOT and validates all paths are within it
    - Protects against directory traversal attacks
    - Wraps all removals in try/except with warning logs
    - Never raises exceptions (always safe to call in finally blocks)
    """
    from pathlib import Path

    try:
        # Resolve MEDIA_ROOT for path containment checks
        media_root = Path(settings.MEDIA_ROOT).resolve()

        # Clean up temp_file_path with directory traversal protection
        if temp_file_path and os.path.exists(temp_file_path):
            try:
                temp_file_resolved = Path(temp_file_path).resolve()

                # Verify temp_file_path is within MEDIA_ROOT
                try:
                    is_safe = temp_file_resolved.is_relative_to(media_root)
                except AttributeError:
                    # Fallback for Python < 3.9
                    try:
                        is_safe = os.path.commonpath([media_root, temp_file_resolved]) == str(media_root)
                    except ValueError:
                        is_safe = False

                if is_safe:
                    rm_file(temp_file_path)
                else:
                    logger.warning(
                        f"Attempted directory traversal: temp_file_path {temp_file_resolved} is outside MEDIA_ROOT "
                        f"for media {media_friendly_token}",
                        exc_info=True,
                    )
            except Exception as e:
                logger.warning(
                    f"Failed to remove temp_file_path {temp_file_path} for media {media_friendly_token}: {e}",
                    exc_info=True,
                )

        # Clean up upload_file_path with directory traversal protection
        if upload_file_path and os.path.exists(upload_file_path):
            try:
                upload_file_resolved = Path(upload_file_path).resolve()

                # Verify upload_file_path is within MEDIA_ROOT
                try:
                    is_safe = upload_file_resolved.is_relative_to(media_root)
                except AttributeError:
                    # Fallback for Python < 3.9
                    try:
                        is_safe = os.path.commonpath([media_root, upload_file_resolved]) == str(media_root)
                    except ValueError:
                        is_safe = False

                if is_safe:
                    shutil.rmtree(upload_file_path)
                else:
                    logger.warning(
                        f"Attempted directory traversal: upload_file_path {upload_file_resolved} is outside MEDIA_ROOT "
                        f"for media {media_friendly_token}",
                        exc_info=True,
                    )
            except Exception as e:
                logger.warning(
                    f"Failed to remove upload_file_path {upload_file_path} for media {media_friendly_token}: {e}",
                    exc_info=True,
                )
    except Exception as e:
        # Catch-all to ensure this function never raises
        logger.warning(
            f"Unexpected error during temp file cleanup for media {media_friendly_token}: {e}", exc_info=True
        )


def can_view_all_user_media(requesting_user, profile_user):
    """
    Check if requesting_user can view ALL media (including private, unlisted, and restricted)
    from profile_user's profile page.

    Returns True if:
    - Requesting user is the profile owner
    - Requesting user is a Manager
    - Requesting user is a Superuser
    - Requesting user is a Curator

    Returns False otherwise (including for Editors)

    Args:
        requesting_user: User making the request
        profile_user: User whose profile is being viewed

    Returns:
        bool: True if user can view all media, False otherwise
    """
    from .methods import is_curator, is_mediacms_manager

    if not requesting_user.is_authenticated:
        return False

    # Owner can always see their own content
    if requesting_user == profile_user:
        return True

    # Superusers can see all content
    if requesting_user.is_superuser:
        return True

    # Managers can see all content (but NOT editors)
    if is_mediacms_manager(requesting_user):
        return True

    # Curators can see all content
    return bool(is_curator(requesting_user))


def _composite_grid_layout(video_count):
    """Pick a grid layout (rows, cols) for a given playlist size.

    Returns None if the playlist has fewer than 4 videos — callers should
    fall back to the single-video thumbnail in that case.
    """
    if video_count >= 12:
        return (3, 4)  # 12 tiles
    if video_count >= 8:
        return (2, 4)  # 8 tiles
    if video_count >= 6:
        return (2, 3)  # 6 tiles
    if video_count >= 4:
        return (2, 2)  # 4 tiles
    return None


def generate_composite_thumbnail(playlist):
    """Generate a composite thumbnail from playlist video thumbnails.

    Creates a 1280x720 JPEG (16:9) grid image from the first N media
    thumbnails in the playlist. Grid size depends on playlist length:
        4-5 videos  -> 2x2 grid (4 tiles)
        6-7 videos  -> 2x3 grid (6 tiles)
        8-11 videos -> 2x4 grid (8 tiles)
        12+ videos  -> 3x4 grid (12 tiles)
        <4 videos   -> None (caller falls back to single-video thumbnail)

    Saved to composite_thumbnails/{friendly_token}.jpg under MEDIA_ROOT
    using an atomic temp-file + rename to prevent partial reads under
    concurrent generation.

    Returns the relative path from MEDIA_ROOT, or None on failure or
    when the playlist has fewer than 4 videos.
    """
    from PIL import Image, UnidentifiedImageError

    if not playlist.friendly_token:
        return None

    canvas_width = 1280
    canvas_height = 720

    # Walk the full playlist in order and collect all public media thumbnails
    # that actually exist on disk. Items whose media is missing an image or
    # is non-public are skipped.
    #
    # Only include public media. The composite is served as the Open Graph
    # image for the public playlist URL (see `PUBLIC_MEDIA_PATHS` in
    # files/secure_media_views.py) and is fetched by unauthenticated social
    # media crawlers, so it must not leak posters from private, unlisted, or
    # restricted videos. This matches the anonymous-viewer filter used by
    # PlaylistDetail.get() in files/views.py (`media__state="public"`).
    #
    # Prefer posters (width=1280/720) over thumbnails (width=344) so composite
    # tiles render at full quality instead of being upscaled from the small
    # thumbnail crop.
    #
    # We collect up to 12 paths (the maximum grid needs 3×4 = 12 tiles),
    # then pick the grid layout from the number of usable thumbnails we
    # actually found — NOT from playlist.media_count, which includes
    # non-public items and would over-estimate the grid for mixed-visibility
    # playlists.
    max_tiles = 12  # 3×4 is the largest grid
    public_playlist_media = playlist.playlistmedia_set.filter(media__state="public").select_related("media")
    thumb_paths = []
    for pm in public_playlist_media.iterator():
        media = pm.media
        field = media.uploaded_poster or media.poster or media.uploaded_thumbnail or media.thumbnail
        if field and field.name:
            full_path = os.path.join(settings.MEDIA_ROOT, field.name)
            if os.path.exists(full_path):
                thumb_paths.append(full_path)
                if len(thumb_paths) >= max_tiles:
                    break

    # Pick the grid layout from how many usable public thumbnails we found.
    layout = _composite_grid_layout(len(thumb_paths))
    if layout is None:
        return None

    rows, cols = layout
    tiles_needed = rows * cols

    canvas = Image.new("RGB", (canvas_width, canvas_height), (26, 26, 26))
    cell_w = canvas_width // cols
    cell_h = canvas_height // rows

    try:
        for idx, path in enumerate(thumb_paths[:tiles_needed]):
            row = idx // cols
            col = idx % cols
            img = Image.open(path)
            img = _crop_to_fill(img, cell_w, cell_h)
            canvas.paste(img, (col * cell_w, row * cell_h))

        output_dir = os.path.join(settings.MEDIA_ROOT, "composite_thumbnails")
        os.makedirs(output_dir, exist_ok=True)
        relative_path = f"composite_thumbnails/{playlist.friendly_token}.jpg"
        full_path = os.path.join(settings.MEDIA_ROOT, relative_path)

        # Atomic write: save to a temp file in the same directory,
        # then os.replace() to swap into place. This prevents crawlers
        # from reading a partially-written JPEG under concurrent generation.
        fd, tmp_path = tempfile.mkstemp(suffix=".jpg", dir=output_dir)
        try:
            os.close(fd)
            canvas.save(tmp_path, "JPEG", quality=85)
            os.replace(tmp_path, full_path)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise

        return relative_path
    except (OSError, UnidentifiedImageError, ValueError) as e:
        logger.warning(
            "Composite thumbnail generation failed for playlist %s: %s",
            playlist.friendly_token,
            e,
        )
        return None


def _crop_to_fill(img, target_w, target_h):
    """Resize and center-crop an image to exactly fill target dimensions."""
    from PIL import Image

    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w = int(src_w * scale)
    new_h = int(src_h * scale)
    img = img.resize((new_w, new_h), Image.LANCZOS)

    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return img.crop((left, top, left + target_w, top + target_h))
