"""The social links a profile shows: which platform each link belongs to, and which links a profile may save."""

import re
from dataclasses import asdict, dataclass
from urllib.parse import parse_qs, unquote, urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator


@dataclass(frozen=True)
class Platform:
    id: str
    name: str
    hosts: tuple[str, ...]
    # Path segments that come before the handle, such as "in" in linkedin.com/in/<handle>.
    handle_prefixes: tuple[str, ...] = ()
    # A profile link must start with one of handle_prefixes.
    prefix_required: bool = False
    # A profile link's first segment is "@<handle>", as in tiktok.com/@<handle>.
    at_handles: bool = False
    # First path segments that open a post, a search or another page instead of a profile.
    not_profiles: tuple[str, ...] = ()
    # A first segment of digits is a post, as in vimeo.com/<video id>.
    numeric_posts: bool = False
    # A page whose "id" query parameter names the account, as in facebook.com/profile.php?id=<id>.
    id_page: str | None = None
    # Second path segments that open a post, as in x.com/<handle>/status/<post id>.
    post_segments: tuple[str, ...] = ()


# The profile shows a link to one of these platforms with its icon and the account's @handle.
PLATFORMS = (
    Platform(
        "instagram",
        "Instagram",
        ("instagram.com",),
        not_profiles=("p", "reel", "reels", "tv", "stories", "explore", "accounts", "direct"),
    ),
    Platform(
        "facebook",
        "Facebook",
        ("facebook.com", "fb.com"),
        id_page="profile.php",
        not_profiles=(
            "watch",
            "events",
            "photo",
            "photo.php",
            "story.php",
            "permalink.php",
            "share",
            "sharer",
            "sharer.php",
            "hashtag",
            "marketplace",
            "login",
            "help",
            "reel",
            "gaming",
            "plugins",
            "dialog",
        ),
    ),
    Platform(
        "youtube",
        "YouTube",
        ("youtube.com",),
        handle_prefixes=("c", "channel", "user"),
        not_profiles=("watch", "shorts", "playlist", "results", "embed", "live", "feed", "hashtag", "redirect"),
    ),
    Platform(
        "vimeo",
        "Vimeo",
        ("vimeo.com",),
        not_profiles=(
            "channels",
            "groups",
            "showcase",
            "album",
            "ondemand",
            "search",
            "categories",
            "watch",
            "upload",
            "features",
            "blog",
        ),
        numeric_posts=True,
    ),
    Platform("tiktok", "TikTok", ("tiktok.com",), at_handles=True, post_segments=("video", "photo")),
    Platform(
        "x",
        "X",
        ("x.com", "twitter.com"),
        not_profiles=(
            "home",
            "search",
            "explore",
            "hashtag",
            "i",
            "intent",
            "share",
            "settings",
            "notifications",
            "messages",
            "compose",
            "login",
            "tos",
            "privacy",
        ),
        post_segments=("status",),
    ),
    Platform("threads", "Threads", ("threads.net", "threads.com"), at_handles=True, post_segments=("post",)),
    Platform("bluesky", "Bluesky", ("bsky.app",), handle_prefixes=("profile",), prefix_required=True),
    Platform("linkedin", "LinkedIn", ("linkedin.com",), handle_prefixes=("in", "company"), prefix_required=True),
)


# A link that starts with a scheme, such as "https:" or "mailto:". Without one, the link gets "https://".
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.IGNORECASE)
# "festival.example.org:8443/programme" also matches SCHEME, but the part after ":" is a port.
HOST_AND_PORT = re.compile(r"[a-z0-9.-]+:[0-9]+(?:[/?#]|$)", re.IGNORECASE)


# Rejects what browsers refuse to parse, such as a space or "%00" in the host, which the profile would drop.
BROWSER_URL = URLValidator(schemes=["http", "https"])


class SocialLinkError(ValueError):
    """A link the profile cannot show. The message tells the person what to change."""


@dataclass(frozen=True)
class SocialLink:
    url: str
    # Two links with the same key point to the same profile or page.
    key: str
    platform: Platform | None = None
    handle: str | None = None

    @property
    def duplicate_message(self):
        if self.platform:
            return f"You already added this {self.platform.name} profile."
        return "You already added this link."

    def as_dict(self):
        return {
            "url": self.url,
            "platform": self.platform.id if self.platform else None,
            "platform_name": self.platform.name if self.platform else None,
            "handle": self.handle,
        }


