# Deploy CinemataCMS

Use `install.sh` for a new Ubuntu 24.04 or 26.04 server. Use
`deploy/apply-release-config.sh` after an application upgrade. Both commands use
the same nginx, systemd, and observability files. To move an existing Ubuntu
22.04 or 24.04 server to a newer release, follow
[Upgrade a server to a newer Ubuntu release](#upgrade-a-server-to-a-newer-ubuntu-release).

## Runtime configuration

CinemataCMS reads deployment-varying application settings only from environment
variables. Local development loads the repository `.env` file. Systemd services
load `/etc/cinematacms/app.env`; `deploy/apply-release-config.sh` creates it with
mode `0640`, preserves operator-managed values, and supplies stable telemetry
worker identity values. `install.sh` creates it before its first management
command and loads it, so installation runs with the same settings and keys as
the services.

`/etc/cinematacms/deployment.env` contains only inputs owned by the release tool,
such as domain, proxy, and observability mode. It is not loaded by Django.

During the first upgrade, the release updater imports supported values from the
ignored legacy `cms/local_settings.py` and `/etc/cinematacms/observability.env`.
The application no longer imports either legacy configuration source.
If a client has an uppercase legacy setting outside the migration contract, the
upgrade stops and reports only its name. Add an explicit environment mapping or
confirm that the setting is obsolete before retrying; values are never printed.

Existing installations must provision the runtime environment before installing
or restarting the new systemd units:

```bash
sudo git -c safe.directory=/home/cinemata/cinematacms -C /home/cinemata/cinematacms pull --ff-only
sudo /home/cinemata/cinematacms/deploy/apply-release-config.sh --no-restart
sudo /home/cinemata/cinematacms/restart_script.sh
```

The CI deploy job performs these steps in this order. This ordering also makes
the first deployment safe when the currently running `restart_script.sh` comes
from a release that predates `app.env`.

### Restart after a Python package change

A running process imports modules on first use. A process that keeps running
after the Python packages change can load a new module beside an old one and
fail. A Celery worker in that state can lose its tracing, which
`CinemataTracingUnconfigured` reports (see the
[observability contract](../docs/technical/observability-contract.md#traces-and-logs)).

`restart_script.sh` and `rollback.sh` restart the seven application units
(`mediacms`, `cinematacms-ws`, `celery_long`, `celery_short`, `celery_whisper`,
`celery_email`, and `celery_beat`) once `pip install -r requirements.txt`
starts. They restart `mediacms` first, which restarts `cinematacms-ws` with
it, then reload nginx, then restart the Celery units, so nginx
serves the new site configuration as soon as gunicorn listens. A failed nginx
reload fails the deploy, and the Celery units still restart. They restart
the units even when a later step fails or the script receives `SIGTERM` or
`SIGHUP`, and still exit with the failure status. A signal can reach the
script but not `pip`, so the restart waits until `pip` exits. The restart does
not run after `SIGKILL` or a host crash.

After a failed frontend build or migration, the units therefore run the new
code with the previous static files or a partly migrated database. Fix the
failure and run `restart_script.sh` again, or run `rollback.sh`.

If you change the Python packages by hand, restart all seven units before you do
anything else:

```bash
sudo systemctl restart mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat
```

### Health check after a restart

After the restart, `restart_script.sh` checks the new release, trying a probe
that fails while the services start up to 8 times, 2 seconds apart.
`/health/live` and `/health/ready` must answer 200 with
`"status": "ok"` from gunicorn on loopback, and nginx must serve the entry file
that the served Vite manifest names at `https://127.0.0.1/static/`. Each application unit and nginx must be
active, and the `short`, `long`, `whisper` and `email` Celery workers must
answer a ping. A failed check fails the deploy and prints the `rollback.sh`
commands. The script does not roll back by itself, because a rollback does not
reverse migrations.

The `deploy-dev` job then requests `/health/live`, `/health/ready` and the
homepage from the dev site's public address. Set that origin, such as
`https://dev.example.org`, in the repository variable `DEPLOY_DEV_SITE_URL`.
The job fails while the variable is unset. When the dev server sets
`HEALTH_READY_TOKEN`, put the same value in the repository secret
`DEPLOY_DEV_HEALTH_READY_TOKEN`.

## Size the process budget for a small server

The released process counts suit a server with memory to spare. On a small
server, set a lower count for each service in `/etc/cinematacms/app.env`:

| Key | Sets | Default | Trial value |
| --- | --- | ---: | ---: |
| `CINEMATA_WEB_WORKERS` | gunicorn workers, each with 10 threads | 8 | 4 |
| `CINEMATA_CELERY_LONG_CONCURRENCY` | `celery_long` pool, which runs the encodings | 4 | 1 |
| `CINEMATA_CELERY_SHORT_CONCURRENCY` | `celery_short` pool | 10 | 2 |
| `CINEMATA_CELERY_EMAIL_CONCURRENCY` | `celery_email` pool | 4 | 1 |
| `CINEMATA_CELERY_WHISPER_CONCURRENCY` | `celery_whisper` pool | 1 | 1 |

The defaults live in `deploy/gunicorn.conf.py` and in the `deploy/celery_*.service` units. A
key in `app.env` replaces its default, and a missing key keeps it. The release
updater preserves the keys. It accepts only a positive integer for each, with
no comment on the same line. For any other value it stops before it restarts a
service.

The trial values come from one development server with about 6 GiB of memory,
recorded in
[issue #999](https://github.com/EngageMedia-video/cinematacms/issues/999). Use
them as a starting point, not as a rule. No out-of-memory kill occurred in the
51 hours after the change, but one heavy encoding still left less than 1 GiB
available. Measure available memory under your own encoding load and adjust.

A drop-in that already sets `CELERYD_OPTS` with its own `--concurrency` still
decides that pool size. Remove the option from the drop-in when you move the
value to `app.env`.

### Return freed web memory to the system

The trial also set a fixed glibc `mmap` threshold for the web service. Every
unit loads `app.env`, so set it in a drop-in for the web unit only,
`/etc/systemd/system/mediacms.service.d/allocator.conf`:

```ini
[Service]
Environment=MALLOC_MMAP_THRESHOLD_=131072
```

By default, glibc raises this threshold as a process frees large blocks, up to
32 MiB on a 64-bit system, and keeps the freed blocks in the heap of the
process. A fixed 128 KiB
threshold makes glibc map each larger block separately and return it to the
system when the process frees it. The cost is a system call and new page faults
for each of those allocations. The trial did not measure this setting apart
from the lower process counts, so its share of the saving is unknown. Leave it
out unless measurements on your server show that web memory stays high after
traffic falls.

The release updater replaces only the unit files, so a drop-in directory stays
in place.

### Apply and verify

First let the release updater check the new values. It reports an invalid count
and changes no service:

```bash
sudo /home/cinemata/cinematacms/deploy/apply-release-config.sh --no-restart
```

A restart of the web service does not touch a running task, so it is safe at
any time:

```bash
sudo systemctl daemon-reload
sudo systemctl restart mediacms
```

Do not restart any Celery unit while an encoding runs. The restart of one
worker, including `celery_short` or `celery_email`, can stop an encoding that
another worker runs. When no encoding is active, restart the Celery units:

```bash
sudo systemctl restart celery_long celery_short celery_email celery_whisper
```

While an encoding runs, leave the units running and remove idle processes from
each pool instead. The key in `app.env` then takes effect at the next restart.
The number is how many processes to remove, and the name before `@` is `long`,
`short`, `email`, or `whisper`:

```bash
cd /home/cinemata/cinematacms
sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a; /home/cinemata/venv/bin/celery -A cms control pool_shrink 3 -d "long@$(hostname)"'
```

Then check the live sizes. The first command counts the gunicorn workers. In the
output of the second, the length of each `pool.processes` list is the live size
of that pool. `max-concurrency` keeps the size the worker started with, so it
does not show a later `pool_shrink`.

```bash
pgrep -c -P "$(systemctl show -p MainPID --value mediacms)"
sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a; /home/cinemata/venv/bin/celery -A cms inspect stats'
```

To roll back, delete the keys from `app.env` and the drop-in, then repeat the
steps above. The defaults return. `pool_grow` adds processes to a running pool
as `pool_shrink` removes them.

### Add swap for short peaks

Swap is an optional capacity measure that an operator provisions outside this
repository. It absorbs a short memory peak, such as one heavy encoding, that
would otherwise end in an out-of-memory kill. On the trial server, 2 GiB of
swap peaked at 187 MiB of use over 51 hours. Swap that stays in heavy use means
the process budget is too large for the server.

```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

To remove it, run `sudo swapoff /swapfile`, delete the `/swapfile` line from
`/etc/fstab`, and delete the file.

## Install a new server

Run the interactive installer:

```bash
sudo ./install.sh
```

The installer asks for the portal hostname, portal name, reverse proxy mode,
and observability mode. Run the installer without prompts for an automated
deployment:

```bash
sudo ./install.sh \
  --non-interactive \
  --domain video.example.org \
  --portal-name "Example Video" \
  --proxy cloudflare \
  --observability local
```

Use `--proxy none` when nginx receives traffic directly. Use
`--proxy cloudflare` only when Cloudflare proxies the domain.

The `local` observability mode installs the Ubuntu Prometheus package and the
pinned OpenTelemetry Collector Contrib package when they are missing.
Prometheus listens on `127.0.0.1:9090` and scrapes the protected nginx
`/metrics` endpoint. The collector listens for OTLP HTTP traces on
`127.0.0.1:4318` and writes trace summaries to its systemd journal. Run these
commands to inspect each service:

```bash
curl --fail http://127.0.0.1:9090/-/healthy
sudo journalctl -u cinematacms-otelcol
```

Use `--observability none` when another deployment system manages Prometheus
and application tracing is disabled.

To add a local Grafana dashboard, follow the
[self-hosted observability tutorial](https://github.com/EngageMedia-video/cinematacms/wiki/Self-hosted-Observability).

Use `--observability managed` when another deployment system provides the
Prometheus and OpenTelemetry Collector services. This mode enables application
tracing to `http://127.0.0.1:4318/v1/traces`, stops the local observability
services, and does not install a second Collector. When
`deploy/observability/install.sh` has installed the full stack, its
`cinematacms-otelcol` unit reads `/etc/cinematacms-observability/otelcol.yml`;
each later apply leaves that unit in place and keeps the Collector running.
The generated application environment also contains
`OBSERVABILITY_REFERENCE_LOOKUP_TOKEN` and
`OBSERVABILITY_REFERENCE_HMAC_KEY`. Give the lookup token only to the managed
monitoring service that calls the internal incident-reference endpoint. The
endpoint allows loopback callers by default, resolves forwarded addresses only
through `TRUSTED_PROXIES`, limits each caller to 30 requests per minute, rejects
bodies larger than 1 KiB, and emits audit events without the submitted value.
Configure `OBSERVABILITY_REFERENCE_ALLOWED_IPS` with explicit addresses or CIDR
ranges only when the monitoring service runs on another host, and use HTTPS or
mTLS for that connection.

### Upgrade Node.js on an existing server

`install.sh` runs `install-nodejs.sh`, which installs the Node.js LTS release
line that the frontend requires, makes it the nvm default for root, installs the
pnpm that `packageManager` declares in `frontend/package.json`, and points
`/usr/local/bin/node`, `npm`, `npx` and `pnpm` at them. `restart_script.sh` finds
these tools through those links, because `sudo` does not load nvm. When a
release raises the Node.js line or the pnpm version, run the release's
`install-nodejs.sh` on each existing server before you deploy the release.
Otherwise the server builds the frontend with the old tools. The script also
installs `libatomic1` with `apt-get`, because Node.js 26 does not start without
`libatomic.so.1`.

```bash
cd /home/cinemata/cinematacms
sudo git -c safe.directory="$PWD" fetch origin
sudo git -c safe.directory="$PWD" show <commit-sha>:install-nodejs.sh > /tmp/install-nodejs.sh
sudo git -c safe.directory="$PWD" show <commit-sha>:frontend/package.json > /tmp/frontend-package.json
sudo bash /tmp/install-nodejs.sh /tmp/frontend-package.json
sudo sh -c 'command -v node; command -v pnpm; node --version; pnpm --version'
```

Use the commit that you are about to deploy as `<commit-sha>`. The last
command shows the `node` and `pnpm` that `restart_script.sh` finds on the `PATH`
that `sudo` sets. They must be in `/usr/local/bin`, `node` must report the major
version in `frontend/.nvmrc`, and `pnpm` the version in `packageManager`. If
`command -v` shows another path, an earlier entry on the `sudo` `PATH` holds an
old install. Remove that install before you deploy.

### Move an existing server to pnpm

The frontend is one pnpm workspace with one lockfile, `frontend/pnpm-lock.yaml`.
A server that was installed for an npm release needs two steps for its first
deploy of a pnpm release.
A server on a release older than v3.5.0 first upgrades to v3.5.0, because the
new `restart_script.sh` runs `deploy/migrate-python-runtime.sh` from the
checkout, and older checkouts do not have it.

1. Install pnpm with the commands of
   [Upgrade Node.js on an existing server](#upgrade-nodejs-on-an-existing-server).
2. Deploy with the `restart_script.sh` of the new release, not the one that the
   server has:

   ```bash
   cd /home/cinemata/cinematacms
   sudo git -c safe.directory="$PWD" show <commit-sha>:restart_script.sh > /tmp/restart_script.sh
   sudo bash /tmp/restart_script.sh --revision <commit-sha>
   ```

The server's old script runs `npm ci` after it has moved the checkout, and
`npm ci` fails without `package-lock.json`. It stops there with the new code and
Python packages in place, the application services restarted, the old frontend
served and no database migration applied. If you ran the old script, finish the
deploy with the checkout's script, which is now the new one:
`sudo ./restart_script.sh --revision <commit-sha>`. A deploy with
`--frontend-artifact` installs no frontend dependencies, so it needs neither
step.

`rollback.sh` still works for a rollback to an npm release, because it builds
with `npm run build` and the `frontend/node_modules` that the server has. Keep
`npm` linked in `/usr/local/bin`. To deploy a pnpm release again after such a
rollback, follow step 2 again, because the checkout holds the old script.

### Keep the Celery queues across a Redis restart

Celery keeps its queues in the same Redis as Django's cache and sessions. The
stock Ubuntu Redis saves them in snapshots only, so a Redis that stops
uncleanly loses the messages queued since its last snapshot. The installer
does not change this.

We recommend two settings for the Redis that `CELERY_BROKER_URL` names (or
`REDIS_LOCATION` when that is unset):

- Turn on its append-only file (`appendonly yes`), so a restart keeps the
  queued messages. Turn it on in the running Redis first
  (`CONFIG SET appendonly yes`) and wait until `INFO persistence` shows the
  rewrite finished, then add it to the configuration file. Redis that starts
  with `appendonly yes` and no append-only file ignores its snapshot and
  starts empty.
- Keep queued messages from eviction. Use `maxmemory-policy noeviction`, or a
  separate Redis for the broker. Under `noeviction`, Redis rejects cache and
  session writes too once it reaches `maxmemory`. The stock Ubuntu Redis sets
  no `maxmemory`, so it evicts nothing.

### Upgrade to Celery 5.7

Celery 5.7 and redis-py 8 need Redis server 6.2 or newer. Ubuntu 24.04 ships
Redis 7.0 and Ubuntu 26.04 ships a newer one, so a server on either release
meets this. Ubuntu 22.04 ships Redis 6.0, which is too old: a worker on it
fails to connect to the broker.

Before you deploy a release with Celery 5.7, ask each Redis that the
application uses for its version. The command runs with the settings of
`app.env`, as the services do, and prints each broker URL without its
password:

```bash
sudo -i
cd /home/cinemata/cinematacms
systemd-run --quiet --collect --pipe --wait -p User=www-data -p Group=www-data \
  -p WorkingDirectory=/home/cinemata/cinematacms -p EnvironmentFile=/etc/cinematacms/app.env \
  /home/cinemata/venv/bin/python manage.py shell --no-imports -c '
from django_redis import get_redis_connection

from cms.celery import app, broker_urls

print("cache runs Redis", get_redis_connection("default").info("server")["redis_version"])
for url in sorted(broker_urls()):
    with app.connection(url) as connection:
        print(connection.as_uri(), "runs Redis", connection.default_channel.client.info("server")["redis_version"])
'
```

If every line shows 6.2 or newer, deploy as usual. `restart_script.sh`
installs the new Celery, Kombu and redis-py from `requirements.txt` and restarts
the seven application units (see
[Restart after a Python package change](#restart-after-a-python-package-change)):

```bash
sudo /home/cinemata/cinematacms/restart_script.sh --revision <commit-sha>
sudo systemctl --no-pager status celery_long celery_short celery_whisper celery_email celery_beat
```

If a line shows an older Redis, do not deploy the release on that server.
First move the server to Ubuntu 24.04 or newer
(see [Upgrade a server to a newer Ubuntu release](#upgrade-a-server-to-a-newer-ubuntu-release)),
or point the setting at a Redis 6.2 or newer, then run the check again.

### Mark lost encodes failed after a broker purge

A purge of the Celery queues removes the messages of encodes that were waiting.
Their rows stay pending and dispatched, so nothing sends them again, and they
hold their uploader's encode slots. Follow
[Mark lost encodes failed after a broker purge](../docs/admin-guides/fail-lost-encodes.md)
in a maintenance window after every deliberate purge, and after Redis stops
uncleanly. Then encode the listed media again.

### Create missing HLS streams

`MP4HLS_COMMAND` names the Bento4 command that creates HLS streams. It defaults
to `/opt/bento4/bin/mp4hls`, where `install.sh` installs Bento4. A server that
still has the older `Bento4-SDK-1-6-0-632.x86_64-unknown-linux` directory in its
checkout keeps using that one: the release updater writes its path to
`/etc/cinematacms/app.env`.

In releases up to v3.5.0, the default named the older directory only, so a
server without it created no HLS streams unless `MP4HLS_COMMAND` was set. After
such a server is upgraded, check that the command exists
(`ls /opt/bento4/bin/mp4hls`, or the path in `app.env`), because the tasks
create nothing without it. Then queue the missing streams once:

```bash
sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
cd /home/cinemata/cinematacms
runuser -u www-data -- /home/cinemata/venv/bin/python manage.py shell' <<'PY'
from files.models import Media
from files.tasks import create_hls
missing = Media.objects.filter(hls_file="", encodings__status="success", encodings__chunk=False, encodings__profile__codec="h264")
tokens = list(missing.order_by().values_list("friendly_token", flat=True).distinct())
_ = [create_hls.delay(token) for token in tokens]
print(f"Queued {len(tokens)} media")
PY
```

## Upgrade a server to a newer Ubuntu release

This procedure moves an existing server to a newer Ubuntu LTS release with
`do-release-upgrade`. Run it on a test copy of the server before you run it on a
server that serves visitors.

Ubuntu upgrades one LTS release at a time. A 22.04 server goes to 24.04 first,
and then to 26.04. Each hop follows the same steps. Finish and check one hop
before you start the next.

| Hop | PostgreSQL project suite (PGDG) before | PGDG suite after | `python3` after |
| --- | --- | --- | --- |
| 22.04 to 24.04 | `jammy-pgdg` | `noble-pgdg` | 3.12 |
| 24.04 to 26.04 | `noble-pgdg` | `resolute-pgdg` | 3.14 |

An in-place release upgrade cannot be undone. Ubuntu has no downgrade path, so
the only rollback is to restore the server from a copy. That copy is a provider
snapshot or a disk image. If neither can be restored, you rebuild the server from
your backups, so on a server with no provider snapshot, such as a bare-metal
server, the backups are the rollback. Do not start the first hop until you have
finished [Back up what a rebuild needs](#back-up-what-a-rebuild-needs). See also
[Roll back a release upgrade](#roll-back-a-release-upgrade).

### Back up what a rebuild needs

This is required. Do it all once before the upgrade window, including the
restore test. Then take the backup again before each hop.

One run of this section is one backup generation: the database dumps, the file
archive and the media copy, all taken while the application units are stopped.
Sync the media only after the database dumps, the row counts and the file archive
of the same run are on the other machine and passed `COPY OK`. A generation is
complete when its media sync has succeeded too and the list of its media files
is on the other machine. A rollback restores the newest complete generation.
The media copy is a single directory that each sync updates, even a sync that
fails part way. Each sync moves the files that it replaces into a directory named
for its generation, so you can still
[rebuild the media of an older generation](#copy-the-media-files). Keep the
dumps, the file archive and the replaced media of each generation.

The backup holds passwords, private keys and, in the database dump, the keys of
encrypted films. Encrypt the copy on the other machine, or its disk, and let only
the operators who restore backups read it. Run every command on the server in
one root shell with `umask 077`, so that only root can read the files. Do not
print `globals.sql` or any env or settings file to the terminal.

#### Stop new work and drain the queues

The backup does not hold the Redis broker. A task that is still queued is gone
after a rebuild, but the row of a queued encode stays pending and holds its
uploader's encode slot. So let the workers finish every queued task before you
stop them.

Open a root shell:

```bash
sudo -i
```

In that shell, define `as_app` and `count_tasks` with the functions in
[Switch an existing server to a broker database of its own](#switch-an-existing-server-to-a-broker-database-of-its-own).

Let every management command that queues tasks, such as
`backfill_video_sprites`, finish, or stop it. Then stop the scheduler and the web
service, so that nothing new is queued. The site is down from here:

```bash
umask 077
cd /
systemctl stop celery_beat mediacms
```

Run these commands until each of the four workers, `long@`, `short@`, `whisper@`
and `email@` followed by the host name, answers `- empty -` to each `inspect`,
and each line of `count_tasks` ends in `holds 0 tasks`. A worker that does not
answer is missing from the output, so wait until all four appear. The loop asks
in the order that a task moves, so a task that moves between two questions shows
in a later answer. An encode can take up to two hours.

```bash
for state in scheduled reserved active; do
  as_app celery -A cms inspect "$state" --timeout 10
done
count_tasks
```

Then stop the workers. Stop the services of any other databases on the server
too, so that the row counts match the dumps:

```bash
systemctl stop celery_long celery_short celery_whisper celery_email
```

If the server runs Docker, stop its containers as well, such as an error
tracker that keeps its data in this PostgreSQL. The block records which
containers ran, so that you start the same ones again later. It keeps a list
from an earlier run whose containers are still stopped, such as the run before
the previous hop. A container with the restart policy `always` would start
again at the next reboot, before the indexes are rebuilt after a hop, so the
block sets it to `unless-stopped` until you start the containers again. A
stopped container with `always` also starts at a reboot, so the block stops when
any container still has that policy. Go on only when it prints
`CONTAINERS STOPPED`:

```bash
(
set -euo pipefail
cd /root
if [ ! -s running-containers.txt ]; then
  docker ps -q > running-containers.new && mv running-containers.new running-containers.txt
fi
if [ ! -s always-restart-containers.txt ]; then
  xargs -r docker inspect -f '{{if eq .HostConfig.RestartPolicy.Name "always"}}{{.Id}}{{end}}' \
    < running-containers.txt | sed '/^$/d' > always-restart-containers.new
  mv always-restart-containers.new always-restart-containers.txt
fi
xargs -r docker update --restart=unless-stopped < always-restart-containers.txt > /dev/null
xargs -r docker stop < running-containers.txt > /dev/null
running=$(docker ps -q)
[ -z "$running" ] || { echo "STOP: these containers still run:"; echo "$running"; exit 1; }
always=$(docker ps -aq | xargs -r docker inspect -f '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' | { grep ' always$' || true; })
[ -z "$always" ] || { echo "STOP: these containers would start at a reboot:"; echo "$always"; exit 1; }
echo "CONTAINERS STOPPED"
)
```

A count can stay above zero while every worker is idle. A worker that died or
was stopped still holds a task, and Redis delivers it again only after a day.
Wait for that. If you cannot, or the queues cannot drain for another reason, the
tasks that are left are lost in a rebuild. After such a rebuild,
[mark the lost encodes failed](#mark-lost-encodes-failed-after-a-broker-purge).

#### Find the application's database cluster

A server can run more than one PostgreSQL cluster. The commands that back up,
check and reindex the database need the port of the application's cluster in
`PGPORT`. Run this in each new shell before them. It reads `DATABASE_PORT` from
`/etc/cinematacms/app.env`. Without that setting, the application uses 5432,
so the command does too:

```bash
unset PGPORT
port=$(sudo sed -n 's/^DATABASE_PORT=//p' /etc/cinematacms/app.env | tail -n 1 | tr -d "\"'")
[ -n "$port" ] || port=5432
cluster=$(pg_lsclusters --no-header | awk -v port="$port" '$3 == port && $4 ~ /^online/ { print $1 "/" $2 }')
if [ -n "$cluster" ]; then
  export PGPORT="$port"
  echo "application cluster: $cluster on port $PGPORT"
else
  echo "STOP: no online cluster on the application's port '$port'"
  pg_lsclusters
fi
```

Go on only when it prints the `application cluster` line. `sudo` does not pass
`PGPORT` on, so each command names the port with `-p`.

#### Dump the databases

Check that `/var/backups` has room for the dumps and the file archive. The
commands back up the
[application's cluster](#find-the-applications-database-cluster) only.

`APP_DB` is the application's database. The block reads it from
`DATABASE_NAME` in `/etc/cinematacms/app.env`. Without that setting, the
application uses `mediacms`, so the block does too. Do not type the name
yourself: a server can hold a database named `mediacms` that the application
does not use, and the checks below would then pass on the wrong database. The
block saves the name in the backup, where the restore test reads it. Go on only
when it prints the `application database` line:

```bash
BACKUP=/var/backups/cinematacms-upgrade/$(date +%Y%m%d-%H%M)
mkdir -p "$BACKUP"
APP_DB=
if names=$(sudo sed -n 's/^DATABASE_NAME=//p' /etc/cinematacms/app.env); then
  APP_DB=$(tail -n 1 <<< "$names" | sed -E "s/^\"(.*)\"\$/\\1/; s/^'(.*)'\$/\\1/")
  [ -n "$APP_DB" ] || APP_DB=mediacms
  echo "$APP_DB" > "$BACKUP/app-db.txt"
  echo "backup: $BACKUP"
  echo "application database: $APP_DB"
else
  echo "STOP: cannot read /etc/cinematacms/app.env"
fi
```

Dump the roles, and then each database into a file of its own. Each block in
parentheses stops at its first error and ends with an `OK` line. Go on only when
you see that line.

```bash
(
set -euo pipefail
: "${PGPORT:?find the application cluster first}"
sudo -u postgres pg_dumpall -p "$PGPORT" --globals-only > "$BACKUP/globals.sql"
sudo -u postgres psql -p "$PGPORT" -Atc "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate" > "$BACKUP/databases.txt"
cat "$BACKUP/databases.txt"
grep -qx "$APP_DB" "$BACKUP/databases.txt" || { echo "STOP: $APP_DB is not in the database list"; exit 1; }
while read -r db; do
  sudo -u postgres pg_dump -p "$PGPORT" -Fc "$db" < /dev/null > "$BACKUP/$db.dump"
done < "$BACKUP/databases.txt"
echo "DUMPS OK"
)
```

Count the rows of every table. The restore test compares against these counts.
The first query writes the number of tables, so a database without tables still
gets a count file that is not empty.

```bash
(
set -euo pipefail
: "${PGPORT:?find the application cluster first}"
cat > "$BACKUP/count-rows.sql" <<'SQL'
SELECT 'tables', count(*) FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema');
SELECT format('SELECT %L, count(*) FROM %I.%I', schemaname || '.' || tablename, schemaname, tablename)
FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
\gexec
SQL
grep -qx "$APP_DB" "$BACKUP/databases.txt" || { echo "STOP: $APP_DB is not in the database list"; exit 1; }
while read -r db; do
  sudo -u postgres psql -p "$PGPORT" -At -v ON_ERROR_STOP=1 -d "$db" < "$BACKUP/count-rows.sql" \
    | LC_ALL=C sort > "$BACKUP/$db.counts"
  [ -s "$BACKUP/$db.counts" ] || { echo "STOP: no counts for $db"; exit 1; }
done < "$BACKUP/databases.txt"
echo "COUNTS OK"
)
```

#### Archive the configuration and programs

The archive holds `/etc`, which includes the systemd units in
`/etc/systemd/system`, `/etc/crontab`, the `/etc/cron.*` directories, and the apt
sources and keyrings. It also holds `/opt`, every user's crontab, the apt
keyrings outside `/etc`, and the CinemataCMS checkout without the media files.

The block checks the archive by listing the file names. Do not extract or print
the files. The last line must be `ARCHIVE OK`. The copy step refuses a backup
without it:

```bash
(
set -euo pipefail
rm -f "$BACKUP/files.ok"
paths=()
for path in etc opt var/spool/cron/crontabs usr/share/keyrings usr/share/postgresql-common/pgdg home/cinemata/cinematacms; do
  if [ -e "/$path" ]; then paths+=("$path"); fi
done
tar --numeric-owner --exclude=home/cinemata/cinematacms/media_files --exclude=node_modules \
  -czf "$BACKUP/files.tar.gz" -C / "${paths[@]}"
dpkg --get-selections > "$BACKUP/packages.txt"
tar -tzf "$BACKUP/files.tar.gz" > "$BACKUP/files.list"
wc -l < "$BACKUP/files.list"
grep -E '^etc/(cinematacms|apt/sources\.list\.d|apt/keyrings|systemd/system)/[^/]+$|^var/spool/cron/' "$BACKUP/files.list"
touch "$BACKUP/files.ok"
echo "ARCHIVE OK"
)
```

#### Archive Docker projects

Skip this if the server does not run Docker. A database inside a container is not
in the dumps above and is not covered by the restore test. Its volume is archived
here. Dump it with its own tools as well.

Save each compose project directory, and list the host directories that
containers mount:

```bash
docker ps -aq | xargs -r docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' \
  | sed '/^$/d' | sort -u > "$BACKUP/compose-dirs.txt"
tar --numeric-owner -czf "$BACKUP/compose.tar.gz" -T "$BACKUP/compose-dirs.txt"
docker ps -aq | xargs -r docker inspect -f '{{range .Mounts}}{{if eq .Type "bind"}}{{println .Source}}{{end}}{{end}}' \
  | sed '/^$/d' | sort -u
```

Add each listed directory that is outside the archived paths to your backup. Then
archive every volume. The containers are already stopped, from
[Stop new work and drain the queues](#stop-new-work-and-drain-the-queues). A
volume that fails to archive is recorded in `FAILED`. The copy step refuses the
backup until you fix the cause, delete `FAILED` and archive the volumes again:

```bash
cp /root/running-containers.txt "$BACKUP/running-containers.txt"
docker volume ls -q > "$BACKUP/volumes.txt"
while read -r volume; do
  tar --numeric-owner -czf "$BACKUP/volume-$volume.tar.gz" \
    -C "$(docker volume inspect -f '{{.Mountpoint}}' "$volume")" . \
    || { echo "FAILED: $volume"; echo "$volume" >> "$BACKUP/FAILED"; }
done < "$BACKUP/volumes.txt"
```

#### Copy everything off the server

The other machine needs SSH that can run `rsync`, and nothing else. Every
command here and in [Copy the media files](#copy-the-media-files) runs on this
server, so a backup account that may run `rsync` but has no interactive shell
works too. An account that offers only SFTP does not. A minimal server image
may lack `rsync` itself. Install it with `apt-get install rsync` if
`command -v rsync` prints nothing.

Write the checksums, copy the backup to the other machine, and compare the copy
with the original. `rsync` reads both sides and lists each file that differs.
The last line must be `COPY OK`:

```bash
(
set -euo pipefail
grep -qx "$APP_DB" "$BACKUP/databases.txt" || { echo "STOP: $APP_DB is not in the database list"; exit 1; }
[ -e "$BACKUP/files.ok" ] || { echo "STOP: the file archive did not finish"; exit 1; }
[ ! -e "$BACKUP/FAILED" ] || { echo "STOP: these volumes failed to archive:"; cat "$BACKUP/FAILED"; exit 1; }
(cd "$BACKUP" && find . -maxdepth 1 -type f ! -name SHA256SUMS ! -name SHA256SUMS.new -printf '%P\0' \
  | sort -z | xargs -0 sha256sum -- > SHA256SUMS.new && mv SHA256SUMS.new SHA256SUMS)
name=$(basename "$BACKUP")
rsync -a --relative "$(dirname "$BACKUP")/./$name" <user>@<backup-host>:cinematacms-upgrade/
different=$(rsync -rcn --out-format=%n "$BACKUP/" "<user>@<backup-host>:cinematacms-upgrade/$name/")
[ -z "$different" ] || { echo "STOP: these files differ on the other machine:"; echo "$different"; exit 1; }
echo "COPY OK"
)
```

`SHA256SUMS` stays with the backup, so you can check the files again wherever
you copy them, as `sha256sum -c SHA256SUMS` in the backup directory.

#### Copy the media files

The media files are not in the dumps or the file archive. Copy them to the other
machine after `COPY OK`, while the units are still stopped, so that they match
the dumps.

The first copy can take a long time. Before your first backup generation, while
the other machine has no `cinemata-media` directory yet, you can run this once
with the site live, so that the run with the units stopped copies only the
changes. Do not run it later, because it changes the media copy with no dump to
match:

```bash
rsync -a --numeric-ids /home/cinemata/cinematacms/media_files/ <user>@<backup-host>:cinemata-media/
```

For each backup generation, run this in the shell where `BACKUP` is set. It moves
each file that it replaces on the other machine into
`cinemata-media-replaced/<generation>/`. Then it writes the list of the media
files of this generation, and copies it into the generation's backup directory on
the other machine. The last line must be `MEDIA SYNC OK`:

```bash
(
set -euo pipefail
: "${BACKUP:?}"
generation=${BACKUP##*/}
media=/home/cinemata/cinematacms/media_files
rsync -a --numeric-ids --backup --backup-dir="../cinemata-media-replaced/$generation" \
  "$media/" <user>@<backup-host>:cinemata-media/ || { echo "STOP: the media sync failed"; exit 1; }
find "$media/" ! -type d -printf '%P\0' > "$BACKUP/media-files.list"
rsync "$BACKUP/media-files.list" "<user>@<backup-host>:cinematacms-upgrade/$generation/media-files.list" \
  || { echo "STOP: the list of media files was not copied"; exit 1; }
echo "MEDIA SYNC OK"
)
```

The command adds and updates files and deletes none. Do not add `--delete`. If
you use another media sync, run it in place of the first `rsync`, and make sure
that it deletes nothing and keeps the files that it replaces.

To rebuild the media of an older generation, run this on the machine that gets
the media back, in an empty directory on the disk that will hold them. It copies
the media from the other machine into the new directory `media-restore`, and
then puts back the files that later generations replaced, the newest first.
Then it removes from `media-restore` each file that is not in the generation's
list, such as a later upload. The generation is the name of its backup
directory. The last line must be `MEDIA OK`:

```bash
(
set -euo pipefail
generation=<generation>
remote=<user>@<backup-host>:
rsync "${remote}cinematacms-upgrade/$generation/media-files.list" media-files.list \
  || { echo "STOP: no list of media files for $generation"; exit 1; }
[ -s media-files.list ] || { echo "STOP: no list of media files for $generation"; exit 1; }
mkdir media-restore
top=$(rsync --list-only "$remote" | awk '{ print $NF }')
grep -qx cinemata-media <<< "$top" || { echo "STOP: the other machine has no cinemata-media directory"; exit 1; }
rsync -a --numeric-ids "${remote}cinemata-media/" media-restore/
if grep -qx cinemata-media-replaced <<< "$top"; then
  replaced=$(rsync --list-only "${remote}cinemata-media-replaced/") \
    || { echo "STOP: cannot list cinemata-media-replaced on the other machine"; exit 1; }
  for later in $(awk '$NF != "." { print $NF }' <<< "$replaced" | sort -r); do
    [[ $later > $generation ]] || continue
    rsync -a --numeric-ids "${remote}cinemata-media-replaced/$later/" media-restore/
  done
fi
work=$(mktemp -d)
LC_ALL=C sort -z media-files.list > "$work/wanted"
find media-restore/ ! -type d -printf '%P\0' | LC_ALL=C sort -z > "$work/found"
LC_ALL=C comm -z -13 "$work/found" "$work/wanted" > "$work/missing"
if [ -s "$work/missing" ]; then
  echo "STOP: media-restore lacks these files of $generation:"
  tr '\0' '\n' < "$work/missing"
  exit 1
fi
LC_ALL=C comm -z -23 "$work/found" "$work/wanted" | (cd media-restore && xargs -0 -r rm -f --)
rm -rf "$work"
echo "MEDIA OK"
)
```

A backup host without a shell may not keep the owners of the files. Before the
application uses the restored media, give them to `www-data`, as the installer
does: `chown -R www-data:www-data media-restore`.

Before a hop, leave the units stopped. Otherwise start them and the other
services again:

```bash
systemctl start mediacms celery_long celery_short celery_whisper celery_email celery_beat
if [ -f /root/running-containers.txt ]; then
  xargs -r docker update --restart=always < /root/always-restart-containers.txt > /dev/null \
    && xargs -r docker start < /root/running-containers.txt > /dev/null \
    && rm -f /root/running-containers.txt /root/always-restart-containers.txt \
    && echo "CONTAINERS STARTED"
fi
```

#### Test the restore

A backup that you have not restored may not work. Before the upgrade window,
restore the dumps on a test machine that has the same PostgreSQL major version.
Copy the backup directory there. In a root shell, set `BACKUP` to that directory
and `VERSION` to the PostgreSQL major version, and create an empty cluster with
a new name for the test. `APP_DB` comes from the backup:

```bash
umask 077
cd /
BACKUP=<backup directory>
VERSION=<PostgreSQL major version>
APP_DB=$(cat "$BACKUP/app-db.txt")
CLUSTER=
name=restoretest_$(date +%s)
if pg_lsclusters --no-header | awk '{ print $2 }' | grep -qx "$name"; then
  echo "STOP: a cluster named $name already exists"
else
  pg_createcluster "$VERSION" "$name" --start && CLUSTER=$name
fi
echo "test cluster: ${CLUSTER:-none}"
```

`CLUSTER` is set only when this run created the cluster. The commands below
refuse to run without it.

Restore the roles and every database. The roles file reports
`role "postgres" already exists`, which is expected. Any other error in the roles
file stops the block. The last line must be `RESTORE OK`:

```bash
(
set -euo pipefail
: "${CLUSTER:?create the test cluster first}"
grep -qx "$APP_DB" "$BACKUP/databases.txt" || { echo "STOP: $APP_DB is not in the database list"; exit 1; }
errors=$(mktemp)
sudo -u postgres psql --cluster "$VERSION/$CLUSTER" -q -f - < "$BACKUP/globals.sql" 2> "$errors"
if grep -v 'role "postgres" already exists' "$errors" | grep -q .; then
  echo "STOP: the roles did not restore:"; cat "$errors"; rm -f "$errors"; exit 1
fi
rm -f "$errors"
while read -r db; do
  create=--create
  if [ "$db" = postgres ]; then create=; fi
  sudo -u postgres pg_restore --cluster "$VERSION/$CLUSTER" --exit-on-error $create -d postgres \
    < "$BACKUP/$db.dump"
done < "$BACKUP/databases.txt"
echo "RESTORE OK"
)
```

Compare the row counts with the source. Every database must say `MATCH`, and the
last line must be `COMPARE OK`:

```bash
(
set -euo pipefail
: "${CLUSTER:?create the test cluster first}"
grep -qx "$APP_DB" "$BACKUP/databases.txt" || { echo "STOP: $APP_DB is not in the database list"; exit 1; }
while read -r db; do
  [ -s "$BACKUP/$db.counts" ] || { echo "NO COUNTS: $db"; exit 1; }
  restored=$(sudo -u postgres psql --cluster "$VERSION/$CLUSTER" -At -v ON_ERROR_STOP=1 -d "$db" \
    < "$BACKUP/count-rows.sql" | LC_ALL=C sort)
  diff "$BACKUP/$db.counts" - <<< "$restored" || { echo "DIFFERENT: $db"; exit 1; }
  echo "MATCH: $db"
done < "$BACKUP/databases.txt"
echo "COMPARE OK"
)
```

Remove the test cluster that this run created:

```bash
pg_dropcluster "$VERSION" "${CLUSTER:?no test cluster from this run}" --stop && CLUSTER=
```

### Before the first hop

Do these once, while the server still runs its old release.

1. Check that the application does not run on Ubuntu's Python. Each release
   ships a different Python, so an application virtualenv built from
   `/usr/bin/python3` stops working after the upgrade:

   ```bash
   readlink -f /home/cinemata/venv/bin/python 2>/dev/null || readlink -f /home/cinemata/bin/python
   ```

   The command shows the interpreter that the services run: the one behind
   the `/home/cinemata/venv` link, or the one in `/home/cinemata` on an install
   that has no link yet. If the path starts with `/usr/bin/python3`,
   [move the application to the uv-managed interpreter](#move-to-another-python)
   first. Do not continue until the check shows no `/usr/bin` interpreter.

   After that move, `/home/cinemata/bin/python` still points at Ubuntu's
   Python. It belongs to the previous virtualenv that
   `migrate-python-runtime.sh --rollback` returns to. The upgrade breaks that
   virtualenv, so after the upgrade the Python rollback has nothing to return to.
2. Deploy a CinemataCMS release that supports Ubuntu 26.04. Its
   `install.sh --check-platform` accepts both 24.04 and 26.04, and its
   observability installer works with Python 3.14. A server on an older release
   may first need the steps in
   [Move an existing server to pnpm](#move-an-existing-server-to-pnpm).

   Check the Redis version first:

   ```bash
   redis-server --version
   ```

   Celery 5.7 needs Redis 6.2 or newer, and its workers exit at startup on an
   older Redis. Ubuntu 22.04 ships Redis 6.0. On such a server, deploy commit
   `e2cbc426`, the last release before Celery 5.7. It supports Ubuntu 26.04
   and runs Celery 5.6.3. Deploy the current release after the first hop,
   when Ubuntu 24.04 has installed Redis 7, and after step 6 of
   [After each hop](#after-each-hop) shows no failed unit.

   A server that already runs a later release goes back to `e2cbc426` this way.
   `restart_script.sh --revision` only moves forward, so check the commit out and
   deploy the checkout. The restart script cannot undo a migration of a later
   release, so first [find the application's database cluster](#find-the-applications-database-cluster),
   and check that the database has no migration that `e2cbc426` lacks. An
   earlier `rollback.sh` can leave such a migration applied while the checkout
   no longer has its file. Go on only when the block prints `MIGRATIONS OK`.
   Git refuses to work as root in a checkout that `www-data` owns, so these
   commands trust the checkout for that one git call:

   ```bash
   (
   set -euo pipefail
   : "${PGPORT:?find the application cluster first}"
   cd /home/cinemata/cinematacms
   db=$(sudo sed -n 's/^DATABASE_NAME=//p' /etc/cinematacms/app.env | tail -n 1 | tr -d "\"'")
   migrations() {
     sudo git -c safe.directory="$PWD" ls-tree -r --name-only "$1" \
       | sed -n 's#^\([^/]*\)/migrations/\([^/]*\)\.py$#\1.\2#p' | grep -v '\.__init__$'
   }
   target=$(migrations e2cbc426 | LC_ALL=C sort)
   apps=$( (migrations e2cbc426; migrations HEAD) | cut -d. -f1 | sort -u | paste -sd '|')
   applied=$(sudo -u postgres psql -p "$PGPORT" -d "${db:-mediacms}" -v ON_ERROR_STOP=1 -Atc \
     "SELECT app || '.' || name FROM django_migrations" | { grep -E "^($apps)\." || true; } | LC_ALL=C sort)
   later=$(LC_ALL=C comm -13 <(echo "$target") <(echo "$applied") | sed '/^$/d')
   [ -z "$later" ] || { echo "STOP: the database has migrations that e2cbc426 lacks:"; echo "$later"; exit 1; }
   echo "MIGRATIONS OK"
   )
   ```

   Then deploy `e2cbc426`. Its restart script does not trust the checkout by
   itself, so the last command passes the setting to it:

   ```bash
   cd /home/cinemata/cinematacms
   command -v pnpm || sudo ./install-nodejs.sh
   sudo git -c safe.directory="$PWD" checkout --detach e2cbc426
   sudo env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$PWD" \
     ./restart_script.sh --no-pull
   ```

   `install-nodejs.sh` runs when pnpm is missing, which is the case on a server
   that took its frontend from a CI artifact. After the hop, `git checkout main`
   and deploy again.
3. Check which PostgreSQL version CinemataCMS uses:
   [find the application's database cluster](#find-the-applications-database-cluster).
   If the cluster that it prints starts with `18/`, skip the rest of this step.
   The upgrade script stops with an error on such a server. Otherwise,
   [upgrade PostgreSQL to 18](#upgrade-postgresql-to-18). Do this after the
   deploy, because an older checkout has no upgrade script.

### Before each hop

1. [Stop new work and drain the queues](#stop-new-work-and-drain-the-queues).
   Then disable the application units, so that no reboot starts them before the
   indexes are rebuilt after the hop:

   ```bash
   sudo systemctl disable mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat
   ```

   A server on a release without the WebSocket server, such as `e2cbc426`,
   has no `cinematacms-ws` unit. There, leave `cinematacms-ws` out of this
   command and of the unit lists in the rest of this procedure, and expect six
   units where it says seven.

   Disable every other service that uses a database on this server too. With the
   observability stack, that includes `postgres-exporter`:

   ```bash
   sudo systemctl disable --now postgres-exporter
   ```

2. [Back up what a rebuild needs](#back-up-what-a-rebuild-needs) again, from
   [Find the application's database cluster](#find-the-applications-database-cluster)
   to [Copy the media files](#copy-the-media-files), and leave the units
   stopped. The restore test does not need to run again.

   Then copy the whole server. Take a snapshot of the disk from the hosting
   provider. A server with no provider snapshot, such as a bare-metal server,
   needs a disk image instead. See
   [Roll back a release upgrade](#roll-back-a-release-upgrade).
3. Bring the current release fully up to date, and reboot if the system asks for
   it. The application units are disabled, so they stay stopped:

   ```bash
   sudo apt-get update && sudo apt-get full-upgrade
   [ -f /var/run/reboot-required ] && sudo reboot
   ```

4. List held packages. The upgrader cannot upgrade a held package and can stop
   on one. Release each hold that you do not need, and note the rest:

   ```bash
   apt-mark showhold
   sudo apt-mark unhold <package>
   ```

5. List the third-party apt sources. The upgrader disables them, and you
   re-enable them after the hop. Record each file and its suite, such as PGDG or
   Grafana:

   ```bash
   grep -r '^deb\|^Suites\|^URIs' /etc/apt/sources.list.d/
   ```

6. Check the free space on `/` and `/boot`. The upgrader calculates the space
   that it needs and stops before it changes anything when the space is too
   small:

   ```bash
   df -h / /boot
   ```

7. Make sure that you can get back in if SSH stops during the hop. SSH goes
   down while its package is replaced, and an upgrader that waits for an answer
   in a lost session keeps it down.

   - Check that you can open the hosting provider's console and log in there.
     A root account without a password cannot log in at the console, so set a
     password or learn how the provider resets it. Without a console, a stuck
     upgrade cannot be recovered.
   - Let your own address reach port 1022, where the upgrader starts a second
     SSH server. A firewall that admits only ports 22, 80 and 443 blocks it.
     With `ufw`, use
     `sudo ufw allow from <your address> to any port 1022 proto tcp` instead,
     and delete it after the hop. With `iptables-persistent`, add the rule to
     the saved rules as well, because the upgrade reloads them when it replaces
     `iptables-persistent` and drops a rule that is not saved. Keep a copy of
     the saved rules, so that you can put it back after the hop:

     ```bash
     sudo iptables -I INPUT -p tcp --dport 1022 -s <your address> -j ACCEPT
     sudo cp -a /etc/iptables/rules.v4 /root/rules.v4.before-hop
     sudo sed -i '/^-A INPUT/{i -A INPUT -s <your address>/32 -p tcp -m tcp --dport 1022 -j ACCEPT
     :a;n;ba}' /etc/iptables/rules.v4
     ```

     After the hop, put the copy back and delete the rule:

     ```bash
     sudo cp -a /root/rules.v4.before-hop /etc/iptables/rules.v4
     sudo iptables -D INPUT -p tcp --dport 1022 -s <your address> -j ACCEPT
     ```

     The second SSH server accepts logins only until the upgrade replaces
     `openssh-server`. By then the main SSH server on port 22 runs the new
     version again.

### Run the hop

1. Open a root shell with `sudo -i` and keep it open until the reboot. The
   `sudo` command can be missing for a while during the upgrade to 26.04.

   Start the upgrade in that interactive SSH session. Do not start it inside
   `tmux`, `screen` or a command that SSH runs without a terminal. The
   upgrader runs itself inside `screen` and starts the fallback SSH server on
   port 1022 only when it sees an interactive SSH session. It asks
   `Continue running under SSH?` first. If it does not ask, stop and start it
   from a plain SSH login. A minimal image may not have the command or
   `screen`. Install both with
   `sudo apt-get install ubuntu-release-upgrader-core screen`.

   ```bash
   sudo do-release-upgrade
   ```

   It offers the next LTS release when `/etc/update-manager/release-upgrades`
   has `Prompt=lts`. Ubuntu offers a new LTS release to an older LTS only after
   its first point release.

   If the SSH session drops, the upgrade goes on inside `screen` and stops at
   its next question. Log in on port 1022, or on the provider's console, and
   take the session back:

   ```bash
   ssh -p 1022 <user>@<server>
   sudo screen -x ubuntu-release-upgrade-screen-window
   ```

2. Answer the questions this way:

   - `Do you want to continue the upgrade anyways?` after a list of foreign
     packages from `apt.postgresql.org`: Yes. You switch PGDG to the new suite
     in step 2 of [After each hop](#after-each-hop).
   - `General mail configuration type` from `postfix`: `No configuration`,
     which leaves the current mail configuration unchanged.
   - `Remove obsolete packages?`: Yes. The list holds libraries of the old
     release, such as `python3.12` and ImageMagick 6. The application runs on
     its own Python, and `convert` then runs ImageMagick 7.
   - `Restart required`: No. Reboot yourself after step 3.
   - A configuration file that you, the hosting provider or CinemataCMS
     changed, such as `/etc/nginx/nginx.conf`, `/etc/ssh/sshd_config`,
     `/etc/redis/redis.conf` or `/etc/default/grub`: keep the installed
     version. `deploy/apply-release-config.sh` writes
     `/etc/nginx/nginx.conf` only when the file is missing, so it does not bring
     back a file that the upgrader replaced.
   - `Do you want to upgrade glibc now?` from `libc6`: Yes. It stops the
     services that it lists, such as `postgresql`, and starts them again.
   - `Restart services during package upgrades without asking?`: Yes.
   - `Automatically restart Docker daemon?` from `docker.io`: Yes. The
     containers are already stopped.
   - `Save current IPv4 rules?` and `Save current IPv6 rules?` from
     `iptables-persistent`: No. The saved rules stay as they are. On a server
     that runs Docker, the current rules also hold Docker's own chains, which
     do not belong in the saved file.
3. When the upgrader finishes, check that each application unit is still
   disabled. This must print `disabled` seven times, or six without
   `cinematacms-ws`:

   ```bash
   systemctl is-enabled mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat
   ```

   Then reboot.

If the upgrade stopped part way, because the server rebooted or the session was
lost with no way back, finish it with the package tools. Keep the installed
configuration files, as above. Then check the units and reboot as in step 3:

```bash
sudo dpkg --configure -a
sudo apt-get -f install
sudo apt-get update && sudo apt-get dist-upgrade
sudo dpkg --audit
```

`dpkg --audit` prints nothing when every package is installed. The third-party
sources may still name the old release, so check them in step 2 of
[After each hop](#after-each-hop).

### After each hop

1. Confirm the release:

   ```bash
   cd /home/cinemata/cinematacms && sudo ./install.sh --check-platform
   ```

   The command prints `Supported platform: Ubuntu 24.04 (amd64)` after the first
   hop and `Ubuntu 26.04` after the second. An `arm64` server prints `(arm64)`.

   Check that the server can still look up names. This must print an address:

   ```bash
   getent hosts archive.ubuntu.com
   ```

   A server that listed its DNS servers in a plain `/etc/resolv.conf` file can
   lose them, because the upgrade puts the `systemd-resolved` stub in its place.
   Give the stub the same servers. The file archive of the backup holds the old
   file as `etc/resolv.conf`:

   ```bash
   sudo mkdir -p /etc/systemd/resolved.conf.d
   printf '[Resolve]\nDNS=<server> <server>\n' | sudo tee /etc/systemd/resolved.conf.d/dns.conf
   sudo systemctl restart systemd-resolved
   ```
2. Re-enable each third-party source that you recorded.

   - PGDG: write the source again with the suite of the new release. The
     upgrader renames the file, such as to `pgdg.list.distUpgrade` or
     `pgdg.list.disabled`:

     ```bash
     echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo "$VERSION_CODENAME")-pgdg main" \
       | sudo tee /etc/apt/sources.list.d/pgdg.list
     ```

     If your recorded source used another key path in `signed-by`, keep that
     path.
   - A source in the newer `.sources` format, such as NodeSource, stays in
     place with the line `Enabled: no` added. Delete that line:

     ```bash
     sudo sed -i '/^Enabled: no$/d' /etc/apt/sources.list.d/<file>.sources
     ```

   - Grafana: its suite is `stable` on every release. Write the entry that you
     recorded again. For a Grafana that CinemataCMS installed:

     ```bash
     echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" \
       | sudo tee /etc/apt/sources.list.d/grafana.list
     ```

   Then update the packages from those sources:

   ```bash
   sudo apt-get update && sudo apt-get full-upgrade
   ```

3. Rebuild the database indexes. The new release sorts text with a newer C
   library, so PostgreSQL reports a collation version mismatch, and an index on
   a text column can return wrong results until it is rebuilt. The application
   units are still disabled and stopped. Keep them that way until this step
   succeeds.

   First [find the application's database cluster](#find-the-applications-database-cluster)
   again. If it stops because that cluster is `down`, start it with
   `sudo systemctl start postgresql@18-<cluster name>` and run it again. Then
   rebuild:

   ```bash
   (
   set -euo pipefail
   : "${PGPORT:?find the application cluster first}"
   sudo -u postgres reindexdb -p "$PGPORT" --all
   sudo -u postgres psql -p "$PGPORT" -v ON_ERROR_STOP=1 -Atc "SELECT format('ALTER DATABASE %I REFRESH COLLATION VERSION;', datname) FROM pg_database WHERE datallowconn" \
     | sudo -u postgres psql -p "$PGPORT" -v ON_ERROR_STOP=1
   echo "REINDEX OK"
   )
   ```

   `REFRESH COLLATION VERSION` records the new version and ends the warning. It
   [does not check](https://www.postgresql.org/docs/18/sql-altercollation.html)
   that the indexes were rebuilt. So the block stops before it when
   `reindexdb` fails. Fix the cause and run the block again.

   Then check that this command prints nothing:

   ```bash
   sudo -u postgres psql -p "${PGPORT:?}" -Atc "SELECT datname FROM pg_database WHERE datcollversion <> pg_database_collation_actual_version(oid)"
   ```

4. Rebuild whisper.cpp with the new compiler and libraries, before step 5
   starts the transcription worker:

   ```bash
   cd /home/cinemata/whisper.cpp
   sudo rm -rf build
   sudo make
   sudo chown -R www-data:www-data /home/cinemata/whisper.cpp
   cd /home/cinemata/cinematacms
   ```

5. Only after step 3 printed `REINDEX OK`, apply the release configuration. It
   validates nginx with `nginx -t`, and enables and restarts the application
   units:

   ```bash
   sudo ./deploy/apply-release-config.sh
   ```

   Then enable and start the other services that you disabled before the hop.
   With the observability stack:

   ```bash
   sudo systemctl enable --now postgres-exporter
   ```

   Start the Docker containers that you stopped before the hop, and give back
   the restart policy `always` to those that had it. When both succeed, the
   block deletes the lists and prints `CONTAINERS STARTED`, so that the drain
   before the next hop records the containers again. When it does not, the
   lists stay, so that you can run it again after you fix the cause:

   ```bash
   sudo -i
   if [ -f /root/running-containers.txt ]; then
     xargs -r docker update --restart=always < /root/always-restart-containers.txt > /dev/null \
       && xargs -r docker start < /root/running-containers.txt > /dev/null \
       && rm -f /root/running-containers.txt /root/always-restart-containers.txt \
       && echo "CONTAINERS STARTED"
   fi
   exit
   ```

6. Check that no unit failed. After a hop, `celery-exporter` from the
   observability stack stays failed until step 7 rebuilds it:

   ```bash
   systemctl --failed
   systemctl status nginx redis-server postgresql mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat
   ```

7. If the full observability stack is installed, run its installer again with
   the environment file that you installed it with. It rebuilds the Celery
   exporter virtualenv with the new release's `python3`, because the old
   virtualenv cannot run any more. Do not run this installer on Ubuntu 22.04:
   the pinned exporter needs Python 3.11 or later, and 22.04 has 3.10. Then
   verify the stack:

   ```bash
   sudo deploy/observability/install.sh --env <environment file>
   sudo deploy/observability/install.sh --env <environment file> --verify-only
   ```

8. Check that the media tools still run:

   ```bash
   ffmpeg -version | head -1
   convert -version | head -1
   /opt/bento4/bin/mp4hls --help | head -3
   /home/cinemata/whisper.cpp/build/bin/whisper-cli --help | head -3
   ```

   An older install can keep Bento4 elsewhere. Then `MP4HLS_COMMAND` in
   `/etc/cinematacms/app.env` names its `mp4hls`. Check that one with
   `sudo grep -E '^MP4HLS_COMMAND=' /etc/cinematacms/app.env`.

9. Upload a short video with an audio track. Confirm that the encodings, the
   poster, the sprite sheet, the animated preview, and HLS playback all
   complete, and that a transcription request produces subtitles.
10. Check that Certbot can still renew the certificate:

   ```bash
   sudo certbot renew --dry-run
   ```

11. Check that the daily log rotation still works. `systemctl --failed` in
    step 6 does not show this yet, because the timer first runs it the next
    day. A package that the new release renamed can leave its old logrotate
    file behind next to the renamed one. On 26.04, `cloud-init` leaves
    `/etc/logrotate.d/cloud-init` next to `cloud-init-base`. Logrotate then
    reports a duplicate log entry and stops. The block moves each such
    leftover to `/root` when dpkg marks it obsolete and another file in
    `/etc/logrotate.d`, one that logrotate reads, has the same content. It then prints `LOGROTATE OK`
    or the errors that are left:

    ```bash
    (
    set -euo pipefail
    dpkg-query -W -f='${Conffiles}\n' \
      | awk '$3 == "obsolete" && $1 ~ "^/etc/logrotate[.]d/" {print $1}' | sort -u \
      | while read -r old; do
          [ -f "$old" ] || continue
          for other in /etc/logrotate.d/*; do
            # Logrotate skips backups like these, so they cannot replace the leftover.
            case "$other" in
              "$old" | */.* | *~ | *,v | *.dpkg-* | *.ucf-* | *.rpm* | *.disabled | *.cfsaved | *.swp) continue ;;
            esac
            if [ -f "$other" ] && cmp -s "$old" "$other"; then
              sudo mv "$old" "/root/$(basename "$old").logrotate-obsolete"
              echo "moved $old, a copy of $other"
              break
            fi
          done
        done
    status=0
    output=$(sudo logrotate --debug /etc/logrotate.conf 2>&1) || status=$?
    errors=$(grep '^error:' <<< "$output" || true)
    if [ "$status" -ne 0 ] || [ -n "$errors" ]; then
      echo "STOP: logrotate exited with $status:"
      echo "${errors:-$output}" | tail -n 20
      exit 1
    fi
    echo "LOGROTATE OK"
    )
    ```

### Changes in Ubuntu 26.04

Ubuntu 26.04 replaces two basic tools. Check your own scripts and `sudoers`
files before the hop.

- `sudo` is [sudo-rs](https://github.com/trifectatechfoundation/sudo-rs). It
  does not support every `sudoers` option of the original `sudo`.
- The core utilities are
  [uutils coreutils](https://github.com/uutils/coreutils). A few commands behave
  differently from GNU coreutils. For example, `chown user: file` changes the
  owner and leaves the group, where GNU `chown` also sets the user's login
  group. Write `chown user:group` when the group matters.

### Roll back a release upgrade

Restore the snapshot or disk image that you took before the hop. Content
uploaded after the copy is lost unless you copy it out first. A newer Redis
writes its dump file in a format that an older Redis cannot read, so do not copy
`/var/lib/redis/dump.rdb` back to the restored server.

The copy was taken with the application units disabled. After you restore it,
enable and start them, and any other service that you disabled:

```bash
sudo systemctl enable --now mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat
```

With a provider snapshot, restore the snapshot.

A server with no provider snapshot restores from a disk image. Take the image
before the hop:

1. Finish [Back up what a rebuild needs](#back-up-what-a-rebuild-needs). Those
   backups protect the server if the image turns out to be unusable.
2. Boot the server into the hosting provider's rescue system. The image is only
   consistent when the server's disks are not mounted.
3. List the disks with `lsblk -f`, and save the output with the image.
4. Write an image of each system disk, the one that holds `/` and `/boot`, to
   another machine. Run these commands in `bash` once for each disk. Set the
   disk, the hop and the destination:

   ```bash
   DISK=/dev/<disk>
   HOP=<hop, such as 22.04-to-24.04>
   BACKUP_HOST=<user>@<backup-host>
   ```

   ```bash
   (
   set -euo pipefail
   image=cinemata-disk-images/$(basename "$DISK")-$HOP-$(date +%Y%m%d-%H%M%S).img.zst
   ssh "$BACKUP_HOST" 'umask 077 && mkdir -p cinemata-disk-images && chmod 700 cinemata-disk-images'
   dd if="$DISK" bs=4M status=progress | zstd -T0 | ssh "$BACKUP_HOST" "umask 077 && set -C && cat > $image.partial"
   size=$(blockdev --getsize64 "$DISK")
   copied=$(ssh "$BACKUP_HOST" "bash -o pipefail -c 'zstd -dc $image.partial | wc -c'")
   [ "$copied" -eq "$size" ] || { echo "BAD IMAGE: $copied bytes copied, $DISK has $size"; exit 1; }
   ssh "$BACKUP_HOST" "mv -n $image.partial $image"
   echo "IMAGE OK: $image"
   )
   ```

   The image holds passwords and private keys, so only the backup user can read
   it. The last line must be `IMAGE OK` with the file name. Record that name.
   Delete a `.partial` file, which is not a usable image.
5. Reboot into the server's own system.

To roll back, boot the rescue system again and write each disk's image from
before the failed hop back to the same disk. This overwrites the disk:

```bash
(
set -o pipefail
ssh <user>@<backup-host> 'cat cinemata-disk-images/<image file>' | zstd -d | dd of=/dev/<disk> bs=4M status=progress \
  && echo "WRITE OK"
)
```

Reboot, then enable and start the units as above.

#### Image the file systems to a second disk

The image above copies every block of each system disk over the network, and
needs a shell on the backup host. When the server has a disk that holds neither
`/` nor `/boot`, such as a separate data disk, you can image the file systems
onto that disk instead. Only the blocks in use are copied, so an image is about
as big as the data on its file system, and it needs no upload.

This works when:

- `/` and `/boot` are ext2, ext3 or ext4 file systems, on partitions, on LVM
  volumes, or on software RAID (`md`) arrays.
- The server boots with UEFI. The image holds the file systems and the EFI
  system partitions, not the start of each disk, where a BIOS boot loader
  lives. On a BIOS server, use the whole-disk image above.
- The partition table and the arrays are still intact when you write the image
  back. The image does not rebuild them.

The data disk is not a backup of its own. If it fails during the upgrade, the
image goes with it, and you rebuild from
[the backups](#back-up-what-a-rebuild-needs).

Finish [Back up what a rebuild needs](#back-up-what-a-rebuild-needs), and boot
the rescue system. Assemble the arrays if the rescue system has not, with
`mdadm --assemble --scan`, and mount the data disk, for example on `/mnt`. Do
not mount `/` or `/boot`. Run `lsblk -f` to find the devices. Then set:

```bash
HOP=<hop, such as 22.04-to-24.04>
IMAGES=<directory on the data disk, such as /mnt/cinemata-disk-images>
FILESYSTEMS="root:<device of />"
EFI_PARTS="<EFI system partition of each disk>"
```

When `/boot` has a file system of its own, add it to `FILESYSTEMS`, as
`"root:/dev/md1 boot:/dev/md0"`. Use the array device on a RAID server, not a
partition of one disk. List the EFI system partition of every disk that has
one, as `"/dev/sda1 /dev/sdb1"`.

Take the image. Each file system ends with an `IMAGE OK` line, and the last line
must be `IMAGES OK` with a directory name. Record that name with the hop:

```bash
(
set -euo pipefail
: "${HOP:?}" "${IMAGES:?}" "${FILESYSTEMS:?}"
check_device() {
  case "$(blkid -p -o value -s TYPE "$1" 2> /dev/null)" in
    ext2|ext3|ext4) ;;
    *) echo "STOP: $1 is not an ext2, ext3 or ext4 file system"; return 1 ;;
  esac
  ! findmnt -rn --source "$1" > /dev/null || { echo "STOP: $1 is mounted"; return 1; }
  if detail=$(mdadm --detail "$1" 2> /dev/null); then
    active=$(awk -F': *' '/Active Devices/ { print $2 }' <<< "$detail")
    members=$(awk -F': *' '/Raid Devices/ { print $2 }' <<< "$detail")
    [ "$active" = "$members" ] || { echo "STOP: $1 runs on $active of its $members disks"; return 1; }
  fi
}
fs_bytes() { dumpe2fs -h "$1" 2> /dev/null | awk -F': *' '/^Block count/ { n = $2 } /^Block size/ { s = $2 } END { printf "%.0f\n", n * s }'; }
for entry in $FILESYSTEMS; do
  check_device "${entry#*:}"
done
dir=$IMAGES/$HOP-$(date +%Y%m%d-%H%M%S)
mkdir -p -m 700 "$IMAGES"
mkdir -m 700 "$dir"
{ lsblk -f; cat /proc/mdstat 2> /dev/null || true; } > "$dir/layout.txt"
for entry in $FILESYSTEMS; do
  name=${entry%%:*}
  device=${entry#*:}
  e2image -ra -p "$device" "$dir/$name.img"
  e2fsck -fn "$dir/$name.img" > /dev/null 2>&1 || { echo "STOP: $name.img does not pass e2fsck"; exit 1; }
  [ "$(stat -c %s "$dir/$name.img")" -eq "$(fs_bytes "$device")" ] || { echo "STOP: $name.img has the wrong size"; exit 1; }
  echo "IMAGE OK: $name"
done
for part in ${EFI_PARTS:-}; do
  efi=$dir/efi-$(basename "$part").img
  dd if="$part" of="$efi" bs=4M conv=fsync status=none
  cmp "$part" "$efi" || { echo "STOP: $efi does not match $part"; exit 1; }
  echo "IMAGE OK: efi-$(basename "$part")"
done
if [ -n "${EFI_PARTS:-}" ]; then
  (cd "$dir" && sha256sum efi-*.img > efi.sha256)
fi
chmod 600 "$dir"/*
sync
echo "IMAGES OK: $dir"
)
```

If `e2fsck` stops it, run `e2fsck -fn` on the device itself. If that fails too,
the file system was not shut down cleanly: boot the server's own system, shut it
down, and take the image again. Unmount the data disk and reboot into the
server's own system.

To roll back, boot the rescue system again, assemble the arrays and mount the
data disk read-only. Set `FILESYSTEMS` and `EFI_PARTS` as before, and `dir` to
the directory from `IMAGES OK`. This overwrites `/`, `/boot` and the EFI system
partitions:

```bash
(
set -euo pipefail
dir=<directory from IMAGES OK>
: "${FILESYSTEMS:?}"
check_device() {
  case "$(blkid -p -o value -s TYPE "$1" 2> /dev/null)" in
    ext2|ext3|ext4) ;;
    *) echo "STOP: $1 is not an ext2, ext3 or ext4 file system"; return 1 ;;
  esac
  ! findmnt -rn --source "$1" > /dev/null || { echo "STOP: $1 is mounted"; return 1; }
  if detail=$(mdadm --detail "$1" 2> /dev/null); then
    active=$(awk -F': *' '/Active Devices/ { print $2 }' <<< "$detail")
    members=$(awk -F': *' '/Raid Devices/ { print $2 }' <<< "$detail")
    [ "$active" = "$members" ] || { echo "STOP: $1 runs on $active of its $members disks"; return 1; }
  fi
}
for entry in $FILESYSTEMS; do
  check_device "${entry#*:}"
  e2fsck -fn "$dir/${entry%%:*}.img" > /dev/null 2>&1 || { echo "STOP: ${entry%%:*}.img does not pass e2fsck"; exit 1; }
done
for part in ${EFI_PARTS:-}; do
  grep -q " efi-$(basename "$part").img\$" "$dir/efi.sha256" 2> /dev/null || { echo "STOP: no image of $part"; exit 1; }
done
if [ -n "${EFI_PARTS:-}" ]; then
  (cd "$dir" && sha256sum --quiet -c efi.sha256) || { echo "STOP: an EFI image changed after it was taken"; exit 1; }
fi
for entry in $FILESYSTEMS; do
  e2image -ra -p "$dir/${entry%%:*}.img" "${entry#*:}"
  e2fsck -fn "${entry#*:}" > /dev/null 2>&1 || { echo "STOP: ${entry#*:} does not pass e2fsck after the write"; exit 1; }
done
for part in ${EFI_PARTS:-}; do
  dd if="$dir/efi-$(basename "$part").img" of="$part" bs=4M conv=fsync status=none
done
sync
echo "WRITE OK"
)
```

On a RAID server it writes to the arrays, not to one disk, so every disk gets
the old system and none can resync the new one over it. After `WRITE OK`,
unmount the data disk, reboot, and enable and start the units as above.

The image and write-back commands were tested on ext3 and ext4 file systems on
loop devices. They have not run on a RAID array or in a hosting provider's
rescue system.

If you cannot write the image back, rebuild the server from
[the backups](#back-up-what-a-rebuild-needs). Take the database dumps, the file
archive and the media files from the newest complete backup generation. If a
later media sync ran, even one that failed, or you need an older generation,
[rebuild that generation's media](#copy-the-media-files) and use it with its
dumps.

1. Reinstall the old Ubuntu release from the rescue system, and install
   CinemataCMS. The installer does not run on 22.04, so rebuild a 22.04 server
   on 24.04. Stop the application units.
2. Extract `files.tar.gz` into an empty directory, not over `/`:
   `mkdir /root/restore && tar -xzpf files.tar.gz -C /root/restore`. Copy back
   the configuration, settings, units, and crontabs that you need.
3. Restore `globals.sql`, then each database dump, with the commands of the
   restore test, but into the application's cluster.
   [Find it](#find-the-applications-database-cluster), write `-p "$PGPORT"` in
   place of each `--cluster` option, and leave out the line that checks
   `CLUSTER`. If no cluster is on that port, give the new cluster the port with
   `sudo pg_conftool <version> main set port <port>`, restart it, and find it
   again. Drop the empty database that the installer created before you restore
   its dump.
4. Copy the media files back, and restore the Docker projects and volumes.
5. Before you start the application units, mark failed the encodes whose
   message is lost. The Redis broker is not in the backups, so a restored encode
   that was waiting has no message and holds its uploader's encode slot. With
   the units still stopped and Redis running, list those encodes:

   ```bash
   sudo systemd-run --quiet --collect --pipe --wait -p User=www-data -p Group=www-data \
     -p WorkingDirectory=/home/cinemata/cinematacms -p EnvironmentFile=/etc/cinematacms/app.env \
     /home/cinemata/venv/bin/python manage.py fail_lost_encodings --web-beat-and-workers-stopped
   ```

   systemd loads `app.env` here as it does for the services, so a broker URL
   with `&` reads the same as in the services. A shell `source` would split it.

   Then mark them failed:

   ```bash
   sudo systemd-run --quiet --collect --pipe --wait -p User=www-data -p Group=www-data \
     -p WorkingDirectory=/home/cinemata/cinematacms -p EnvironmentFile=/etc/cinematacms/app.env \
     /home/cinemata/venv/bin/python manage.py fail_lost_encodings --web-beat-and-workers-stopped --apply
   ```

   If the command refuses, do not start the web application. Fix the cause as
   [the guide](../docs/admin-guides/fail-lost-encodes.md) describes, and run it
   again.
6. Start the application units. Then encode the listed media again, as step 7
   of [the guide](../docs/admin-guides/fail-lost-encodes.md#procedure)
   describes.

## Nginx request handling

The deployment files split nginx ownership as follows:

- `deploy/nginx.conf` owns the complete nginx template and the default
  `compression` access log. A fresh install keeps the distribution's
  `/etc/nginx/nginx.conf`, so this file is not installed there.
- `deploy/nginx/cinematacms-proxy.conf` owns the `5800M` request-body limit and
  the headers for every location that passes to gunicorn. The release updater
  installs it on new and existing servers. It also removes a
  `client_max_body_size` set by hand inside such a location, which would
  otherwise fail `nginx -t`. A limit at server or http level does not apply to
  these locations; the snippet's limit does.
- `deploy/nginx/cinematacms-http.conf` owns settings that the release updater
  installs into `/etc/nginx/conf.d/` on both new and existing servers. It defines
  the public-site log format and waits up to 300 seconds between reads from a
  client request body. The five-minute idle window supports slow upload
  requests (8 MiB tus chunks) without leaving dead client connections open
  indefinitely.
- `deploy/mediacms.io` owns the public HTTP and HTTPS servers. Each user-facing
  location passes requests over HTTP to the local gunicorn server. It waits up
  to 300 seconds between writes to gunicorn and 900 seconds between reads from
  it. The longer read window covers the synchronous final-chunk combine and
  media-file save for large uploads.
- `deploy/nginx/cinematacms-upstream.conf` owns the address of the
  `cinematacms_app` upstream, which every location that passes to gunicorn
  names. Gunicorn reads its listen address from this file. The release updater
  installs it into `/etc/nginx/conf.d/`, and so does
  `deploy/observability/install.sh`, whose application metrics listener names
  the same upstream.
- `deploy/nginx/cinematacms-proxy.conf` owns the request headers of every
  location that passes to gunicorn: `Host`, `X-Real-IP`, and
  `X-Forwarded-Proto`. Each line replaces what the client sent, except that
  `cinematacms-http.conf` keeps the scheme that Cloudflare reports. See
  [Application server](#application-server).
- `deploy/nginx/cinematacms-websocket.conf` owns the `/ws/` location in each
  server. It passes WebSocket upgrades to the `cinematacms_ws` upstream, which
  `deploy/nginx/cinematacms-ws-upstream.conf` points at `127.0.0.1:9002`, and
  waits up to an hour between messages in either direction. It replaces
  `X-Forwarded-For` with the client address, which uvicorn trusts from nginx,
  and uses no variable of `cinematacms-http.conf`, so nginx still accepts it
  after a rollback to a release without it. See
  [WebSocket server](#websocket-server).
- `deploy/nginx/cinematacms-metrics.conf` owns the loopback-only `/metrics`
  location. It is not a user-request path, so it keeps the nginx proxy timeout
  defaults.
- `deploy/nginx/cinematacms-rate-limits.conf` owns per-client-network request
  limits for `/view` (10 r/s, burst 40), media reactions (5 r/s, burst 20),
  restricted-media passwords (1 r/s, burst 10), film files (25 r/s, burst 1,500)
  and film keys (5 r/s, burst 300). Rejected requests get `429`. The
  zones in `cinematacms-http.conf` key an IPv4 address, or the /64 of an IPv6
  address, matching the application limiters. The application's own limits still
  apply behind these edge limits.
- `deploy/logrotate-cinematacms-nginx` rotates the public-site access and error
  logs in `/var/log/cinematacms/nginx/` daily and deletes them after 14 days.
  These logs hold raw client IPs, so the directory (`root:www-data`, `0750`)
  admits only root and processes running as `www-data`: the nginx workers,
  which reopen the logs after rotation, gunicorn and the Celery services. The
  installer also grants the full-stack observability collector an ACL entry so
  it can ingest them.
  The release updater points an existing site's logs there; files already
  written under `/var/log/nginx/` age out under the distribution's nginx
  rotation.
- `deploy/cloudflare_real_ip.conf` owns the trusted Cloudflare address ranges
  installed when the deployment uses `--proxy cloudflare`.

The public locations explicitly keep `proxy_request_buffering on`.
Nginx therefore receives each upload request (one tus `PATCH`) before assigning a gunicorn
worker and can retry an upstream that has not received the request body. Turning
buffering off would occupy an application worker for the duration of a slow
client upload and would prevent retry after nginx starts sending the body.

The default access log uses the `compression` format from `deploy/nginx.conf`.
The public servers use the `cinematacms` format from
`deploy/nginx/cinematacms-http.conf`. Both record `$request_time`,
`$upstream_response_time`, and `$request_length` so an operator can distinguish
a slow client transfer from slow application work. The timeout values are
initial operational bounds. Tune them from the access logs.

Run a dry run to validate installer options without changing the server:

```bash
./install.sh \
  --non-interactive \
  --domain video.example.org \
  --proxy none \
  --observability none \
  --dry-run
```

## Application server

`deploy/mediacms.service` runs gunicorn with the settings in
`deploy/gunicorn.conf.py`: `CINEMATA_WEB_WORKERS` workers of 10 threads each,
as `www-data`, on the address of the `cinematacms_app` upstream in
`deploy/nginx/cinematacms-upstream.conf`. Gunicorn writes its own messages and
the output of the application to `logs/errorlog.txt`. It reopens that log on
`SIGUSR1`, which the full-stack log rotation sends after it renames the log.

The application takes the client address from `X-Real-IP` and the scheme from
`X-Forwarded-Proto` only when nginx on the same host sends the request over
loopback. nginx sets both on every request: the client address after realip,
and the scheme the request reached nginx with. A request that realip accepted
from Cloudflare keeps Cloudflare's `X-Forwarded-Proto`, which holds the
visitor's scheme. A client that reaches nginx directly cannot set either
header.

`sudo systemctl reload mediacms` starts new workers with the code on disk and
stops the old ones after their requests finish. A restart also lets requests in
progress finish, for up to 25 seconds, but nginx answers `502` until gunicorn
listens again.

Releases before gunicorn ran uWSGI behind `uwsgi_pass 127.0.0.1:9000`. On such
a server the release updater turns every such pass into a pass to the
`cinematacms_app` upstream and stops when a `uwsgi_pass` names any other
address. When the full observability stack is installed, it also renders that
stack's nginx listener and log rotation again. Gunicorn does not listen on
uWSGI's address, so nginx running the uWSGI site finds no listener there and
answers `502` at once. A uwsgi request that reached gunicorn would wait for an
HTTP request line until nginx's 900-second read timeout.

The first deploy of gunicorn runs the `restart_script.sh` of the uWSGI release
it replaces. That script restarts nginx only after every Celery unit, and not at
all when the deploy fails after the updater installed the gunicorn unit. So
that nginx serves the new site as soon as gunicorn listens,
`deploy/mediacms.service` queues an nginx reload each time gunicorn starts:

```ini
ExecStartPost=+/bin/systemctl --no-block try-reload-or-restart nginx.service
```

Delete that line together with `uwsgi.ini` once no server deploys from a uWSGI
release.

### Roll back to a uWSGI release

`rollback.sh` refuses to go from a gunicorn release to a uWSGI release, because
it installs neither the units nor the nginx files of its target. Run
`sudo ./rollback.sh --dry-run` first. It lists the commits to revert and the
apps whose migrations changed, then stops at this refusal.

Save the following script as `/root/rollback-to-uwsgi.sh` and run it with
`sudo bash /root/rollback-to-uwsgi.sh`. It stops at the first command that
fails. Fix the reported cause and run the remaining commands by hand.

```bash
set -Eeuo pipefail
cd /home/cinemata/cinematacms
# Git refuses to work as root in a checkout that www-data owns.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$PWD"
source restart_script.sh
deploy/migrate-python-runtime.sh --adopt-legacy-venv
source /home/cinemata/venv/bin/activate
# Django reads its settings, SECRET_KEY among them, from this file.
set -a; source /etc/cinematacms/app.env; set +a
TARGET="$(tail -n 1 /var/log/cinemata/deploy.log | cut -f2)"
DEPLOYED="$(tail -n 1 /var/log/cinemata/deploy.log | cut -f3)"
[ "$(git rev-parse HEAD)" = "$DEPLOYED" ] || { echo "HEAD is not the last deployed commit" >&2; exit 1; }
# The same refusal as rollback.sh. See "Move to another Python".
if ! git cat-file -e "$TARGET:deploy/migrate-python-runtime.sh" 2>/dev/null &&
  [ ! /home/cinemata/venv -ef /home/cinemata ]; then
  echo "Run deploy/migrate-python-runtime.sh --rollback first" >&2
  exit 1
fi

# The same steps as rollback.sh: the code, the Python packages and the frontend.
adopt_served_frontend
git checkout --detach "$TARGET"
install_python_requirements
roll_back_static_release "$TARGET"
reset_app_ownership

# Undo the conversion of the site to gunicorn.
sed -i \
  -e 's|^\([[:space:]]*\)include /etc/nginx/snippets/cinematacms-proxy\.conf;|\1include /etc/nginx/sites-enabled/uwsgi_params;|' \
  -e 's|^\([[:space:]]*\)proxy_read_timeout 900s;|\1uwsgi_read_timeout 900s;|' \
  -e 's|^\([[:space:]]*\)proxy_send_timeout 300s;|\1uwsgi_send_timeout 300s;|' \
  -e 's|^\([[:space:]]*\)proxy_request_buffering on;|\1uwsgi_request_buffering on;|' \
  -e 's|^\([[:space:]]*\)proxy_pass http://cinematacms_app;|\1uwsgi_pass 127.0.0.1:9000;|' \
  /etc/nginx/sites-available/mediacms.io
# The full observability stack, when installed, gets its uWSGI nginx listener and
# log rotation back. At a uWSGI release, render_nginx_app_metrics writes its file.
if [ -f /etc/cinematacms-observability/stack.env ]; then
  (
    set -a; source /etc/cinematacms-observability/stack.env; set +a
    source deploy/observability/install.sh
    render_nginx_app_metrics
    render_app_log_rotation > /etc/cinematacms-observability/app-logs.logrotate
  )
fi
# Installs the target's uwsgi_params, nginx snippets and units, then runs nginx -t.
deploy/apply-release-config.sh --no-restart

systemctl restart mediacms
systemctl reload nginx
systemctl restart celery_long celery_short celery_whisper celery_email celery_beat
printf '%s\t%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$DEPLOYED" "$TARGET" rollback >> /var/log/cinemata/deploy.log
```

Requests fail with `502` between the restart of `mediacms` and the reload of
nginx, usually for a few seconds. Then reverse the migrations that the dry run
listed, as its warning describes.

## WebSocket server

`deploy/cinematacms-ws.service` runs one uvicorn process on `127.0.0.1:9002`,
as `www-data`, with the same `app.env` as gunicorn. It serves `cms/asgi.py`,
which answers WebSocket connections under `/ws/` and nothing else; gunicorn
keeps every page. It accepts a connection only when its `Origin` is a host in
`ALLOWED_HOSTS`. Consumers share messages through the Redis at
`REDIS_LOCATION`, the one that holds the cache.

`/ws/ping/` answers `ping` with `pong`. Check a server through nginx:

```bash
sudo -u www-data /home/cinemata/venv/bin/python - video.example.org <<'PY'
import asyncio, sys
from websockets import connect

async def ping(host):
    async with connect(f"wss://{host}/ws/ping/", origin=f"https://{host}") as ws:
        await ws.send("ping")
        print(await ws.recv())

asyncio.run(ping(sys.argv[1]))
PY
```

It prints `pong`. A restart of `cinematacms-ws` closes every open connection,
and clients reconnect.

`mediacms.service` wants `cinematacms-ws.service`, which is part of it, so
every restart of `mediacms` starts or restarts the WebSocket server, whatever
release's script runs it. The first deploy of this unit runs the
`restart_script.sh` of the release it replaces. The updater installs the new
`mediacms.service` and this unit, and that script's `daemon-reload` and
restart of `mediacms` then start `cinematacms-ws`.

The unit starts only when the checkout has `cms/asgi.py`. After `rollback.sh`
to a release without it, the restart of `mediacms` leaves `cinematacms-ws`
inactive and `/ws/` answers `502`; nginx keeps the `/ws/` location and still
accepts its configuration. Undoing the rollback starts it again.

A deploy of a release without the WebSocket server runs its own updater, which
installs a `mediacms.service` without `Wants=cinematacms-ws.service`. A later
`rollback.sh` to a release with it installs no unit, so `cinematacms-ws` stays
inactive and `/ws/` answers `502` until the next deploy. Start it by hand:
`sudo systemctl start cinematacms-ws`.

## Celery broker database

A cache clear deletes every key in the cache's Redis database. A Celery broker
in that database loses its queued tasks at each clear, so the broker needs a
database of its own. `CELERY_BROKER_URL` names the broker. Without it, the
broker is the cache URL, `REDIS_LOCATION`.

- `install.sh` gives a new server the database after the cache's: the cache in
  database 1 and the broker in database 2, unless the installer's environment
  names another `REDIS_LOCATION` or `CELERY_BROKER_URL`. Without
  `CELERY_BROKER_URL`, it stops when the cache URL is not a plain `redis://`
  URL. Before any service starts, it stops when the broker database holds a
  key, or when the Redis server does not have that database or does not
  answer. It writes `/etc/cinematacms/app.env` only after these checks pass.
  On a server that already has that file, it derives no broker and runs no
  check: it writes each setting that its own environment holds into the file,
  as a release does.
- A release never changes the broker of an existing server.
  `deploy/apply-release-config.sh` and `install.sh` write each setting that
  their own environment holds into `app.env`, so run them from a shell that
  exports no `CELERY_BROKER_URL` or `REDIS_LOCATION` other than the server's.
- While the broker shares the cache's database, each `manage.py` command
  prints the warning `cms.W001`. The check reads the settings and asks no
  server. It takes two host names for two servers, except `localhost` and the
  loopback addresses, and it does not compare a Sentinel broker or cache.
- `deploy/observability/install.sh` points its exporters at `REDIS_URL` from
  its environment file. Without `REDIS_URL`, it asks the application in
  `/home/cinemata/cinematacms`, with the settings of
  `/etc/cinematacms/app.env`, for the broker that Celery sends tasks to.

### Switch an existing server to a broker database of its own

Switch during a maintenance window. No command moves tasks between databases:
the workers finish every task of the old broker while no service sends a new
one, and the services then start on the new broker.

Run the steps in one root shell. `as_app` runs a program of the application's
virtual environment as its services do: as `www-data`, in the checkout, with
only the settings of `app.env`. systemd loads `app.env` for it, as it does for
the services, so a value such as `redis://...?heartbeat=5&login_method=AMQPLAIN`
reads the same as in the services, where a shell would split it at the `&`.
`count_tasks` asks the application for every broker URL that it reads tasks
from or sends them to, and prints the tasks in each, as Celery reads its lists.
It counts `long_tasks`, `short_tasks`, `whisper_tasks` and `email_tasks`, the
only four queues that CinemataCMS defines, one for each Celery worker unit.
`count_new_broker_keys` counts the keys in the database that the application
connects to for `NEW_BROKER`. `worker_tasks` asks the four workers which
queues they consume and which tasks they schedule, reserve and run. It names
each worker that does not answer or that has one, and fails until none does.
It asks in the order that a task moves, from scheduled to reserved to active,
so a task that moves between two questions shows in a later answer.

```bash
sudo -i
cd /home/cinemata/cinematacms
as_app() {
  systemd-run --quiet --collect --pipe --wait -p User=www-data -p Group=www-data \
    -p WorkingDirectory=/home/cinemata/cinematacms -p EnvironmentFile=/etc/cinematacms/app.env \
    --setenv=NEW_BROKER="${NEW_BROKER:-}" "/home/cinemata/venv/bin/$1" "${@:2}"
}
count_tasks() {
  as_app python manage.py shell --no-imports -c '
from cms.celery import app, broker_urls

for url in sorted(broker_urls()):
    with app.connection(url) as connection:
        channel = connection.default_channel
        queues = ("long_tasks", "short_tasks", "whisper_tasks", "email_tasks")
        lists = [channel._q_for_pri(queue, step) for queue in queues for step in channel.priority_steps]
        tasks = sum(channel.client.llen(name) for name in lists) + channel.client.hlen(channel.unacked_key)
    print(connection.as_uri(), "holds", tasks, "tasks")
'
}
count_new_broker_keys() {
  as_app python manage.py shell --no-imports -c '
import os

from cms.celery import app

with app.connection(os.environ["NEW_BROKER"]) as connection:
    print(connection.as_uri(), "holds", connection.default_channel.client.dbsize(), "keys")
'
}
worker_tasks() {
  as_app python manage.py shell --no-imports -c '
from cms.celery import app

inspect = app.control.inspect(timeout=10)
replies = (
    ("queues", inspect.active_queues()),
    ("scheduled tasks", inspect.scheduled()),
    ("reserved tasks", inspect.reserved()),
    ("active tasks", inspect.active()),
)
idle = True
for worker in ("long", "short", "whisper", "email"):
    for kind, reply in replies:
        held = [items for node, items in (reply or {}).items() if node.startswith(worker + "@")]
        if not held:
            print(worker + "@ does not answer for its", kind)
            idle = False
        elif any(held):
            print(worker + "@ has", sum(map(len, held)), kind)
            idle = False
if not idle:
    raise SystemExit(1)
print("every worker is idle")
'
}
```

Name the new broker. It uses the server and the password of `REDIS_LOCATION`
and a database that holds no key:

```bash
NEW_BROKER=redis://127.0.0.1:6379/2
count_new_broker_keys
```

The last line must end in `holds 0 keys`. An error such as
`DB index is out of range` means that the server does not have the database.
Choose another one.

Before step 1, let every management command that queues tasks, such as
`backfill_video_sprites`, finish, or stop it. Such a command keeps sending
tasks to the old broker after the workers stop. This must print nothing:

```bash
pgrep -af 'manage\.py'
```

1. Turn maintenance mode on:

   ```bash
   as_app python manage.py maintenance_mode on
   ```

   The command fails when `app.env` sets `MAINTENANCE_MODE`. Remove that line
   and restart `mediacms` first. Maintenance mode does not stop staff,
   superusers, or the admin site, so their uploads still queue tasks until
   step 4.
2. Stop the scheduler:

   ```bash
   systemctl stop celery_beat
   ```

3. Wait for the workers to finish. Run these commands until each of the four
   workers, `long@`, `short@`, `whisper@` and `email@` followed by the host
   name, answers `- empty -` to each `inspect`, and each line of
   `count_tasks` ends in `holds 0 tasks`. A worker that does not answer is
   missing from the output, so wait until all four appear. An encode can take
   up to two hours.

   ```bash
   for state in scheduled reserved active; do
     as_app celery -A cms inspect "$state" --timeout 10
   done
   count_tasks
   ```

4. Stop the web service, so that no request queues a task. The site answers
   `502` until step 9:

   ```bash
   systemctl stop mediacms
   ```

   Then repeat the commands of step 3 until they report no task. A request
   that arrived before the stop can have queued one.
5. Stop each worker from taking a task, and wait until no worker holds one.
   A task can start after the last check of step 4: an upload queues
   `media_init` to run 5 seconds later, for example. A worker that shuts down
   stops the `ffmpeg` of the task that it runs. A transcription then ends
   without a retry, and an encode uses its one retry. So no worker gets a
   signal until it holds no task.

   Each worker unit restarts its worker when it exits, and the new worker
   consumes its queue again. Turn the restart off until step 9. Then tell the
   workers to stop consuming each of the four queues, and wait until
   `worker_tasks` reports that each of the four workers consumes no queue and
   runs, reserves and schedules no task:

   ```bash
   workers="celery_long celery_short celery_whisper celery_email"
   for unit in $workers; do
     mkdir -p "/run/systemd/system/$unit.service.d"
     printf '[Service]\nRestart=no\n' > "/run/systemd/system/$unit.service.d/broker-switch.conf"
   done
   systemctl daemon-reload
   for queue in long_tasks short_tasks whisper_tasks email_tasks; do
     as_app celery -A cms control --timeout 10 cancel_consumer "$queue"
   done
   deadline=$((SECONDS + 3 * 60 * 60))
   until worker_tasks; do
     [ "$SECONDS" -lt "$deadline" ] || break
     sleep 30
   done
   count_tasks
   worker_tasks
   ```

   The wait ends within three hours. Go on only when each line of
   `count_tasks` ends in `holds 0 tasks` and the `worker_tasks` after it
   reads `every worker is idle` again. A task that waits in a worker's rate
   limit can start between the wait and the count, and only this last
   `worker_tasks` sees it. If it reports a task, run the `deadline` line, the
   loop and the two last lines again. Otherwise run the `deadline`
   line and the loop again. `as_app celery -A cms inspect active` names the
   tasks that still run. A task that a worker already holds for its
   countdown, which `inspect scheduled` lists, still runs at its time after
   the cancel, and the wait lasts until it ends.

   Each line of `count_tasks` must then end in `holds 0 tasks`. A task that
   ends after the cancel can queue another one, such as the encodes that
   `media_init` queues or its own retry, and no worker takes that one from
   its list. When a line does not end in `holds 0 tasks`, let each worker
   consume its own queue again, wait as in step 3, and run this step again:

   ```bash
   for worker in long short whisper email; do
     as_app celery -A cms control --timeout 10 add_consumer "${worker}_tasks" -d "$worker@$(hostname)"
   done
   ```

6. Stop the workers. Do not stop a worker with `systemctl stop` or
   `systemctl kill`: the stop of a worker unit also sends `SIGTERM` to the
   pool processes, and in three of the units the main process is a shell,
   not Celery. Send `SIGTERM` to the Celery process of each unit instead. It
   holds no task, so it exits at once, and its unit stays down:

   ```bash
   for unit in $workers; do
     pid="$(cat "/home/cinemata/cinematacms/pids/$unit.service.pid")"
     if [ "$(ps -o unit= -p "$pid")" = "$unit.service" ]; then
       kill -TERM "$pid"
     else
       echo "$unit has no Celery process $pid"
     fi
   done
   timeout 10m sh -c "while systemctl is-active $workers | grep -qx active; do sleep 5; done"
   systemctl is-active $workers
   count_tasks
   ```

   `systemctl is-active` prints one line for each worker. A worker that has
   exited prints `inactive`, or `failed` in the three units whose `ExecStop`
   then finds no process to signal. A line `active` is a worker that has not
   exited yet. Run the `timeout` line again until no line says `active`. A
   line `has no Celery process` means that the PID file names no process of
   that unit. When the unit is `inactive` or `failed`, nothing is left to do.
   When it is `active`, `systemctl status <unit>` shows its process tree.
   Send `kill -TERM` to the Celery process only: the main PID of
   `celery_long`, and in the other three units the single child of the main
   PID, which is a shell. A signal to the shell or to a pool process ends the
   running tasks.

   Each line of `count_tasks` must then end in `holds 0 tasks`, as in
   step 5. When a line does not, start the four workers, wait as in step 3,
   and run steps 5 and 6 again.
7. Save `app.env`, then set the new broker in it:

   ```bash
   cp -p /etc/cinematacms/app.env /etc/cinematacms/app.env.before-broker-change
   echo "CELERY_BROKER_URL=$NEW_BROKER" >> /etc/cinematacms/app.env
   ```

   When `app.env` already sets `CELERY_BROKER_URL`, `CELERY_BROKER_READ_URL`
   or `CELERY_BROKER_WRITE_URL`, edit those lines to the new broker instead.
8. Confirm that the application reads the new broker apart from the cache.
   The check prints `cms.W001` and fails when they share a database, and
   `count_tasks` must print only the new broker, with `holds 0 tasks`:

   ```bash
   as_app python manage.py check --tag celery_broker --fail-level WARNING
   count_tasks
   ```

9. Turn the restart of the workers back on, and start the services:

   ```bash
   rm -f /run/systemd/system/celery_{long,short,whisper,email}.service.d/broker-switch.conf
   systemctl daemon-reload
   systemctl start mediacms celery_beat celery_long celery_short celery_whisper celery_email
   ```

10. Turn maintenance mode off:

    ```bash
    as_app python manage.py maintenance_mode off
    ```

11. On a server with the full observability stack, run its installer again
    so that the exporters read the new database. When its environment file
    sets `REDIS_URL`, set it to the new broker first:

    ```bash
    deploy/observability/install.sh --env <environment file>
    ```

To return to the old broker before step 9, restore the saved file, and
continue with steps 9 and 10. No service ran on the new broker, so it holds no
task:

```bash
cp -p /etc/cinematacms/app.env.before-broker-change /etc/cinematacms/app.env
```

After step 9, new tasks wait in the new database. To return then, repeat
steps 1 to 6. `count_tasks` then reads the new broker, which `app.env` names.
Restore the saved file as above, and continue with steps 9 to 11. The restored
file also undoes any other change to `app.env` since step 7, and `cms.W001`
returns.

Limits:

- `count_tasks` reads the four queues that the worker units consume, their
  priority lists, and `unacked`. A task sent to another queue name is in
  another list. Check that list too when the server uses one.
- The results of finished tasks stay in the old database until they expire.

## Apply release configuration

The installer saves the selected domain, proxy, and observability modes in
`/etc/cinematacms/deployment.env`. After you update the repository, apply its
deployment files:

```bash
sudo ./deploy/apply-release-config.sh
```

The updater performs these actions:

1. Backs up every file that it changes under `/var/backups/cinematacms/`.
2. Installs the nginx request policy, metrics restriction, WebSocket location,
   and selected proxy config.
3. Installs the application and observability systemd units.
4. Runs `nginx -t`.
5. Restores the backup if nginx rejects the configuration.
6. Restarts the application and Celery services, updates the selected
   observability services, and reloads nginx.

Use `--no-restart` to install and validate the files without changing any
service state. Run the updater without that option during a maintenance window
because the application restart briefly interrupts requests and background
tasks.

Pass new proxy or observability values to change the saved deployment settings:

```bash
sudo ./deploy/apply-release-config.sh \
  --proxy cloudflare \
  --observability local
```

The updater rejects domain changes because nginx and Certbot must change
together. To change the domain, update the nginx certificate and site config as
one maintenance operation.

Use `--no-restart` to install and validate files without restarting services.

## Move to another Python

The services, `restart_script.sh`, and `rollback.sh` reach the Python
virtualenv only through the link `/home/cinemata/venv`. The link names one of
two virtualenvs:

| Virtualenv | Python | Made by |
| --- | --- | --- |
| `/home/cinemata/venvs/py3.14` | 3.14 from uv | `install.sh`, or `deploy/migrate-python-runtime.sh` on an existing install |
| `/home/cinemata` itself | the Ubuntu `python3` | an install made before versioned virtualenvs |

uv and its interpreters live in `/opt/cinematacms/bin/uv` and
`/opt/cinematacms/python`. Both stay owned by root and readable by `www-data`.
The script pins the uv release and the checksum of its download.

### First deploy on an existing install

An existing install has no link. The first deploy of a release with versioned
virtualenvs links `/home/cinemata/venv` to `/home/cinemata` and changes nothing
else. The services keep the same interpreter and packages. A deploy runs the
`restart_script.sh` of the release it replaces, which calls
`deploy/apply-release-config.sh` of the new release before it installs the new
units. That script makes the link, and so do `restart_script.sh` and
`rollback.sh` before they activate the virtualenv. Each of them leaves an
existing link alone.

On such an install the link points at its own parent directory. `chown -R` and
`find` do not follow it. A backup or copy tool that follows links must exclude
`/home/cinemata/venv`.

`uwsgi.ini` still sets `virtualenv = /home/cinemata`, for a uWSGI unit that an
older release installed. The uWSGI unit of the last uWSGI release passes
`--virtualenv /home/cinemata/venv` after `--ini`, and uWSGI uses the value it
reads last.

### Upgrade

Commit `52e0ac01` is the last release that runs on Python 3.10. Later releases
neither install nor import on it. A server on Python 3.10 therefore runs the
migration from commit `52e0ac01` before it deploys anything newer.

1. Deploy commit `52e0ac01` as usual
   (`sudo /home/cinemata/cinematacms/restart_script.sh --revision 52e0ac010f6ec6312e57b3024bb57ea7aaf901ee`).
   The services still run on the old virtualenv.
2. Run the migration:

   ```bash
   sudo /home/cinemata/cinematacms/deploy/migrate-python-runtime.sh
   ```

3. Confirm the interpreter:

   ```bash
   /home/cinemata/venv/bin/python --version
   systemctl status mediacms celery_long celery_short celery_whisper celery_email celery_beat
   ```

4. Deploy the newer release as usual.

The script installs uv and Python 3.14 when they are missing. It builds
`/home/cinemata/venvs/py3.14` from `requirements.txt`. It runs
`manage.py check` as `www-data` with `/etc/cinematacms/app.env`. Only then does
it point the link at the new
virtualenv, record the old one as `/home/cinemata/venvs/previous`, and run
`deploy/apply-release-config.sh` to install the units and restart the services.
A failure before the switch leaves the services on the old virtualenv.

The switch resets the celery beat schedule once. Beat keeps its schedule in
`/home/cinemata/cinematacms/celerybeat-schedule`, a `shelve` file whose dbm
format depends on the interpreter build. The Python 3.14 from uv cannot open
the `dbm.gnu` file that the OS Python writes, and Python 3.10 cannot open the
`dbm.sqlite3` file that Python 3.14 writes. Before the switch, the script stops
`celery_beat` and removes the file with its `-shm`, `-wal` and other dbm
companion files. When beat restarts, it creates a new schedule and forgets when
each periodic task last ran. Without this step, beat would log
`Removing corrupted schedule file` and reset the schedule anyway. If a step
after the stop fails, the script starts `celery_beat` again before it exits.

The script of commit `52e0ac01` predates this reset. When it switches, beat
logs `Removing corrupted schedule file` once and creates a new schedule itself.
Nothing needs to be done. A later checkout runs its own script, which resets
the schedule as described above.

The script runs no database migration and changes no code. Running it again
builds nothing new. It installs the requirements of the checkout, checks, and
restarts. A run that keeps the same virtualenv keeps the beat schedule. Do not
run it while a deploy runs.

### Roll back

Roll back in the reverse order of the upgrade. Each commit then runs on an
interpreter that its code and its deploy scripts support.

To move the services back to the previous virtualenv:

```bash
sudo /home/cinemata/cinematacms/deploy/migrate-python-runtime.sh --rollback
```

Deploys since the migration installed packages only into the virtualenv in use.
The rollback therefore installs the requirements of the checkout into the
previous virtualenv and checks it as `www-data` before it switches. A failure
leaves the services where they were. The Python 3.14 virtualenv stays, so a
later migration reuses it. Like the upgrade, the rollback resets the celery beat
schedule once.

A commit from before versioned virtualenvs knows only `/home/cinemata`. Its
`restart_script.sh` would install packages there while the units run from the
link. `rollback.sh` refuses such a commit while the link names another
virtualenv. Run `migrate-python-runtime.sh --rollback` first, then `rollback.sh`.

Once a release needs Python 3.14, the order reverses. Roll back the code to a
release that still supports the old Python, then the interpreter. Never move
the interpreter back under code that needs the newer one.

## Upgrade PostgreSQL to 18

New servers get PostgreSQL 18 from `install.sh`. A server installed with an
older PostgreSQL keeps that cluster until you upgrade it with
`deploy/upgrade-postgresql.sh`. The script handles exactly one cluster older
than 18 and refuses to run when it finds more than one.

Upgrade PostgreSQL before you
[upgrade the server to a newer Ubuntu release](#upgrade-a-server-to-a-newer-ubuntu-release).
The release upgrade then keeps the 18 cluster, and you re-enable PGDG for the
new release with the other third-party sources. If the release upgrade runs
first, it can add the new release's own PostgreSQL cluster beside the old one,
such as 16 beside 14, and this script will not choose between them.

The upgrade uses `pg_upgradecluster` in copy mode. The old cluster's data
directory is not changed, so you can roll back until the application writes to
the new cluster. Copy mode needs free space under `/var/lib/postgresql` for a
second copy of the data, and the script checks it first.

1. Prepare while the site is live. This installs PostgreSQL 18 from the
   PostgreSQL apt repository beside the running cluster and runs
   `pg_upgrade --check` against it:

   ```bash
   sudo ./deploy/upgrade-postgresql.sh prepare
   ```

2. In a maintenance window, stop every database client, then take a database
   dump. A dump taken before the clients stop misses their last writes:

   ```bash
   sudo systemctl stop mediacms cinematacms-ws celery_beat celery_email celery_long celery_short celery_whisper
   sudo systemctl stop postgres-exporter  # if local observability is installed
   ```

3. Upgrade. The script refuses to start while any client is still connected.
   The new cluster takes the old cluster's port, so the application settings
   do not change. The script counts the rows in every table before and after
   the upgrade, and stops with the differences if any count changed; roll back
   in that case. Counting reads every table twice, so it adds time in
   proportion to the data size:

   ```bash
   sudo ./deploy/upgrade-postgresql.sh upgrade
   ```

4. Start the services you stopped and check the site.

To roll back before the application writes to PostgreSQL 18, stop the clients
again, then run:

```bash
sudo ./deploy/upgrade-postgresql.sh rollback
```

The rollback stops PostgreSQL 18, gives the old cluster its port back, and
starts it. Writes made on PostgreSQL 18 are lost. To try the upgrade again
after a rollback, drop the stopped cluster with `pg_dropcluster 18 main` first.

Once the upgraded server has run long enough that you no longer need a
rollback, drop the old cluster, for example `pg_dropcluster 14 main`.

## Deploy a prebuilt frontend

By default, `restart_script.sh` builds the frontend on the server with
`pnpm install --frozen-lockfile` and `npm run build`. On a server with little free memory, give the script a
frontend that CI already built:

```bash
sudo /home/cinemata/cinematacms/restart_script.sh \
  --revision <commit-sha> \
  --frontend-artifact /absolute/path/to/artifact
```

`--frontend-artifact` requires `--revision`. The artifact directory holds two
files, which `deploy/frontend-artifact.py pack` writes from a finished build:

| File | Contents |
| --- | --- |
| `frontend-build.tar.gz` | Every file under `frontend/build/production/static/`, including `.vite/manifest.json`. |
| `frontend-build.json` | `commit`, the commit the build came from, and `sha256`, the checksum of the archive. |

The `Frontend Lint & Build` CI job packs every build. For a push to `main`, it
uploads the two files as the artifact `frontend-build-<commit-sha>`. The
`Deploy to Dev VPS` job downloads that artifact, checks it, copies it to the
server, and passes its directory to `restart_script.sh`.

The server runs the `restart_script.sh` of the release that it already has. The
first deploy after this option arrives therefore builds the frontend on the
server once more. The CI job reports that case with a notice.

### Releases

No deploy and no rollback writes into a directory that is served. Each one
builds a new release directory and then makes that release the served one with
one rename. This holds for an artifact, for a build from source, and for a
rollback.

```text
/home/cinemata/cinematacms/
├── static_releases/
│   ├── current  -> release.Ab12Cd     the release that is served
│   ├── previous -> release.Ef34Gh     the release that was served before it
│   ├── release.Ab12Cd/
│   │   ├── REVISION                   commit of the artifact, if one supplied the build
│   │   ├── build/                     Vite build with .vite/manifest.json
│   │   └── collected/                 output of collectstatic
│   └── release.Ef34Gh/
├── static_collected                   -> static_releases/current/collected
└── frontend/build/production/static   -> ../../../static_releases/current/build
```

nginx serves `/static/` from `static_collected`, and Django reads the Vite
manifest from `frontend/build/production/static`. Both paths are links into
`static_releases/current`, so they change together when `current` changes. The
nginx configuration and the settings of the running services stay as they are.

With `--frontend-artifact`, the script runs neither `pnpm` nor Vite. It does
these steps instead:

1. Before it moves the checkout, it deletes every release that neither
   `current` nor `previous` names. It then unpacks the artifact into a new
   release with a new random name and checks it. The recorded commit must
   equal `--revision`, and the archive must match the recorded checksum. The
   archive must hold only regular files inside the build directory. Every file
   that the manifest references must be present, and every chunk that a chunk
   imports must be in the manifest. If a check fails, the script stops. The
   checkout, the served frontend, and the services stay as they were. After
   the checks pass, it writes the commit into `REVISION`.
2. It fast-forwards the checkout to `--revision`. The checkout must then be at
   exactly that commit. If it is already at a later commit, the script stops
   before it installs anything, because the artifact belongs to another commit
   than the code. This check applies to every `--revision` deploy, with or
   without an artifact.
3. After it installs the Python requirements and reconciles the release
   configuration, it copies the collected files of the current release into
   the new release. A service that is still running renders the bundle names
   of the old manifest until it restarts, so the new release must also hold
   the old bundles.
4. It runs `collectstatic` from the build of the new release into the
   `collected` directory of the new release. See
   [How collectstatic gets its directories](#how-collectstatic-gets-its-directories).
5. It gives the release to `www-data` and runs `sync`, so that the release is
   on disk before a link names it.
6. It points `previous` at the current release and then `current` at the new
   release. From that rename on, nginx and Django use the new frontend.
7. It runs the migrations, installs the units, and restarts the services, as it
   does after a source build.

If the script stops before step 6, also after `SIGTERM`, `SIGHUP`, `SIGKILL`,
or a host crash, the served frontend is the complete old one. No recovery step
exists and none is needed. The unfinished release stays on disk until the next
deploy or rollback deletes it. A Vite build or a `collectstatic` that outlives
its deploy writes only into that unfinished release. If it writes again after
the release is deleted, it creates a directory that no later deploy serves or
reuses, because each release gets a new random name. The application units
restart as described in
[Restart after a Python package change](#restart-after-a-python-package-change),
so they can run the new code with the old frontend. Fix the reported failure
and deploy again, or run `rollback.sh`.

Do not run two deploys on one server at the same time. A deploy deletes the
unfinished release of another deploy. The CI job runs one deploy at a time.

The checks detect a truncated, corrupted, or mislabeled artifact. They do not
prove who built it, because the commit and the checksum arrive beside the
archive. An account that may run `restart_script.sh` with this option can supply
any frontend, so protect that account as you protect the deploy key.

### Build from source

Without `--frontend-artifact`, the script skips the artifact in step 1. After
step 2, it runs `pnpm install --frozen-lockfile` and then `npm run build` with
`--outDir` set to the `build` directory of a new release. Steps 3 to 7 then run as they do for an
artifact. The build still needs the memory that Vite needs, but the served
frontend stays whole while it runs. If Vite or `collectstatic` fails, the
script stops and the served frontend is the complete old one.

A release that was built on the server has no `REVISION` file. Only a checked
artifact shows which commit a build came from.

`make quick-build` is a development command. It writes through the two links
into the release that is served. Do not run it on a server. If you do, delete
`static_releases/current/REVISION` first, because the release then no longer
holds the frontend of that commit. `make frontend-clean` deletes the two links,
and a build after it creates real directories again. The next deploy converts
them as described in
[First deploy with releases on an existing server](#first-deploy-with-releases-on-an-existing-server).

### How collectstatic gets its directories

`collectstatic` has no option for its source or its destination. Both come
from the settings. For each run, the script writes a settings module into a
temporary directory and names it in `DJANGO_SETTINGS_MODULE` for that one
command. The module imports everything from `cms.settings` and then replaces
three values with the directories of the new release: `STATIC_ROOT`, the Vite
build in `STATICFILES_DIRS`, and the manifest path in `DJANGO_VITE`.

`cms/settings.py` has no key for these directories, so the same step works for
any commit that a rollback checks out. If `STATICFILES_DIRS` of that commit
does not name `frontend/build/production/static`, the command stops with an
error before it collects a file.

### First deploy with releases on an existing server

A server that was deployed before releases existed serves two real
directories. The first deploy or rollback converts them before it moves the
checkout or installs a package:

1. It copies both directories into a new release, runs `sync`, and points
   `current` at the release.
2. It swaps `static_collected` for a link to `static_releases/current/collected`.
3. It swaps `frontend/build/production/static` for a link to
   `static_releases/current/build`.

Each swap is one `renameat2` call with `RENAME_EXCHANGE`, which
`deploy/exchange-paths.py` makes. The path is never absent, and the link leads
to a copy of what the directory held, so nothing that is served changes. The
script then deletes the directory that the swap moved aside. If the script
stops during the conversion, the next deploy starts the conversion again from
the paths that are still directories.

The conversion needs free disk space equal to the size of both directories.
The release that it creates has no `REVISION` file.

### Swap the directories by hand

The swap needs Linux 3.15 or later, glibc 2.28 or later, and a filesystem that
supports `RENAME_EXCHANGE`, such as ext4, XFS, Btrfs, or overlayfs. Ubuntu 24.04
has both. Every deploy and every rollback needs the two links, with or without
an artifact. If the script reports `Error: static_collected is still a directory`,
it stopped before it moved the checkout. The served frontend, the code, and the
services are unchanged, and `static_releases/current` holds a copy of the
served frontend. Swap the directories
with two commands each. `/static/` answers with 404 in the moment between the
two commands, so choose a quiet moment:

```bash
cd /home/cinemata/cinematacms
sudo mv static_collected static_collected.old && \
  sudo ln -s static_releases/current/collected static_collected
sudo mv frontend/build/production/static frontend/build/production/static.old && \
  sudo ln -s ../../../static_releases/current/build frontend/build/production/static
```

Run the deploy again. After it succeeds, delete `static_collected.old` and
`frontend/build/production/static.old`.

### Roll back

`rollback.sh` checks out the commit before the most recent deploy and installs
its Python requirements. It then restores the frontend of that commit in a new
release, in one of three ways:

| State of the releases | What the rollback does |
| --- | --- |
| `current/REVISION` names the target | Nothing. The reverted deploy stopped before it served its frontend. |
| `previous/REVISION` names the target | It copies that release into a new one, without `npm`. |
| No release names the target | It builds from source into a new release, as a deploy without an artifact does. |

The copy takes the build, with its manifest, and `REVISION` from the previous
release. Its `collected` directory starts with the files that are served now.
The collected files of the previous release are then copied over them. The
files of the previous release win, and the bundles that only the reverted
deploy has stay in place.

The services restart only after the links change. Until then they render the
bundle names of the manifest that they read at their start, which is the
manifest of the reverted deploy. The new release holds those bundles, so no
request for them fails in that interval. A page that a user opened before the
rollback also keeps working.

The script then points `current` at the new release and `previous` at the
release that it replaces, and restarts the services. If a step fails before the
rename, the script stops and the served frontend is the complete one of the
reverted deploy. The checkout is then at the target commit, and the application
units restart as described in
[Restart after a Python package change](#restart-after-a-python-package-change).
Fix the reported failure and run `rollback.sh` again. It finds the checkout at
the target commit with another frontend served, and it resumes from the package
installation. When the target's frontend is already served, it reports that
nothing is left to roll back. A release built from source has no `REVISION`,
so with such a release served the script cannot tell that it finished, and it
runs the remaining steps again. Each of them is safe to repeat.

A checkout that Git refuses, for example over local changes, stops the script
before any package changes, so no unit restarts.

A build from source runs with the checkout at the target commit. It uses the
`frontend/node_modules` that the server has, as it did before releases existed.
The step in
[How collectstatic gets its directories](#how-collectstatic-gets-its-directories)
needs nothing from the target commit, so it also works for a commit that
predates releases.

The script keeps two releases because `rollback.sh` reverts only the most
recent deploy. A deploy or a rollback deletes every older release.

### Disk space

Each release holds one collected tree and one build. The server keeps two
releases, and a third one exists while a deploy or a rollback runs. The first
deploy with releases on an existing server needs a fourth copy for a short
time.

`collectstatic` never deletes a file, and each release starts as a copy of the
one before it. A release therefore grows with every deploy that changes a
bundle, as `static_collected/` did before. Check the use on the server with
`du -sh /home/cinemata/cinematacms/static_releases/*`.

A build from source also needs the pnpm store, under `/root/.local/share/pnpm`,
beside `frontend/node_modules`. A deploy copies each package out of the store, so
the two together take about 1.2 GB. `pnpm store prune`, run as root, deletes the
store versions that no install uses any more.

## Placeholder certificates

The `.pem` files in this directory are placeholder self-signed certificates
for initial installation. The installer copies them to `/etc/cinematacms/tls/`,
outside the Certbot-owned `/etc/letsencrypt`, and a new nginx site points at
them. For a real domain, the installer runs Certbot once, and Certbot replaces
the site's certificate paths with its own. Do not use the placeholder
certificates in production.
