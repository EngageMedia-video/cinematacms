"""Format of the public IDs of media, playlists and channels."""

import string
from unittest.mock import patch

from django.test import SimpleTestCase

from files.helpers import produce_friendly_token


class ProduceFriendlyTokenTest(SimpleTestCase):
    def test_token_is_nine_letters_or_digits(self):
        token = produce_friendly_token()

        self.assertEqual(len(token), 9)
        self.assertTrue(set(token) <= set(string.ascii_letters + string.digits))

    def test_token_is_built_with_secrets_choice(self):
        with patch("files.helpers.secrets.choice", return_value="a"):
            self.assertEqual(produce_friendly_token(), "aaaaaaaaa")
