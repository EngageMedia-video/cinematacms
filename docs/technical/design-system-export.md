# Design-System Export

The Cinemata design system that designers and design agents work from is generated from this repository. Every value in it comes from code, so it changes when the code changes and never drifts on its own.

## What it contains

| Part | Source |
| --- | --- |
| Colour tokens, per theme, as aliases of the palette | `frontend/src/static/css/tokens.json`, `frontend/src/static/css/config/_light_theme.scss` |
| Spacing, size and radius scales | `frontend/src/static/css/config/index.scss` |
| Text styles and font families | `frontend/src/static/css/includes/typography/_text_styles.scss`, `frontend/src/static/css/tailwind.css` |
| Font files (Inter, Barlow Semi Condensed, Material Icons) | `frontend/src/static/lib/` |
| Usage notes for tokens without a `$description` | `frontend/design-system/token-usage.json` |
| One card per shared component, showing its Storybook stories | `frontend/design-system/catalog.js`, the `*.stories.jsx` files |
| The components themselves, as one script (`window.Cinemata`) | `frontend/design-system/index.jsx`, bundled with React |
| Brand rules and the cover card | `frontend/design-system/README.md`, `frontend/design-system/cover.html` |
| Page templates (optional) | snapshots of the live site, see below |

Tokens whose text colour fails WCAG AA (4.5:1) on the page or surface background in either theme carry a contrast note.

## Build it

```bash
make design-system
```

This runs two steps:

1. `npm --prefix frontend run build:design-system` bundles the shared components, their stories, React and the compiled site CSS into `frontend/build/design-system/bundle/`, and records each component's stories and props in `catalog.json` there.
2. `uv run python -m scripts.build_design_system` writes the export to `frontend/build/design-system/project/`, replacing what was there.

The output is build output. It is ignored by Git and is not committed.

The build fails, and says why, when:

- a shared component has a story file that `frontend/design-system/catalog.js` does not list, or the catalog lists a story file that does not exist;
- a colour token has neither a `$description` in `tokens.json` nor a note in `token-usage.json`, or has both;
- a token names a palette step that does not exist;
- the bundle exceeds 6 MB, its CSS exceeds 2 MB, or it contains a sequence that would end an inline `<script>`.

When you add a shared component with stories, add an entry to `catalog.js` with its group and card height.

## Page templates

The PageShell and FilmPage cards are snapshots of a live film page, flattened to inline styles and images. They are optional: without them the export has no template cards, and the build says so. To take them:

```bash
uv run --with playwright python -m scripts.snapshot_design_templates FILM_PAGE_URL
make design-system
```

The snapshot uses the installed Chrome. Playwright is not a project dependency; `uv run --with` installs it for that command only. The snapshots are written to `frontend/build/design-system/templates/` and survive later builds. Retake them when the site's header, sidebar or film page changes.

## Publish it

The export is the file set of the team's Cinemata design-system artifact. To update the artifact, run `make design-system` (and the snapshot, if the templates are stale), then ask Claude to publish `frontend/build/design-system/project/` to that artifact. The artifact keeps its own `design-system.json`; the export does not write one.

Check the cards in both themes after publishing. A component whose story needs app state (a signed-in user, a media item) shows what its stories render, nothing more.
