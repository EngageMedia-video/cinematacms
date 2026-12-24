---
status: accepted
---

# Visibility schedule expiry is checked inline and permission caching has no partial toggle

Two access-control gaps arise from asynchronous state transitions and partial caching flags:

1. Relying solely on a periodic Celery task to transition a film whose `visibility_expires_at` has passed leaves the film accessible for up to a minute after its scheduled expiry.
2. `ENABLE_PERMISSION_CACHE` previously controlled only cache invalidation rather than cache reads and writes, so disabling it kept stale permission decisions cached without clearing them on state changes.

Permission evaluation therefore checks `visibility_expires_at` inline against the current time, enforcing expiry with zero scheduler delay. `ENABLE_PERMISSION_CACHE` is removed so permission caching and its invalidation hooks always operate together.

## Considered Options

- **Accept the ~1-minute Celery scheduler delay for `visibility_expires_at`.** Leaves timed screenings open briefly past their scheduled cutoff and depends on beat worker health for access enforcement.
- **Keep `ENABLE_PERMISSION_CACHE` and wire it to disable both reads and writes.** Preserves an operational knob that is unnecessary once cache invalidation is reliable and adds a second code path to test and maintain.

## Consequences

- A film with an expired `visibility_expires_at` is refused immediately on the next permission check, even if the periodic state-transition task has not yet run.
- Permission cache reads, writes, and invalidation cannot drift out of sync through configuration.
