# Profile social links

Members add up to five links on Edit Profile, and the Details section of their
profile shows them. A link to a known platform shows the platform's icon and the
account's @handle. Any other link shows its full address, so visitors can see
where it leads before they open it.

## How a link shows

| Platform | Domains | Shows as |
| --- | --- | --- |
| Instagram | `instagram.com` | `@<handle>` |
| Facebook | `facebook.com`, `fb.com` | `@<handle>` |
| YouTube | `youtube.com` (`/@<handle>`, `/c/`, `/channel/`, `/user/`) | `@<handle>` |
| Vimeo | `vimeo.com` | `@<handle>` |
| TikTok | `tiktok.com` | `@<handle>` |
| X | `x.com`, `twitter.com` | `@<handle>` |
| Threads | `threads.net`, `threads.com` | `@<handle>` |
| Bluesky | `bsky.app` (`/profile/<handle>`) | `@<handle>` |
| LinkedIn | `linkedin.com` (`/in/`, `/company/`) | `@<handle>` |
| Any other site | | Its address without `https://` or `www.`, such as `festival.example.org/programme` |

A domain matches its subdomains too: `www.facebook.com` and `m.youtube.com` count
as Facebook and YouTube. `notfacebook.com` and `facebook.com.example.org` are
other sites.

The platform list lives in `users/social_links.py` (`PLATFORMS`). Each platform
also needs an icon in `frontend/src/features/shared/icons/social-<id>.svg` and an
entry in `PLATFORM_ICONS` in
`frontend/src/features/profile/components/sections/AboutSection.jsx`.

The profile marks every link, including Website, with
`rel="nofollow ugc noopener noreferrer"` and opens it in a new tab.

## Rules for a saved link

Edit Profile, the Django admin and `UserDetailSerializer` share these rules
(`validate_social_media_links` in `users/validators.py`):

- A link without a scheme gets `https://`, so `instagram.com/your-name` is
  accepted. The profile opens every social link over `https`.
- A link with another scheme, such as `javascript:` or `mailto:`, is rejected.
- A link with sign-in details, such as `https://name@example.org`, is rejected.
  In `facebook.com@example.org` the part before `@` is a user name, so the link
  opens `example.org`.
- A platform link must point to a profile. `https://www.instagram.com/` alone is
  rejected.
- The same profile or address added twice is rejected. The check ignores case,
  `www.`, and a trailing `/`.
- A link with a backslash, an invalid port, or a host that cannot be read is
  rejected. A browser reads `\` as `/`, so such a link could open a different
  host from the one the profile shows.
- A link that Django's `URLValidator` rejects, such as one with a space or `%00`
  in the host, is rejected. The profile page drops a link that the browser cannot
  parse, so it would be saved but never shown. `URLValidator` also rejects a host
  with an underscore, such as `my_band.example.org`, which a browser would open.
- A profile holds at most `SOCIAL_MEDIA_LINKS_MAX` links.

One broken rule rejects the whole save. The error names each link and the rule
it breaks, such as
`https://www.instagram.com/: Link to your Instagram profile, not the Instagram home page.`

Links saved before these rules existed stay in the database. The profile page
and `GET /api/v1/users/{username}` leave out every stored link that breaks a
rule, and show no more than `SOCIAL_MEDIA_LINKS_MAX` links. Edit Profile and the
Django admin show the error the next time someone saves that profile with the
link still in the field.

## Configure the link limit

| Key | Default | Meaning |
| --- | --- | --- |
| `SOCIAL_MEDIA_LINKS_MAX` | `5` | The most links one profile can hold and show. `0` turns social links off; a negative value counts as `0`. |

Set the key in `.env` for local development, or in `/etc/cinematacms/app.env`
for a systemd deployment (see
[runtime configuration](../../deploy/README.md#runtime-configuration)). Restart
the application to apply a change. No migration is needed.

With `SOCIAL_MEDIA_LINKS_MAX=0`, Edit Profile hides the field and profiles show
no stored links. The Django admin still shows the field and refuses to save a
profile until its stored links are cleared.

## Limits

A link shortener, such as `bit.ly`, or a link-in-bio service shows its own
address, not the address it forwards to.
