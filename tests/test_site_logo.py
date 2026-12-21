"""The topbar, the maintenance page and the profile share card show one logo, set in settings.

docs/customization/site-branding.md describes the settings. site.html hands them to the frontend.
"""

import json
import re

from django.test import TestCase, override_settings

HOST = "https://cinemata.example"
# site.html: logo: { desktop: { img: "...", svg: "..." }, mobile: { img: "...", svg: "..." } }
LOGO_RE = re.compile(
    r'logo:\s*{\s*desktop:\s*{\s*img:\s*"(?P<desktop_img>[^"]*)",\s*svg:\s*"(?P<desktop_svg>[^"]*)"\s*},'
    r'\s*mobile:\s*{\s*img:\s*"(?P<mobile_img>[^"]*)",\s*svg:\s*"(?P<mobile_svg>[^"]*)"\s*},?\s*}'
)


@override_settings(FRONTEND_HOST=HOST)
class SiteLogoConfigTests(TestCase):
    def site_logo(self):
        match = LOGO_RE.search(self.client.get("/").content.decode())
        self.assertIsNotNone(match, "site.html has no logo block")
        # The values are JavaScript strings, whose \u escapes JSON reads the same way.
        return {key: json.loads(f'"{value}"') for key, value in match.groupdict().items()}

    # The paths cms/settings.py defaults to, set here so that a developer's .env cannot change them.
    @override_settings(
        PORTAL_LOGO_DESKTOP="images/placeholder-logo-desktop.svg",
        PORTAL_LOGO_MOBILE="images/placeholder-logo-mobile.svg",
    )
    def test_the_placeholder_logos_reach_the_topbar(self):
        self.assertEqual(
            self.site_logo(),
            {
                "desktop_img": "",
                "desktop_svg": f"{HOST}/static/images/placeholder-logo-desktop.svg",
                "mobile_img": "",
                "mobile_svg": f"{HOST}/static/images/placeholder-logo-mobile.svg",
            },
        )

    @override_settings(PORTAL_LOGO_DESKTOP="brand/logo-desktop.svg", PORTAL_LOGO_MOBILE="brand/logo-mobile.png")
    def test_the_logo_settings_reach_the_topbar(self):
        # An SVG file goes in svg and another image in img, the fields site.html has for them.
        self.assertEqual(
            self.site_logo(),
            {
                "desktop_img": "",
                "desktop_svg": f"{HOST}/static/brand/logo-desktop.svg",
                "mobile_img": f"{HOST}/static/brand/logo-mobile.png",
                "mobile_svg": "",
            },
        )

    @override_settings(PORTAL_LOGO_MOBILE="")
    def test_without_a_mobile_logo_both_mobile_fields_are_empty(self):
        # The topbar then shows the desktop logo on phones too (ThemeStore).
        logo = self.site_logo()

        self.assertEqual((logo["mobile_img"], logo["mobile_svg"]), ("", ""))
