from django.db import transaction
from django.test import RequestFactory, TestCase

from files.cache_utils import (
    clear_user_permission_cache,
    get_cached_permission,
    get_permission_cache_key,
    permission_cache,
)
from files.secure_media_views import check_media_access_permission
from files.tests.helpers import create_test_media, create_test_user


class RoleChangeClearsPermissionCacheTest(TestCase):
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

    def test_rolled_back_demotion_keeps_cached_access(self):
        manager = self.create_user_with_clean_cache(is_manager=True)
        self.assertTrue(self.check_access(manager))

        manager.is_manager = False
        with self.captureOnCommitCallbacks(execute=True), self.assertRaises(RuntimeError):
            with transaction.atomic():
                manager.save()
                raise RuntimeError("roll back the demotion")

        cached_grant = get_cached_permission(get_permission_cache_key(manager.id, self.private_media.uid))
        self.assertTrue(cached_grant)

    def test_saving_last_login_keeps_cached_access_without_extra_query(self):
        curator = self.create_user_with_clean_cache(is_curator=True)
        self.assertTrue(self.check_access(curator))

        with self.captureOnCommitCallbacks(execute=True), self.assertNumQueries(1):
            curator.save(update_fields=["last_login"])

        cached_grant = get_cached_permission(get_permission_cache_key(curator.id, self.private_media.uid))
        self.assertTrue(cached_grant)
