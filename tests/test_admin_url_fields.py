from django.contrib import admin
from django.test import RequestFactory, TestCase

from files.models import CommunityImpact
from users.models import User


class AdminURLFieldTests(TestCase):
    def test_an_address_typed_without_a_scheme_is_read_as_http(self):
        request = RequestFactory().get("/")
        request.user = User.objects.create_superuser(
            username="admin", email="admin@example.org", password="sample-password-875"
        )

        for model, field in ((User, "home_page"), (CommunityImpact, "url")):
            with self.subTest(model=model.__name__):
                form = admin.site.get_model_admin(model).get_form(request)

                self.assertEqual(form.base_fields[field].clean("example.org"), "http://example.org")
