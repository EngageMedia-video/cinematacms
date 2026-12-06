# FilmPage

The live film page (player, title, actions, description, related films, comments) captured from cinemata.org and flattened to inline styles. Start here for any change to the watch page, such as a new player overlay or a side panel.

File: `templates/film-page.html` (1440×1024, dark, self-contained: images inline, fonts from `templates/fonts.css`). Add the new part on top of or inside the snapshot and leave the rest as it is; reviewers then see only the change. The video is a still of the poster. The player's icons use the VideoJS icon font, which the export does not ship, so they show as empty boxes; draw over them when the design touches the player.

It is a snapshot, not the app: retake it with `scripts/snapshot_design_templates.py` when the film page changes.
