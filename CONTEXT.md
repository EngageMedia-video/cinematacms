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

A short identifier stored with a Viewing pass and rendered alongside the UTC timestamp in the visible watermark when a restricted-film viewer is not signed in (target design).

Avoid: session hash, anonymous watermark id

**Elevated access**

Bypass permissions for media file delivery, the detail API, and watch pages granted to a film's owner, editors, managers, and superusers. Under the target design, curators do not have Elevated access to private films on any surface (current `main` denies curators on watch pages while `SecureMediaView` and the detail API are being aligned).

Avoid: staff access, admin bypass
