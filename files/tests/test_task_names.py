"""Queued Celery messages name their task, so a task's registered name must survive every move."""

from django.test import SimpleTestCase

import files.tasks
from cms.celery import app

# Registered name -> (files.tasks attribute, queue), as registered before files/tasks.py became a package.
REGISTERED_TASKS = {
    "apply_visibility_schedules": ("apply_visibility_schedules", "short_tasks"),
    "check_running_states": ("check_running_states", "short_tasks"),
    "chunkize_media": ("chunkize_media", "short_tasks"),
    "cleanup_orphaned_draft_media": ("cleanup_orphaned_draft_media", "short_tasks"),
    "cleanup_orphaned_uploads": ("cleanup_orphaned_uploads", "short_tasks"),
    "clear_sessions": ("clear_sessions", "short_tasks"),
    "create_hls": ("create_hls", "long_tasks"),
    "dispatch_deferred_encodings": ("dispatch_deferred_encodings", "short_tasks"),
    "encode_media": ("encode_media", "long_tasks"),
    "get_list_of_popular_media": ("get_list_of_popular_media", "long_tasks"),
    "media_init": ("media_init", "short_tasks"),
    "produce_sprite_from_video": ("produce_sprite_from_video", "long_tasks"),
    "purge_playback_summaries": ("purge_playback_summaries", "short_tasks"),
    "recover_stalled_chunk_groups": ("recover_stalled_chunk_groups", "long_tasks"),
    "refresh_media_storage_usage": ("refresh_media_storage_usage_task", "short_tasks"),
    "save_user_action": ("save_user_action", "short_tasks"),
    "subscribe_user": ("subscribe_user", "short_tasks"),
    "sum_two_numbers_two": ("add_two", "long_tasks"),
    "update_listings_thumbnails": ("update_listings_thumbnails", "long_tasks"),
    "whisper_transcribe": ("whisper_transcribe", "whisper_tasks"),
}


class RegisteredTaskNameTests(SimpleTestCase):
    def test_every_files_task_keeps_its_registered_name(self):
        registered = {name for name, task in app.tasks.items() if task.__module__.startswith("files.tasks")}

        self.assertEqual(registered, set(REGISTERED_TASKS))

    def test_each_name_resolves_to_the_task_files_tasks_exports(self):
        # A files.tasks attribute is a proxy to the task in whichever Celery app is current, which a
        # test that re-imports cms.celery replaces, so compare names rather than task objects.
        for name, (attribute, queue) in REGISTERED_TASKS.items():
            with self.subTest(name=name):
                self.assertEqual(getattr(files.tasks, attribute).name, name)
                self.assertEqual(app.tasks[name].queue, queue)
