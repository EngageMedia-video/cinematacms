from django.db import transaction
from django.test import RequestFactory, TestCase

from files.cache_utils import (
    clear_media_permission_cache,
    clear_user_permission_cache,
    get_cached_permission,
    get_elevated_access_cache_key,
    get_permission_cache_key,
    permission_cache,
)
from files.secure_media_views import check_media_access_permission
from files.tests.helpers import create_test_media, create_test_user
from users.models import User


class RoleChangePermissionCacheTest(TestCase):
    def setUp(self):
        if not permission_cache.supports("delete_pattern"):
            self.skipTest("Cache backend does not support pattern deletion")
        owner = create_test_user()
        self.private_media = create_test_media(owner, state="private")

    def check_access(self, user):
        request = RequestFactory().get("/media")
        request.user = user
        request.session = {}
        return check_media_access_permission(request, self.private_media)

    def create_user_with_clean_cache(self, **roles):
        user = create_test_user(**roles)
        clear_user_permission_cache(user.id)
        self.addCleanup(clear_user_permission_cache, user.id)
        return user

    def test_demoted_manager_loses_cached_access_to_private_media(self):
        manager = self.create_user_with_clean_cache(is_manager=True)
        self.assertTrue(self.check_access(manager))

        manager.is_manager = False
        with self.captureOnCommitCallbacks(execute=True):
            manager.save()

        self.assertFalse(self.check_access(manager))

    def test_promoted_editor_gains_access_to_private_media_at_once(self):
        member = self.create_user_with_clean_cache()
        self.assertFalse(self.check_access(member))

        member.is_editor = True
        with self.captureOnCommitCallbacks(execute=True):
            member.save(update_fields=["is_editor"])

        self.assertTrue(self.check_access(member))

    def test_request_holding_the_old_manager_cannot_regrant_access_after_demotion(self):
        manager = self.create_user_with_clean_cache(is_manager=True)
        in_flight_manager = User.objects.get(pk=manager.pk)

        manager.is_manager = False
        with self.captureOnCommitCallbacks(execute=True):
            manager.save()
        self.assertTrue(self.check_access(in_flight_manager))

        self.assertFalse(self.check_access(User.objects.get(pk=manager.pk)))

    def test_demotion_by_queryset_update_denies_the_next_request(self):
        manager = self.create_user_with_clean_cache(is_manager=True)
        self.assertTrue(self.check_access(manager))

        User.objects.filter(pk=manager.pk).update(is_manager=False)

        self.assertFalse(self.check_access(User.objects.get(pk=manager.pk)))

    def test_rolled_back_demotion_keeps_access(self):
        manager = self.create_user_with_clean_cache(is_manager=True)
        self.assertTrue(self.check_access(manager))

        manager.is_manager = False
        with self.captureOnCommitCallbacks(execute=True), self.assertRaises(RuntimeError):
            with transaction.atomic():
                manager.save()
                raise RuntimeError("roll back the demotion")

        self.assertTrue(self.check_access(User.objects.get(pk=manager.pk)))

    def test_saving_last_login_keeps_access(self):
        curator = self.create_user_with_clean_cache(is_curator=True)
        self.assertTrue(self.check_access(curator))

        with self.captureOnCommitCallbacks(execute=True):
            curator.save(update_fields=["last_login"])

        self.assertTrue(self.check_access(User.objects.get(pk=curator.pk)))

    def test_clearing_one_users_media_cache_removes_their_cached_decisions(self):
        manager = self.create_user_with_clean_cache(is_manager=True)
        self.assertTrue(self.check_access(manager))

        clear_media_permission_cache(self.private_media.uid, manager.id)

        self.assertIsNone(get_cached_permission(get_permission_cache_key(manager, self.private_media.uid)))
        self.assertIsNone(get_cached_permission(get_elevated_access_cache_key(manager, self.private_media.uid)))
