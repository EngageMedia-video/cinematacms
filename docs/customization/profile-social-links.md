# Profile social links

Members add links to their social media profiles on Edit Profile, and the
profile page shows them. CinemataCMS saves a link only when it points to a
domain that the deployment allows, so a profile cannot link to an arbitrary
site.

## Rules for a saved link

A link must:

- use `http` or `https`;
- point to an allowed domain or one of its subdomains. `www.facebook.com`
  matches `facebook.com`; `notfacebook.com` and `facebook.com.example.org` do
  not;
- contain no backslash.

A profile holds at most `SOCIAL_MEDIA_LINKS_MAX` links. Edit Profile rejects the
whole save when any rule fails. The error names each link that breaks a rule.

Links saved before these rules existed stay in the database. The profile page
and `GET /api/v1/users/{username}` leave out every stored link that breaks a
rule. Edit Profile and the Django admin show the error the next time someone
saves that profile with the link still in the field.

## Configure the allowed domains

| Key | Default | Meaning |
| --- | --- | --- |
| `SOCIAL_MEDIA_LINK_DOMAINS` | The list below | Comma-separated domains. A value replaces the whole default list. An empty value turns social links off. |
| `SOCIAL_MEDIA_LINKS_MAX` | `8` | The most links one profile can hold. |

Set the keys in `.env` for local development, or in `/etc/cinematacms/app.env`
for a systemd deployment (see
[runtime configuration](../../deploy/README.md#runtime-configuration)). Restart
the application to apply a change. No migration is needed.

The default list, defined in `cms/settings.py`:

```text
facebook.com,instagram.com,x.com,twitter.com,youtube.com,youtu.be,vimeo.com,tiktok.com,linkedin.com,bsky.app,threads.com,threads.net
```

To add a platform, copy the default list and append its domain:

```text
SOCIAL_MEDIA_LINK_DOMAINS=facebook.com,instagram.com,x.com,twitter.com,youtube.com,youtu.be,vimeo.com,tiktok.com,linkedin.com,bsky.app,threads.com,threads.net,letterboxd.com
```

To turn social links off, set an empty value. Edit Profile then hides the field,
and profiles show no stored links. The Django admin still shows the field and
refuses to save a profile until its stored links are cleared:

```text
SOCIAL_MEDIA_LINK_DOMAINS=
```

### Choose entries carefully

Each entry must be a bare domain with at least two labels, such as
`letterboxd.com`. An entry with a scheme, port, path, or wildcard, or a single
label such as `com`, stops the application at startup with an
`ImproperlyConfigured` error that names the entry.

The startup check cannot tell a platform from a shared suffix. List only the
platform's own domain. An entry such as `co.uk`, a link shortener such as
`bit.ly`, or a link-in-bio service lets a profile link to any site.
