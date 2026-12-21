"""Role and permission transitions: who can grant a role, who can edit or delete an account."""

from typing import Any

from django.contrib import admin
from django.test import RequestFactory, override_settings
from django.urls import reverse

from events.models import DomainEvent

from .admin import UserAdmin
from .models import User
from .tests_support import PASSWORD, ProfileMediaRootTestCase, UsersTestCase


class AdminRoleChangeTest(UsersTestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            username="siteadmin", email="admin@example.com", password=PASSWORD
        )
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)
        self.request: Any = RequestFactory().post("/admin/users/user/")
        self.request.user = self.admin_user
        self.model_admin = UserAdmin(User, admin.site)

    def _save(self, user, change=True):
        self.model_admin.save_model(self.request, user, form=None, change=change)

    def _role_events(self):
        return list(DomainEvent.objects.filter(type="user.role_changed").order_by("occurred_at"))  # pyright: ignore[reportAttributeAccessIssue]

    def test_granting_roles_records_who_granted_which_roles(self):
        self.member.is_curator = True
        self.member.advancedUser = True
        self._save(self.member)

        [event] = self._role_events()
        self.assertEqual(event.actor, self.admin_user)
        self.assertEqual(
            event.payload,
            {"user_id": self.member.pk, "added_roles": ["advancedUser", "is_curator"], "removed_roles": []},
        )

    def test_revoking_a_role_records_it_as_removed(self):
        User.objects.filter(pk=self.member.pk).update(is_manager=True)
        self.member.refresh_from_db()

        self.member.is_manager = False
        self._save(self.member)

        [event] = self._role_events()
        self.assertEqual(event.payload["added_roles"], [])
        self.assertEqual(event.payload["removed_roles"], ["is_manager"])

    def test_swapping_one_role_for_another_records_both(self):
        User.objects.filter(pk=self.member.pk).update(is_editor=True)
        self.member.refresh_from_db()

        self.member.is_editor = False
        self.member.is_manager = True
        self._save(self.member)

        [event] = self._role_events()
        self.assertEqual(event.payload["added_roles"], ["is_manager"])
        self.assertEqual(event.payload["removed_roles"], ["is_editor"])

    def test_a_save_that_changes_no_role_records_nothing(self):
        self.member.name = "Renamed Member"
        self._save(self.member)

        self.assertEqual(self._role_events(), [])
        self.member.refresh_from_db()
        self.assertEqual(self.member.name, "Renamed Member")

    def test_creating_an_account_with_a_role_records_no_role_change(self):
        new_user = User(username="newcurator", email="new@example.com", is_curator=True)
        self._save(new_user, change=False)

        self.assertTrue(User.objects.filter(username="newcurator", is_curator=True).exists())
        self.assertEqual(self._role_events(), [])


class EditProfileRoleBoundaryTest(ProfileMediaRootTestCase):
    ROLE_FLAGS = ("advancedUser", "is_editor", "is_manager", "is_curator")

    def setUp(self):
        super().setUp()
        self.member = User.objects.create_user(
            username="member", email="member@example.com", password=PASSWORD, name="Member"
        )
        self.other = User.objects.create_user(username="other", email="other@example.com", password=PASSWORD)
        self.manager = User.objects.create_user(
            username="manager", email="manager@example.com", password=PASSWORD, is_manager=True
        )
        self.superuser = User.objects.create_superuser(username="root", email="root@example.com", password=PASSWORD)

    def _edit(self, editor, target, **extra):
        self.client.force_login(editor)
        data = {"name": target.name or target.username, "email": target.email, **extra}
        return self.client.post(
            reverse("edit_user", kwargs={"username": target.username}),
            data,
            headers={"x-requested-with": "XMLHttpRequest"},
        )

    def _roles(self, user):
        user.refresh_from_db()
        return {flag: getattr(user, flag) for flag in self.ROLE_FLAGS}

    def test_a_member_cannot_grant_themselves_a_role(self):
        response: Any = self._edit(self.member, self.member, **dict.fromkeys(self.ROLE_FLAGS, "on"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(self._roles(self.member), dict.fromkeys(self.ROLE_FLAGS, False))

    def test_a_manager_can_edit_another_profile_but_cannot_grant_roles(self):
        response: Any = self._edit(self.manager, self.member, name="Changed By Manager", is_editor="on")

        self.assertTrue(response.json()["success"])
        self.member.refresh_from_db()
        self.assertEqual(self.member.name, "Changed By Manager")
        self.assertFalse(self.member.is_editor)

    def test_a_superuser_can_grant_and_revoke_roles_from_the_edit_page(self):
        self._edit(self.superuser, self.member, is_editor="on", is_curator="on")
        self.assertEqual(
            self._roles(self.member),
            {"advancedUser": False, "is_editor": True, "is_manager": False, "is_curator": True},
        )

        self._edit(self.superuser, self.member, is_curator="on")
        self.assertEqual(
            self._roles(self.member),
            {"advancedUser": False, "is_editor": False, "is_manager": False, "is_curator": True},
        )

    def test_a_member_cannot_edit_another_members_profile(self):
        response = self._edit(self.member, self.other, name="Hijacked")

        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.other.refresh_from_db()
        self.assertNotEqual(self.other.name, "Hijacked")

    def test_an_anonymous_visitor_is_sent_to_sign_in(self):
        response = self.client.get(reverse("edit_user", kwargs={"username": self.member.username}))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("account_login")))

    def test_an_unknown_username_sends_the_editor_home(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("edit_user", kwargs={"username": "nobody"}))

        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_the_edit_page_shows_role_toggles_to_a_superuser_only(self):
        url = reverse("edit_user", kwargs={"username": self.member.username})

        self.client.force_login(self.member)
        member_page: Any = self.client.get(url)
        self.assertIsNone(member_page.context["edit_profile_page_config"]["values"]["roles"])

        self.client.force_login(self.superuser)
        superuser_page: Any = self.client.get(url)
        self.assertEqual(
            superuser_page.context["edit_profile_page_config"]["values"]["roles"],
            {"advancedUser": False, "is_curator": False, "is_editor": False, "is_manager": False},
        )


