# Notifications

A Notification is a message to one Recipient about one Domain event. The
`notifications` app creates every Notification from a
[Domain event](domain-events.md): domain code emits the event inside its
transaction, apart from the upload and signup exceptions below, and the
notification handler turns it into notification types and Recipients after the commit. Issue
#1019 holds the design, #1148 the registry, #1149 the types that replaced
the legacy emails and #1150 the settings page. Terms follow [`GLOSSARY.md`](../../GLOSSARY.md).

```mermaid
flowchart LR
  view["Domain code: views, media operations, tasks, admin, signup"] -->|"emit() in the same transaction,<br/>except media.uploaded and user.registered"| event[("DomainEvent")]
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
| `category` | Settings page group, such as `comments` or `staff`. It must be defined with `define_category()`. |
| `default_channels` | Delivery channels for a user who has not chosen: `(IN_APP,)` or `(IN_APP, EMAIL)`. |
| `render` | `render(*, recipient, actor, target, context)` returns a `Rendered` with the in-app message, `action_url`, `metadata`, email subject and email body. |
| `user_can_disable` | `False` sends every default channel whatever the user chose, so the user cannot change the type. |
| `throttle_window` | Defaults to 5 minutes. `None` turns the throttle off. |
| `is_confirmation` | A Confirmation is the one notification an Actor gets about their own change. |
| `description` | Optional line under the label on the settings page. |
| `group` | Optional subheading inside the category on the settings page. Types with the same group sit together under it. |
| `shown_to` | Optional `shown_to(user) -> bool`. The settings page lists the type only for users it returns true for. `None` lists it for everyone. A hidden type still reaches the user, with their stored choice or its default. |

| Type | Event | Recipient | Can disable | Default channels |
|---|---|---|---|---|
| `comment`, `reply`, `mention` | `comment.posted` | owner, parent comment author, mentioned users | yes | in-app, email |
| `like` | `media.liked` | owner | yes | in-app |
| `added_to_playlist` | `media.added_to_playlist` | owner | yes | in-app |
| `follow`, `new_media` | none until the follow API exists | | yes | in-app, email / in-app |
| `media_uploaded` | `media.uploaded` | Staff | no | in-app, email |
| `upload_received` (Confirmation) | `media.uploaded` | owner | yes | in-app, email |
| `media_published` | `media.published` | owner, when the Actor is not the owner | yes | in-app, email |
| `visibility_changed` | `media.visibility_changed` | owner, when the Actor is not the owner | yes | in-app, email |
| `media_reported` | `media.reported` | Staff | no | in-app, email |
| `subtitle_generated` | `subtitle.generated` | owner | yes | in-app, email |
| `role_upgraded` | `user.role_changed`, when a role was added | the user | no | in-app, email |
| `user_registered` | `user.registered` | Staff | yes | in-app, email |
| `impact_moderation` | `community_impact.submitted`, `community_impact.edited` by the film's owner | moderators | no | in-app, email |
| `impact_on_film` | `community_impact.approved` | film owner, when someone else added the entry | yes | in-app, email |
| `impact_film_change` | `community_impact.edited` by a moderator, `community_impact.deleted` by a moderator | film owner, when someone else added the entry | yes | in-app, email |
| `impact_reviewed` | `community_impact.approved`, `community_impact.rejected`, `community_impact.edited` | entry contributor | yes | in-app, email |
| `impact_removed` | `community_impact.deleted` by a moderator | entry contributor | yes | in-app, email |
| `impact_thanked` | `community_impact.thanked` | entry contributor | yes | in-app |

Staff are active users with `is_manager` or `is_editor`. `ADMIN_EMAIL_LIST`
now only receives the contact form, which writes to addresses that are not
users.

### Where the events come from

| Event | Emitted by | Actor |
|---|---|---|
| `media.uploaded` | `uploader.views.record_upload`, after the insert, for a resumable (TUS) upload and for `POST /api/v1/media` | the uploader |
| `media.published` | `files/media_operations.py`, when it records Published | the Actor of the change that completed Listed, `None` for the system |
| `media.visibility_changed` | `files/media_operations.py`, for every change of Visibility | the Actor of the change, `None` for the schedule and reports |
| `media.reported` | `save_user_action`, in the transaction that stores the report and its count, once per reporter and media inside `REPORT_NOTIFICATION_WINDOW_SECONDS` | the reporter, `None` when signed out |
| `subtitle.generated` | `whisper_transcribe`, in the transaction that stores the subtitle | `None` |
| `user.role_changed` | `UserAdmin.save_model`, when a role field changed | the admin user |
| `user.registered` | allauth's `user_signed_up` signal, for a form or social signup | the new user |
| `community_impact.*` | `files/community_impact_events.py`, called by the film page and review page views in the transaction that saves or deletes the entry | the person who made the change |

Media created by a management command or the admin, and accounts created by an
admin or `createsuperuser`, record no upload or signup event.

Two events are recorded after their change commits, each in a transaction of
its own:

- `media.uploaded`: the Media insert cannot share a transaction with the event,
  because `media_init` runs inside the first `Media.save()` and queues
  encoding tasks that must find the committed row. If recording the event
  fails, the upload still succeeds, so a retry never stores a second Media.
- `user.registered`: allauth saves the account and only then sends
  `user_signed_up`, outside any transaction this code controls.

For these two, a crash between the change and the event, or a failure to record
the event, loses that change's notices: no event row exists for
`recover_domain_events` to dispatch.

Inside `one_edit()`, which the edit form and the admin use, an edit records at
most one `media.visibility_changed`, from the Visibility before the edit to the
one after it, and at most one `media.published`. The change that first makes a
Media Listed sets `published` in its `media.visibility_changed` payload, and the
owner hears about it only through `media_published`. Review decisions are not
Visibility changes. A review that makes a Media Listed for the first time
records `media.published`, so the owner gets `media_published`; any other
review decision notifies nobody. The payload's `reason` tells the owner
why the system changed the Visibility: `schedule`, `reports`, or empty.

`media_published`, `visibility_changed` and `role_upgraded` have no throttle,
because each notification stands for one change.

For community impact, `files/community_impact_events.py` compares the entry
before and after a save and records one event: `submitted` (with `resubmitted`
when an edit sent a published entry back to review), `approved` (with
`with_edits`), `rejected`, `edited` (with `by_owner`), `deleted` or `thanked`.
The handlers in `notifications/event_handlers.py` find the entry and call
`notifications/community_impact.py`, which picks the Recipients. A deleted
entry is gone, so `community_impact.deleted` carries a snapshot of its uid,
film, contributor and category, and the notices render from that snapshot.
Several entries share a film's link, so these types turn the `action_url`
throttle off. Their `source_key` names the entry, the event and the Domain
event's id, and `notifications/community_impact.py` applies its own five-minute
throttle per entry and event while the earlier notification is unread.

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
turned email off before it went out. Push is a follow-up (#1151).

Each channel is delivered on its own. A Recipient who chose email only still
gets a row, with `in_app` set to false: it backs the duplicate check, the
throttle and the email's send-time check, and the in-app list, the unread count
and both mark-read endpoints leave it out. A Recipient without an email address
gets no email; when email was their only channel, `notify()` stores nothing and
reports the type as off. An address the outbox rejects is found only when the
email is built, so an email-only notification to it reaches no channel.

## Preferences

`NotificationPreference.channels_by_type` stores only the user's overrides, for
example `{"comment": ["in_app", "email"], "like": []}`. An empty list means off.
A missing type follows its `default_channels`. Each Delivery channel is chosen
on its own, so `["email"]` means email only. A stored choice for a type that
cannot be disabled is ignored. A user who has never saved a
preference and turned off "Notify me about comments on my content" on the
account form starts with `{"comment": []}`.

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

Before migration `notifications.0005`, a stored list with email but no in-app
also delivered in-app. `0005` writes in-app into each such list, so every user
keeps what they got. It also adds `Notification.in_app` with a database
default, so the previous release can keep inserting rows. After a rollback of
the code, the previous release shows email-only notifications in the in-app
list and reads a stored `["email"]` as in-app plus email.

## Settings page

`GET /api/v2/notifications/preferences/` returns the settings page for the
signed-in user, built from the registry. A type added to `catalog.py` appears
on the page with no frontend change. It replaces the v1 API at
`/api/v1/notifications/preferences/`, which returned one field per type, such
as `on_comment`, and was removed in #1150.

```json
{
  "delivery_channels": [{"key": "in_app", "label": "App"}, {"key": "email", "label": "Email"}],
  "categories": [
    {
      "key": "comments",
      "label": "Comments",
      "types": [
        {"key": "comment", "label": "New comment on your media", "description": "", "group": "", "user_can_disable": true, "channels": ["in_app", "email"]}
      ]
    }
  ]
}
```

Categories appear in the order `catalog.py` defines them, and types in the
order of their `define()` calls. The page leaves out every type whose
`shown_to` returns false for the user, and a category with no type left.
Only Staff see the Staff types (`media_uploaded`, `media_reported` and
`user_registered`), because only Staff receive them: their `shown_to` is
`catalog.is_staff_member()`, the same rule `staff_members()` applies when it
picks the Recipients. The page heads their group "Moderators", though the
code and `GLOSSARY.md` still call these users Staff, until the site-wide terms
review settles the word users see. Nobody sees `follow` or `new_media`, because nothing
sends them until the follow API exists (#863), so the Following category does
not appear. Nobody sees `reply` either: no screen posts a reply to a comment,
though the comment API still accepts a `parent`, and a reply posted through it
still notifies the parent comment's author. For Community Impact, admins and editors (superusers, managers and editors) see
only "Impact you added was reviewed" and "Thanks for impact you added". Everyone
else, curators included, also sees the film owner's rows and "Impact you added
was deleted". Nobody sees `impact_moderation`, which moderators always get.

`PATCH` takes the types to change and returns the page:
`{"channels_by_type": {"like": [], "comment": ["email"]}}`. Types left out
keep their choice. The request fails with 400, and saves nothing, when it names
an unknown type, an unknown or repeated Delivery channel, any change to a type
that cannot be disabled, or any change to a type that the user's page leaves
out.

The page shows one checkbox per Delivery channel, and each turns on and off on
its own. A type with no channel ticked is off. A type that cannot be disabled
shows every channel ticked and locked, with "App and Email are always on". A
type's `description` shows under its label, and each `group` shows as a
subheading above the first type in it.

`notifications/tests/test_role_coverage.py` checks, for every combination of
the five role flags, active and inactive, that the page lists a type exactly
when the user can receive it, and that the Recipient queries match the same
table.

## Behaviour changes in the settings page role fix

Copy these into the same release notes:

- Only managers and editors see the upload, report and signup rows on the
  notification settings page. Other users never received those notifications.
- That group's heading reads "Moderators" instead of "Staff".
- The Following rows ("Someone followed you" and "New upload from someone you
  follow") are no longer shown, because following is not available yet.
- The "Reply to your comment" row is no longer shown, because replying to a
  comment is not available.

## Behaviour changes in the #1150 follow-up

Copy these into the same release notes:

- App and Email are separate choices. A user can get a notification by email
  only; it does not appear in their in-app notifications.
- Unticking every channel of a type turns it off.
- Choices saved before keep what they delivered.

## Behaviour changes in #1150

Copy these into the same release notes:

- The notification settings page lists every notification type by group, with
  an App and an Email checkbox for each.
- Staff upload and report notices, and the role change notice, are always sent
  in-app and by email. Choices users saved for them earlier no longer count.
- The v1 preferences API at `/api/v1/notifications/preferences/` is removed.
  Use `/api/v2/notifications/preferences/`.

## Behaviour changes in #1149

Copy these into the release notes of the release that ships #1149. That
release must also ship #1150, whose settings page holds the preferences these
notes describe.

- Owners and Staff get in-app notifications, with preferences on the
  notification settings page, for the notices that used to be email only.
- Upload, report and signup notices go to managers and editors instead of
  `ADMIN_EMAIL_LIST`. Signup notices can be turned off; upload and report
  notices cannot.
- Owners no longer get the "published" notice for their own publish. A
  scheduled publish sends one.
- Owners now hear when the schedule, reports or Staff change a film's
  Visibility. The schedule-close notice is sent only when the schedule changed
  the Visibility. If the owner already applied the after-expiry state by saving
  the edit form, nothing is sent.
- Media created by a management command no longer sends an upload notice.
- A role change made in the admin by any admin user, not only a superuser, now
  notifies the user about added roles.
- The `USERS_NOTIFICATIONS` and `ADMINS_NOTIFICATIONS` settings are removed. A
  deployment that overrode them in `local_settings.py` should delete the
  override.

## Add a notification type

1. Reuse the Domain event that describes the change, or add one as
   [Domain events](domain-events.md#add-an-event-type) describes, and emit it
   where the change is made.
2. Add a `NotificationSpec` with its `render` function to
   `notifications/catalog.py`. Its `category` places it on the settings page.
   Never put data in the message that the Recipient may not see.
3. Call `notify()` or `notify_many()` from a `@handles` function in
   `notifications/event_handlers.py`, with a `source_key` built from the domain
   fact.
4. Run `python manage.py makemigrations notifications` for the new
   `notification_type` choice. The preference table needs no change.
5. Test the handler end to end: post through the view with on-commit callbacks
   running, then assert the rows and the email handed to the email channel.
