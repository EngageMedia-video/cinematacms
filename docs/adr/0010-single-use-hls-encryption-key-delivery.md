---
status: accepted
---

# HLS encryption keys are delivered once per Viewing pass

When AES-128 HLS encryption is enabled on a film, an unrestricted key endpoint allows any tool with the viewer's cookies or a copied URL to fetch the key independently of the browser player.

Cinemata delivers the AES-128 key strictly **once per Viewing pass**, enforced atomically in Redis (mark-used on first fetch). The web player enables `cacheEncryptionKeys: true` so normal playback, seeking, and quality switching reuse the cached key without re-requesting it.

If a browser or mobile OS (such as backgrounded mobile Safari) evicts the cached key from memory and a subsequent key request fails, the player silently requests a fresh Viewing pass using its existing session and Session clearance and resumes playback at the saved timestamp.

## Considered Options

- **Allow 2 to 3 key fetches per Viewing pass during a short startup window.** Absorbs flaky mobile startup without re-issuing a pass, but leaves a window where a second client using the same pass can also obtain the key.
- **Allow unlimited key fetches while the Viewing pass is valid.** Lets external downloaders reuse the active Viewing pass to fetch the key alongside the browser player.

## Consequences

- Once the player fetches the key, any second request with the same Viewing pass is refused.
- Mobile and Safari recovery relies on the player catching a key-fetch failure and transparently renewing its Viewing pass at the current playback position.
- Real-device testing on physical iOS Safari is required to verify key caching and background-resume behavior.
