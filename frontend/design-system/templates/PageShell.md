# PageShell

The live Cinemata page with its content area emptied: the real top bar, search, sidebar and footer links, captured from cinemata.org and flattened to inline styles. Start every page mockup here.

File: `templates/page-shell.html` (1440×1024, dark, self-contained: images inline, fonts from `templates/fonts.css`). Replace the element marked `data-cm-slot` with the new page's content, built from this system's tokens and components. Change nothing outside the slot unless the design is about the shell itself.

It is a snapshot, not the app: it has no scripts, and it goes stale when the site's header or sidebar changes. Retake it then with `scripts/snapshot_design_templates.py`.
