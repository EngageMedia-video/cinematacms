"""The image a profile link shows when it is shared on social platforms (#849).

The card follows the Figma "OG CARDS" frame (420x221), drawn at 1200x630. The ripple, logo and
icons in ``share_card_assets/`` were rasterized from that frame at this size.
"""

import hashlib
import io
import logging
import math
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from files import helpers
from files.models import CommunityImpact, Media

logger = logging.getLogger(__name__)

WIDTH, HEIGHT = 1200, 630
SCALE = WIDTH / 420
CARD_DIR = "profile_cards"
# The generic image the other public pages share.
FALLBACK_IMAGE = "userlogos/cinemata_share_banner-01.png"
# Bump when the drawing changes, so every card gets a new address and platforms fetch it again.
DESIGN_VERSION = "1"
ASSETS = Path(__file__).resolve().parent / "share_card_assets"
INTER_CSS = Path(settings.BASE_DIR) / "static" / "lib" / "Inter" / "inter.css"

NAME_COLOR = "#d3ffef"
HANDLE_COLOR = "#f6a474"
DETAIL_COLOR = "#f0fdf4"
# Figma gives the card gradient as 10.49deg; the other presets reuse that angle on the card.
GRADIENT_ANGLE = 10.49


@dataclass(frozen=True)
class Gradient:
    stops: tuple
    initials_fill: str
    initials_text: str

    def css(self):
        stops = ", ".join(f"{color} {position * 100:g}%" for position, color in self.stops)
        return f"linear-gradient({GRADIENT_ANGLE}deg, {stops})"


GRADIENTS = {
    "teal": Gradient(((0.0235, "#28979b"), (0.9971, "#1a3f61")), "#d3ffef", "#1a3f61"),
    "blue": Gradient(((0.007, "#1a3f61"), (1.0, "#026690")), "#d3ffef", "#1a3f61"),
    # Figma lists a #1a3f61 stop at 8.95% that its own render does not show, so it is left out.
    "sunset": Gradient(((0.0894, "#0f1a25"), (0.4883, "#026690"), (0.967, "#ed7c30")), "#f6a474", "#1a3f61"),
}
DEFAULT_GRADIENT = "teal"
LISTED = {"state": "public", "is_reviewed": True, "encoding_status": "success"}


@dataclass(frozen=True)
class ShareImage:
    url: str
    width: int | None = None
    height: int | None = None


class UnsupportedText(ValueError):
    """The bundled Inter fonts cannot draw the text."""


def profile_share_image(user):
    """Return the image a shared link to ``user``'s profile previews, drawing the card if needed."""
    fallback = ShareImage(helpers.url_from_path(FALLBACK_IMAGE))
    if not user.is_active:
        return fallback
    try:
        relative_path = _card_path(user, ProfileCard.for_user(user))
        if not (Path(settings.MEDIA_ROOT) / relative_path).exists():
            relative_path = _draw_current_card(user)
    except UnsupportedText:
        return fallback
    except (OSError, ValueError, UnidentifiedImageError) as error:
        logger.warning("Profile share card could not be drawn: %s", type(error).__name__)
        return fallback
    if relative_path is None:
        return fallback
    return ShareImage(helpers.url_from_path(relative_path), WIDTH, HEIGHT)


def _card_path(user, card):
    return f"{CARD_DIR}/{user.pk}-{card.digest()}.jpg"


def _draw_current_card(user):
    """Draw the card for the member as they are now, and remove their older cards.

    The member's row stays locked meanwhile. A request that read the member before a change would
    otherwise draw the old card and remove the new one, whose address another request returned.
    """
    with transaction.atomic():
        member = type(user).objects.select_for_update().get(pk=user.pk)
        if not member.is_active:
            return None
        card = ProfileCard.for_user(member)
        relative_path = _card_path(member, card)
        path = Path(settings.MEDIA_ROOT) / relative_path
        if not path.exists():
            _save_atomically(card.render(), path)
            _remove_older_cards(member.pk, keep=path)
    return relative_path


