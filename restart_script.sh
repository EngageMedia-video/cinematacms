#!/bin/bash
set -e

# Cinemata restart script after code changes
# Run as root

# Each release holds one frontend: build/ is the Vite output with its manifest and
# collected/ is what collectstatic made of it. `current` names the release that is
# served and `previous` the one that was served before it.
STATIC_RELEASES=static_releases
# STATIC_ROOT of cms/settings.py, which nginx serves as /static/.
COLLECTED_STATIC=static_collected
COLLECTED_STATIC_LINK=$STATIC_RELEASES/current/collected
# The Vite build in STATICFILES_DIRS of cms/settings.py, where django-vite reads the manifest.
FRONTEND_BUILD=frontend/build/production/static
FRONTEND_BUILD_LINK=../../../$STATIC_RELEASES/current/build

restart_usage() {
  echo "Usage: $0 [--no-pull | --revision COMMIT_SHA [--frontend-artifact DIRECTORY]]" >&2
}

parse_restart_args() {
  PULL_LATEST=true
  DEPLOY_REVISION=""
  FRONTEND_ARTIFACT_DIR=""
  case "${1:-}" in
    --no-pull)
      if [ "$#" -ne 1 ]; then
        restart_usage
        return 2
      fi
      PULL_LATEST=false
      ;;
    --revision)
      if ! [[ "${2:-}" =~ ^[0-9a-f]{40}$ ]]; then
        echo "--revision requires a full 40-character lowercase commit SHA" >&2
        return 2
      fi
      DEPLOY_REVISION="$2"
      if [ "$#" -eq 4 ] && [ "$3" = --frontend-artifact ] && [[ "$4" = /* ]]; then
        FRONTEND_ARTIFACT_DIR="$4"
      elif [ "$#" -ne 2 ]; then
        restart_usage
        return 2
      fi
      ;;
    "")
      ;;
    *)
      restart_usage
      return 2
      ;;
  esac
}

# Git refuses to work in a checkout that another user owns, and this script runs git as root
# in a checkout that www-data owns. This lets this script's git calls use the current
# directory without adding it to root's git configuration.
trust_checkout() {
  local index=${GIT_CONFIG_COUNT:-0}
  export "GIT_CONFIG_KEY_$index=safe.directory" "GIT_CONFIG_VALUE_$index=$PWD"
  export GIT_CONFIG_COUNT=$((index + 1))
}

select_release() {
  if [ -n "$DEPLOY_REVISION" ]; then
    echo "Deploying requested commit $DEPLOY_REVISION..."
    git fetch origin "$DEPLOY_REVISION"
    git merge --ff-only "$DEPLOY_REVISION"
    # A fast-forward to a commit that the checkout already contains succeeds and moves nothing.
    local checked_out
    checked_out=$(git rev-parse HEAD)
    if [ "$checked_out" != "$DEPLOY_REVISION" ]; then
      echo "Error: the checkout is at $checked_out, which is later than the requested commit $DEPLOY_REVISION." >&2
      echo "Nothing was deployed. Request $checked_out or a later commit." >&2
      return 1
    fi
  elif [ "$PULL_LATEST" = true ]; then
    echo "Pulling latest changes from git repository..."
    git pull --ff-only
  fi
}

require_pnpm() {
  command -v pnpm >/dev/null 2>&1 && return 0
  echo "Error: pnpm is not on the PATH, and the frontend build needs it." >&2
  echo "Run install-nodejs.sh from the commit you are deploying. See \"Move an existing server to pnpm\" in deploy/README.md." >&2
  echo "This script changed nothing." >&2
  return 1
}

# pnpm hardlinks from its store by default. reset_app_ownership would then give
# root's store files to www-data, and a later deploy would build from them.
# The app imports the packages' dist/, which git does not track.
prepare_frontend_workspace() {
  echo "Installing frontend dependencies..."
  (
    cd frontend
    pnpm install --frozen-lockfile --package-import-method=clone-or-copy
    echo "Building frontend packages..."
    pnpm run build:packages
  )
}

# rename(2) puts the new link in place of the old one in one step.
point_symlink() {
  local link=$1 target=$2
  rm -rf "$link.new" &&
    ln -s "$target" "$link.new" &&
    python3 -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$link.new" "$link"
}

linked_release() {
  readlink "$STATIC_RELEASES/$1" 2>/dev/null || true
}

release_revision() {
  cat "$STATIC_RELEASES/$1/REVISION" 2>/dev/null || true
}

# A deploy that stopped leaves a release that no link names. Its build or its
# collectstatic can still be running, so no later deploy writes into that directory again.
# It can also leave the link that it was about to rename into place.
prune_static_releases() {
  local release
  rm -f "$STATIC_RELEASES/current.new" "$STATIC_RELEASES/previous.new"
  for release in "$STATIC_RELEASES"/release.*; do
    case "${release##*/}" in
      "$(linked_release current)" | "$(linked_release previous)") continue ;;
    esac
    [ ! -d "$release" ] || rm -rf "$release" || echo "Warning: could not delete $release." >&2
  done
}

