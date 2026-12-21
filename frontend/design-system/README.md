# Cinemata

The look of cinemata.org, the Asia-Pacific film platform: deep navy screens, orange calls to action, Barlow Semi Condensed headings over Inter text. Use this system for any mockup, prototype, hi-fi board or explainer that shows Cinemata, so it matches what people see on the site today.

Everything here is generated from the cinematacms repository by `make design-system`: the colour tokens from `frontend/src/static/css/tokens.json`, the `--cinemata-*` palette, the `index.scss` scales, the text-style classes, the site's fonts, and the shared React components with their Storybook stories. `tokens.json` records the commit it was built from. The two page templates are snapshots of the live site.

## The one rule: start from the live page

A design for a page that already exists starts from that page as it renders today, and changes only the part the work is about. Reviewers rejected a first set of Screening Room boards drawn from tokens alone because the header, sidebar and layout were invented. So:

1. **Page mockups start from a template**, when the export has the PageShell and FilmPage cards (they come from an optional snapshot; without them, ask for one to be taken with `scripts/snapshot_design_templates.py`). `templates/page-shell.html` is the real Cinemata page with its content area emptied: replace the element marked `data-cm-slot` with the new content. `templates/film-page.html` is the real film page: add the new part to it. Both are 1440×1024, dark, self-contained (see the PageShell and FilmPage cards).
2. **New UI inside the template uses this system:** the semantic colour tokens, the text-style classes, and the components in `window.Cinemata`.
3. **Don't redraw what the template already has.** No new header, no new sidebar, no new logo, no different page background.
4. **For a phone layout,** keep the same tokens and components at 390 px wide.

## Theme

**Dark is the default**: cinemata.org renders dark for a visitor who has not chosen. Light exists for every token and is what a person gets after switching. Design in dark first; check light before handoff.

The components read the theme from `<html data-theme="dark|light">`: the bundle sets the site's own theme classes (`dark` on `html`, `dark_theme` or `light_theme` on `body`) to match, and follows later changes.

## Colour

Use the **semantic tokens**; their names are the site's own CSS variables (`--bg-surface`, `--text-muted`, …), so markup moves into the code unchanged. The `cinemata-*` palette steps are listed for reference only: UI never uses a palette step or a raw hex.

| Role | Tokens | Use |
|---|---|---|
| Page | `bg-page` | the ground of every screen |
| Surface | `bg-surface`, `bg-surface-raised` | panels, cards, menus |
| Chrome | `bg-chrome` | top bar, sidebar, tab bars |
| Call to action | `bg-secondary` + `text-on-secondary` | the one main action per view |
| Blue action | `bg-primary` + `text-on-primary` | every other filled button |
| Text | `text-strong`, `text`, `text-muted` | headings, body, meta |
| Accent | `text-accent`, `text-link` | accents, inline links |
| Lines | `border`, `border-strong` | dividers, field underlines, outlines |
| Status | `bg-*-subtle` + `text-success` / `text-warning` / `text-danger` | pills and messages; always with a word |
| Focus | `ring-focus` | 2 px outline on every interactive element |

Notes:
- Names follow the code, and the code's names cross over: `bg-secondary` is orange and `bg-primary` is blue. The Button variant `primary` uses the orange one.
- The orange text tokens (`text-accent`, `text-secondary`) fail contrast in light mode, below 3:1 on the light page, so even large or bold orange text fails there. This is a known, accepted gap until the post-Figma redesign; their usage notes give the ratios. In light mode use another text token for words a reader needs and keep orange text for decoration.
- `bg-surface-inverse` is white in dark mode.

## Type

Two families, both bundled in `fonts/`:

- **Barlow Semi Condensed** (400, 500, 700) for titles and headings, weight 500 by default (`--font-heading`).
- **Inter** (variable 100–900) for everything else (`--font-sans`).

The text styles are the site's own classes (`heading-h4-32-medium`, `body-body-14-regular`, `caption-caption-10-regular`, …): put the class on the element. Common picks: page title `heading-h4-32-medium`, section title `heading-h6-20-medium`, body `body-body-14-regular`, meta `body-body-12-regular` in `text-muted`. Buttons and tabs are Inter 14 bold, uppercase in CSS: write their labels in sentence case.

## Space, radius, layout

- Spacing: the `space-*` scale (`space-xs` 8, `space-base` 16, `space-lg` 24, `space-xl4` 48) and the `size-*` scale for control and icon sizes.
- Radius: 2 badge, 4 buttons and pills, 8 small buttons and panels, 12 cards, full for switches, progress bars and avatars.
- Desktop frame 1440×1024 with the sidebar open (240 px); the header is part of the template.
- Depth comes from the three navy steps (page, surface, raised/chrome). Don't add shadows or gradients the site doesn't have.

## Iconography

Material Icons (the bundled `fonts/` face), written as ligatures: `<span class="material-icons">live_tv</span>`. 24 px by default, 20 px in buttons, 14 px in breadcrumbs. Icons take the colour of their text; no emoji in UI. There is no logo file in this system: the templates carry the live logo, so take it from there.

## Content

- Plain and specific: say what happens ("Your screening starts in 10 minutes"), not system talk.
- Sentence case everywhere in the source text; CSS uppercases buttons and tabs.
- Example data is clearly invented: made-up titles and people, never real users' names or emails.

## Components

The cards are the site's real shared React components (`frontend/src/features/shared/components`), built once into `components/bundle.js` with the site's compiled CSS in `components/bundle.css`. Each card renders that component's Storybook stories with their own arguments, and its guidelines list the props and name the source file.

- `window.Cinemata.<Component>` is the component itself, for example `Cinemata.Button`. The other shared exports, such as `DialogContent` and `TabContent`, are there too.
- `window.Cinemata.stories.<Component>.<Story>` is a story ready to render with its arguments.
- React 19 is inside the bundle. Render with the bundle's own copy, so hooks work: `Cinemata.mount(element, Cinemata.React.createElement(Cinemata.Button, { variant: 'primary' }, 'Upload media'))`. `window.React` and `window.ReactDOM` point at the same copy when a page has not loaded its own.
- Style with the site's Tailwind utilities (`bg-bg-surface`, `text-text-muted`, …) and text-style classes; `bundle.css` holds the utilities the components use.

## Keeping it current

Run `make design-system` in the repository after a token, component or story changes, then publish the output folder again. Retake the templates when the header, sidebar or film page changes on the live site.
