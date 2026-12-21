# Cinemata mediacms-frontend

## **Requirements**

- Node.js **26** (see `.nvmrc`)
- the pnpm version that `packageManager` declares in `package.json`

---

## Pre-installation

`packages/media-player`, `packages/vjs-plugin` and `packages/vjs-plugin-font-icons` are part of the pnpm workspace in this folder. The installation step below installs their dependencies and builds them.

> [!WARN]
> Make sure that the `/dist` folders for all packages (`vjs-plugin`, `media-player`, and `vjs-plugin-font-icons`) have their respective `.css` and `.js` files. This will be important for the development and build steps listed below.

---

## **Installation**

    pnpm install --frozen-lockfile
    pnpm run build:packages

---

## **Development**

    pnpm run dev

Open in browser: [localhost:5173](http://localhost:5173)

- Django app still runs separately in local development. See `docs/technical/FRONTEND_WORKFLOW.md` for full workflow.

## **Storybook**

Run isolated shared-component workbench from `frontend/`:

    pnpm run storybook

Build static Storybook:

    pnpm run build-storybook

Run shared component tests:

    pnpm run test:components

Shared reusable primitives live in `src/features/shared/components/`. Keep stories colocated with components as `*.stories.jsx`.

---

## **Build**

    pnpm run build

Generates the folder "**_build/production_**".

---

## **Transfer files into backend/server (django root)**

You can either:

1. Manually copy files and folders:
   - from "**_build/production/_**" into "**_static/_**"

2. Or run the collectstatic command:

    ```bash
    python manage.py collectstatic --noinput

    # or with uv:
    uv run manage.py collectstatic --noinput
    ```
