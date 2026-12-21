# from allauth.mfa.utils import encrypt, decrypt
import tempfile
import time
from pathlib import Path

from allauth.mfa.totp.internal.auth import (
    TOTP,
    format_hotp_value,
    generate_totp_secret,
    hotp_value,
    validate_totp_code,
    yield_hotp_counters_from_time,
)
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import User
from .serializers import UserDetailSerializer


@override_settings(MFA_REQUIRED_ROLES=["superuser", "manager", "curator"])
class LoginTestCase(TestCase):
    """Test cases for user authentication"""

    def setUp(self):
        # Create a test user
        self.username = "testuser"
        self.password = "securepassword123"
        self.email = "test@example.com"

        # Superuser creds
        self.superuser_username = "test_superuser"
        self.superuser_password = "superuser123"
        self.superuser_email = "superuser@example.com"

        self.user = User.objects.create_user(
            username=self.username,
            email=self.email,
            password=self.password,
        )

        self.superuser = User.objects.create_superuser(
            username=self.superuser_username, email=self.superuser_email, password=self.superuser_password
        )

        # Setup the test client
        self.client = Client()

    def test_successful_login(self):
        """Test that a (regular) user can successfully log in with correct credentials"""
        # Get the login URL
        login_url = reverse("account_login")

        # Attempt to login with correct credentials
        response = self.client.post(
            login_url,
            {
                "login": self.username,  # allauth uses 'login' for username or email
                "password": self.password,
            },
        )

        # Check if the login was successful (should redirect to home page)
        self.assertRedirects(response, "/", fetch_redirect_response=False)

        # Verify the user is authenticated
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertEqual(response.wsgi_request.user.username, self.username)

    def test_superuser_redirect(self):
        """Test that checks if a new superuser on creation has been redirected to the MFA setup page"""
        login_url = reverse("account_login")
        response = self.client.post(login_url, {"login": self.superuser_username, "password": self.superuser_password})

        # Check if the login was successful (should redirect to home page)
        self.assertRedirects(response, "/accounts/2fa/totp/activate", fetch_redirect_response=False)

        # Verify the user is authenticated
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertEqual(response.wsgi_request.user.username, self.superuser_username)