@dataclass(frozen=True)
class ProfileCard:
    name: str
    handle: str
    details: tuple
    photo: str | None
    gradient: str

    @classmethod
    def for_user(cls, user):
        name = unicodedata.normalize("NFC", (user.name or user.username).strip()).upper()
        handle = unicodedata.normalize("NFC", f"@{user.username}")
        _text_runs(name)
        _text_runs(handle)
        details = []
        location = (user.location or "").strip() or next((item["title"] for item in user.location_info), "")
        if location and _can_draw(location):
            details.append(("location", location))
        details.append(("calendar", joined_label(user.date_added)))
        # Crawlers are anonymous, so the card counts only the films a visitor can open.
        videos = Media.objects.filter(user=user, **LISTED).count()
        if videos:
            details.append(("video", f"{videos} {'video' if videos == 1 else 'videos'}"))
        # The same entries the Impact tab lists (users.views.UserCommunityImpactList).
        impact = (
            CommunityImpact.objects.filter(
                media__user=user,
                status=CommunityImpact.APPROVED,
                **{f"media__{field}": value for field, value in LISTED.items()},
            )
            .exclude(category__in=(CommunityImpact.CURATED, CommunityImpact.SAVES))
            .count()
        )
        if impact:
            details.append(("impact", f"{impact} {'impact entry' if impact == 1 else 'impact entries'}"))
        return cls(
            name=name,
            handle=handle,
            details=tuple(details),
            photo=_photo_path(user),
            gradient=user_gradient(user),
        )

    def digest(self):
        photo_version = ""
        if self.photo:
            photo_version = f"{self.photo}:{os.path.getmtime(self.photo)}"
        parts = [DESIGN_VERSION, self.name, self.handle, repr(self.details), photo_version, self.gradient]
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]

    def render(self):
        gradient = GRADIENTS[self.gradient]
        card = _linear_gradient(gradient.stops, GRADIENT_ANGLE, (WIDTH, HEIGHT)).convert("RGBA")
        card.alpha_composite(_asset("ripple.png"))
        card.alpha_composite(_asset("logo.png"), (_px(20.3), _px(20.8)))
        draw = ImageDraw.Draw(card)
        self._draw_name_block(draw)
        self._draw_details(card, draw)
        self._draw_avatar(card, gradient)
        return card.convert("RGB")

    def _draw_name_block(self, draw):
        name_size, name_line = _px(24), _px(32)
        handle_size, handle_line = _px(12), _px(16)
        max_width = _px(228)
        tracking = -0.3 * SCALE
        lines = _wrap(self.name, lambda text: _text_width(text, name_size, 600, tracking), max_width, max_lines=2)
        handle = _wrap(self.handle, lambda text: _text_width(text, handle_size, 500), max_width, max_lines=1)[0]
        content_height = len(lines) * name_line + _px(4) + handle_line
        top = _px(55) + (_px(96) - content_height) / 2
        for line in lines:
            _draw_text(draw, (_px(20), top), line, name_size, 600, name_line, NAME_COLOR, tracking=tracking)
            top += name_line
        _draw_text(draw, (_px(20), top + _px(4)), handle, handle_size, 500, handle_line, HANDLE_COLOR)

    def _draw_details(self, card, draw):
        rows = [self.details[index : index + 2] for index in range(0, len(self.details), 2)]
        row_heights = [max([_asset(f"icon-{icon}.png").height for icon, _ in row] + [_px(10)]) for row in rows]
        top = _px(201) - sum(row_heights) - _px(4) * (len(rows) - 1)
        column_width = (_px(209) - _px(4)) / 2
        for row, row_height in zip(rows, row_heights, strict=True):
            for column, (icon_name, label) in enumerate(row):
                left = _px(20) + column * (column_width + _px(4))
                icon = _asset(f"icon-{icon_name}.png")
                card.alpha_composite(icon, (round(left), round(top + (row_height - icon.height) / 2)))
                text_left = left + icon.width + _px(12)
                # As in Figma, a label may run past its grid column; it stops at the next item or the text block edge.
                right = left + column_width - _px(4) if column + 1 < len(row) else _px(20 + 228)
                label = _wrap(label, lambda text: _text_width(text, _px(10), 400), right - text_left, max_lines=1)[0]
                text_top = top + (row_height - _px(10)) / 2
                _draw_text(draw, (text_left, text_top), label, _px(10), 400, _px(10), DETAIL_COLOR)
            top += row_height + _px(4)

    def _draw_avatar(self, card, gradient):
        diameter = _px(110)
        position = (_px(277), _px(38))
        if self.photo:
            with Image.open(self.photo) as source:
                face = _crop_to_square(source.convert("RGB"), diameter)
        else:
            face = Image.new("RGB", (diameter, diameter), gradient.initials_fill)
            draw = ImageDraw.Draw(face)
            initials = _initials(self.name)
            size = round(diameter * 0.36)
            _draw_text(draw, (0, 0), initials, size, 600, diameter, gradient.initials_text, width=diameter)
        card.paste(face, position, _circle_mask(diameter))


