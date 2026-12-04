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
import sys

from scripts.build_design_system import ROOT, SNAPSHOT_DIR

FLATTEN = ROOT / "scripts/flatten_live_page.js"
VIEWPORT = {"width": 1440, "height": 1024}
CONTENT_AREA = ".page-main-inner"
PLAYER_POSTER = ".video-js .vjs-poster"
FLATTEN_OPTIONS = {"inlineMax": 6000, "largeImageWidth": 720, "thumbnailWidth": 336, "quality": 0.7}
SETTLE_MS = 800
LOAD_TIMEOUT_MS = 60_000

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


def snapshot(browser, url, slug, flatten_js, empty_content):
    page = browser.new_page(viewport=VIEWPORT, device_scale_factor=1, color_scheme="dark")
    try:
        page.goto(url, wait_until="networkidle", timeout=LOAD_TIMEOUT_MS)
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
        # Images on the site's media host are inlined with fetch(), which CORS
        # would block from the page's origin.
        browser = playwright.chromium.launch(channel="chrome", args=["--disable-web-security"])
        try:
            snapshot(browser, args.film_page_url, "film-page", flatten_js, empty_content=False)
            snapshot(browser, args.film_page_url, "page-shell", flatten_js, empty_content=True)
        finally:
            browser.close()
    print("Run `make design-system` to add them to the export.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
