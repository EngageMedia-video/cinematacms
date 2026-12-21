#!/usr/bin/env python3
"""Snapshot a live Cinemata film page into the design-system page templates.

Usage:
    uv run --with playwright python -m scripts.snapshot_design_templates FILM_PAGE_URL

Opens the film page in Chrome at 1440x1024 in the dark theme, flattens it with
scripts/flatten_live_page.js, and writes two self-contained templates to
frontend/build/design-system/templates/:

- film-page.html, the page as it is;
- page-shell.html, the same page with its content area replaced by an empty
  slot marked data-cm-slot.

`make design-system` then adds them to the export as the FilmPage and
PageShell cards. Playwright is not a project dependency; `uv run --with`
installs it for this run only. The browser is the installed Chrome.
"""

import argparse
import base64
import http.client
import sys
from http import HTTPStatus
from urllib.parse import urlsplit

from scripts.build_design_system import ROOT, SNAPSHOT_DIR

FLATTEN = ROOT / "scripts/flatten_live_page.js"
VIEWPORT = {"width": 1440, "height": 1024}
CONTENT_AREA = ".page-main-inner"
PLAYER_POSTER = ".video-js .vjs-poster"
FLATTEN_OPTIONS = {"inlineMax": 6000, "largeImageWidth": 720, "thumbnailWidth": 336, "quality": 0.7}
SETTLE_MS = 800
LOAD_TIMEOUT_MS = 60_000
IMAGE_TIMEOUT_S = 20
MAX_IMAGE_BYTES = 20 * 1024 * 1024
# The site refuses a request with Python's default agent.
USER_AGENT = "cinematacms-design-snapshot"

# The site's own dark-mode switch (frontend/src/static/js/stores/ThemeStore.js).
DARK_THEME = """() => {
  document.documentElement.classList.add('dark');
  document.body.classList.add('dark_theme');
}"""

EMPTY_SLOT = """(selector) => {
  const area = document.querySelector(selector);
  if (!area) return false;
  area.innerHTML = '<div data-cm-slot style="min-height:880px;margin:24px;'
    + 'border:2px dashed var(--border-strong, #5a7999);border-radius:8px;display:flex;align-items:center;'
    + 'justify-content:center;color:var(--text-muted, #7b98b6);'
    + 'font:500 20px/24px var(--font-heading, \\'Barlow Semi Condensed\\', sans-serif)">'
    + 'Your page content goes here</div>';
  return true;
}"""


def template_document(slug, fragment):
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">\n'
        f"<title>Cinemata {slug} (live snapshot)</title>\n"
        '<link rel="stylesheet" href="./fonts.css">\n'
        "<style>body{margin:0}</style></head><body>\n"
        f'<div style="width:{VIEWPORT["width"]}px;height:{VIEWPORT["height"]}px;overflow:hidden;position:relative">'
        f"{fragment}</div>\n</body></html>\n"
    )


def site_host(url):
    """The host a snapshot may read from: the film page's host without `www.`."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise SystemExit(f"{url} is not an https URL")
    return parts.hostname.removeprefix("www.")


def on_site(url, host):
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname == host or (parts.hostname or "").endswith(f".{host}"))


def image_fetcher(host):
    """Fetch an image on the site for flatten_live_page.js, outside the page's origin rules.

    It uses http.client, not Playwright: a Playwright call inside an exposed
    function blocks the sync API that is waiting on the page. A redirect is
    not followed, so a fetch never leaves the site.
    """

    def fetch_image(url):
        if not on_site(url, host):
            return None
        parts = urlsplit(url)
        path = f"{parts.path or '/'}?{parts.query}" if parts.query else parts.path or "/"
        connection = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=IMAGE_TIMEOUT_S)
        try:
            connection.request("GET", path, headers={"User-Agent": USER_AGENT})
            response = connection.getresponse()
            content_type = response.headers.get_content_type()
            body = response.read(MAX_IMAGE_BYTES + 1)
        except OSError, http.client.HTTPException:
            return None
        finally:
            connection.close()
        if response.status != HTTPStatus.OK or not content_type.startswith("image/") or len(body) > MAX_IMAGE_BYTES:
            return None
        return {"type": content_type, "base64": base64.b64encode(body).decode()}

    return fetch_image


def snapshot(browser, url, flatten_js, empty_content):
    host = site_host(url)
    page = browser.new_page(viewport=VIEWPORT, device_scale_factor=1, color_scheme="dark")
    try:
        page.expose_function("cmFetchImage", image_fetcher(host))
        page.goto(url, wait_until="networkidle", timeout=LOAD_TIMEOUT_MS)
        if not on_site(page.url, host):
            raise SystemExit(f"{url} redirected off the site to {page.url}")
        page.evaluate(DARK_THEME)
        if empty_content:
            if not page.evaluate(EMPTY_SLOT, CONTENT_AREA):
                raise SystemExit(f"{url} has no {CONTENT_AREA}; the page shell needs it for its slot")
        else:
            page.wait_for_selector(PLAYER_POSTER, state="visible", timeout=LOAD_TIMEOUT_MS)
        page.wait_for_timeout(SETTLE_MS)
        result = page.evaluate(flatten_js, FLATTEN_OPTIONS)
    finally:
        page.close()
    for dropped in result["droppedImages"]:
        print(f"left out an image that is off {host} or could not be fetched: {dropped}", file=sys.stderr)
    return result


def write_template(slug, result):
    target = SNAPSHOT_DIR / f"{slug}.html"
    target.write_text(template_document(slug, result["html"]))
    print(f"wrote {target.relative_to(ROOT)}: {result['elementCount']} elements, {target.stat().st_size} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("film_page_url", help="a film page on the live site, such as https://cinemata.org/view?m=...")
    args = parser.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "Playwright is missing. Run: uv run --with playwright python -m scripts.snapshot_design_templates URL",
            file=sys.stderr,
        )
        return 1

    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    flatten_js = FLATTEN.read_text()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        try:
            film_page = snapshot(browser, args.film_page_url, flatten_js, empty_content=False)
            page_shell = snapshot(browser, args.film_page_url, flatten_js, empty_content=True)
        finally:
            browser.close()
    # Both are written only after both captures succeed, so the pair always comes from one run.
    write_template("film-page", film_page)
    write_template("page-shell", page_shell)
    print("Run `make design-system` to add them to the export.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