@override_settings(MFA_REQUIRED_ROLES=["superuser", "manager", "curator"])
class MFATestCase(TestCase):
    """Comprehensive test cases for MFA functionality"""

    def setUp(self):
        # Create test users
        self.regular_user = User.objects.create_user(
            username="regularuser",
            email="regular@example.com",
            password="testpassword123",
        )

        self.superuser = User.objects.create_superuser(
            username="superuser", email="super@example.com", password="superpassword123"
        )

        self.editor_user = User.objects.create_user(
            username="editor", email="editor@example.com", password="editorpass123", is_editor=True
        )

        self.manager_user = User.objects.create_user(
            username="manager", email="manager@example.com", password="managerpass123", is_manager=True
        )

        self.client = Client()

    def _generate_valid_totp_code(self, secret):
        """Helper method to generate a valid TOTP code"""
        counters = yield_hotp_counters_from_time()
        counter = next(counters)  # Use current counter
        value = hotp_value(secret, counter)
        return format_hotp_value(value)

    def test_superuser_mfa_redirect_on_first_login(self):
        """Test that superusers are redirected to MFA setup on first login"""
        login_url = reverse("account_login")
        response = self.client.post(login_url, {"login": self.superuser.username, "password": "superpassword123"})

        # Should redirect to MFA setup
        self.assertRedirects(response, "/accounts/2fa/totp/activate", fetch_redirect_response=False)
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def test_regular_user_no_mfa_redirect(self):
        """Test that regular users are not forced to set up MFA"""
        login_url = reverse("account_login")
        response = self.client.post(login_url, {"login": self.regular_user.username, "password": "testpassword123"})

        # Should redirect to home page
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def test_editor_mfa_redirect(self):
        """Test that editors are not redirected to MFA setup"""
        login_url = reverse("account_login")
        response = self.client.post(login_url, {"login": self.editor_user.username, "password": "editorpass123"})

        # Should redirect to MFA setup
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def test_manager_mfa_redirect(self):
        """Test that managers are redirected to MFA setup"""
        login_url = reverse("account_login")
        response = self.client.post(login_url, {"login": self.manager_user.username, "password": "managerpass123"})

        # Should redirect to MFA setup (manager is in MFA_REQUIRED_ROLES)
        self.assertRedirects(response, "/accounts/2fa/totp/activate", fetch_redirect_response=False)
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    # def test_mfa_setup_flow(self):
    #   """Test the complete MFA setup flow"""
    #   # Login as superuser
    #   self.client.login(username='superuser', password='superpassword123')

    #   # Visit MFA setup page
    #   setup_url = reverse('mfa_activate_totp')
    #   response = self.client.get(setup_url)
    #   self.assertEqual(response.status_code, 200)

    #   # The secret should be stored in session
    #   session = self.client.session
    #   secret = session.get('mfa.totp.secret')
    #   self.assertIsNotNone(secret)

    #   # Generate valid TOTP code
    #   valid_code = self._generate_valid_totp_code(secret)

    #   # Submit TOTP code
    #   response = self.client.post(setup_url, {
    #       'code': valid_code,
    #   }, follow=True)

    #   # Check if MFA was set up successfully
    #   self.assertTrue(Authenticator.objects.filter(user=self.superuser).exists())

    def test_login_with_mfa(self):
        """Test login flow with MFA enabled"""
        # First, set up MFA for the user
        secret = generate_totp_secret()
        TOTP.activate(self.superuser, secret)

        # Attempt login
        login_url = reverse("account_login")
        response = self.client.post(
            login_url, {"login": self.superuser.username, "password": "superpassword123"}, follow=True
        )

        # Should be redirected to MFA authentication page
        self.assertContains(response, "Two-Factor Authentication")

        # Submit TOTP code
        valid_code = self._generate_valid_totp_code(secret)
        mfa_auth_url = reverse("mfa_authenticate")
        response = self.client.post(mfa_auth_url, {"code": valid_code}, follow=True)

        # Should be successfully logged in
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def _get_mfa_authenticate_page(self):
        TOTP.activate(self.superuser, generate_totp_secret())
        self.client.post(reverse("account_login"), {"login": self.superuser.username, "password": "superpassword123"})
        return self.client.get(reverse("mfa_authenticate"))

    def test_mfa_authenticate_form_opts_into_the_code_input_script(self):
        """The bundled script (frontend/src/features/auth/mfaCodeInput.js) binds only to a marked form."""
        response = self._get_mfa_authenticate_page()

        self.assertContains(response, "data-mfa-code-form")

    def test_mfa_authenticate_page_says_the_code_is_sent_on_the_last_digit(self):
        """WCAG 3.2.2 allows submitting on input only when users are told before they type."""
        response = self._get_mfa_authenticate_page()

        self.assertContains(response, "It is verified as soon as you enter the last digit.")

    # def test_invalid_totp_code(self):
    #   """Test login with invalid TOTP code"""
    #   # Set up MFA
    #   secret = generate_totp_secret()
    #   totp = TOTP.activate(self.superuser, secret)

    #   # Login with username/password
    #   self.client.post(reverse('account_login'), {
    #       'login': self.superuser.username,
    #       'password': 'superpassword123'
    #   })

    #   # Submit invalid TOTP code
    #   response = self.client.post(reverse('mfa_authenticate'), {
    #       'code': '000000'  # Invalid code
    #   })

    #   # Should show error
    #   self.assertFormError(response, 'form', 'code', 'Incorrect code.')

    def test_totp_code_reuse_prevention(self):
        """Test that TOTP codes cannot be reused"""
        # Set up MFA
        secret = generate_totp_secret()
        totp = TOTP.activate(self.superuser, secret)

        # Generate valid code
        valid_code = self._generate_valid_totp_code(secret)

        # Use the code once
        self.assertTrue(totp.validate_code(valid_code))

        # Try to use the same code again
        self.assertFalse(totp.validate_code(valid_code))

    def test_totp_tolerance_window(self):
        """Test TOTP tolerance window for clock skew"""
        secret = generate_totp_secret()

        # Test that validate_totp_code works with counters within tolerance
        current_counter = int(time.time()) // 30  # Assuming 30-second period

        # Generate code for current time
        current_value = hotp_value(secret, current_counter)
        current_code = format_hotp_value(current_value)

        # Should validate successfully
        self.assertTrue(validate_totp_code(secret, current_code))

    # def test_mfa_deactivation(self):
    #     """Test MFA deactivation flow"""
    #     # Set up MFA
    #     secret = generate_totp_secret()
    #     totp = TOTP.activate(self.superuser, secret)

    #     # Login with MFA
    #     self.client.login(username='superuser', password='superpassword123')

    #     # Generate valid code for deactivation confirmation
    #     valid_code = self._generate_valid_totp_code(secret)

    #     # Visit MFA management page
    #     deactivate_url = reverse('mfa_deactivate_totp')
    #     response = self.client.get(deactivate_url)
    #     self.assertEqual(response.status_code, 200)

    #     # Deactivate MFA (may require code confirmation)
    #     response = self.client.post(deactivate_url, {
    #         'code': valid_code  # Some configurations require code to deactivate
    #     }, follow=True)

    #     # MFA should be deactivated
    #     self.assertFalse(Authenticator.objects.filter(user=self.superuser).exists())

    def test_mfa_success_page(self):
        """Test MFA success page after setup"""
        # Login as superuser
        self.client.login(username="superuser", password="superpassword123")

        # Visit success page
        success_url = reverse("mfa_success")
        response = self.client.get(success_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "mfa/totp/success.html")


