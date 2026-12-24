---
status: accepted
---

# Playback protection uses layered deterrence without DRM

Cinemata hosts independent films across public, unlisted, restricted, and private visibility levels. Any browser that decodes unencrypted video frames gives a determined viewer a path to save a copy, and only hardware-backed DRM (Widevine and FairPlay) closes that gap for mainstream browsers.

Cinemata does not adopt DRM in any form, including commercial DRM vendors, self-hosted DRM, or ClearKey. Instead, playback protection relies on strict server-side access control for non-public films, session-bound Viewing passes, single-use AES-128 key delivery, configurable Turnstile Session clearance, per-pass HLS segment pacing, anomaly revocation, and visible viewer watermarking on restricted and private films. Filmmaker-facing copy describes the setting as "Downloads disabled", never "download-proof".

## Considered Options

- **Commercial DRM (Widevine plus FairPlay via a vendor).** Requires recurring per-viewing licensing fees, Apple FairPlay licensee approval, re-packaging every protected film, an older player plugin compatible with Cinemata's Video.js stack, and locking out browsers or devices without working DRM.
- **ClearKey or a custom obfuscated player.** ClearKey still hands the decryption key to the browser page, and Cinemata's source code is public, so obfuscation adds maintenance cost without raising the bar over standard AES-128 HLS.
- **Hosted video delivery (such as Cloudflare Stream).** Adds recurring per-minute storage and delivery fees across the catalogue and still does not prevent a viewer with a valid link from saving the stream without DRM.

## Consequences

- Every browser that supports standard HLS continues to play Cinemata films without DRM plugins or device lockouts.
- Common download tools and copied links are stopped or slowed to near real time, while custom scrapers, browser capture extensions, and screen recordings remain possible and are addressed through visible watermarking on restricted and private films.
- No per-viewing DRM vendor fees or platform-specific licensee agreements are introduced.