# Every build and every collectstatic writes into a release that no link names yet,
# so a run that outlives its deploy cannot change a release that is served later.
new_static_release() {
  prune_static_releases
  NEW_STATIC_RELEASE=$(mktemp -d "$STATIC_RELEASES/release.XXXXXX")
  chmod 755 "$NEW_STATIC_RELEASE"
}

unpack_frontend_artifact() {
  echo "Checking the prebuilt frontend for $DEPLOY_REVISION..."
  python3 deploy/frontend-artifact.py unpack \
    --artifact-dir "$FRONTEND_ARTIFACT_DIR" --commit "$DEPLOY_REVISION" --target "$NEW_STATIC_RELEASE/build"
  echo "$DEPLOY_REVISION" > "$NEW_STATIC_RELEASE/REVISION"
}

# The command names the directory, because vite.config.js names the one that is served.
# It uses npm, not pnpm: rollback.sh runs this function against the commit that it
# checked out, which can be an npm release, and `npm run` works in both.
build_frontend_from_source() {
  local build=$PWD/$NEW_STATIC_RELEASE/build
  (
    cd frontend
    npm run build -- --outDir "$build" --emptyOutDir
  )
}

serves_from_current_release() {
  [ "$(readlink "$COLLECTED_STATIC" 2>/dev/null || true)" = "$COLLECTED_STATIC_LINK" ] &&
    [ "$(readlink "$FRONTEND_BUILD" 2>/dev/null || true)" = "$FRONTEND_BUILD_LINK" ] &&
    [ -d "$COLLECTED_STATIC" ] && [ -d "$FRONTEND_BUILD" ]
}

# -a keeps each file's time, which collectstatic compares with the time of its source.
copy_directory() {
  local source=$1 copy=$2
  mkdir "$copy"
  [ ! -d "$source" ] || cp -a "$source/." "$copy/"
}

link_served_path() {
  local path=$1 target=$2
  if [ -d "$path" ] && [ ! -L "$path" ]; then
    ln -s "$target" "$path.new"
    if ! python3 deploy/exchange-paths.py "$path.new" "$path"; then
      echo "Error: $path is still a directory. See \"Swap the directories by hand\" in deploy/README.md." >&2
      return 1
    fi
    rm -rf "$path.new"
  else
    mkdir -p "$(dirname "$path")"
    point_symlink "$path" "$target"
  fi
}