class MentionSuggestionListTest(TestCase):
    """The @mention autocomplete source."""

    url = "/api/v1/users/mention-suggestions"

    def setUp(self):
        self.client = Client()
        self.caller = User.objects.create_user(
            username="caller",
            email="caller@example.com",
            password="securepassword123",
        )
        self.alice = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="securepassword123",
            name="Alice Anderson",
        )
        self.bob = User.objects.create_user(
            username="bobby",
            email="bob@example.com",
            password="securepassword123",
            name="Bob Brown",
        )

    def _login(self):
        self.client.login(username="caller", password="securepassword123")

    def test_requires_authentication(self):
        response = self.client.get(self.url, {"q": "ali"})
        self.assertIn(response.status_code, (401, 403))

    def test_matches_on_handle(self):
        self._login()
        response = self.client.get(self.url, {"q": "ali"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([entry["username"] for entry in response.json()], ["alice"])

    def test_matches_on_display_name(self):
        self._login()
        response = self.client.get(self.url, {"q": "Brown"})
        self.assertEqual([entry["username"] for entry in response.json()], ["bobby"])

    def test_tolerates_a_leading_at_sign(self):
        self._login()
        response = self.client.get(self.url, {"q": "@ali"})
        self.assertEqual([entry["username"] for entry in response.json()], ["alice"])

    def test_handle_prefix_matches_rank_first(self):
        self._login()
        User.objects.create_user(
            username="zoe",
            email="zoe@example.com",
            password="securepassword123",
            name="Alicia Zane",
        )
        response = self.client.get(self.url, {"q": "ali"})
        self.assertEqual([entry["username"] for entry in response.json()], ["alice", "zoe"])

    def test_excludes_the_caller_and_inactive_users(self):
        self._login()
        User.objects.create_user(
            username="callerghost",
            email="ghost@example.com",
            password="securepassword123",
            is_active=False,
        )
        response = self.client.get(self.url, {"q": "caller"})
        self.assertEqual(response.json(), [])

    def test_empty_query_returns_a_starting_list(self):
        self._login()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        usernames = [entry["username"] for entry in response.json()]
        self.assertIn("alice", usernames)
        self.assertNotIn("caller", usernames)

    def test_returns_the_shape_the_autocomplete_needs(self):
        self._login()
        entry = self.client.get(self.url, {"q": "ali"}).json()[0]
        self.assertEqual(set(entry.keys()), {"username", "name", "thumbnail_url"})

    def test_excludes_users_who_opted_out_of_being_mentioned(self):
        self._login()
        self.alice.allow_mentions = False
        self.alice.save(update_fields=["allow_mentions"])

        response = self.client.get(self.url, {"q": "ali"})
        self.assertEqual(response.json(), [])

    def test_opted_out_users_are_absent_from_the_starting_list(self):
        self._login()
        self.alice.allow_mentions = False
        self.alice.save(update_fields=["allow_mentions"])

        usernames = [entry["username"] for entry in self.client.get(self.url).json()]
        self.assertNotIn("alice", usernames)
        self.assertIn("bobby", usernames)


class EditProfileMentionOptOutTest(TestCase):
    """The profile form is where a member turns @mentions off."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username="editor_user",
            email="editor_user@example.com",
            password="securepassword123",
        )
        self.client.login(username="editor_user", password="securepassword123")

    def test_new_users_are_mentionable(self):
        self.assertTrue(self.user.allow_mentions)

    def test_the_edit_page_offers_the_mentions_toggle(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.user.username}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="allow_mentions"')


class EditProfileSocialLinksTest(TestCase):
    """Edit Profile checks social links against the rules of the profile design (#875)."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username="festival_account",
            email="festival_account@example.com",
            password="securepassword123",
            name="Festival Account",
        )
        self.client.login(username="festival_account", password="securepassword123")

    def _save_profile(self, social_media_links):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            # UserForm.clean_logo reads the size of the default logo, which a deployment ships.
            default_logo = Path(media_root, self.user.logo.name)
            default_logo.parent.mkdir(parents=True)
            default_logo.write_bytes(b"logo")
            return self.client.post(
                reverse("edit_user", kwargs={"username": self.user.username}),
                {
                    "name": self.user.name,
                    "email": self.user.email,
                    "social_media_links": social_media_links,
                },
            )

    def _social_links_errors(self, response):
        self.assertEqual(response.status_code, 200, "the form should be shown again with an error")
        return " ".join(response.context["form"].errors.get("social_media_links", []))

    def test_the_edit_page_explains_the_limit_and_how_each_link_shows(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.user.username}))

        self.assertContains(
            response,
            "Up to 5 links, separated by commas. Instagram, Facebook, YouTube, Vimeo, TikTok, X, Threads, Bluesky "
            "and LinkedIn show as your @handle. Any other link shows its full address.",
        )

    def test_a_link_to_a_site_outside_the_platform_list_is_saved(self):
        links = "https://www.instagram.com/festival, https://festival.example.org/programme"

        response = self._save_profile(links)

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, links)

    def test_links_to_platform_profiles_are_saved(self):
        links = "https://www.facebook.com/festival, https://m.youtube.com/@festival, https://vimeo.com/festival, https://WWW.Instagram.com/festival"

        response = self._save_profile(links)

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, links)

    def test_a_link_that_a_browser_would_open_on_another_host_is_rejected(self):
        # Browsers read "\" as "/", so this opens evil.example; Python's urlsplit sees facebook.com.
        link = "https://evil.example\\@www.facebook.com/festival"

        response = self._save_profile(link)

        self.assertIn("evil.example", self._social_links_errors(response))

    def test_a_link_that_a_browser_cannot_open_is_rejected(self):
        # The profile drops a link that the browser cannot parse, so it would be saved but never shown.
        for link in ("https://www.festival example.org/programme", "https://%00festival.example.org/programme"):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertIn(
                    f"{link}: Enter a full link, such as https://instagram.com/your-name",
                    self._social_links_errors(response),
                )

    def test_a_link_with_sign_in_details_is_rejected(self):
        # The part before "@" is a user name, so facebook.com@evil.example opens evil.example.
        for link in (
            "https://facebook.com@evil.example/festival",
            "https://festival:secret@www.instagram.com/festival",
        ):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertIn(
                    f"{link}: Remove the sign-in details from this link.", self._social_links_errors(response)
                )

    def test_a_link_to_the_home_page_of_a_platform_is_rejected(self):
        for link, platform in (
            ("https://www.instagram.com/", "Instagram"),
            ("https://www.linkedin.com/in/", "LinkedIn"),
        ):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertIn(
                    f"{link}: Link to your {platform} profile, not the {platform} home page.",
                    self._social_links_errors(response),
                )

    def test_the_same_profile_or_link_added_twice_is_rejected(self):
        for links, error in (
            (
                "https://www.instagram.com/festival, https://instagram.com/Festival/",
                "https://instagram.com/Festival/: You already added this Instagram profile.",
            ),
            (
                "https://festival.example.org/programme, https://www.festival.example.org/programme/",
                "https://www.festival.example.org/programme/: You already added this link.",
            ),
        ):
            with self.subTest(links=links):
                response = self._save_profile(links)

                self.assertIn(error, self._social_links_errors(response))

    def test_a_link_typed_without_https_is_saved(self):
        response = self._save_profile("instagram.com/festival")

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, "instagram.com/festival")

    def test_a_link_typed_as_a_host_and_port_without_https_is_saved(self):
        response = self._save_profile("festival.example.org:8443/programme")

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)

    def test_links_that_differ_only_by_port_are_different_links(self):
        saved = self._save_profile(
            "https://festival.example.org/programme, https://festival.example.org:8443/programme"
        )
        rejected = self._save_profile(
            "https://festival.example.org/programme, https://festival.example.org:443/programme"
        )

        self.assertRedirects(saved, self.user.get_absolute_url(), fetch_redirect_response=False)
        self.assertIn(
            "https://festival.example.org:443/programme: You already added this link.",
            self._social_links_errors(rejected),
        )

    def test_links_that_differ_only_by_the_case_of_their_path_are_different_links(self):
        saved = self._save_profile("https://bit.ly/AbC, https://bit.ly/abc")
        rejected = self._save_profile("https://Festival.example.org/Programme, https://festival.example.org/Programme")

        self.assertRedirects(saved, self.user.get_absolute_url(), fetch_redirect_response=False)
        self.assertIn(
            "https://festival.example.org/Programme: You already added this link.",
            self._social_links_errors(rejected),
        )

    def test_a_link_to_a_post_or_page_on_a_platform_is_rejected(self):
        for link, platform in (
            ("https://www.youtube.com/watch?v=abc123", "YouTube"),
            ("https://www.instagram.com/p/C0abc123/", "Instagram"),
            ("https://vimeo.com/123456789", "Vimeo"),
            ("https://www.linkedin.com/feed/", "LinkedIn"),
            ("https://www.tiktok.com/tag/film", "TikTok"),
            ("https://x.com/search?q=film", "X"),
            ("https://www.facebook.com/watch/?v=1", "Facebook"),
            ("https://bsky.app/search?q=film", "Bluesky"),
            ("https://www.threads.net/search", "Threads"),
            ("https://x.com/Interior/status/463440424141459456", "X"),
            ("https://www.tiktok.com/@festival/video/7234567890123456789", "TikTok"),
            ("https://www.threads.net/@festival/post/C0abc123", "Threads"),
            ("https://x.com/Interior/%73tatus/463440424141459456", "X"),
        ):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertIn(
                    f"{link}: Link to your {platform} profile, not a post or page on {platform}.",
                    self._social_links_errors(response),
                )

    def test_links_to_profile_routes_on_each_platform_are_saved(self):
        for link in (
            "https://www.youtube.com/@festival",
            "https://www.youtube.com/channel/UCabc123",
            "https://www.youtube.com/c/festival",
            "https://www.instagram.com/festival",
            "https://vimeo.com/festival",
            "https://www.linkedin.com/in/festival",
            "https://www.linkedin.com/company/festival",
            "https://www.tiktok.com/@festival",
            "https://x.com/festival",
            "https://www.facebook.com/festival",
            "https://bsky.app/profile/festival.bsky.social",
            "https://www.threads.net/@festival",
        ):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)

    def test_a_profile_link_with_an_escape_that_does_not_decode_is_saved(self):
        response = self._save_profile("https://x.com/Interior/%E0%A4%A")

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)

    def test_a_facebook_profile_link_by_id_is_checked_by_its_id(self):
        same_id = self._save_profile(
            "https://www.facebook.com/profile.php?id=100012345, https://facebook.com/profile.php?id=100012345"
        )
        no_id = self._save_profile("https://www.facebook.com/profile.php")

        self.assertIn(
            "https://facebook.com/profile.php?id=100012345: You already added this Facebook profile.",
            self._social_links_errors(same_id),
        )
        self.assertIn(
            "https://www.facebook.com/profile.php: Link to your Facebook profile, not a post or page on Facebook.",
            self._social_links_errors(no_id),
        )

    def test_a_malformed_link_is_rejected_instead_of_failing_the_save(self):
        for link in ("https://[www.facebook.com/festival", "https:///festival"):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertIn(
                    f"{link}: Enter a full link, such as https://instagram.com/your-name",
                    self._social_links_errors(response),
                )

    def test_a_link_with_a_port_that_a_browser_refuses_is_rejected(self):
        # The profile page drops a URL that the browser cannot parse, so the saved link would never appear.
        for link in ("https://www.facebook.com:abc/festival", "https://www.facebook.com:65536/festival"):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertIn(link, self._social_links_errors(response))

    def test_a_link_with_a_valid_port_is_saved(self):
        response = self._save_profile("https://www.facebook.com:443/festival")

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)

    def test_more_than_five_links_are_rejected(self):
        six_links = ", ".join(f"https://www.facebook.com/festival-{n}" for n in range(6))

        response = self._save_profile(six_links)

        self.assertIn("at most 5 social links", self._social_links_errors(response))
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, "")

    def test_a_supported_platform_link_with_a_non_web_scheme_is_rejected(self):
        response = self._save_profile("javascript://www.facebook.com/%0Aalert(document.cookie)")

        self.assertIn("javascript://www.facebook.com", self._social_links_errors(response))
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, "")

    @override_settings(SOCIAL_MEDIA_LINKS_MAX=3)
    def test_the_edit_page_names_the_limit_of_the_deployment(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.user.username}))

        self.assertContains(response, "Up to 3 links, separated by commas.")

    @override_settings(SOCIAL_MEDIA_LINKS_MAX=0)
    def test_a_limit_of_zero_removes_the_field_from_the_edit_page(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.user.username}))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="social_media_links"')

    @override_settings(SOCIAL_MEDIA_LINKS_MAX=2)
    def test_a_deployment_can_lower_the_link_limit(self):
        response = self._save_profile("https://vimeo.com/a, https://vimeo.com/b, https://vimeo.com/c")

        self.assertIn("at most 2 social links", self._social_links_errors(response))


