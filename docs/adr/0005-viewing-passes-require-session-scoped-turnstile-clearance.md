---
status: accepted
---

# Viewing passes require session-scoped Cloudflare Turnstile clearance

When Cloudflare Turnstile is enabled, a viewer must hold a valid Session clearance before Cinemata issues a Viewing pass. Turnstile is configurable through environment settings (enable toggle, site key, secret key, and widget mode, defaulting to Managed mode on Cinemata). Deployments without Turnstile configured, such as local development or self-hosted instances that do not use Cloudflare, skip the check cleanly. Managed mode stays invisible for most browsers and presents an interactive checkbox only when Cloudflare suspects automated traffic.

Every viewer, whether signed in or anonymous, must complete this check. Once verified, the Session clearance is stored on the browser session so the viewer passes once across films rather than on every watch page. Embedded players on `/embed` also require Turnstile; when third-party cookies are blocked in an iframe, the clearance scopes to that embed load's Viewing pass. Screening Room playback reuses the same Session clearance.

Missing or invalid Turnstile tokens always fail closed. If Cloudflare's `siteverify` endpoint fails with a network or 5xx error, public and unlisted films fail open so playback continues during an upstream outage, while restricted and private films stay closed. A server-side feature flag or environment kill switch allows operators to disable the check during extended outages.

## Considered Options

- **Skip Turnstile for signed-in viewers.** Leaves automated tools running with a signed-in viewer's cookies unchallenged, including on restricted and private films.
- **Require a fresh Turnstile check on every film.** Adds friction and latency for viewers browsing multiple films in one session without meaningfully raising the bar over session-scoped clearance.
- **Non-interactive or always-interactive widget modes.** Non-interactive cannot escalate to a checkbox when needed; always-interactive adds a mandatory click before every playback session.
- **Skip Turnstile on `/embed`.** Leaves `/embed` as an unchallenged path to obtain a Viewing pass for public and unlisted films.
- **Strict fail closed for all film states on upstream Turnstile errors.** Breaks public playback during a Cloudflare `siteverify` outage without a clear security benefit for public content.

## Consequences

- `cms/csp.py` must allow `https://challenges.cloudflare.com` in `script-src` and `frame-src` when Turnstile is enabled.
- Viewers on strict privacy networks or browsers that block `challenges.cloudflare.com` see a retry prompt rather than a silent bypass; operators can use the kill switch only for broad outages.
- Embeds remain functional even when browsers block third-party session cookies by tying the Turnstile verification to the embed load's Viewing pass.
