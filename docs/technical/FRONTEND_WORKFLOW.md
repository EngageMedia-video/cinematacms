# Frontend Development Workflow

This document describes the frontend build and deployment process for CinemataCMS.

## Overview

The frontend consists of:

- Main frontend application (`/frontend`) — built with **Vite**
- VJS Plugin packages (`/frontend/packages/`) — built independently with their own build tools
  - `vjs-plugin`
  - `vjs-plugin-font-icons`
  - `media-player`

## Prerequisites

### Node.js Installation

CinemataCMS requires Node.js v26 LTS for building frontend assets.

- **Verification**: Run `node -v` and `npm -v` to confirm installation
- See [Developer Onboarding](../setup/Developer-Onboarding.md) for installation instructions

## Quick Start for Developers

### 1. After Making Frontend Changes

```bash
# Option 1: Use the build script (Recommended)
./scripts/build_frontend.sh

# Option 2: Use Makefile
make frontend-build

# Option 3: Quick build (main app only, skips packages)
make quick-build
```

### 2. Development Workflow (with HMR)

```bash
# Terminal 1: Start Django with Vite dev mode enabled
VITE_DEV_MODE=True make dev-server

# Terminal 2: Start Vite dev server
make frontend-dev

# Browse at http://127.0.0.1:8000 — HMR is automatic
```

### 3. Clean Build

```bash
# Remove all build artifacts
make frontend-clean

# Full rebuild
make frontend-clean && make frontend-build
```

## Understanding the Build System

### Vite Configuration

**File**: `frontend/vite.config.js`

Vite is configured with:

- **27 entry points** — one per Django template/page type
- **JSX-in-.js plugin** — handles legacy `.js` files containing JSX
- **SVGR support** — imports `*.svg?react` as React components for the modern icon pipeline
- **SCSS support** — built-in via the `sass` package
- **Code splitting** — `manualChunks` for vendor libraries (React, axios, flux, etc.)
- **Content hashing** — production filenames include content hashes (e.g., `index-EGWbBqaA.css`)

### Modern SVG Workflow

Modern-track SVG icons are bundled through Vite instead of copied from `src/static/images`.

- Semantic icons live in `frontend/src/features/shared/icons/`
- Use the shared runtime in `frontend/src/features/shared/components/Icon.jsx`
- Shared semantic icons are auto-registered from filenames at build time
- Import raw SVG components with `?react` only for decorative one-off components or special cases
- The optimization rules live in `frontend/svgo.config.mjs`

For the full workflow, see `docs/technical/frontend-modernization/svg-icon-system.md`.

### Frontend Component Tests

The main frontend workspace now supports component tests with Vitest.

```bash
cd frontend
npm run test:run
```

Use this for shared modern-track components such as the SVG icon system. Legacy package subprojects still keep their own build/test setups.

### Design-System Export

`make design-system` builds the files of the Cinemata design system (tokens, fonts, and the shared components and their stories) into `frontend/build/design-system/project/`. Page templates are optional and require a separate snapshot step; `make design-system` does not create snapshots and produces no template cards when none exist. See [design-system-export.md](design-system-export.md).

### Entry Points

Each page type has a corresponding entry file in `frontend/src/entries/`:

```
src/entries/
├── base.js           # Base layout (header + sidebar)
├── index-revamp.js   # Home page
├── media-revamp.js   # Media viewing page
├── search.js         # Search page
├── embed.js          # Embedded player
├── playlist.js       # Playlist page
├── add-media.js      # Upload page
├── manage-media.js   # Media management
├── profile-revamp.js # User profile
├── profile-home.js   # Channel page
└── ...
```

Each entry imports the page component and calls `renderPage()`:

```javascript
import { renderPage } from "../static/js/_helpers";
import { HomePage } from "../features/home";

renderPage("page-home", HomePage);
```

### Page Shells

Legacy pages still use `templates/base.html`, which keeps Django-owned header/sidebar slots and lets `renderPage()` mount into `#app-header`, `#app-sidebar`, and the page-specific `#page-*` node.

Home, Media, Upload, Edit Media, and Profile always use `templates/base_modern.html`. That template exposes a single `#app-root`, and `renderPage()` detects `data-ui-variant="v2"` before mounting the React-owned app shell from `frontend/src/features/layout/`.

Shell selection:

