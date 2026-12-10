import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_link_limit(**env_overrides):
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "cms.test_settings"
    env.update(env_overrides)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from django.conf import settings; print(json.dumps(settings.SOCIAL_MEDIA_LINKS_MAX))",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout.strip().splitlines()[-1])


class SocialMediaLinkSettingsTests(unittest.TestCase):
    def test_the_environment_sets_the_link_limit(self):
        self.assertEqual(load_link_limit(SOCIAL_MEDIA_LINKS_MAX="3"), 3)

    def test_a_negative_link_limit_turns_social_links_off(self):
        self.assertEqual(load_link_limit(SOCIAL_MEDIA_LINKS_MAX="-1"), 0)
