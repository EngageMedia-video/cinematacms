"""The image a profile link shows when it is shared on social platforms (#849).

The card follows the Figma "OG CARDS" frame (420x221), drawn at 1200x630. The ripple and icons in
``share_card_assets/`` were rasterized from that frame at this size. The logo is the site's own, the one the topbar
shows (settings.PORTAL_LOGO_DESKTOP).
"""

import bisect
import hashlib
import io
import logging
import math
import os
import re
import struct
import tempfile
import unicodedata
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path

import resvg_py
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.exceptions import SuspiciousFileOperation
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError, features

from files import helpers
from files.models import CommunityImpact, Media, listed_q

logger = logging.getLogger(__name__)

WIDTH, HEIGHT = 1200, 630
SCALE = WIDTH / 420
CARD_DIR = "profile_cards"
# The Figma logo slot is 21 high. A wide logo may reach as far as the name below it, 228 wide.
LOGO_HEIGHT = round(21 * SCALE)
LOGO_MAX_WIDTH = round(228 * SCALE)
# The generic image the other public pages share.
FALLBACK_IMAGE = "userlogos/cinemata_share_banner-01.png"
# Bump when the drawing changes, so every card gets a new address and platforms fetch it again.
DESIGN_VERSION = "2"
ASSETS = Path(__file__).resolve().parent / "share_card_assets"
INTER_CSS = Path(settings.BASE_DIR) / "static" / "lib" / "Inter" / "inter.css"
# Tried in this order for the characters Inter lacks (fonts/README.md). Han, kana and Hangul need no shaping.
FALLBACK_FONTS = (
    ("NotoSansThai.ttf", True),
    ("NotoSansLao.ttf", True),
    ("NotoSansKhmer.ttf", True),
    ("NotoSansMyanmar.ttf", True),
    ("NotoSansDevanagari.ttf", True),
    ("NotoSansBengali.ttf", True),
    ("NotoSansGurmukhi.ttf", True),
    ("NotoSansGujarati.ttf", True),
    ("NotoSansTamil.ttf", True),
    ("NotoSansTelugu.ttf", True),
    ("NotoSansKannada.ttf", True),
    ("NotoSansMalayalam.ttf", True),
    ("NotoSansSinhala.ttf", True),
    ("NotoSerifTibetan.ttf", True),
    ("NotoSansArabic.ttf", True),
    ("NotoSansThaana.ttf", True),
    ("NotoSansSC.ttf", False),
    ("NotoSansKR.ttf", False),
)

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


@dataclass(frozen=True)
class ShareImage:
    url: str
    width: int | None = None
    height: int | None = None


class UnsupportedText(ValueError):
    """The bundled fonts cannot draw the text, or Raqm is not there to shape it."""


@dataclass(frozen=True)
class Face:
    """A font the card draws with: an Inter subset in memory, or a fallback font on disk."""

    source: bytes | Path
    # The Inter subsets list their ranges in inter.css; a fallback font's come from its cmap table.
    unicode_ranges: tuple | None = None
    # A fallback font needs Raqm to place its vowel marks, conjuncts and right-to-left letters.
    shaped: bool = False

    @property
    def inter(self):
        return isinstance(self.source, bytes)

    def covers(self, code):
        ranges = self.unicode_ranges if self.inter else _cmap_ranges(self.source)
        index = bisect.bisect_right(ranges, (code, math.inf)) - 1
        if index < 0 or ranges[index][1] < code:
            return False
        # An Inter subset can lack a character in its inter.css ranges, as cyrillic-ext lacks Ґ.
        return not self.inter or _inter_draws(self.source, code)


def profile_share_image(user):
    """Return the image a shared link to ``user``'s profile previews, drawing the card if needed."""
    fallback = ShareImage(helpers.url_from_path(FALLBACK_IMAGE))
    if not user.is_active:
        return fallback
    try:
        relative_path = _card_path(user, ProfileCard.for_user(user))
        if not (Path(settings.MEDIA_ROOT) / relative_path).exists():
            relative_path = _draw_current_card(user)
    except UnsupportedText as error:
        # The reason is a fixed phrase, never the member's text.
        logger.warning("Profile share card could not be drawn: %s", error)
        try:
            _remove_cards_of_undrawable_member(user)
        except OSError as removal_error:
            # The next view of the banner tries again.
            logger.warning("Profile share cards could not be removed: %s", type(removal_error).__name__)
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
        # A member deleted or deactivated since the profile was read shares the banner.
        member = type(user).objects.select_for_update().filter(pk=user.pk).first()
        if member is None or not member.is_active:
            return None
        card = ProfileCard.for_user(member)
        relative_path = _card_path(member, card)
        path = Path(settings.MEDIA_ROOT) / relative_path
        if not path.exists():
            _save_atomically(card.render(), path)
            try:
                _remove_older_cards(member.pk, keep=path)
            except OSError:
                # Later views skip the cleanup while the new card exists. Without it, the next view draws the card
                # again and retries, so an older card does not stay public.
                path.unlink(missing_ok=True)
                raise
    return relative_path


