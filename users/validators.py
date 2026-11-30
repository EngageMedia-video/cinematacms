import re
from urllib.parse import urlsplit

from django.conf import settings
from django.core import validators
from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext_lazy as _


@deconstructible
class ASCIIUsernameValidator(validators.RegexValidator):
    regex = r"^[\w]+$"
    message = _("Enter a valid username. This value may contain only English letters and numbers")
    flags = re.ASCII


custom_username_validators = [ASCIIUsernameValidator()]


def validate_internal_html(value):
    """
    Validates HTML content to allow only safe internal links and basic formatting.
    Blocks dangerous tags, event handlers, and external URLs.
    """
    if not value:
        return value

    MAX_LENGTH = 10000  # 10KB limit - adjust as needed
    if len(value) > MAX_LENGTH:
        raise ValidationError(f"Content too large. Maximum {MAX_LENGTH} characters allowed.")

    if re.search(r"<\w+(?:\s+[^>]{0,500})?$", value.strip()):
        raise ValidationError("Incomplete HTML tag detected. Please ensure all tags are properly closed.")
    link_pattern = r'<a\s+(?:[^>]{0,500})?href=["\']([^"\']{1,2000})["\'](?:[^>]{0,500})?>'
    links = re.findall(link_pattern, value, re.IGNORECASE)

    if not links and "<a" in value.lower():
        raise ValidationError("All <a> tags must have an href attribute with proper quotes.")

    # Validate each URL in href attributes
    for url in links:
        if not is_valid_url(url):
            raise ValidationError(
                f"Invalid URL detected: {url}. Only internal links (starting with / or #) or external links (starting with http:// or https://) are allowed."
            )

    # Solution 2: Block dangerous HTML tags with bounded repetition
    dangerous_tags = [
        "script",
        "iframe",
        "object",
        "embed",
        "form",
        "input",
        "base",
        "link",
        "meta",
        "svg",
    ]
    for tag in dangerous_tags:
        if re.search(f"<{tag}(?:\\s+[^>]{{0,500}})?>", value, re.IGNORECASE):
            raise ValidationError(f"Dangerous tag not allowed: <{tag}>")

    # Block event handler attributes (with or without values)
    event_handlers = [
        "onclick",
        "ondblclick",
        "onmousedown",
        "onmouseup",
        "onmouseover",
        "onmousemove",
        "onmouseout",
        "onmouseenter",
        "onmouseleave",
        "onkeydown",
        "onkeypress",
        "onkeyup",
        "onload",
        "onunload",
        "onabort",
        "onerror",
        "onresize",
        "onscroll",
        "onselect",
        "onchange",
        "onsubmit",
        "onreset",
        "onfocus",
        "onblur",
        "oninput",
        "oninvalid",
        "onsearch",
        "oncontextmenu",
        "oncopy",
        "oncut",
        "onpaste",
        "ondrag",
        "ondragend",
        "ondragenter",
        "ondragleave",
        "ondragover",
        "ondragstart",
        "ondrop",
        "onloadstart",
        "onprogress",
        "onsuspend",
        "onemptied",
        "onstalled",
        "onloadedmetadata",
        "onloadeddata",
        "oncanplay",
        "oncanplaythrough",
        "onplaying",
        "onwaiting",
        "onseeking",
        "onseeked",
        "onended",
        "ondurationchange",
        "ontimeupdate",
        "onplay",
        "onpause",
        "onratechange",
        "onvolumechange",
    ]
    for handler in event_handlers:
        # Match handler with or without value assignment (boolean attributes)
        # Matches: onclick="..." or onclick='...' or onclick or onclick>
        if re.search(f"\\b{handler}(\\s*=|\\s|>)", value, re.IGNORECASE):
            raise ValidationError(f"Event handler not allowed: {handler}")

    # Block dangerous attributes
    dangerous_attrs = ["style", "formaction", "srcdoc", "data"]
    for attr in dangerous_attrs:
        # Match attribute with or without value (boolean attributes)
        if re.search(f"\\b{attr}(\\s*=|\\s|>)", value, re.IGNORECASE):
            raise ValidationError(f"Dangerous attribute not allowed: {attr}")

    return value


def is_valid_url(url):
    """
    Check if URL is valid (internal or external).
    Args:
        url (str): The URL to check
    Returns:
        bool: True if URL is internal (starts with / or #) or external (starts with http:// or https://)
    """
    url = url.strip()
    return url.startswith("/") or url.startswith("#") or url.startswith("http://") or url.startswith("https://")


def _is_social_media_link(link):
    # Browsers read "\" as "/", so a backslash can move the host they open away from what urlsplit reports.
    if "\\" in link:
        return False
    try:
        url = urlsplit(link)
        host = url.hostname or ""
    except ValueError:
        return False
    return url.scheme in ("http", "https") and any(
        host == domain or host.endswith(f".{domain}") for domain in settings.SOCIAL_MEDIA_LINK_DOMAINS
    )


def _split_social_media_links(value):
    return [link.strip() for link in (value or "").split(",") if link.strip()]


def supported_social_media_links(value):
    """Return the stored links that pass the platform allowlist, for values saved before validation."""
    return [link for link in _split_social_media_links(value) if _is_social_media_link(link)]


def validate_social_media_links(value):
    links = _split_social_media_links(value)
    unsupported = [link for link in links if not _is_social_media_link(link)]
    if unsupported and not settings.SOCIAL_MEDIA_LINK_DOMAINS:
        raise ValidationError(
            "Remove %(links)s. This site does not accept social links.",
            code="social_links_turned_off",
            params={"links": ", ".join(unsupported)},
        )
    if unsupported:
        raise ValidationError(
            "Remove %(links)s. Social links must point to %(domains)s.",
            code="unsupported_social_platform",
            params={"links": ", ".join(unsupported), "domains": ", ".join(settings.SOCIAL_MEDIA_LINK_DOMAINS)},
        )
    if len(links) > settings.SOCIAL_MEDIA_LINKS_MAX:
        raise ValidationError(
            "Add at most %(limit)d social links.",
            code="too_many_social_links",
            params={"limit": settings.SOCIAL_MEDIA_LINKS_MAX},
        )
