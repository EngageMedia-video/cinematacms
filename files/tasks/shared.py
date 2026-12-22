"""The lock cache that more than one task module uses."""

from cms.cache_telemetry import owned_cache

scheduled_task_lock_cache = owned_cache.bind("scheduled_task_lock")