def _remove_cards_of_undrawable_member(user):
    """Remove the cards of a member whose card can no longer be drawn, so a card of an earlier name stays private.

    The member is read again under the row lock _draw_current_card takes: if the card can be drawn again, as after
    another name change, the card another request has just drawn stays.
    """
    with transaction.atomic():
        member = type(user).objects.select_for_update().filter(pk=user.pk).first()
        if member is None:
            return
        try:
            ProfileCard.for_user(member)
        except UnsupportedText:
            remove_cards(member.pk)


@dataclass(frozen=True)
class ProfileCard:
    name: str
    handle: str
    details: tuple
    photo: str | None
    gradient: str
    logo: str | None = None
    # The logo file's SHA-256, so a new logo gives every card a new address.
    logo_version: str = ""

    @classmethod
    def for_user(cls, user):
        # A name left blank once User.save strips its tags, such as "<b> </b>", or once its emoji are left out
        # shows the username.
        name = _without_emoji(unicodedata.normalize("NFC", user.name or "")) or user.username
        name = name.upper()
        handle = unicodedata.normalize("NFC", f"@{user.username}")
        _text_runs(name)
        _text_runs(handle)
        details = []
        location = (user.location or "").strip() or next((item["title"] for item in user.location_info), "")
        if location and _can_draw(location):
            details.append(("location", location))
        details.append(("calendar", joined_label(user.date_added)))
        # Crawlers are anonymous, so the card counts only the films a visitor can open.
        videos = Media.objects.filter(listed_q(), user=user).count()
        if videos:
            details.append(("video", f"{videos} {'video' if videos == 1 else 'videos'}"))
        # The same entries the Impact tab lists (users.views.UserCommunityImpactList).
        impact = (
            CommunityImpact.objects.filter(listed_q("media"), media__user=user, status=CommunityImpact.APPROVED)
            .exclude(category__in=(CommunityImpact.CURATED, CommunityImpact.SAVES))
            .count()
        )
        if impact:
            details.append(("impact", f"{impact} {'impact entry' if impact == 1 else 'impact entries'}"))
        logo, logo_version = _site_logo()
        return cls(
            name=name,
            handle=handle,
            details=tuple(details),
            photo=_photo_path(user),
            gradient=user_gradient(user),
            logo=logo,
            logo_version=logo_version,
        )

    def digest(self):
        photo_version = ""
        if self.photo:
            photo_version = f"{self.photo}:{os.path.getmtime(self.photo)}"
        parts = [
            DESIGN_VERSION,
            self.name,
            self.handle,
            repr(self.details),
            photo_version,
            self.gradient,
            self.logo_version,
        ]
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]

    def render(self):
        gradient = GRADIENTS[self.gradient]
        card = _linear_gradient(gradient.stops, GRADIENT_ANGLE, (WIDTH, HEIGHT)).convert("RGBA")
        card.alpha_composite(_asset("ripple.png"))
        logo = _logo_image(self.logo, self.logo_version) if self.logo else None
        if logo:
            # A logo too wide for the slot is drawn shorter, in the middle of the slot's height.
            card.alpha_composite(logo, (_px(20.3), _px(20.8) + (LOGO_HEIGHT - logo.height) // 2))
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
        lines = wrap_text(self.name, lambda text: _text_width(text, name_size, 600, tracking), max_width, max_lines=2)
        handle = wrap_text(self.handle, lambda text: _text_width(text, handle_size, 500), max_width, max_lines=1)[0]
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
                label = wrap_text(label, lambda text: _text_width(text, _px(10), 400), right - text_left, max_lines=1)[
                    0
                ]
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
            letters = initials(self.name)
            size = round(diameter * 0.36)
            # Wide letters, such as Malayalam ones, shrink to fit the circle; the widest Latin pairs reach 0.74.
            # Zero width characters, such as a name of only U+200B, have nothing to shrink.
            width = _text_width(letters, size, 600)
            if width:
                size = min(size, math.floor(size * 0.75 * diameter / width))
            _draw_text(draw, (0, 0), letters, size, 600, diameter, gradient.initials_text, width=diameter)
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


def _site_logo():
    """Return the path and SHA-256 of the logo the topbar shows, or (None, "") when it is unset or missing."""
    if not settings.PORTAL_LOGO_DESKTOP:
        return None, ""
    try:
        path = finders.find(settings.PORTAL_LOGO_DESKTOP)
        if path is None:
            return None, ""
        with open(path, "rb") as logo:
            return path, hashlib.file_digest(logo, "sha256").hexdigest()
    except (OSError, SuspiciousFileOperation) as error:
        logger.warning("The site logo could not be read for the share card: %s", type(error).__name__)
        return None, ""


@lru_cache(maxsize=1)
def _logo_image(path, version):
    """Return the logo fitted to the card's logo slot, or None when it cannot be drawn.

    ``version``, the file's SHA-256, keys the cache, so a new logo is drawn again.
    """
    try:
        if path.lower().endswith(".svg"):
            # resvg keeps the logo's proportions when it is given one side.
            logo = _svg_image(path, height=LOGO_HEIGHT)
            if logo.width > LOGO_MAX_WIDTH:
                logo = _svg_image(path, width=LOGO_MAX_WIDTH)
            return logo
        with Image.open(path) as source:
            return ImageOps.contain(source.convert("RGBA"), (LOGO_MAX_WIDTH, LOGO_HEIGHT), Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        # UnidentifiedImageError is an OSError; resvg raises ValueError for a file that is not SVG.
        logger.warning("The site logo could not be drawn on the share card: %s", type(error).__name__)
        return None


def _svg_image(path, **size):
    # No resources_dir: the topbar shows the logo in an <img>, where browsers load no file the SVG links to, so the
    # card leaves those files out too. An image embedded as a data: URI is drawn in both.
    with Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_path=path, **size))) as image:
        return image.convert("RGBA")


