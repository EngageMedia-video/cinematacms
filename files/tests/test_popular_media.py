from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from actions.models import MediaAction
from cms.scheduled_jobs import SCHEDULED_JOBS
from files import tasks
from files.methods import popular_media_cache, show_recommended_media
from files.tests.helpers import create_test_media, create_test_user


class PopularMediaScheduleTests(SimpleTestCase):
    def test_beat_runs_the_popular_media_task_once_every_ten_hours(self):
        entry = settings.CELERY_BEAT_SCHEDULE["get_list_of_popular_media"]

        self.assertEqual(entry["task"], tasks.get_list_of_popular_media.name)
        self.assertEqual(entry["schedule"].minute, {0})
        self.assertEqual(entry["schedule"].hour, {0, 10, 20})

    def test_a_missed_run_alerts_once_the_cached_list_can_have_expired(self):
        self.assertEqual(SCHEDULED_JOBS["get_list_of_popular_media"].absence_seconds, tasks.POPULAR_MEDIA_CACHE_SECONDS)


class GetListOfPopularMediaTests(TestCase):
    def setUp(self):
        popular_media_cache.delete("popular_media_ids")
        self.addCleanup(popular_media_cache.delete, "popular_media_ids")
        user = create_test_user()
        self.watched = create_test_media(user)
        self.liked = create_test_media(user)
        create_test_media(user)
        MediaAction.objects.create(media=self.watched, action="watch")
        MediaAction.objects.create(media=self.liked, action="like")

    def test_recommended_media_comes_from_the_computed_list(self):
        result = tasks.get_list_of_popular_media()

        self.assertEqual(result, {"outcome": "succeeded", "processed": 3, "changed": 2})
        self.assertCountEqual(
            popular_media_cache.get("popular_media_ids"),
            [self.watched.friendly_token, self.liked.friendly_token],
        )
        self.assertCountEqual(show_recommended_media(request=None), [self.watched, self.liked])

    def test_a_failed_cache_write_reports_a_failed_run(self):
        with mock.patch.object(tasks.popular_media_cache, "set", return_value=False):
            result = tasks.get_list_of_popular_media()

        self.assertEqual(
            result,
            {"outcome": "failed", "reason_code": "dependency_unavailable", "processed": 3, "failed": 1},
        )
        self.assertIsNone(popular_media_cache.get("popular_media_ids"))
