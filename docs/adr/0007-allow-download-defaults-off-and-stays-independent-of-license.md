---
status: accepted
---

# Allow download defaults to off and stays independent of license

Status note: accepted decision awaiting implementation (current `main` still defaults `Media.allow_download` to `True` and does not yet enforce it in `SecureMediaView`).

Previously `Media.allow_download` defaulted to `True`, and turning it off hid the download button without restricting server delivery of original files or MP4 copies. Enforcing `allow_download` on the server makes the default a real access-control choice for every new upload.

New films will default to `allow_download = False`. Existing restricted and private films will be migrated to `allow_download = False`, while existing public and unlisted films keep their current setting so existing publisher choices are not silently altered.

`allow_download` remains independent of `Media.license`, including Creative Commons and CC0 (Public Domain) licenses. A license grants legal reuse rights rather than obligating the platform to serve direct file downloads, and a filmmaker may legitimately disable downloads on a private or restricted film that carries a CC license. When a filmmaker pairs a CC or CC0 license with downloads disabled, the edit UI displays a non-blocking warning so the mismatch is visible without blocking valid workflows.

## Considered Options

- **Force `allow_download = True` on CC0 or Creative Commons films.** Prevents filmmakers from keeping direct file downloads disabled on private or restricted CC-licensed films.
- **Migrate all existing films (including public and unlisted) to `allow_download = False`.** Silently disables downloads on public films whose uploaders intentionally left them downloadable.
- **Keep `allow_download = True` as the default for new films.** Leaves new restricted and private uploads downloadable unless the uploader remembers to opt out.

## Consequences

- A data migration sets `allow_download = False` on existing restricted and private films only.
- The edit form warns when a CC or CC0 license is combined with `allow_download = False`, without preventing save.
- Server-side file serving and API responses enforce `allow_download`, while owners and staff retain download access.