def _photo_path(user):
    # The default logo is a placeholder, so a member who never uploaded a photo shows initials.
    if not user.logo or user.logo.name == type(user)._meta.get_field("logo").default:
        return None
    try:
        path = user.logo.path
    except ValueError:
        return None
    return path if os.path.isfile(path) else None


def _without_emoji(text):
    """Leave out the emoji, which no bundled font draws, and the extra spaces they leave."""
    # A keycap, such as 1️⃣, is a digit, # or * with the keycap mark; the digit goes with it.
    text = re.sub("[0-9#*]\ufe0f?\u20e3", "", text)
    kept = []
    in_emoji = False
    for character in text:
        code = ord(character)
        in_emoji = (
            # Presentation selectors, the keycap mark, and the tags of subdivision flags.
            code in (0xFE0E, 0xFE0F, 0x20E3)
            or 0xE0020 <= code <= 0xE007F
            # The joiner between the emoji of a sequence such as a family.
            or (character == "\u200d" and in_emoji)
            # Emoji, skin tones and the letters of flags are symbols.
            or (unicodedata.category(character) in ("So", "Sk") and _face_for(character) is None)
        )
        if not in_emoji:
            kept.append(character)
    return " ".join("".join(kept).split())


def initials(name):
    """The letters an avatar without a photo shows: the first letters of the first and last words."""
    words = name.split()
    letters = [_initial(word) for word in (words[:1] if len(words) == 1 else (words[0], words[-1]))]
    # An Arabic letter joins the next one, as in a word; a zero width non-joiner keeps the initials apart.
    if len(letters) == 2 and all(unicodedata.bidirectional(letter[0]) == "AL" for letter in letters):
        return "\u200c".join(letters)
    return "".join(letters)


def _initial(word):
    """The word's first letter with its accents, but not its vowel signs."""
    # Thai and Lao write these vowels before the consonant they follow.
    start = 0
    while start < len(word) - 1 and word[start] in "\u0e40\u0e41\u0e42\u0e43\u0e44\u0ec0\u0ec1\u0ec2\u0ec3\u0ec4":
        start += 1
    letter = word[start]
    # Accents, nuktas and kana voicing marks stay. Vowel signs, tone marks and viramas do not: their combining
    # classes are 0, the fixed positions 10 to 199, and 9.
    for character in word[start + 1 :]:
        combining_class = unicodedata.combining(character)
        if combining_class == 0 or 9 <= combining_class <= 199:
            break
        letter += character
    return letter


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


@cache
def _faces():
    inter = [Face(data, _merged(ranges)) for data, ranges in _inter_faces()]
    fallback = [Face(ASSETS / "fonts" / name, shaped=shaped) for name, shaped in FALLBACK_FONTS]
    return (*inter, *fallback)


