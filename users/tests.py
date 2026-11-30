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
    """Edit Profile only accepts social links to the supported platforms."""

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

    def test_the_edit_page_names_the_default_domains_and_limit(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.user.username}))

        self.assertContains(
            response,
            "Up to 8 comma-separated links to your profiles on facebook.com, instagram.com, x.com, twitter.com, "
            "youtube.com, youtu.be, vimeo.com, tiktok.com, linkedin.com, bsky.app, threads.com, threads.net.",
        )

    def test_a_link_to_an_unsupported_site_is_rejected_and_nothing_is_saved(self):
        response = self._save_profile("https://www.instagram.com/festival, https://free-prizes.example/claim")

        self.assertIn("free-prizes.example", self._social_links_errors(response))
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, "")

    def test_links_to_supported_platforms_are_saved(self):
        links = "https://www.facebook.com/festival, https://m.youtube.com/@festival, https://youtu.be/abc123, https://WWW.Instagram.com/festival"

        response = self._save_profile(links)

        self.assertRedirects(response, self.user.get_absolute_url(), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, links)

    def test_hosts_that_only_look_like_a_supported_platform_are_rejected(self):
        for link in (
            "https://notfacebook.com/festival",
            "https://facebook.com.evil.example/festival",
            "https://facebook.com@evil.example/festival",
        ):
            with self.subTest(link=link):
                response = self._save_profile(link)

                self.assertIn(link, self._social_links_errors(response))

    def test_a_link_that_a_browser_would_open_on_another_host_is_rejected(self):
        # Browsers read "\" as "/", so this opens evil.example; Python's urlsplit sees facebook.com.
        link = "https://evil.example\\@www.facebook.com/festival"

        response = self._save_profile(link)

        self.assertIn("evil.example", self._social_links_errors(response))

    def test_a_malformed_link_is_rejected_instead_of_failing_the_save(self):
        response = self._save_profile("https://[www.facebook.com/festival")

        self.assertIn("https://[www.facebook.com/festival", self._social_links_errors(response))

    def test_more_than_eight_links_are_rejected(self):
        nine_links = ", ".join(f"https://www.facebook.com/festival-{n}" for n in range(9))

        response = self._save_profile(nine_links)

        self.assertIn("at most 8 social links", self._social_links_errors(response))
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, "")

    def test_a_supported_platform_link_with_a_non_web_scheme_is_rejected(self):
        response = self._save_profile("javascript://www.facebook.com/%0Aalert(document.cookie)")

        self.assertIn("javascript://www.facebook.com", self._social_links_errors(response))
        self.user.refresh_from_db()
        self.assertEqual(self.user.social_media_links, "")

    @override_settings(SOCIAL_MEDIA_LINK_DOMAINS=["letterboxd.com"])
    def test_a_deployment_list_of_domains_replaces_the_default_list(self):
        saved = self._save_profile("https://letterboxd.com/festival")
        rejected = self._save_profile("https://www.facebook.com/festival")

        self.assertRedirects(saved, self.user.get_absolute_url(), fetch_redirect_response=False)
        self.assertIn("www.facebook.com", self._social_links_errors(rejected))

    @override_settings(SOCIAL_MEDIA_LINK_DOMAINS=["letterboxd.com", "vimeo.com"], SOCIAL_MEDIA_LINKS_MAX=3)
    def test_the_edit_page_names_the_domains_and_limit_of_the_deployment(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.user.username}))

        self.assertContains(response, "Up to 3 comma-separated links to your profiles on letterboxd.com, vimeo.com.")

    @override_settings(SOCIAL_MEDIA_LINK_DOMAINS=[])
    def test_an_empty_domain_list_removes_the_field_from_the_edit_page(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.user.username}))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="social_media_links"')

    @override_settings(SOCIAL_MEDIA_LINKS_MAX=2)
    def test_a_deployment_can_lower_the_link_limit(self):
        response = self._save_profile("https://vimeo.com/a, https://vimeo.com/b, https://vimeo.com/c")

        self.assertIn("at most 2 social links", self._social_links_errors(response))


class UserDetailSerializerSocialLinksTest(TestCase):
    """The profile API serializer applies the same social link allowlist as Edit Profile."""

    def test_a_link_to_an_unsupported_site_is_invalid(self):
        user = User.objects.create_user(username="api_account", password="securepassword123")
        serializer = UserDetailSerializer(
            user, data={"social_media_links": "https://free-prizes.example/claim"}, partial=True
        )

        self.assertFalse(serializer.is_valid())
        self.assertIn("free-prizes.example", " ".join(serializer.errors["social_media_links"]))

    @override_settings(SOCIAL_MEDIA_LINK_DOMAINS=[])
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
