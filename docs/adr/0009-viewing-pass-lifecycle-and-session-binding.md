---
status: accepted
---

# Viewing passes use a 30-minute sliding session-bound lifecycle across all players

Previously, restricted-media tokens were 4-hour bearer tokens stored in Redis with no binding to a viewer's session, surviving logout and working from any browser that copied the URL. Public, unlisted, and private films used no per-viewing pass at all, and Screening Room playback introduced its own film-token path.

Every film viewing, across the standard watch page, `/embed`, and Screening Room, now uses a single Viewing pass mechanism:

- Each Viewing pass is bound to the viewer's Django `session_key` (and, for restricted films, stamped with the film's current password version).
- Passes have a **30-minute sliding TTL**, automatically refreshed while the viewer's session remains valid, up to a **6-hour hard maximum lifetime**.
- Passes are revoked immediately on user logout, password change (after database commit), film visibility or ownership change, or anomaly revocation.
- For `/embed` when an initial pass URL is loaded, the URL token is exchanged once for a session-bound Viewing pass (or scoped to that embed load when third-party cookies are blocked).
- Screening Room uses this same Viewing pass lifecycle so there are no duplicate token validation paths.

## Considered Options

- **Fixed 2-hour TTL with no refresh endpoint.** Simpler to implement, but leaves stolen passes valid for 2 hours and forces viewers who pause a long film beyond 2 hours to reload the page.
- **Fixed 30-minute TTL with no refresh.** Breaks feature-length documentaries and screenings unless the player reloads mid-film.
- **Separate token systems for restricted films, public films, and Screening Room.** Duplicates session binding, revocation, pacing, and watermarking logic across multiple code paths.

## Consequences

- A copied playlist or segment URL fails in any other browser session and after logout.
- Feature-length films and Screening Room events play smoothly through sliding renewal without keeping long-lived bearer credentials active.
- Every downstream control (single-use key delivery, Segment budget pacing, anomaly revocation, and Viewing code watermarking) attaches to one Viewing pass record.