@cache
def _inter_draws(source, code):
    """Whether an Inter subset has a glyph for the character, rather than its missing-glyph box.

    The subsets are WOFF2, whose tables are compressed, so the glyph is compared with the box a character no font
    has gets.
    """
    font = ImageFont.truetype(io.BytesIO(source), 32)

    def pixels(character):
        image = Image.new("L", (64, 64))
        ImageDraw.Draw(image).text((16, 48), character, font=font, fill=255, anchor="ls")
        return image.tobytes()

    return pixels(chr(code)) != pixels("\U0010fffd")


@cache
def _cmap_ranges(path):
    """Return the code point ranges the font maps to glyphs, from its cmap table (OpenType spec, "cmap")."""
    with open(path, "rb") as font:
        header = font.read(12)
        (table_count,) = struct.unpack_from(">H", header, 4)
        tables = {
            tag: (offset, length)
            for tag, _, offset, length in struct.iter_unpack(">4sIII", font.read(16 * table_count))
        }
        offset, length = tables[b"cmap"]
        font.seek(offset)
        cmap = font.read(length)
    (subtable_count,) = struct.unpack_from(">H", cmap, 2)
    records = struct.iter_unpack(">HHI", cmap[4 : 4 + 8 * subtable_count])
    subtables = {(platform, encoding): start for platform, encoding, start in records}
    # The full Unicode subtables (format 12) first, then the ones limited to the Basic Multilingual Plane (format 4).
    for key in ((3, 10), (0, 4), (3, 1), (0, 3)):
        start = subtables.get(key)
        if start is None:
            continue
        (table_format,) = struct.unpack_from(">H", cmap, start)
        if table_format == 12:
            (count,) = struct.unpack_from(">I", cmap, start + 12)
            groups = struct.iter_unpack(">III", cmap[start + 16 : start + 16 + 12 * count])
            return _merged((first, last) for first, last, _ in groups)
        if table_format == 4:
            (doubled_count,) = struct.unpack_from(">H", cmap, start + 6)
            count = doubled_count // 2
            ends = struct.unpack_from(f">{count}H", cmap, start + 14)
            starts = struct.unpack_from(f">{count}H", cmap, start + 16 + doubled_count)
            return _merged((first, last) for first, last in zip(starts, ends, strict=True) if first != 0xFFFF)
    return ()