# A host that serves the two directories themselves gets a release that holds a copy
# of them, and then a link in place of each directory. Nothing that is served changes.
adopt_served_frontend() {
  mkdir -p "$STATIC_RELEASES"
  # nginx reads through this directory before the deploy resets the ownership.
  chmod 755 "$STATIC_RELEASES"
  rm -rf "$COLLECTED_STATIC.new" "$FRONTEND_BUILD.new"
  if serves_from_current_release; then
    return 0
  fi
  echo "Moving the served frontend into $STATIC_RELEASES..."
  local release
  release=$(mktemp -d "$STATIC_RELEASES/release.XXXXXX")
  chmod 755 "$release"
  copy_directory "$COLLECTED_STATIC" "$release/collected"
  copy_directory "$FRONTEND_BUILD" "$release/build"
  chown -R www-data: "$release"
  sync
  point_symlink "$STATIC_RELEASES/current" "${release##*/}"
  link_served_path "$COLLECTED_STATIC" "$COLLECTED_STATIC_LINK"
  link_served_path "$FRONTEND_BUILD" "$FRONTEND_BUILD_LINK"
}

# Django takes the build and the destination of collectstatic from its settings, and
# the settings of every commit name the directories that are served. This run reads a
# settings module that names two other directories instead.
collect_static_files() {
  local build=$1 collected=$2 settings status=0
  settings=$(mktemp -d)
  cat > "$settings/static_release_settings.py" <<'SETTINGS'
import os

from cms.settings import *

served_build = os.path.join(BASE_DIR, os.environ["SERVED_FRONTEND_BUILD"])
if served_build not in STATICFILES_DIRS:
    raise SystemExit(f"Error: STATICFILES_DIRS in cms/settings.py does not name {served_build}.")
build = os.environ["STATIC_RELEASE_BUILD"]
STATIC_ROOT = os.environ["STATIC_RELEASE_COLLECTED"]
STATICFILES_DIRS = [build if directory == served_build else directory for directory in STATICFILES_DIRS]
DJANGO_VITE["default"]["manifest_path"] = os.path.join(build, ".vite", "manifest.json")
SETTINGS
  PYTHONPATH="$settings${PYTHONPATH:+:$PYTHONPATH}" DJANGO_SETTINGS_MODULE=static_release_settings \
    SERVED_FRONTEND_BUILD="$FRONTEND_BUILD" STATIC_RELEASE_BUILD="$build" STATIC_RELEASE_COLLECTED="$collected" \
    python manage.py collectstatic --noinput || status=$?
  rm -rf "$settings"
  return "$status"
}

# A worker that is still running renders the bundle names of the manifest that it
# read, so a new release starts with the files that the served one holds.
keep_served_files_in_new_release() {
  copy_directory "$COLLECTED_STATIC_LINK" "$NEW_STATIC_RELEASE/collected"
}

collect_static_release() {
  echo "Collecting static files into $NEW_STATIC_RELEASE..."
  keep_served_files_in_new_release
  collect_static_files "$PWD/$NEW_STATIC_RELEASE/build" "$PWD/$NEW_STATIC_RELEASE/collected"
}

# After a host crash, the disk must not hold a link without the files behind it.
write_new_release_to_disk() {
  chown -R www-data: "$NEW_STATIC_RELEASE"
  sync
}

activate_static_release() {
  write_new_release_to_disk
  point_symlink "$STATIC_RELEASES/previous" "$(linked_release current)"
  point_symlink "$STATIC_RELEASES/current" "${NEW_STATIC_RELEASE##*/}"
  echo "Now serving the frontend from $NEW_STATIC_RELEASE."
  prune_static_releases
}

# The files of the previous release win over the files that the served release adds.
republish_previous_static_release() {
  local replaced
  new_static_release
  copy_directory "$STATIC_RELEASES/previous/build" "$NEW_STATIC_RELEASE/build"
  keep_served_files_in_new_release
  cp -a "$STATIC_RELEASES/previous/collected/." "$NEW_STATIC_RELEASE/collected/"
  cp -a "$STATIC_RELEASES/previous/REVISION" "$NEW_STATIC_RELEASE/REVISION"
  write_new_release_to_disk
  replaced=$(linked_release current)
  # `previous` names a release of the commit until `current` does, so a rollback that
  # stops between the two renames finds one when it runs again.
  point_symlink "$STATIC_RELEASES/current" "${NEW_STATIC_RELEASE##*/}"
  point_symlink "$STATIC_RELEASES/previous" "$replaced"
  prune_static_releases
}

