"""The social links a profile shows: which platform each link belongs to, and which links a profile may save."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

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


# The profile shows a link to one of these platforms with its icon and the account's @handle.
PLATFORMS = (
    Platform("instagram", "Instagram", ("instagram.com",)),
    Platform("facebook", "Facebook", ("facebook.com", "fb.com")),
    Platform("youtube", "YouTube", ("youtube.com",), ("c", "channel", "user")),
    Platform("vimeo", "Vimeo", ("vimeo.com",)),
    Platform("tiktok", "TikTok", ("tiktok.com",)),
    Platform("x", "X", ("x.com", "twitter.com")),
    Platform("threads", "Threads", ("threads.net", "threads.com")),
    Platform("bluesky", "Bluesky", ("bsky.app",), ("profile",)),
    Platform("linkedin", "LinkedIn", ("linkedin.com",), ("in", "company")),
)


# A link that starts with a scheme, such as "https:" or "mailto:". Without one, the link gets "https://".
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.IGNORECASE)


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
    if not SCHEME.match(text):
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
        site = host.removeprefix("www.") + url.path + (f"?{url.query}" if url.query else "")
        return SocialLink(url=href, key=f"url:{site.removesuffix('/').lower()}")
    handle = _handle(platform, url.path)
    if not handle:
        raise SocialLinkError(f"Link to your {platform.name} profile, not the {platform.name} home page.")
    return SocialLink(url=href, key=f"{platform.id}:{handle.lower()}", platform=platform, handle=handle)


def social_links_to_show(value):
    """Return the stored links the profile shows, leaving out any saved before the current rules."""
    links = []
    for text in split_social_links(value):
        try:
            links.append(parse_social_link(text))
        except SocialLinkError:
            continue
    return links[: settings.SOCIAL_MEDIA_LINKS_MAX]


def _platform_for(host):
    return next(
        (
            platform
            for platform in PLATFORMS
            if any(host == domain or host.endswith(f".{domain}") for domain in platform.hosts)
        ),
        None,
    )


def _handle(platform, path):
    segments = [segment for segment in path.split("/") if segment]
    if segments and segments[0] in platform.handle_prefixes:
        return segments[1] if len(segments) > 1 else ""
    return segments[0].removeprefix("@") if segments else ""
