# Community Impact notifications

This page lists every notification that a change to a Community Impact entry
sends. QA can use the [notification flow](#notification-flow) table as a test
checklist.

The code is the source of truth:

- `files/community_impact_events.py` decides which event a save or a delete
  is, and records it as a `community_impact.*` Domain event.
- `notifications/event_handlers.py` and `notifications/community_impact.py`
  pick the recipients after the save commits.
- `notifications/catalog.py` holds the message copy and each card type's
  default channels.

## Roles

| Role | Who it is |
|---|---|
| Moderator | Any active superuser, manager, editor, or curator. Moderators manage entries at `/manage/film-impact`. |
| Film owner | The user who uploaded the film. |
| Contributor | The user who added the entry. |
| Trusted user | A user with the Trusted User flag (`advancedUser`). |

Set the role flags (`is_manager`, `is_editor`, `is_curator`, `advancedUser`)
on the user in the Django admin.

## Entry status

| Action | Resulting status |
|---|---|
| A moderator adds an entry. | Published at once. |
| A trusted user adds an entry to their own film. | Published at once. |
| Anyone else adds an entry. | Waits for review. |
| A moderator edits an entry. | Unchanged. |
| A trusted user edits an entry on their own film. | Unchanged. |
| Anyone else edits a published entry. | Back to review. |

The film page never lists rejected entries, so nobody can edit one there.

## Notification flow

Each step below sends one card to each listed recipient. Steps with two rows
send both cards. In steps 1, 6, 7, and 8, the person who acts is not a
moderator. A moderator's action follows steps 2 to 5, 9, and 10. Step 11
applies to any film owner.

Placeholders in the messages:

- `{contributor}` is the contributor's full name, or their username when the
  name is empty.
- `{owner}` is the film owner's full name, or their username when the name is
  empty.
- `{film}` is the film's title.

Links:

- **Film page**: `/view?m=<friendly_token>&tab=impact`. It opens the film on
  its Community Impact tab.
- **Review page**: `/manage/film-impact/<uid>/review`.

Senders:

- **Actor**: the card shows the person who acted.
- **Cinemata**: the card shows Cinemata and hides which moderator acted.

| Step | Trigger | Recipient | Card type | Message | Link | Sender |
|---|---|---|---|---|---|---|
| 1 | A user who is not a moderator adds an entry that waits for review. | Each moderator | `impact_moderation` | {contributor} added a new impact story to {film}. It’s ready for your review. | Review page | Actor |
| 2 | A moderator adds an entry. It is published at once. | Film owner | `impact_on_film` | A new impact story from {contributor} has been approved and is now published on {film}. | Film page | Cinemata |
| 3 | A moderator approves a waiting entry without changing its content. | Film owner | `impact_on_film` | A new impact story from {contributor} has been approved and is now published on {film}. | Film page | Cinemata |
| 3 | | Contributor | `impact_reviewed` | Your impact story on {film} has been approved by a moderator. It is now published. | Film page | Cinemata |
| 4 | A moderator approves a waiting entry after a moderator changed its content, earlier or in the same save. | Film owner | `impact_on_film` | A new impact story from {contributor} has been approved with minor edits by a moderator. It is now published on {film}. | Film page | Cinemata |
| 4 | | Contributor | `impact_reviewed` | Your impact story on {film} has been approved with minor edits by a moderator. | Film page | Cinemata |
| 5 | A moderator rejects a waiting entry. | Contributor | `impact_reviewed` | Your impact story on {film} wasn’t approved. Check the helper texts for guidance. Feel free to try again. | Film page | Cinemata |
| 6 | A contributor who does not own the film edits their published entry. It goes back to review. | Each moderator | `impact_moderation` | {contributor} edited their impact story on {film}. It’s ready for your review. | Review page | Actor |
| 7 | A film owner who is not a trusted user edits a published entry. It goes back to review. | Each moderator | `impact_moderation` | An impact story on {film} has been edited by the owner of the film. It’s ready for your review. | Review page | Actor |
| 8 | A film owner who is a trusted user changes the content of a published entry. It stays published. | Each moderator | `impact_moderation` | An impact story on {film} has been edited by the owner of the film. | Film page | Actor |
| 8 | | Contributor | `impact_reviewed` | The owner of the film edited your impact story on {film}. It’s still published on the film’s page. | Film page | Actor |
| 9 | A moderator changes the content of a published entry. It stays published. | Film owner | `impact_film_change` | An impact story on {film} has been edited by a moderator. It’s still published on your film’s page. | Film page | Cinemata |
| 9 | | Contributor | `impact_reviewed` | A moderator edited your impact story on {film}. It’s still published on the film’s page. | Film page | Cinemata |
| 10 | A moderator deletes a published entry. | Film owner | `impact_film_change` | {contributor}’s impact story on {film} was removed by a moderator. It’s no longer visible on your film’s page. Contact support if you have questions. | Film page | Cinemata |
| 10 | | Contributor | `impact_removed` | Your impact story on {film} was removed by a moderator. Contact support if you have questions. | Film page | Cinemata |
| 11 | The film owner selects **SAY THANKS** on a published entry that someone else added. | Contributor | `impact_thanked` | {owner} appreciated your impact story on {film}. Thanks for your help! | Film page | Actor |

Steps 6 and 7 do not compare the content. Saving the edit form sends the entry
back to review even when nothing changed.

### Review cards marked read

When an entry is approved, rejected, or deleted, every moderator's unread
"ready for your review" card for that entry (steps 1, 6, and 7) is marked read.

### Actions that send no notification

- A trusted user adds an entry to their own film.
- A moderator edits a waiting entry. The approval later uses the step 4 copy.
- The film owner or the contributor edits a waiting entry.
- A moderator, or a trusted user on their own film, saves a published entry
  without changing its content.
- Anyone deletes a waiting entry.
- The film owner or the contributor deletes a published entry.
- The film owner thanks the contributor a second time. The request returns
  the entry and sends nothing.

## Preferences

Each user picks the channels for each row in the **Community Impact** group of
the preferences on the Notifications page (`/notifications/#preferences`). Each
row has an **App** and an **Email** checkbox. Clearing **App** turns the row
off, with no card and no email.

| Subheading | Row | Description | Card type | Default channels | Admin view |
|---|---|---|---|---|---|
| Your film | Impact added to your film | Live or waiting for review, and when someone else’s entry is approved. | `impact_on_film` | App and Email | Hidden |
| Your film | Changes to impact on your film | When a Moderator or Curator edits an entry on your film. | `impact_film_change` | App and Email | Hidden |
| Impact story you added | Impact you added was reviewed | Approved or not approved, with the reviewer’s note if there is one. | `impact_reviewed` | App and Email | Shown |
| Impact story you added | Impact you added was deleted | When a moderator deleted an impact that was previously approved. | `impact_removed` | App and Email | Hidden |
| Impact story you added | Thanks for impact you added | When a filmmaker thanks you for adding impact. | `impact_thanked` | App | Shown |

- Superusers, managers, and editors see the admin view. Everyone else,
  curators included, sees every row.
- A row that the admin view hides keeps the channels saved before the role
  changed, or its default. The settings API refuses a change to it.
- `impact_moderation` has no row. Moderators need the review notice to run the
  review queue, so every moderator receives it in the app and by email.

## Delivery rules

These rules apply to every card in the flow table, in this order:

1. The person who acted never receives a card. The film owner receives no
   owner card for an entry they added; they hear about it as its contributor.
2. A card is skipped when the recipient already holds an unread card of the
   same type, from the same actor, for the same entry and event, created in the
   last 5 minutes.
3. The recipient's channel for the card type applies. Off skips the card.
4. With Email, the email is queued with the card. A Celery worker that
   consumes the `email_tasks` queue must run for it to be sent. The subject is
   `[<portal name>] <message>`, without the message's final period. The body
   holds the message, a "View it here" link, and a link to the preferences.

The cards are created after the save commits, by the Domain event's handler. A
Celery worker that consumes the `short_tasks` queue must run for them to
appear. A failed handler is retried, then waits for a replay. It never fails the
save. See [Domain events](../technical/domain-events.md).

## Test accounts

Use one account for each role so each card lands in a separate inbox:

- A moderator, such as a curator.
- A film owner without the Trusted User flag.
- A film owner with the Trusted User flag, for step 8 and the actions that
  send no notification.
- A contributor who does not own the film.
