from copy import deepcopy

from django.conf import settings
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from waffle.models import Flag

from users.models import User

V2_FLAG = "ui_v2_contact"
HERMETIC_DJANGO_VITE = deepcopy(settings.DJANGO_VITE)
HERMETIC_DJANGO_VITE["default"]["dev_mode"] = True


@override_settings(DJANGO_VITE=HERMETIC_DJANGO_VITE, RECAPTCHA_PUBLIC_KEY="", RECAPTCHA_PRIVATE_KEY="")
class ContactPageTestCase(TestCase):
    def setUp(self):
        # Waffle clears its cache on commit, which never runs inside TestCase.
        cached_flag = Flag(name=V2_FLAG)
        cached_flag.flush()
        self.addCleanup(cached_flag.flush)
        self.url = reverse("contact")

    def turn_on_v2(self):
        Flag.objects.create(name=V2_FLAG, everyone=True)

    def sign_in(self):
        user = User.objects.create_user(
            username="rivers", email="rivers@example.org", password="sample-password-681", name="Rivers Collective"
        )
        self.client.force_login(user)
        return user

    def send(self, **fields):
        return self.client.post(self.url, fields, headers={"X-Requested-With": "XMLHttpRequest"})


class ContactRolloutTests(ContactPageTestCase):
    def test_the_page_keeps_the_v1_form_until_the_flag_is_on(self):
        response = self.client.get(self.url)

        self.assertTemplateUsed(response, "cms/contact.html")

    def test_the_page_uses_the_v2_shell_when_the_flag_is_on(self):
        self.turn_on_v2()

        response = self.client.get(self.url)

        self.assertTemplateUsed(response, "cms/contact_revamp.html")
        self.assertContains(response, 'data-ui-variant="v2"')
        self.assertContains(response, 'id="contact-page-config"')

    def test_a_visitor_gets_the_csrf_cookie_the_v2_page_sends_back(self):
        # The v2 page posts with fetch and reads the token from the cookie; it renders no form token.
        self.turn_on_v2()

        response = self.client.get(self.url)

        self.assertIn(settings.CSRF_COOKIE_NAME, response.cookies)


class ContactPageConfigTests(ContactPageTestCase):
    def page_config(self):
        self.turn_on_v2()
        return self.client.get(self.url).context["contact_page_config"]

    def test_a_visitor_writes_from_their_own_address(self):
        config = self.page_config()

        self.assertEqual(config["action"], self.url)
        self.assertIsNone(config["sender"])
        self.assertIsNone(config["recaptchaSiteKey"])

    def test_a_member_sends_as_their_account(self):
        self.sign_in()

        self.assertEqual(self.page_config()["sender"], {"name": "Rivers Collective", "email": "rivers@example.org"})

    @override_settings(RECAPTCHA_PUBLIC_KEY="sample-site-key", RECAPTCHA_PRIVATE_KEY="sample-secret")
    def test_the_page_receives_the_recaptcha_site_key_when_recaptcha_is_set_up(self):
        self.assertEqual(self.page_config()["recaptchaSiteKey"], "sample-site-key")


class ContactBackgroundSendTests(ContactPageTestCase):
    def test_a_visitor_message_is_sent_and_names_the_reply_address(self):
        response = self.send(name="Dara", from_email="dara@example.org", message="Hello Cinemata")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["success"], True)
        self.assertEqual(response.json()["replyTo"], "dara@example.org")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].reply_to, ["dara@example.org"])

    def test_a_member_message_replies_to_the_account_address(self):
        self.sign_in()

        response = self.send(message="Hello Cinemata")

        self.assertEqual(response.json()["replyTo"], "rivers@example.org")

    def test_a_message_without_a_name_email_or_text_returns_the_field_errors(self):
        response = self.send(name="", from_email="", message="")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()["errors"]), {"name", "from_email", "message"})
        self.assertEqual(len(mail.outbox), 0)

    def test_a_visitor_must_give_a_name(self):
        response = self.send(from_email="dara@example.org", message="Hello Cinemata")

        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.json()["errors"])
        self.assertEqual(len(mail.outbox), 0)

    def test_a_form_post_shows_the_v1_confirmation_while_the_flag_is_on(self):
        # A v1 form opened before the flag changed still posts without fetch.
        self.turn_on_v2()

        response = self.client.post(
            self.url, {"name": "Dara", "from_email": "dara@example.org", "message": "Hello Cinemata"}
        )

        self.assertTemplateUsed(response, "cms/contact.html")
        self.assertContains(response, "Message was queued. Thanks for contacting us.")

    def test_a_form_post_without_a_name_shows_the_v1_form_with_its_error(self):
        response = self.client.post(self.url, {"from_email": "dara@example.org", "message": "Hello Cinemata"})

        self.assertTemplateUsed(response, "cms/contact.html")
        self.assertContains(response, 'name="name"')
        self.assertContains(response, "This field is required.")
        self.assertContains(response, "Hello Cinemata")

    @override_settings(ANALYTICS_ENABLED=True)
    def test_a_sent_message_reports_the_contact_form_event(self):
        response = self.send(name="Dara", from_email="dara@example.org", message="Hello Cinemata")

        self.assertEqual([event["name"] for event in response.json()["analytics_events"]], ["contact_form_accepted"])