class UserDetailPermissionTest(UsersTestCase):
    def setUp(self):
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)
        self.other = User.objects.create_user(username="other", email="other@example.com", password=PASSWORD)
        self.manager = User.objects.create_user(
            username="manager", email="manager@example.com", password=PASSWORD, is_manager=True
        )
        self.url = reverse("api_get_user", kwargs={"username": self.member.username})

    def test_anyone_can_read_a_profile(self):
        response: Any = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["username"], "member")

    def test_reading_an_unknown_profile_says_so(self):
        response: Any = self.client.get(reverse("api_get_user", kwargs={"username": "nobody"}))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "user does not exist"})

    def test_an_anonymous_visitor_cannot_delete_an_account(self):
        response = self.client.delete(self.url)

        self.assertEqual(response.status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.member.pk).exists())

    def test_a_member_cannot_delete_another_members_account(self):
        self.client.force_login(self.other)
        response: Any = self.client.delete(self.url)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "not enough permissions"})
        self.assertTrue(User.objects.filter(pk=self.member.pk).exists())

    def test_a_member_can_delete_their_own_account(self):
        self.client.force_login(self.member)
        response = self.client.delete(self.url)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.member.pk).exists())

    def test_a_manager_can_delete_another_members_account(self):
        self.client.force_login(self.manager)
        response = self.client.delete(self.url)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.member.pk).exists())


class AdminMFAMiddlewareTest(UsersTestCase):
    admin_path = "/admin/"

    def setUp(self):
        self.superuser = User.objects.create_superuser(username="root", email="root@example.com", password=PASSWORD)
        self.member = User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)

    @override_settings(MFA_ENFORCE_ON_PATHS=["/admin/"], MFA_REQUIRED_ROLES=["superuser"])
    def test_an_anonymous_visitor_to_the_admin_is_sent_to_sign_in(self):
        response = self.client.get(self.admin_path)

        self.assertRedirects(response, "/accounts/login/", fetch_redirect_response=False)

    @override_settings(MFA_ENFORCE_ON_PATHS=["/admin/"], MFA_REQUIRED_ROLES=["superuser"])
    def test_a_superuser_without_mfa_is_sent_to_set_it_up(self):
        self.client.force_login(self.superuser)
        response = self.client.get(self.admin_path)

        self.assertRedirects(response, "/accounts/2fa/totp/activate", fetch_redirect_response=False)

    @override_settings(MFA_ENFORCE_ON_PATHS=["/admin/"], MFA_REQUIRED_ROLES=["superuser"])
    def test_a_member_whose_role_needs_no_mfa_reaches_the_admin_itself(self):
        self.client.force_login(self.member)
        response = self.client.get(self.admin_path)

        # The admin, not the middleware, answers: it asks a non-staff member to sign in as staff.
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("2fa", response["Location"])
        self.assertTrue(response["Location"].startswith("/admin/login/"))

    @override_settings(MFA_ENFORCE_ON_PATHS=["/admin/"], MFA_REQUIRED_ROLES=["superuser"])
    def test_pages_outside_the_enforced_paths_are_not_gated(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("api_get_user", kwargs={"username": self.member.username}))

        self.assertEqual(response.status_code, 200)
