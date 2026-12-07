# Notifications

A Notification is a message to one Recipient about one Domain event. The
`notifications` app creates every Notification from a
[Domain event](domain-events.md): domain code emits the event inside its
transaction, and the notification handler turns it into notification types and
Recipients after the commit. Issue #1019 holds the design and #1148 this part
of it. Terms follow [`GLOSSARY.md`](../../GLOSSARY.md).

```mermaid
flowchart LR
  view["View: comment, like, playlist add"] -->|"emit() in the same transaction"| event[("DomainEvent")]
  event -->|worker| handler["notifications/event_handlers.py"]
  handler -->|"notify() or notify_many()"| row[("Notification row = in-app")]
  row -->|email chosen| outbox[("email_delivery outbox,<br/>re-checks the preference at send")]
```

In-app notifications appear a few seconds after the action, once a worker runs
the handler, instead of during the request.

## Types

`notifications/catalog.py` defines one `NotificationSpec` per type, and
`NotificationType` choices are built from it.

| Field | Meaning |
|---|---|
| `key` | Stable value stored in `Notification.notification_type`, at most 20 characters. Never rename it. |
| `label` | Name shown on the settings page. |
| `category` | Settings page group, such as `comments` or `staff`. |
| `default_channels` | Delivery channels for a user who has not chosen: `(IN_APP,)` or `(IN_APP, EMAIL)`. |
| `render` | `render(*, recipient, actor, target, context)` returns a `Rendered` with the in-app message, `action_url`, `metadata`, email subject and email body. |
| `user_can_disable` | `False` keeps the in-app notification whatever the user chose. Email stays the user's choice. |
| `throttle_window` | Defaults to 5 minutes. `None` turns the throttle off. |
| `is_confirmation` | A Confirmation is the one notification an Actor gets about their own change. |

| Type | Event | Recipient | Can disable | Default channels |
|---|---|---|---|---|
| `comment`, `reply`, `mention` | `comment.posted` | owner, parent comment author, mentioned users | yes | in-app, email |
| `like` | `media.liked` | owner | yes | in-app |
| `added_to_playlist` | `media.added_to_playlist` | owner | yes | in-app |
| `follow`, `new_media` | none until the follow API exists | | yes | in-app, email / in-app |
| `media_uploaded`, `media_reported` | none until #1149 | staff | no | in-app, email |
| `role_upgraded` | none until #1149 | the user | no | in-app, email |

For `comment.posted`, each person gets at most one notification. The handler
tries `mention`, then `reply`, then `comment`, and stops at the first type that
applies to the person and that they have not turned off. A person who already
has a notification for the comment, of any type, is skipped, so a retry after
they changed a preference does not add a second one.

## Rules

`notifications.services.notify(type, recipient, *, actor, target, source_key, context)`
creates one notification. `notify_many()` applies the same rules to many
Recipients, with one preference query per batch of 500 and one bulk insert. Both
skip a Recipient when:

1. the Recipient is the Actor, unless the type is a Confirmation;
2. the Recipient turned the type off;
3. the Recipient already has this type for this `source_key`;
4. the throttle applies: the Recipient got this type from the same Actor about
   the same target, identified by the `action_url`, inside the type's window.
   A change with no Actor is never throttled.

The `source_key` names the domain fact, such as `comment:42` or
`playlist_media:7`. A unique constraint on
`(recipient, notification_type, source_key)` makes a repeated handler run
harmless. Rows created before #1148 have no `source_key`.

## Delivery channels

`notifications/channels.py` holds one `DeliveryChannel` per channel. The
`Notification` row is the in-app notification. The email channel hands the
rendered email to the `email_delivery` outbox in the handler's transaction, and
`deliver_email` skips the send with `preference_changed` when the Recipient
turned email off before it went out. A recipient without an email address, or
with one the outbox rejects, still gets the in-app notification. Push is a
follow-up (#1151).

## Preferences

`NotificationPreference.channels_by_type` stores only the user's overrides, for
example `{"comment": ["in_app", "email"], "like": []}`. An empty list means off.
A missing type follows its `default_channels`. Email without in-app is stored
as in-app plus email. A user who has never saved a preference and turned off
"Notify me about comments on my content" on the account form starts with
`{"comment": []}`.

The v1 API at `/api/v1/notifications/preferences/` keeps its shape until the
settings page moves to the registry in #1150. It maps each field onto
`channels_by_type`:

| v1 field | Type |
|---|---|
| `on_comment` | `comment` |
| `on_reply` | `reply` |
| `on_like` | `like` |
| `on_follow` | `follow` |
| `on_mention` | `mention` |
| `on_new_media_from_following` | `new_media` |
| `on_added_to_playlist` | `added_to_playlist` |

| v1 value | Channels |
|---|---|
| `none` | `[]` |
| `in_app` | `["in_app"]` |
| `email` | `["in_app", "email"]` |

Migration `notifications.0003` copies every stored per-type column that differs
from its default into `channels_by_type`. It also drops the `filter_topics` and
`filter_categories` columns that #1145 left behind.

The per-type columns leave the model but stay in the table, so processes of the
previous release keep working between `migrate` and the restart, and after a
rollback of the code. Each column has a database default, and so does
`channels_by_type`, so rows that either release inserts satisfy `NOT NULL`. A
database trigger copies each old column that a process of the previous release
changes into `channels_by_type`, so a choice saved there after the copy runs is
kept. This release never writes the old columns, so they are stale for any
choice saved here; after a rollback of the code, the previous release shows
those stale values. A later release drops the columns, the trigger and its
function. The reverse of `0003` restores
the columns from `channels_by_type`.

## Add a notification type

1. Reuse the Domain event that describes the change, or add one as
   [Domain events](domain-events.md#add-an-event-type) describes, and emit it
   where the change is made.
2. Add a `NotificationSpec` with its `render` function to
   `notifications/catalog.py`. Never put data in the message that the
   Recipient may not see.
3. Call `notify()` or `notify_many()` from a `@handles` function in
   `notifications/event_handlers.py`, with a `source_key` built from the domain
   fact.
4. Run `python manage.py makemigrations notifications` for the new
   `notification_type` choice. The preference table needs no change.
5. Test the handler end to end: post through the view with on-commit callbacks
   running, then assert the rows and the email handed to the email channel.
