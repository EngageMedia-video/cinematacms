# How to Customize Your Site Branding

This guide shows you how to replace the default logo and tagline with your own branding.

## Changing the Logo

The default logo is a "Your Logo Here" placeholder. Replace it with your own
files: one for desktop and one for mobile. The topbar background is the same in
light and dark theme, so one file per breakpoint is enough.

### Where the logo appears

| Place | File | Size it is shown at |
| ----- | ---- | ------------------- |
| Topbar, `sm:` and up | Desktop | 36px high |
| Topbar, below `sm:` | Mobile, or desktop when no mobile file is set | 32px high |
| 503 maintenance page | Desktop | As the topbar |
| Profile share cards, the image a shared profile link previews | Desktop | 60px high, at most 651px wide, on a 1200x630 card |

### Logo specifications

| Breakpoint | Recommended dimensions | Notes |
| ---------- | ---------------------- | ----- |
| Desktop | 240px × 60px (4:1) | Combined mark + wordmark works well. |
| Mobile | 60px × 60px (1:1) | Mark-only works best in the tight row. |

Use an SVG, PNG, JPG or WebP file. The topbar is navy and the share card is a
dark gradient, so use a light logo on a transparent background.

### Steps to change the logo

1. Create your logo files, one for desktop and one for mobile.
2. Place them in the `static/` directory, for example in `static/images/brand/`.
3. Set their paths under `static/`:

   | Key | Default | Meaning |
   | --- | --- | --- |
   | `PORTAL_LOGO_DESKTOP` | `images/placeholder-logo-desktop.svg` | The desktop logo, also drawn on share cards. Empty shows no logo. |
   | `PORTAL_LOGO_MOBILE` | `images/placeholder-logo-mobile.svg` | The mobile logo. Empty shows the desktop logo on phones. |

   Set the keys in `.env` for local development, or in
   `/etc/cinematacms/app.env` for a systemd deployment (see
   [runtime configuration](../../deploy/README.md#runtime-configuration)):

   ```bash
   PORTAL_LOGO_DESKTOP=images/brand/logo-desktop.svg
   PORTAL_LOGO_MOBILE=images/brand/logo-mobile.svg
   ```

4. Run `python manage.py collectstatic` and restart the application.

Each share card is drawn again with the new logo the next time its profile is
viewed. Social platforms keep showing a preview they have already fetched until
they fetch the profile again.

The share card reads the desktop file from the static directories. A logo that
cannot be read or drawn leaves the card without a logo, and the application
logs a warning.

### Logo paths set in `site.html`

Before these settings, the logo paths were written in
`templates/config/installation/site.html`. A deployment that changed them there
still shows its logo in the topbar, but share cards draw `PORTAL_LOGO_DESKTOP`.
Set the two keys to your files, then restore the `logo` block of `site.html`,
which reads them.

## Changing the Tagline

The default tagline "Your Site Tagline" appears next to the logo. Replace it with your own branding message.

### Steps to Change the Tagline

1. Edit the file `templates/config/installation/contents.html`
2. Find the `onLogoRight` property and replace the value with your tagline:

```html
MediaCMS.contents = {
    header: {
        right: null,
        onLogoRight: 'Your Custom Tagline Goes Here',
    },
    // other settings...
};
```

## Testing Your Changes

After making these changes:

1. Run `python manage.py collectstatic` to ensure the static files are properly collected.
2. Restart your web server.
3. Check your site at desktop and mobile viewports to ensure both logos display correctly.
4. Open a member's profile, then open the address in its `og:image` tag to see the share card.

Remember that the tagline should be concise as space in the header is limited.
