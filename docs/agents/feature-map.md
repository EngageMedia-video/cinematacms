# Feature map

Where each core user flow starts, from its URL to its React feature. Paths are
relative to the repository root. `scripts/test_feature_map.py` fails when a
path, view or `verify_flow.py` target below stops existing.

| Flow | URL | View | Template | Vite entry | Feature directory | verify_flow.py |
|---|---|---|---|---|---|---|
| home | `/` | `files/views/pages.py::index` | `templates/cms/index_revamp.html` | `frontend/src/entries/index-revamp.js` | `frontend/src/features/home` | none |
| video-viewer | `/view?m=<token>` | `files/views/media.py::view_media` | `templates/cms/media_revamp.html` | `frontend/src/entries/media-revamp.js` | `frontend/src/features/video-viewer` | `video-viewer` |
| search | `/search?q=<terms>` | `files/views/media.py::search` | `templates/cms/search.html` | `frontend/src/entries/search.js` | `frontend/src/features/search` | `search` |
| upload | `/upload` | `files/views/media.py::upload_media` | `templates/cms/add-media_revamp.html` | `frontend/src/entries/add-media.js` | `frontend/src/features/add-media` | `upload-and-play` |
| playlist | `/playlist/<token>` | `files/views/playlists.py::view_playlist` | `templates/cms/playlist.html` | `frontend/src/entries/playlist.js` | `frontend/src/features/playlist` | none |
| profile | `/user/<username>` | `users/views.py::view_user` | `templates/cms/user_revamp.html` | `frontend/src/entries/profile-revamp.js` | `frontend/src/features/profile` | none |
| manage-media | `/manage/media` | `files/views/management.py::manage_media` | `templates/cms/manage_media.html` | `frontend/src/entries/manage-media.js` | none | none |

- Routes live in `files/urls.py`, except profile, which lives in
  `users/urls.py`. `cms/urls.py` includes both.
- Home, video-viewer, upload and profile choose their template through
  `resolve_template` in `cms/ui_variant.py`.
- Each template loads its entry with `{% vite_asset %}`. See
  [Entry Points](../technical/FRONTEND_WORKFLOW.md#entry-points).
- manage-media still renders the legacy page
  `frontend/src/static/js/pages/management/ManageMediaPage.js` and has no
  modern feature directory.
- The last column is the flow for
  `uv run --extra e2e python scripts/verify_flow.py <flow>`. `none` means no
  flow covers it yet.

## Local encode worker

`docker compose -f docker-compose.dev.yml --profile worker up -d` starts a
Celery worker on `short_tasks,long_tasks` beside the `db` and `redis`
services. It mounts the checkout, so it reads `.env` and writes encodings to
`media_files/` for `make dev-server` to serve. It expects the Redis database
numbers in `.env.example`.
