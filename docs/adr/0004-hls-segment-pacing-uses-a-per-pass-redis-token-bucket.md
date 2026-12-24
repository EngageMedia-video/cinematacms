---
status: accepted
---

# HLS segment pacing uses a per-pass Redis token bucket in Django

Status note: accepted decision awaiting implementation.

Every `/media/` request already runs through Django's `SecureMediaView` before nginx serves the file via `X-Accel-Redirect`, and Bento4 `mp4hls` packages HLS streams in 4-second segments (`--segment-duration=4`). Pacing each Viewing pass will therefore run in `SecureMediaView` against a per-pass token bucket in the existing Redis instance, with no new proxy between nginx and media storage.

Pacing applies to every HLS media segment request (`.ts`, `.m4s`, and segment `.mp4` chunks under `hls/`) that carries a Viewing pass and reaches `SecureMediaView`. Because pass-bearing segment requests bypass CDN edge caching (`Cache-Control: private, no-store` plus the Cloudflare pass-bypass rule), paced public, unlisted, restricted, and private streams all pass through the bucket; any unauthenticated legacy copies cached at the edge prior to rollout are cleared when the CDN rules deploy. Playlists (`.m3u8`), encryption keys, thumbnails, and subtitles do not consume tokens, so manifest refreshes, key fetches, and subtitle loads never stall. Each pass starts with a 15-segment (~60 seconds) burst allowance and refills at 2x real time (1 segment every 2 seconds) so normal playback, 2x playback speed, seeking, and quality switching remain smooth while bulk fetching is bounded to roughly half the film's duration.

When a pass's Segment budget is empty, `SecureMediaView` returns `429 Too Many Requests` with a `Retry-After` header and increments a per-pass throttle counter in Redis for downstream revocation checks. If Redis is unavailable, pacing fails closed, matching Viewing pass validation.

## Considered Options

- **Per-request byte throttling via nginx `X-Accel-Limit-Rate`.** Does not track concurrency across parallel connections sharing one Viewing pass, and nginx does not know the bitrate differences across renditions.
- **A dedicated pacing proxy between nginx and media files.** Adds a new runtime service to deploy, monitor, and maintain when Django already inspects every segment request and shares Redis with pass validation.
- **Sleeping inside gunicorn workers when a pass is over budget.** Ties up synchronous web workers and turns excess segment requests into a worker-exhaustion vector.
- **Strict 1x or 1.25x real-time refill.** Stalls legitimate viewers who watch at 1.5x or 2x playback speed or scrub across a film.

## Consequences

- No new infrastructure sits between nginx and the media files; Redis carries the per-pass token bucket and throttle counter alongside existing pass state.
- Players and user-facing error handling must handle `429` with `Retry-After` gracefully during transient bursts.
- A downstream anomaly detector can read the per-pass throttle counter to flag and cancel passes that sustain over-budget requests without duplicating pacing math.