# How far rollback.sh got towards $1, from the checkout and the served frontend.
# A rollback that stopped after its checkout leaves HEAD at the target while the
# frontend of the deploy is still served, so HEAD alone does not show that it finished.
rollback_progress() {
  local target=$1 deployed=$2 head
  head=$(git rev-parse HEAD)
  if [ "$head" = "$deployed" ]; then
    echo pending
  elif [ "$head" != "$target" ]; then
    echo diverged
  elif [ "$(release_revision current)" = "$target" ]; then
    echo complete
  else
    echo interrupted
  fi
}

# rollback.sh runs this after it checked out the commit and installed its packages.
roll_back_static_release() {
  local revision=$1
  if [ "$(release_revision current)" = "$revision" ]; then
    echo "The served frontend is already the one that was deployed for $revision."
    prune_static_releases
  elif [ "$(release_revision previous)" = "$revision" ]; then
    republish_previous_static_release
    echo "Now serving the frontend that was deployed for $revision."
  else
    echo "No release holds the frontend of $revision. Building it from source..."
    new_static_release
    if ! build_frontend_from_source; then
      echo "Error: the frontend build failed. The checkout is at $revision and the served frontend is unchanged." >&2
      return 1
    fi
    collect_static_release
    activate_static_release
  fi
}

# The Collector rereads a log from its first line after losing read access to it,
# so the logs keep the Collector's group for the whole reset.
reset_app_ownership() {
  if [ -d logs ] && getent group cinematacms-observability >/dev/null; then
    find /home/cinemata/ -path "$PWD/logs" -prune -o -exec chown -h www-data: {} +
    chown -R www-data:cinematacms-observability logs
  else
    chown -R www-data. /home/cinemata/
  fi
}

# nginx reloads as soon as the web server is back, before the Celery restarts that
# can take minutes. Every step runs, and the restart fails when any step fails.
restart_application_services() {
  local status=0
  systemctl restart mediacms || status=$?
  systemctl reload-or-restart nginx || status=$?
  systemctl restart celery_long celery_short celery_whisper celery_email celery_beat || status=$?
  return "$status"
}

# A check that can fail while the services start runs up to this many times, two
# seconds apart. Each try of the HTTP probes takes at most 4 seconds.
HEALTH_CHECK_ATTEMPTS=8

retry_health_check() {
  local attempt
  for ((attempt = 1; attempt <= HEALTH_CHECK_ATTEMPTS; attempt++)); do
    "$@" && return 0
    [ "$attempt" -eq "$HEALTH_CHECK_ATTEMPTS" ] || sleep 2
  done
  return 1
}

# The address that deploy/gunicorn.conf.py binds, read from the file that it reads.
application_address() {
  sed -n 's/^[[:space:]]*server[[:space:]]\{1,\}\(127\.0\.0\.1:[0-9]\{1,\}\);.*$/\1/p' \
    deploy/nginx/cinematacms-upstream.conf
}

# The hostname in FRONTEND_HOST. Prints nothing when it is unset or holds an IP address.
site_hostname() {
  python3 -c '
import ipaddress, sys
from urllib.parse import urlsplit
raw = sys.argv[1].strip()
if raw:
    host = urlsplit(raw if "://" in raw else f"https://{raw}").hostname or ""
    if host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            print(host)
' "${FRONTEND_HOST:-}" 2>/dev/null || true
}