class UserDetailSerializerSocialLinksTest(TestCase):
    """The profile API serializer applies the same social link rules as Edit Profile."""

    def test_a_link_that_breaks_the_rules_is_invalid(self):
        user = User.objects.create_user(username="api_account", password="securepassword123")
        serializer = UserDetailSerializer(
            user, data={"social_media_links": "javascript://www.facebook.com/%0Aalert(1)"}, partial=True
        )

        self.assertFalse(serializer.is_valid())
        self.assertEqual(
            serializer.errors["social_media_links"],
            ["javascript://www.facebook.com/%0Aalert(1): Use a link that starts with https://"],
        )

    @override_settings(SOCIAL_MEDIA_LINKS_MAX=0)
    def test_a_link_is_refused_with_a_clear_reason_when_the_deployment_turns_social_links_off(self):
        user = User.objects.create_user(username="api_account", password="securepassword123")
        serializer = UserDetailSerializer(
            user, data={"social_media_links": "https://www.instagram.com/festival"}, partial=True
        )

        self.assertFalse(serializer.is_valid())
        self.assertEqual(
            serializer.errors["social_media_links"],
            ["Remove https://www.instagram.com/festival. This site does not accept social links."],
        )


class EditChannelTest(TestCase):
    """Saving the channel form keeps the current banner when no new one is uploaded."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username="channel_owner",
            email="channel_owner@example.com",
            password="securepassword123",
        )
        self.client.login(username="channel_owner", password="securepassword123")

    def test_saving_without_an_upload_tolerates_a_missing_banner_file(self):
        channel = self.user.channels.get()
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(reverse("edit_channel", kwargs={"friendly_token": channel.friendly_token}))

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)
