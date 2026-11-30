import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_settings(**env_overrides):
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "cms.test_settings"
    env.update(env_overrides)
    return subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json; "
                "from django.conf import settings; "
                "print(json.dumps({"
                "'domains': settings.SOCIAL_MEDIA_LINK_DOMAINS, "
                "'max': settings.SOCIAL_MEDIA_LINKS_MAX"
                "}))"
            ),
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class SocialMediaLinkSettingsTests(unittest.TestCase):
    def test_the_environment_sets_the_domains_and_the_limit(self):
        result = load_settings(SOCIAL_MEDIA_LINK_DOMAINS=" Letterboxd.com, vimeo.com ", SOCIAL_MEDIA_LINKS_MAX="3")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout.strip().splitlines()[-1]),
            {"domains": ["letterboxd.com", "vimeo.com"], "max": 3},
        )

    def test_an_empty_value_turns_social_links_off(self):
        result = load_settings(SOCIAL_MEDIA_LINK_DOMAINS="")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1])["domains"], [])

    def test_an_entry_that_is_not_a_bare_domain_stops_the_application(self):
        # "com" would allow every .com site; the others are URLs or patterns rather than domains.
        for entry in ("com", "https://evil.example", "*.example.org", "example.org/profiles", "example.org:443"):
            with self.subTest(entry=entry):
                result = load_settings(SOCIAL_MEDIA_LINK_DOMAINS=f"vimeo.com,{entry}")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"SOCIAL_MEDIA_LINK_DOMAINS has an entry that is not a domain: {entry}", result.stderr)
