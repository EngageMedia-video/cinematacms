---
status: accepted
---

# The Python interpreter comes from uv, not the operating system

Shipped in v3.5.0 by [#1187](https://github.com/EngageMedia-video/cinematacms/pull/1187), with gunicorn replacing uWSGI in [#1188](https://github.com/EngageMedia-video/cinematacms/pull/1188). Servers run Ubuntu 24.04 since [#1186](https://github.com/EngageMedia-video/cinematacms/pull/1186) and Ubuntu 26.04 since [#1294](https://github.com/EngageMedia-video/cinematacms/pull/1294) (v3.6.0).

Cinemata runs on Python 3.14. Servers run Ubuntu 24.04 or 26.04, which ship Python 3.12 and Python 3.14. Whatever the release, the application virtualenv is built from a uv-managed CPython (`uv python install`), kept under `/opt/cinematacms/python`. The system `python3` remains on the server for operating-system tools and the observability exporters, but the application never runs on it. Each interpreter gets its own versioned virtualenv under `/home/cinemata/venvs/`. The systemd units and the deploy scripts reach the active one only through the `/home/cinemata/venv` link, so moving to another interpreter, or back, means changing the link and restarting the services.

## Considered Options

- **Use the Python that the Ubuntu release ships.** This ties the Python version to the OS release. Ubuntu 24.04's Python 3.12 is older than the 3.14 the application needs, and a release upgrade replaces the OS Python under the running application.
- **Install Python from the deadsnakes PPA.** This is a third-party apt source with no guaranteed builds for future Ubuntu releases, and it still ties the upgrade to `apt`.

## Consequences

- The OS Python and the app Python are separate interpreters on purpose, also on Ubuntu 26.04 where both are 3.14. Run `/home/cinemata/venv/bin/python`, not `python3`, for anything that imports Django.
- gunicorn installs from `requirements.txt` into each virtualenv, and `deploy/mediacms.service` starts it through the `/home/cinemata/venv` link, so each new virtualenv brings its own gunicorn.
- Moving to a newer Ubuntu release does not move the application's Python. The observability exporter virtualenv uses the OS `python3`, so it is rebuilt after each release upgrade.