def _merged(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _face_for(character, current=None):
    code = ord(character)
    faces = _faces()
    # A space, digit, mark or punctuation stays in the run it continues, so Raqm shapes and orders that run whole.
    if current is not None and not unicodedata.category(character).startswith("L") and faces[current].covers(code):
        return current
    return next((index for index, face in enumerate(faces) if face.covers(code)), None)


def _can_draw(text):
    try:
        _text_runs(text)
    except UnsupportedText:
        return False
    return True


def _text_runs(text):
    runs = []
    for character in text:
        face = _face_for(character, runs[-1][0] if runs else None)
        if face is None:
            raise UnsupportedText("no bundled font covers a character")
        if runs and runs[-1][0] == face:
            runs[-1][1] += character
            continue
        # Pillow falls back to its basic layout without Raqm, which misplaces marks, so the card is not drawn.
        if _faces()[face].shaped and not features.check_feature("raqm"):
            raise UnsupportedText("Raqm text layout is not available")
        runs.append([face, character])
    return runs


def _font(face, size, weight):
    face = _faces()[face]
    if face.inter:
        font = ImageFont.truetype(io.BytesIO(face.source), size)
    else:
        # Opened from disk, not memory: the CJK fonts are large and the card measures text many times.
        layout = ImageFont.Layout.RAQM if face.shaped else None
        font = ImageFont.truetype(str(face.source), size, layout_engine=layout)
    # The weight is the first variation axis of Inter and of every fallback font.
    font.set_variation_by_axes([weight])
    return font


def _text_width(text, size, weight, tracking=0.0):
    width = 0.0
    for face, run in _text_runs(text):
        width += _font(face, size, weight).getlength(run)
        if _faces()[face].inter:
            width += tracking * len(run)
    return width


def _draw_text(draw, origin, text, size, weight, line_height, color, width=None, tracking=0.0):
    """Draw one line as CSS lays it out: the baseline sits half the leading below the line box top."""
    runs = [(_faces()[face], _font(face, size, weight), run) for face, run in _text_runs(text)]
    # Inter sets the line box, as in Figma, whichever script the text is in.
    ascent, descent = _font(0, size, weight).getmetrics()
    left, top = origin
    if width is not None:
        left += (width - _text_width(text, size, weight, tracking)) / 2
    baseline = top + (line_height - ascent - descent) / 2 + ascent
    for face, font, run in visual_order(runs, key=lambda run: run[2]):
        if tracking and face.inter:
            # Pillow has no letter spacing, so each character is placed where the kerned text puts it.
            for index, character in enumerate(run):
                x = left + font.getlength(run[: index + 1]) - font.getlength(character) + index * tracking
                draw.text((x, baseline), character, font=font, fill=color, anchor="ls")
            left += font.getlength(run) + tracking * len(run)
        else:
            # A run in a fallback font is drawn whole, so Raqm can shape it.
            draw.text((left, baseline), run, font=font, fill=color, anchor="ls")
            left += font.getlength(run)


def visual_order(runs, key=lambda run: run):
    """Place a line's runs as the Unicode bidirectional algorithm (UAX #9) does; Raqm orders the characters in each.

    The line reads in the direction of its first strong character. A span of runs in the other direction keeps
    its own reading order, so a Latin and Thai span in an Arabic line stays left to right, to the left of the Arabic.
    """
    directions = [_direction(key(run)) for run in runs]
    right_to_left = next((direction for direction in directions if direction), "L") == "R"
    levels = []
    for index, direction in enumerate(directions):
        if direction is None:
            # A run without letters, such as digits, joins the runs around it when both read the same way.
            before = next((other for other in reversed(directions[:index]) if other), None)
            after = next((other for other in directions[index + 1 :] if other), None)
            direction = before if before == after else ("R" if right_to_left else "L")
        # Embedding levels: right-to-left text is level 1; left-to-right text is 0, or 2 inside a right-to-left line.
        levels.append(1 if direction == "R" else 2 * right_to_left)
    order = list(range(len(runs)))
    # Rule L2: from the highest level down to 1, reverse each stretch of runs at that level or higher.
    for level in range(max(levels, default=0), 0, -1):
        start = 0
        while start < len(order):
            if levels[order[start]] < level:
                start += 1
                continue
            end = start
            while end < len(order) and levels[order[end]] >= level:
                end += 1
            order[start:end] = order[start:end][::-1]
            start = end
    return [runs[index] for index in order]


def _direction(text):
    for character in text:
        direction = unicodedata.bidirectional(character)
        if direction == "L":
            return "L"
        if direction in ("R", "AL"):
            return "R"
    return None


def wrap_text(text, measure, max_width, max_lines):
    """Break text into at most max_lines lines that fit max_width; a cut last line ends with an ellipsis."""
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
            clusters = _clusters(current)
            if len(clusters) == 1:
                break
            cut = len(clusters) - 1
            while cut > 1 and measure("".join(clusters[:cut])) > max_width:
                cut -= 1
            lines.append("".join(clusters[:cut]))
            current = "".join(clusters[cut:])
    if current:
        lines.append(current)
    if len(lines) <= max_lines:
        return lines
    last = lines[max_lines - 1]
    while last and measure(f"{last}…") > max_width:
        last = "".join(_clusters(last)[:-1]).rstrip()
    return [*lines[: max_lines - 1], f"{last}…"]


def _clusters(text):
    """Split text where a line can break: never between a letter and its marks, after a virama that joins the next
    consonant, or around a joiner. Roughly the grapheme clusters of Unicode UAX #29."""
    clusters = []
    for character in text:
        previous = clusters[-1][-1] if clusters else ""
        if clusters and (
            unicodedata.category(character).startswith("M")
            # Thai and Lao SARA AM are spacing marks (UAX #29, GB9a).
            or character in "\u0e33\u0eb3\u200c\u200d"
            or previous == "\u200d"
            or (unicodedata.combining(previous) == 9 and unicodedata.category(character).startswith("L"))
        ):
            clusters[-1] += character
        else:
            clusters.append(character)
    return clusters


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


def remove_cards(user_id):
    """Remove a member's cards, so a deleted account's name and photo are no longer public."""
    for card in (Path(settings.MEDIA_ROOT) / CARD_DIR).glob(f"{user_id}-*.jpg"):
        card.unlink(missing_ok=True)


def card_owner_exists(path):
    """Whether the member a card path such as ``profile_cards/12-<digest>.jpg`` names still has an account.

    The media view serves a card only then, so a card that a failed cleanup left behind is not public.
    """
    match = re.fullmatch(rf"{CARD_DIR}/(\d+)-[0-9a-f]{{16}}\.jpg", path)
    return match is not None and get_user_model().objects.filter(pk=int(match.group(1))).exists()