def user_gradient(user):
    return user.share_card_gradient if user.share_card_gradient in GRADIENTS else DEFAULT_GRADIENT


def joined_label(date_added, now=None):
    """Match the profile header: whole calendar years, or the month joined in the first year."""
    now, joined = _local_date(now or timezone.now()), _local_date(date_added)
    years = now.year - joined.year
    if (now.month, now.day) < (joined.month, joined.day):
        years -= 1
    if years >= 1:
        return f"Member for {years} {'year' if years == 1 else 'years'}"
    return f"Joined {joined.strftime('%b %Y')}"


def _local_date(moment):
    return timezone.localdate(moment) if timezone.is_aware(moment) else moment.date()


def _photo_path(user):
    # The default logo is a placeholder, so a member who never uploaded a photo shows initials.
    if not user.logo or user.logo.name == type(user)._meta.get_field("logo").default:
        return None
    try:
        path = user.logo.path
    except ValueError:
        return None
    return path if os.path.isfile(path) else None


def _initials(name):
    words = name.split()
    if len(words) == 1:
        return words[0][0]
    return f"{words[0][0]}{words[-1][0]}"


def _px(value):
    return round(value * SCALE)


@cache
def _asset(name):
    with Image.open(ASSETS / name) as image:
        return image.convert("RGBA")


@cache
def _inter_faces():
    faces = []
    for block in re.findall(r"@font-face\s*{(.*?)}", INTER_CSS.read_text(), re.S):
        source = re.search(r"url\(['\"]?\./([^'\")]+)", block).group(1)
        ranges = []
        for start, end in re.findall(r"U\+([0-9A-F]+)(?:-([0-9A-F]+))?", block):
            ranges.append((int(start, 16), int(end or start, 16)))
        faces.append(((INTER_CSS.parent / source).read_bytes(), tuple(ranges)))
    # The CSS lists latin last; try it first, since most names are latin.
    return tuple(sorted(faces, key=lambda face: face[1][0][0] != 0))


def _face_for(character):
    code = ord(character)
    for index, (_, ranges) in enumerate(_inter_faces()):
        if any(start <= code <= end for start, end in ranges):
            return index
    return None


def _can_draw(text):
    return all(_face_for(character) is not None for character in text)


def _text_runs(text):
    runs = []
    for character in text:
        face = _face_for(character)
        if face is None:
            raise UnsupportedText(text)
        if runs and runs[-1][0] == face:
            runs[-1][1] += character
        else:
            runs.append([face, character])
    return runs


def _font(face, size, weight):
    font = ImageFont.truetype(io.BytesIO(_inter_faces()[face][0]), size)
    font.set_variation_by_axes([weight])
    return font


def _text_width(text, size, weight, tracking=0.0):
    runs = _text_runs(text)
    return sum(_font(face, size, weight).getlength(run) for face, run in runs) + tracking * len(text)