def split_social_links(value):
    return [link.strip() for link in (value or "").split(",") if link.strip()]


def parse_social_link(text):
    """Return the SocialLink for one link, or raise SocialLinkError."""
    if HOST_AND_PORT.match(text) or not SCHEME.match(text):
        text = f"https://{text}"
    # Browsers read "\" as "/", so a backslash can move the host they open away from what urlsplit reports.
    if "\\" in text:
        raise SocialLinkError("Enter a full link, such as https://instagram.com/your-name")
    try:
        url = urlsplit(text)
        host = url.hostname or ""
        # Reading the port raises ValueError for one that browsers refuse, such as ":abc" or ":65536".
        _ = url.port
    except ValueError as error:
        raise SocialLinkError("Enter a full link, such as https://instagram.com/your-name") from error
    if url.scheme not in ("http", "https"):
        raise SocialLinkError("Use a link that starts with https://")
    if not host:
        raise SocialLinkError("Enter a full link, such as https://instagram.com/your-name")
    if url.username or url.password:
        raise SocialLinkError("Remove the sign-in details from this link.")
    href = url._replace(scheme="https").geturl()
    try:
        BROWSER_URL(href)
    except ValidationError as error:
        raise SocialLinkError("Enter a full link, such as https://instagram.com/your-name") from error
    platform = _platform_for(host)
    if platform is None:
        # The profile opens every link over https, so ":443" is the same address as no port.
        port = f":{url.port}" if url.port not in (None, 443) else ""
        site = host.removeprefix("www.") + port + url.path + (f"?{url.query}" if url.query else "")
        # urlsplit lowercases the host. The path and query keep their case: bit.ly/AbC and bit.ly/abc differ.
        return SocialLink(url=href, key=f"url:{site.removesuffix('/')}")
    handle = _handle(platform, url)
    if handle == "":
        raise SocialLinkError(f"Link to your {platform.name} profile, not the {platform.name} home page.")
    if handle is None:
        raise SocialLinkError(f"Link to your {platform.name} profile, not a post or page on {platform.name}.")
    return SocialLink(url=href, key=f"{platform.id}:{handle.lower()}", platform=platform, handle=handle)


def social_link_rows(value):
    """Return each stored link with the reason it cannot be saved, or None. The second copy of a link is a duplicate."""
    rows = []
    seen = set()
    for text in split_social_links(value):
        try:
            link = parse_social_link(text)
            if link.key in seen:
                raise SocialLinkError(link.duplicate_message)
            seen.add(link.key)
        except SocialLinkError as error:
            rows.append({"url": text, "error": str(error)})
        else:
            rows.append({"url": text, "error": None})
    return rows


def platforms_for_client():
    """The platform rules, for a page that previews how each link will show before it is saved."""
    return [asdict(platform) for platform in PLATFORMS]


def social_links_to_show(value):
    """Return the stored links the profile shows, leaving out any saved before the current rules."""
    links = {}
    for text in split_social_links(value):
        try:
            link = parse_social_link(text)
        except SocialLinkError:
            continue
        links.setdefault(link.key, link)
    return list(links.values())[: settings.SOCIAL_MEDIA_LINKS_MAX]


def _platform_for(host):
    return next(
        (
            platform
            for platform in PLATFORMS
            if any(host == domain or host.endswith(f".{domain}") for domain in platform.hosts)
        ),
        None,
    )


def _handle(platform, url):
    """Return the account handle in a platform link: "" for the home page, None for a post or another page."""
    segments = [segment for segment in url.path.split("/") if segment]
    if not segments:
        return ""
    first = segments[0].lower()
    if first == platform.id_page:
        account_id = parse_qs(url.query).get("id", [""])[0]
        return account_id if account_id.isdigit() else None
    if first in platform.handle_prefixes:
        return segments[1] if len(segments) > 1 else ""
    if platform.prefix_required or first in platform.not_profiles:
        return None
    if platform.numeric_posts and first.isdigit():
        return None
    if len(segments) > 1 and _decoded(segments[1]).lower() in platform.post_segments:
        return None
    if platform.at_handles:
        return segments[0][1:] if segments[0].startswith("@") and len(segments[0]) > 1 else None
    return segments[0].removeprefix("@") or None


def _decoded(segment):
    """A platform reads "%73tatus" as "status". A segment whose escapes do not decode is kept as typed, as the client does."""
    try:
        return unquote(segment, errors="strict")
    except UnicodeDecodeError:
        return segment
