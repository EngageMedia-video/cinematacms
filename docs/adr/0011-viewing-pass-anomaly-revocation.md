---
status: accepted
---

# Viewing passes are revoked on sustained throttling or multi-network use

Per-pass HLS segment pacing (`docs/adr/0004-hls-segment-pacing-uses-a-per-pass-redis-token-bucket.md`) slows individual over-budget bursts with `429 Too Many Requests`, while a shared or automated pass can still hammer the endpoint continuously or distribute fetches across multiple networks.

Cinemata automatically flags and revokes a Viewing pass when either condition holds:

- The pass triggers **5 or more throttled (`429`) segment responses within a 60-second window**, or
- The pass is used from **more than 2 distinct client networks** (`/24` IPv4 or `/64` IPv6) during its lifetime.

Allowing up to 2 client networks tolerates a legitimate mobile viewer switching once between Wi-Fi and cellular during a film while catching shared or proxy-rotated passes. Revoked passes are marked cancelled in Redis and return `403 Forbidden` with a distinct error code so the player can display a clear cancellation message.

## Considered Options

- **Revoke after a single network change (`> 1` network) or 3 throttled responses.** Produces false revocations for commuters switching between Wi-Fi and cellular or viewers scrubbing rapidly across a film.
- **Throttle with `429` only and never revoke.** Allows automated downloaders to keep retrying indefinitely on the same pass and cannot stop a pass shared across multiple locations.

## Consequences

- Normal playback, seeking, Screening Room drift catch-up, and a single mobile network handoff stay below the revocation thresholds.
- Player error handling must distinguish a transient `429` slowdown from a permanent `403` pass-revoked response.
- Revocation thresholds are kept in Redis alongside the pass's Segment budget and can be tuned from production telemetry without schema changes.