def _draw_text(draw, origin, text, size, weight, line_height, color, width=None, tracking=0.0):
    """Draw one line as CSS lays it out: the baseline sits half the leading below the line box top."""
    runs = [(_font(face, size, weight), run) for face, run in _text_runs(text)]
    ascent, descent = runs[0][0].getmetrics()
    left, top = origin
    if width is not None:
        left += (width - _text_width(text, size, weight, tracking)) / 2
    baseline = top + (line_height - ascent - descent) / 2 + ascent
    for font, run in runs:
        if tracking:
            # Pillow has no letter spacing, so each character is placed where the kerned text puts it.
            for index, character in enumerate(run):
                x = left + font.getlength(run[: index + 1]) - font.getlength(character) + index * tracking
                draw.text((x, baseline), character, font=font, fill=color, anchor="ls")
        else:
            draw.text((left, baseline), run, font=font, fill=color, anchor="ls")
        left += font.getlength(run) + tracking * len(run)


def _wrap(text, measure, max_width, max_lines):
    lines, current = [], ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if measure(candidate) <= max_width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = word
        while measure(current) > max_width:
            cut = len(current) - 1
            while cut > 1 and measure(current[:cut]) > max_width:
                cut -= 1
            lines.append(current[:cut])
            current = current[cut:]
    if current:
        lines.append(current)
    if len(lines) <= max_lines:
        return lines
    last = lines[max_lines - 1]
    while last and measure(f"{last}…") > max_width:
        last = last[:-1].rstrip()
    return [*lines[: max_lines - 1], f"{last}…"]


def _color_at(stops, position):
    if position <= stops[0][0]:
        return _rgb(stops[0][1])
    for (start, start_color), (end, end_color) in zip(stops, stops[1:], strict=False):
        if position <= end:
            share = (position - start) / (end - start) if end > start else 1
            return tuple(round(a + (b - a) * share) for a, b in zip(_rgb(start_color), _rgb(end_color), strict=True))
    return _rgb(stops[-1][1])


def _rgb(color):
    return tuple(int(color[index : index + 2], 16) for index in (1, 3, 5))


def _linear_gradient(stops, angle, size):
    """Draw a CSS ``linear-gradient(<angle>deg, ...)`` by rotating a one-pixel strip."""
    width, height = size
    theta = math.radians(angle)
    length = abs(width * math.sin(theta)) + abs(height * math.cos(theta))
    diagonal = math.ceil(math.hypot(width, height)) + 2
    strip = Image.new("RGB", (diagonal, 1))
    strip.putdata([_color_at(stops, (index - diagonal / 2) / length + 0.5) for index in range(diagonal)])
    square = strip.resize((diagonal, diagonal), Image.Resampling.NEAREST)
    rotated = square.rotate(90 - angle, resample=Image.Resampling.BICUBIC)
    left, top = (diagonal - width) // 2, (diagonal - height) // 2
    return rotated.crop((left, top, left + width, top + height))


def _crop_to_square(image, size):
    side = min(image.size)
    left, top = (image.width - side) // 2, (image.height - side) // 2
    return image.crop((left, top, left + side, top + side)).resize((size, size), Image.Resampling.LANCZOS)


def _circle_mask(diameter):
    # Drawn four times larger and reduced, so the edge is smooth.
    large = Image.new("L", (diameter * 4, diameter * 4), 0)
    ImageDraw.Draw(large).ellipse((0, 0, diameter * 4 - 1, diameter * 4 - 1), fill=255)
    return large.resize((diameter, diameter), Image.Resampling.LANCZOS)


def _save_atomically(image, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Crawlers may fetch the card while it is written, so it appears under its name only when complete.
    descriptor, temporary = tempfile.mkstemp(suffix=".jpg", dir=path.parent)
    os.close(descriptor)
    try:
        image.save(temporary, "JPEG", quality=90, subsampling=0, optimize=True)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _remove_older_cards(user_id, keep):
    for older in keep.parent.glob(f"{user_id}-*.jpg"):
        if older != keep:
            older.unlink(missing_ok=True)
