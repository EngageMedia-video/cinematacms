---
status: accepted
---

# Embed framing follows film visibility while CORS stays same-origin

Cinemata's `/embed` player is used by partner sites and articles to show public films, so blocking all third-party framing would break legitimate distribution. At the same time, permitting arbitrary cross-origin JavaScript reads via CORS lets scripts on other domains fetch API metadata, keys, or restricted playlists with a visitor's browser context.

Third-party framing via `/embed` is therefore permitted for public and unlisted films and blocked (`frame-ancestors 'self'`) for restricted and private films. `CORS_ALLOWED_ORIGINS` is restricted strictly to Cinemata's own origins, so external sites can embed the iframe player without gaining cross-origin script access to API or media endpoints.

## Considered Options

- **Restrict `/embed` framing to an explicit domain allowlist for all film states.** Breaks open sharing of public films on partner, news, and activist websites and creates an ongoing allowlist maintenance burden.
- **Keep `/embed` open for restricted films too.** Allows external pages to frame password-protected screenings outside Cinemata's origin, complicating session and Turnstile handling.

## Consequences

- Public and unlisted films remain embeddable on any website through Cinemata's `/embed` iframe.
- Third-party browser framing of restricted and private films is blocked via `frame-ancestors 'self'` (standalone HTTP clients remain governed by server-side access checks).
- Third-party browser scripts cannot read Cinemata API responses, playlists, or keys across origins.