- The migrated pages use their `*_revamp.html` templates.
- Edit Profile, Contact and Manage Film Impact are in rollout. Each keeps its
  v1 template and uses its `*_revamp.html` template when its waffle flag is on:
  `ui_v2_edit_profile`, `ui_v2_contact` and `ui_v2_manage_film_impact` (see
  `PAGES_IN_ROLLOUT` in `cms/ui_variant.py`).
- Channel, History, Liked, and other unmigrated pages retain the legacy shell.
- The base template declares the shell in its `ui_variant` block:
  `root.html` renders `<body data-ui-variant="v1">`, and
  `base_modern.html` overrides it with `v2`.
- the helper only activates the modern shell when both conditions are true:
  - `<body data-ui-variant="v2">`
  - `#app-root` exists in the template

The mount-node check prevents legacy pages from booting into the modern shell.
The old `UI_VARIANT_*` settings and preview parameter no longer select a UI.
See [deployment and rollback](ui-variant-gate-deployment.md) before upgrading.

To roll out the next migrated page, keep its v1 template and follow
[Roll out a migrated page](../features/feature_flags.md#roll-out-a-migrated-page).

### Django Integration (django-vite)

Django templates use `django-vite` template tags to load Vite assets:

```django
{% load django_vite %}

{# In root.html <head>: #}
{% vite_react_refresh %}
{% vite_hmr_client %}

{# In page templates: #}
{% vite_asset 'src/entries/index-revamp.js' %}
```

`{% vite_asset %}` automatically:

- Injects the JS `<script type="module">` tag
- Injects all CSS `<link>` tags from the chunk dependency graph
- Adds `<link rel="modulepreload">` for JS dependencies

### Build Process

**Build Order:**

1. Build frontend packages (in order):
   - `vjs-plugin-font-icons`
   - `vjs-plugin`
   - `media-player`
2. Build main frontend application (`npm run build` → `vite build`)
3. Django `collectstatic` collects everything to `static_collected/`

CI packs the output of step 2 as a deployable artifact, so a server can skip
steps 1 and 2. On a server that `restart_script.sh` deploys, `static_collected`
and `frontend/build/production/static` are links into a release directory. See
[Deploy a prebuilt frontend](../../deploy/README.md#deploy-a-prebuilt-frontend).

### Build Process Sequence Diagram

```mermaid
sequenceDiagram
    participant User
    participant BuildScript as build_frontend.sh
    participant NPM
    participant Vite
    participant Django
    participant FS as File System

    User->>BuildScript: Execute ./scripts/build_frontend.sh

    Note over BuildScript: Set error handling & colors

    loop For each package
        BuildScript->>FS: Check package exists
        alt Package exists
            BuildScript->>NPM: npm install (dependencies)
            NPM-->>BuildScript: Dependencies installed
            BuildScript->>NPM: npm run build
            NPM->>FS: Write to package/dist/
            NPM-->>BuildScript: Build complete
        else Package missing
            BuildScript->>User: Warning: Package not found
        end
    end

    BuildScript->>NPM: npm install (frontend)
    NPM-->>BuildScript: Dependencies installed

    BuildScript->>NPM: npm run build
    NPM->>Vite: vite build
    Vite->>FS: Write to frontend/build/production/static/assets/
    Vite->>FS: Write .vite/manifest.json
    Vite-->>BuildScript: Main build complete

    BuildScript->>Django: python manage.py collectstatic
    Django->>FS: Read from frontend/build/production/static/
    Django->>FS: Read from static/
    Django->>FS: Write to static_collected/
    Django-->>BuildScript: Static files collected
    BuildScript-->>User: Build complete!
```

### Directory Structure

```
cinematacms/
├── frontend/                         # Frontend source
│   ├── src/
│   │   ├── entries/                 # Vite entry points (one per page)
│   │   └── static/
│   │       ├── js/                  # React components, pages, stores
│   │       └── css/                 # SCSS styles and themes
│   ├── build/                       # Build output
│   │   └── production/
│   │       └── static/
│   │           ├── assets/          # Vite-built JS/CSS (content-hashed)
│   │           └── .vite/
│   │               └── manifest.json # Vite manifest (maps entries to hashed files)
│   ├── packages/                    # Frontend packages
│   │   ├── vjs-plugin/
│   │   ├── vjs-plugin-font-icons/
│   │   └── media-player/
│   ├── vite.config.js               # Vite configuration
│   └── postcss.config.js            # PostCSS (autoprefixer)
├── static/                          # Third-party libraries and site images (DO NOT DELETE)
│   ├── lib/                        # Libraries (video.js, fonts, etc.)
│   ├── css/_extra.css              # Site-specific CSS overrides
│   └── ...
├── static_collected/                # Final collected static files (git-ignored)
│   ├── assets/                     # Vite assets (from frontend build)
│   ├── admin/                      # Django admin files
│   ├── lib/                        # Libraries
│   └── css/_extra.css              # Site-specific CSS
└── scripts/
    └── build_frontend.sh            # Build automation script
```

**Important**: The `static/` folder contains third-party libraries, site images, and `_extra.css`. Do NOT delete it. `collectstatic` takes Django admin and other package assets from the installed packages.

## Makefile Commands

| Command               | Description                                    |
| --------------------- | ---------------------------------------------- |
| `make frontend-build` | Build all frontend packages and collect static |
| `make frontend-dev`   | Start Vite development server (HMR)            |
| `make frontend-clean` | Clean all build directories                    |
| `make quick-build`    | Build main app only (skips packages)           |
| `make design-system`  | Build the design-system export                 |

## Configuration

### Django Settings

The following settings in `cms/settings.py` control static file and Vite handling:

```python
# Static files URL prefix
STATIC_URL = "/static/"

# Where collectstatic outputs files
STATIC_ROOT = os.path.join(BASE_DIR, "static_collected")

# Where Django looks for static files
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, "frontend", "build", "production", "static"),
    os.path.join(BASE_DIR, "static"),
]

# Plain storage — Vite already handles content hashing
STORAGES = {
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

# Django-Vite integration
DJANGO_VITE = {
    "default": {
        "dev_mode": os.getenv("VITE_DEV_MODE", "False") == "True",
        "manifest_path": os.path.join(BASE_DIR, "frontend", "build", "production", "static", ".vite", "manifest.json"),
    },
}
```

Vite hashes only the files it builds. When a template references another static
file whose content can change at the same path, such as
`static/lib/videojs-esm-shim.js`, use `{% versioned_static %}` from
`custom_tags` instead of `{% static %}`. The tag appends `?v=` and a content
hash, so a changed file gets a new URL that the CDN has not cached. Each web
worker computes the hash once, so restart the workers after the file changes.
A vendored library whose path carries its version, such as
`static/lib/video-js/7.20.2/`, does not need it.

### Dev Mode

Set `VITE_DEV_MODE=True` in your environment to enable HMR:

- Django serves pages on port 8000
- `{% vite_hmr_client %}` injects a script that connects to Vite on port 5173
- Asset changes reflect instantly without page reload

### NGINX Configuration (Production)

```nginx
# Block Vite manifest from public access
location ^~ /static/.vite/ {
    return 404;
}

# Hashed assets — immutable cache
location ~* ^/static/assets/ {
    alias /home/cinemata/cinematacms/static_collected/assets/;
    expires 1y;
    add_header Cache-Control "public, max-age=31536000, immutable";
}

# All other static files — moderate cache
location /static/ {
    alias /home/cinemata/cinematacms/static_collected/;
    expires 7d;
    add_header Cache-Control "public";
}
```

## Troubleshooting

### Problem: Changes not appearing

1. Clear browser cache
2. Run `make frontend-clean && make frontend-build`
3. Run `uv run manage.py collectstatic --noinput`

### Problem: Build fails

1. Check Node.js installation: `node --version` (should be v26.x)
2. Clear npm cache: `npm cache clean --force`
3. Remove node_modules and reinstall:
   ```bash
   cd frontend && rm -rf node_modules && npm install
   ```

### Problem: HMR not working

1. Verify Vite dev server is running (`make frontend-dev`)
2. Verify `VITE_DEV_MODE=True` is set for the Django process
3. Check browser console for WebSocket connection errors to port 5173
4. Ensure both Django (8000) and Vite (5173) servers are running

### Problem: collectstatic reports 0 files

1. Check `frontend/build/production/static/` contains files
2. Verify `STATICFILES_DIRS` configuration
3. Ensure `static/` folder exists

### Problem: 404 errors for static files

1. Run `uv run manage.py collectstatic --noinput`
2. Check `STATIC_URL` and `STATIC_ROOT` configuration
3. Ensure web server is configured to serve from `STATIC_ROOT`

## Development Tips

1. **Use Vite dev server for rapid development** — CSS/JS changes reflect instantly via HMR
2. **Use `make quick-build`** when only main app code changed (skips package builds)
3. **Sub-packages are independent** — they use their own build tools and only need rebuilding when their code changes
