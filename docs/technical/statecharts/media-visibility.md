# Media visibility, Listed and Published

These are the rules that `files/tests/test_media_state_machine.py` checks in any order of changes. If you change a
rule, change the test's model and this chart together.

There is no stored `listable` column. A Media is **Listed** while all three listing columns hold their Listed
values: `state = public`, `is_reviewed = true` and `encoding_status = success` (`LISTED_CONDITION` in
`files/models/media.py`). Only `files/media_operations.py` writes those columns (ADR 0002). The visibility window never
changes Listed by itself. The scheduler (`apply_visibility_schedules`) changes `state`, and Listed follows from that.

## Listed and Published

```mermaid
stateDiagram-v2
    direction LR
    [*] --> NeverListed: upload
    NeverListed --> Listed: a change completes Listed, records Published
    Listed --> UnlistedAfterPublish: a change of any listing column
    UnlistedAfterPublish --> Listed: a change completes Listed, records nothing

    note right of Listed
        Listed means state public, reviewed,
        and encoding success. Published is
        published_at and published_by, set once,
        with media.published.
    end note
```

- A change outside `one_edit()` records Published when it makes the Media Listed for the first time. A change of
  `state` also emits one `media.visibility_changed`. Its `published` flag is true when the same change recorded
  Published.
- Inside `one_edit()` (and `change_listing()`) the edit records at most one Published and one
  `media.visibility_changed` per Media, when the edit ends. Published needs the Media to end the edit Listed, and it
  names the Actor of the change that last made it Listed. The event goes from the Visibility before the edit to the
  one after it, with the Actor and reason of the last Visibility change. It is not emitted when the two are equal.
- `change_listing()` runs changes that take the Media out of the listings before changes that put it in. An encoding
  change counts as the system's, with no Actor.
- An edit that raises leaves nothing behind: no column change, no Published, no event.

## Visibility window

```mermaid
stateDiagram-v2
    direction LR
    [*] --> NoWindow
    NoWindow --> Scheduled: schedule
    Scheduled --> Scheduled: schedule again
    Scheduled --> NoWindow: clear
    Scheduled --> NoWindow: tick at or after the end

    state Scheduled {
        direction LR
        [*] --> BeforeStart: before the start
        [*] --> Active: from the start, before the end
        [*] --> Ended: at or after the end
        BeforeStart --> Active: tick reaches the start
    }

    note right of BeforeStart: state = private
    note right of Active
        state = chosen Visibility,
        or the current one when none was chosen
    end note
    note right of Ended: state = after-expiry Visibility, default private
```

- A schedule stores `visibility_start_date`, `visibility_expires_at`, `visibility_after_expiry` and
  `visibility_window_state`, then applies the Visibility the window gives now, with the editor as Actor.
  Scheduling again replaces the window.
- Each scheduler tick sets `state` to the window's Visibility at that moment, with no Actor and reason `schedule`:
  `private` before the start, the chosen Visibility inside the window, and `visibility_after_expiry` (default
  `private`) once `now >= visibility_expires_at`. A tick at or after the end applies the after-expiry Visibility and
  then clears the window, so the Media leaves the scheduler's scan. `clear` removes the window and keeps `state`.
- Current behaviour, which the test models as it is: a window still in force wins at the next tick. A Visibility
  change made another way, including the `reports` auto-hide, is set back to the window's Visibility.

## Domain event outbox

Each `media.published` and `media.visibility_changed` gets one handler run per handler. Delivery is at least once:
a message can arrive twice, be lost and recovered by `recover_domain_events`, or fail and be replayed by
`replay_domain_event_runs`. The owner still gets one notification, and one email, per change:

- `media.published` gives one `media_published`, unless the owner was the Actor.
- `media.visibility_changed` gives one `visibility_changed`, unless the owner was the Actor or the same change was
  the first publish, which `media_published` already reports.
