# CinemataCMS

CinemataCMS is a video hosting and screening platform for filmmakers and curators. This glossary defines canonical domain terms shared across code, APIs, and documentation.

## Language

### Media playback and access

**Viewing pass**

A short-lived, session-bound grant that authorizes one viewing of a film's streaming playlist, segments, and encryption key. Every film issues a Viewing pass before playback begins.

Avoid: playback token, media token, stream pass

**Session clearance**

The session-scoped record proving a viewer passed human verification before Cinemata issues a Viewing pass. A browser session carries one Session clearance across films; when an embed cannot persist session cookies, clearance applies to that embed load's Viewing pass.

Avoid: captcha pass, bot check, Turnstile pass

**Segment budget**

The per-pass allowance that paces HLS media segment delivery to a bounded multiple of real-time playback speed while permitting normal startup, seeking, and quality switching. Playlists, keys, thumbnails, and subtitles do not draw from the Segment budget.

Avoid: rate limit, bandwidth throttle

**Viewing code**

A short identifier stored with a Viewing pass and rendered alongside the UTC timestamp in the visible watermark when a restricted-film viewer is not signed in.

Avoid: session hash, anonymous watermark id

**Elevated access**

Bypass permissions for media file delivery and watch pages granted to a film's owner, editors, managers, and superusers. Curators do not have Elevated access to private films.

Avoid: staff access, admin bypass
