# CinemataCMS

CinemataCMS is a video hosting and screening platform for filmmakers and curators. This glossary defines canonical domain terms shared across code, APIs, and documentation.

## Language

### Media playback and access

The terms below define the canonical language for Cinemata's planned playback and access-control architecture (ADRs 0004 to 0012). Where current `main` differs while implementation is in progress, the target behavior is noted.

**Viewing pass**

A short-lived, session-bound grant that authorizes one viewing of a film's streaming playlist, segments, and encryption key. Under the target design (ADR 0009), every film issues a Viewing pass before playback begins.

Avoid: playback token, media token, stream pass

**Session clearance**

The session-scoped record proving a viewer passed human verification before Cinemata issues a Viewing pass (target design, ADR 0005). A browser session carries one Session clearance across films; when an embed cannot persist session cookies, clearance applies to that embed load's Viewing pass.

Avoid: captcha pass, bot check, Turnstile pass

**Segment budget**

The per-pass allowance that paces HLS media segment delivery to a bounded multiple of real-time playback speed while permitting normal startup, seeking, and quality switching (target design, ADR 0004). Playlists, keys, thumbnails, and subtitles do not draw from the Segment budget.

Avoid: rate limit, bandwidth throttle

**Viewing code**

A short identifier stored with a Viewing pass and rendered alongside the UTC timestamp in the visible watermark when a restricted-film viewer is not signed in (target design). For a guest in a Screening, the Viewing code comes from the Invite link.

Avoid: session hash, anonymous watermark id

**Elevated access**

Bypass permissions for media file delivery, the detail API, and watch pages granted to a film's owner, editors, managers, and superusers. Under the target design, curators do not have Elevated access to private films on any surface (current `main` denies curators on watch pages while `SecureMediaView` and the detail API are being aligned).

Avoid: staff access, admin bypass

### Screening Room

A Screening Room shows a programme of films to invited people at the same moment.

**Screening**

One scheduled online showing of a programme, with a start time, a seat cap, and a draft or published status. Edits to a published Screening stay pending until they are published. "Event" alone is not used, because it already means a Domain event or an Analytics event.

Avoid: event, screening event, show

**Programme segment**

One part of a Screening's running order: either a film from Cinemata or a host part with a title, a speaker, and a duration. Start and end times follow from the order. A film takes its length rounded up to the next multiple of five minutes, which leaves time for the changeover.

Avoid: slot, programme item, session

**Film permission**

What is allowed for one film in one Screening: the screening approval, downloads, and replay. A restricted or private film needs an approval, and an approval counts only while the film keeps the Visibility it was approved at. A change of Visibility ends the approval for good: returning to the earlier Visibility needs a new approval. Public and unlisted films need none. Only a public film can be replayed.

Avoid: film approval, screening rights, licence

**Participant**

A person's standing in one Screening, as a viewer, a moderator, or a host. A Participant is an invited account or a guest who came in through an Invite link. Being a Participant does not mean being in the room; that needs a Seat.

Avoid: attendee, member, registrant

**Invite batch**

A numbered group of Invite links that were created together and are revoked together. A group of ten people gets a batch of ten links. A number is never used again within its Screening. Revoking a batch stops its unused links and keeps the places of guests who already came in.

Avoid: multi-seat link, link group

**Invite link**

An invitation for exactly one guest without an account. It takes one place of the seat cap from the moment it is created, and it carries the guest's Viewing code.

Avoid: invite code, multi-seat link, share link

**Seat**

A viewer's hold on a place in the room, from claiming it to releasing it, on one device at a time. A viewer who releases a Seat stays a Participant and can claim another. Moderators and hosts do not count toward the seat cap.

Avoid: ticket, registration, reservation