# The probe goes to gunicorn, not through nginx: nginx would tell Django that the
# request came over plain HTTP, and with SECURE_SSL_REDIRECT Django answers 301.
# Gunicorn takes X-Forwarded-Proto from loopback, as it does from nginx.
# ALLOWED_HOSTS may leave out 127.0.0.1, so the request names the site's own host.
health_endpoint_is_ok() {
  local url host response code body
  local curl_args=(--silent --max-time 2 --header "X-Forwarded-Proto: https")
  url="http://$(application_address)$1"
  host=$(site_hostname)
  [ -z "$host" ] || curl_args+=(--header "Host: $host")
  response=$(curl "${curl_args[@]}" --write-out '\n%{http_code}' "$url") || response=$'\n000'
  code=${response##*$'\n'}
  body=${response%$'\n'*}
  if [ "$code" = 200 ] &&
    printf '%s' "$body" | python3 -c 'import json, sys; sys.exit(json.load(sys.stdin).get("status") != "ok")' 2>/dev/null; then
    return 0
  fi
  echo "$url answered $code: $body" >&2
  return 1
}

application_answers_health_probes() {
  health_endpoint_is_ok /health/live && health_endpoint_is_ok /health/ready
}

# /health/ready checks that the manifest exists. Requesting a file that the manifest
# names from nginx also catches a broken release link or file permission. The
# request goes to port 443, because certbot can turn port 80 into a redirect that
# answers 404 to any other host name. When FRONTEND_HOST carries a hostname,
# --resolve routes that SNI and Host header to 127.0.0.1 so nginx matches the
# site's server block rather than a catch-all default_server.
static_asset_is_served() {
  local manifest=$STATIC_RELEASES/current/build/.vite/manifest.json asset host url code
  local curl_args=(--silent --insecure --output /dev/null --max-time 5 --write-out '%{http_code}')
  if ! asset=$(python3 -c 'import json, sys; print(next(chunk["file"] for chunk in json.load(open(sys.argv[1])).values() if chunk.get("isEntry")))' "$manifest" 2>/dev/null); then
    echo "Error: found no entry file in $manifest." >&2
    return 1
  fi
  host=$(site_hostname)
  if [ -n "$host" ]; then
    curl_args+=(--resolve "$host:443:127.0.0.1")
    url="https://$host/static/$asset"
  else
    url="https://127.0.0.1/static/$asset"
  fi
  code=$(curl "${curl_args[@]}" "$url") || code=000
  [ "$code" = 200 ] && return 0
  echo "Error: nginx answered $code for $url, which the served manifest names." >&2
  return 1
}

# systemctl is-active succeeds when any one of several units is active, so each
# unit is asked on its own.
application_units_are_active() {
  local unit status=0
  for unit in mediacms cinematacms-ws nginx celery_long celery_short celery_whisper celery_email celery_beat; do
    if ! systemctl is-active --quiet "$unit"; then
      echo "Error: $unit is not active." >&2
      status=1
    fi
  done
  return "$status"
}

# celery inspect ping succeeds when any one worker answers, so the reply must name
# each worker of the units. celery_beat runs no worker. The ping runs as the
# workers' user, so no log file that Django opens becomes root's. The broker
# connection has no time limit of its own.
celery_workers_answer() {
  local host workers=() worker replies
  host=$(hostname)
  for worker in short long whisper email; do
    workers+=("$worker@$host")
  done
  replies=$(timeout 30 runuser -u www-data -- "$(command -v celery)" -A cms inspect ping --timeout=5 --json \
    --destination "$(IFS=,; echo "${workers[*]}")") || replies='{}'
  if printf '%s' "$replies" |
    python3 -c 'import json, sys; replies = json.load(sys.stdin); sys.exit(any(worker not in replies for worker in sys.argv[1:]))' \
      "${workers[@]}" 2>/dev/null; then
    return 0
  fi
  echo "Celery workers that answered the ping: $replies" >&2
  return 1
}

# It rolls nothing back, because a rollback does not reverse migrations.
verify_deployment_health() {
  echo "Checking the deployed site..."
  if retry_health_check application_answers_health_probes &&
    static_asset_is_served &&
    application_units_are_active &&
    retry_health_check celery_workers_answer; then
    echo "The site, its static files and every Celery worker answer."
    return 0
  fi
  echo "Error: the new release is running but failed its health check." >&2
  echo "Fix the failure and run restart_script.sh again, or roll back to the previous deploy:" >&2
  echo "  sudo /home/cinemata/cinematacms/rollback.sh --dry-run" >&2
  echo "  sudo /home/cinemata/cinematacms/rollback.sh" >&2
  return 1
}

# Bash runs the EXIT trap at once when a signal reaches only this shell, while a
# foreground pip keeps writing packages. A background pip is a job the trap can wait for.
install_python_requirements() {
  pip install -r requirements.txt &
  wait "$!"
}

# Python imports modules lazily, so a process that outlives a pip install can load
# a new module beside an old one it imported earlier and fail.
restart_application_services_after_interrupted_deploy() {
  local status=$?
  trap - EXIT
  wait
  echo "The deploy stopped after the Python packages changed. Restarting the application services." >&2
  systemctl daemon-reload || echo "Error: systemctl daemon-reload failed." >&2
  restart_application_services || echo "Error: the application services did not restart. Restart them by hand." >&2
  exit "$status"
}

main() {
parse_restart_args "$@"

if [ "$(id -u)" -ne 0 ]
  then echo "Please run as root"
  exit 1
fi

if [ -z "$FRONTEND_ARTIFACT_DIR" ]; then
  require_pnpm
fi

echo "Starting Cinemata restart process..."

# Navigate to cinemata directory
cd /home/cinemata

# Navigate to cinematacms directory
cd cinematacms
trust_checkout

# Activate virtual environment
deploy/migrate-python-runtime.sh --adopt-legacy-venv
# shellcheck source=/dev/null
source /home/cinemata/venv/bin/activate

# Both steps can fail, and neither changes what is served, so they run before the
# checkout moves and before the Python packages change.
adopt_served_frontend
if [ -n "$FRONTEND_ARTIFACT_DIR" ]; then
  new_static_release
  unpack_frontend_artifact
fi

# Record current commit so rollback.sh can find the previous deployment.
DEPLOY_LOG=/var/log/cinemata/deploy.log
mkdir -p "$(dirname "$DEPLOY_LOG")"
PREV_SHA="${CINEMATA_PREV_SHA:-$(git rev-parse HEAD)}"
BRANCH=$(git rev-parse --abbrev-ref HEAD)

select_release

# Append a deploy-log entry only when the pull actually advanced HEAD.
NEW_SHA=$(git rev-parse HEAD)
if [ "$NEW_SHA" != "$PREV_SHA" ]; then
  printf '%s\t%s\t%s\t%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$PREV_SHA" "$NEW_SHA" "$BRANCH" \
    >> "$DEPLOY_LOG"
  echo "Recorded deploy in $DEPLOY_LOG (was $PREV_SHA, now $NEW_SHA)."
fi

trap restart_application_services_after_interrupted_deploy EXIT

# Install any new requirements
echo "Installing any new requirements..."
install_python_requirements

# Reconcile the single runtime environment before Django or systemd reads it.
deploy/apply-release-config.sh --no-restart
set -a
# shellcheck source=/dev/null
source /etc/cinematacms/app.env
set +a

if [ -z "$FRONTEND_ARTIFACT_DIR" ]; then
  prepare_frontend_workspace
  echo "Building frontend..."
  new_static_release
  if ! build_frontend_from_source; then
    echo "Frontend build failed. Aborting restart."
    exit 1
  fi
fi
collect_static_release
activate_static_release
# Apply database migrations
echo "Applying database migrations..."
if ! python manage.py migrate; then
  echo "Database migrations failed. Aborting restart."
  exit 1
fi
python manage.py backfill_media_storage_usage || echo "Warning: storage usage backfill encountered errors; continuing restart."

# Update ownership
echo "Updating ownership..."
reset_app_ownership

# Reload systemd unit files in case service definitions changed
echo "Reloading systemd daemon..."
for unit in mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat; do
  install -m 0644 "deploy/$unit.service" "/etc/systemd/system/$unit.service"
done
systemctl daemon-reload

# Restart services
echo "Restarting services..."
systemctl enable mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat
restart_application_services
verify_deployment_health
trap - EXIT

echo "Cinemata restart completed successfully!"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
