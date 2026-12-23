#!/bin/bash

set -euo pipefail
set -o errtrace

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_ROOT="${CINEMATA_DEPLOY_ROOT:-/}"
SKIP_ROOT_CHECK="${CINEMATA_SKIP_ROOT_CHECK:-0}"
NO_RESTART=false
OBSERVABILITY_INSTALLER="${CINEMATA_OBSERVABILITY_INSTALLER:-$SCRIPT_DIR/install-local-observability.sh}"
CLI_DOMAIN=""
CLI_PROXY=""
CLI_OBSERVABILITY=""

usage() {
    cat <<'EOF'
Usage: sudo ./deploy/apply-release-config.sh [options]

Run without configuration options to reuse /etc/cinematacms/deployment.env.

Options:
  --domain HOST           Portal hostname without a scheme, path, or port.
  --proxy MODE            Reverse proxy mode: none or cloudflare.
  --observability MODE    Observability mode: none, local, or managed.
  --no-restart            Install and validate files without restarting services.
  -h, --help              Show this help text.
EOF
}

fail() {
    echo "Error: $*" >&2
    exit 1
}

root_path() {
    if [ "$DEPLOY_ROOT" = "/" ]; then
        printf '%s\n' "$1"
    else
        printf '%s%s\n' "${DEPLOY_ROOT%/}" "$1"
    fi
}

validate_domain() {
    local domain="$1"
    [[ "$domain" =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$ ]]
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --domain)
            [ "$#" -ge 2 ] || fail "--domain requires a value"
            CLI_DOMAIN="$2"
            shift 2
            ;;
        --proxy)
            [ "$#" -ge 2 ] || fail "--proxy requires a value"
            CLI_PROXY="$2"
            shift 2
            ;;
        --observability)
            [ "$#" -ge 2 ] || fail "--observability requires a value"
            CLI_OBSERVABILITY="$2"
            shift 2
            ;;
        --no-restart)
            NO_RESTART=true
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            fail "unknown option: $1"
            ;;
    esac
done

if [ "$SKIP_ROOT_CHECK" != "1" ] && [ "$(id -u)" -ne 0 ]; then
    fail "run this command as root"
fi

# The units below run from /home/cinemata/venv. A deploy runs the restart script
# of the release it replaces, and that script calls this one before it installs them.
"$SCRIPT_DIR/migrate-python-runtime.sh" --adopt-legacy-venv

CONFIG_DIR="$(root_path /etc/cinematacms)"
CONFIG_FILE="$CONFIG_DIR/deployment.env"
DOMAIN=""
PROXY_MODE=""
OBSERVABILITY_MODE=""
SAVED_DOMAIN=""

if [ -f "$CONFIG_FILE" ]; then
    while IFS='=' read -r key value; do
        case "$key" in
            CINEMATA_DOMAIN) DOMAIN="$value" ;;
            CINEMATA_PROXY) PROXY_MODE="$value" ;;
            CINEMATA_OBSERVABILITY) OBSERVABILITY_MODE="$value" ;;
        esac
    done < "$CONFIG_FILE"
fi

SAVED_DOMAIN="$DOMAIN"

if [ -n "$SAVED_DOMAIN" ] && [ -n "$CLI_DOMAIN" ] && [ "$SAVED_DOMAIN" != "$CLI_DOMAIN" ]; then
    fail "change the domain manually so that Certbot and nginx stay in sync"
fi

[ -z "$CLI_DOMAIN" ] || DOMAIN="$CLI_DOMAIN"
[ -z "$CLI_PROXY" ] || PROXY_MODE="$CLI_PROXY"
[ -z "$CLI_OBSERVABILITY" ] || OBSERVABILITY_MODE="$CLI_OBSERVABILITY"

[ -n "$DOMAIN" ] || fail "--domain is required on the first run"
[ -n "$PROXY_MODE" ] || fail "--proxy is required on the first run"
[ -n "$OBSERVABILITY_MODE" ] || fail "--observability is required on the first run"
validate_domain "$DOMAIN" || fail "--domain must contain a hostname without a scheme, path, or port"
case "$PROXY_MODE" in
    none|cloudflare) ;;
    *) fail "--proxy must be none or cloudflare" ;;
esac
case "$OBSERVABILITY_MODE" in
    none|local|managed) ;;
    *) fail "--observability must be none, local, or managed" ;;
esac

if [ "$OBSERVABILITY_MODE" = "local" ]; then
    if [ "$NO_RESTART" = true ]; then
        if ! command -v prometheus >/dev/null 2>&1 || ! command -v otelcol-contrib >/dev/null 2>&1; then
            fail "--no-restart cannot install missing observability packages; run again without --no-restart"
        fi
        "$OBSERVABILITY_INSTALLER" --no-service-changes
    else
        "$OBSERVABILITY_INSTALLER"
    fi
    command -v prometheus >/dev/null 2>&1 || fail "the Prometheus installation did not provide its binary"
    command -v otelcol-contrib >/dev/null 2>&1 || fail "the OpenTelemetry Collector installation did not provide its binary"
fi

BACKUP_DIR="$(root_path /var/backups/cinematacms)/$(date -u +%Y%m%dT%H%M%SZ)-$$"
BACKUP_PATHS=()
BACKUP_FILES=()
BACKUP_EXISTED=()

backup_file() {
    local target="$1"
    local existing
    local backup
    for existing in "${BACKUP_PATHS[@]:-}"; do
        [ "$existing" != "$target" ] || return 0
    done
    mkdir -p "$BACKUP_DIR"
    backup="$BACKUP_DIR/$(printf '%s' "$target" | tr '/' '_')"
    BACKUP_PATHS+=("$target")
    BACKUP_FILES+=("$backup")
    if [ -e "$target" ] || [ -L "$target" ]; then
        cp -p "$target" "$backup"
        BACKUP_EXISTED+=("1")
    else
        BACKUP_EXISTED+=("0")
    fi
}

rollback() {
    local index
    for ((index=${#BACKUP_PATHS[@]}-1; index>=0; index--)); do
        if [ "${BACKUP_EXISTED[$index]}" = "1" ]; then
            mkdir -p "$(dirname "${BACKUP_PATHS[$index]}")"
            cp -p "${BACKUP_FILES[$index]}" "${BACKUP_PATHS[$index]}"
        else
            rm -f "${BACKUP_PATHS[$index]}"
        fi
    done
}

APPLY_VALIDATED=false
on_error() {
    local status="$?"
    trap - ERR
    if [ "$APPLY_VALIDATED" = false ]; then
        rollback
    fi
    exit "$status"
}
trap on_error ERR

install_managed_file() {
    local source="$1"
    local target="$2"
    local mode="${3:-0644}"
    backup_file "$target"
    mkdir -p "$(dirname "$target")"
    install -m "$mode" "$source" "$target"
}

write_config() {
    local target="$1"
    local mode="$2"
    local content="$3"
    local temporary
    backup_file "$target"
    mkdir -p "$(dirname "$target")"
    temporary="$(mktemp "$(dirname "$target")/.cinematacms.XXXXXX")"
    printf '%s' "$content" > "$temporary"
    chmod "$mode" "$temporary"
    mv "$temporary" "$target"
}

write_config "$CONFIG_FILE" 0600 "CINEMATA_DOMAIN=$DOMAIN
CINEMATA_PROXY=$PROXY_MODE
CINEMATA_OBSERVABILITY=$OBSERVABILITY_MODE
"

if [ "$OBSERVABILITY_MODE" = "local" ] || [ "$OBSERVABILITY_MODE" = "managed" ]; then
    otel_enabled="true"
else
    otel_enabled="false"
fi
APP_ENV="$CONFIG_DIR/app.env"
backup_file "$APP_ENV"
legacy_local_settings=""
if [ "$DEPLOY_ROOT" = "/" ] && [ -f "$SCRIPT_DIR/../cms/local_settings.py" ]; then
    legacy_local_settings="$SCRIPT_DIR/../cms/local_settings.py"
fi
render_args=(
    --output "$APP_ENV"
    --domain "$DOMAIN"
    --otel-enabled "$otel_enabled"
    --legacy-observability "$CONFIG_DIR/observability.env"
)
if [ -n "$legacy_local_settings" ]; then
    render_args+=(--legacy-local-settings "$legacy_local_settings")
fi
python3 "$SCRIPT_DIR/render-app-env.py" "${render_args[@]}"
if [ -f "$CONFIG_DIR/observability.env" ]; then
    backup_file "$CONFIG_DIR/observability.env"
    rm -f "$CONFIG_DIR/observability.env"
fi

NGINX_SNIPPET="$(root_path /etc/nginx/snippets/cinematacms-metrics.conf)"
NGINX_RATE_LIMITS="$(root_path /etc/nginx/snippets/cinematacms-rate-limits.conf)"
NGINX_PROXY="$(root_path /etc/nginx/snippets/cinematacms-proxy.conf)"
NGINX_WEBSOCKET="$(root_path /etc/nginx/snippets/cinematacms-websocket.conf)"
NGINX_HTTP_POLICY="$(root_path /etc/nginx/conf.d/cinematacms-http.conf)"
NGINX_UPSTREAM="$(root_path /etc/nginx/conf.d/cinematacms-upstream.conf)"
NGINX_WS_UPSTREAM="$(root_path /etc/nginx/conf.d/cinematacms-ws-upstream.conf)"
NGINX_LOG_DIR="$(root_path /var/log/cinematacms/nginx)"
NGINX_LOGROTATE="$(root_path /etc/logrotate.d/cinematacms-nginx)"
NGINX_SITE="$(root_path /etc/nginx/sites-available/mediacms.io)"
NGINX_ENABLED="$(root_path /etc/nginx/sites-enabled/mediacms.io)"
NGINX_UWSGI_PARAMS="$(root_path /etc/nginx/sites-enabled/uwsgi_params)"
NGINX_MAIN="$(root_path /etc/nginx/nginx.conf)"
NGINX_CLOUDFLARE="$(root_path /etc/nginx/conf.d/cloudflare_real_ip.conf)"

install_managed_file "$SCRIPT_DIR/nginx/cinematacms-metrics.conf" "$NGINX_SNIPPET"
install_managed_file "$SCRIPT_DIR/nginx/cinematacms-rate-limits.conf" "$NGINX_RATE_LIMITS"
install_managed_file "$SCRIPT_DIR/nginx/cinematacms-proxy.conf" "$NGINX_PROXY"
install_managed_file "$SCRIPT_DIR/nginx/cinematacms-websocket.conf" "$NGINX_WEBSOCKET"
install_managed_file "$SCRIPT_DIR/nginx/cinematacms-http.conf" "$NGINX_HTTP_POLICY"
install_managed_file "$SCRIPT_DIR/nginx/cinematacms-upstream.conf" "$NGINX_UPSTREAM"
install_managed_file "$SCRIPT_DIR/nginx/cinematacms-ws-upstream.conf" "$NGINX_WS_UPSTREAM"
install_managed_file "$SCRIPT_DIR/logrotate-cinematacms-nginx" "$NGINX_LOGROTATE"
# Site logs hold raw client IPs. Only root and the nginx workers, which must
# reopen the logs after rotation, may enter the directory.
install -d -m 0750 "$NGINX_LOG_DIR"
chgrp www-data "$NGINX_LOG_DIR"
# Earlier releases installed this for uWSGI. Nothing includes it after the site
# conversion below.
if [ -e "$NGINX_UWSGI_PARAMS" ]; then
    backup_file "$NGINX_UWSGI_PARAMS"
    rm -f "$NGINX_UWSGI_PARAMS"
fi
if [ ! -e "$NGINX_MAIN" ]; then
    install_managed_file "$SCRIPT_DIR/nginx.conf" "$NGINX_MAIN"
fi

if [ "$PROXY_MODE" = "cloudflare" ]; then
    install_managed_file "$SCRIPT_DIR/cloudflare_real_ip.conf" "$NGINX_CLOUDFLARE"
elif [ -e "$NGINX_CLOUDFLARE" ]; then
    backup_file "$NGINX_CLOUDFLARE"
    rm -f "$NGINX_CLOUDFLARE"
fi

include_before_root_locations() {
    local snippet="$1"
    local rendered
    rendered="$(mktemp)"
    awk -v snippet="$snippet" '
        /^[[:space:]]*location \/ \{/ {
            print "    include " snippet ";"
            found = 1
        }
        { print }
        END { if (!found) exit 42 }
    ' "$NGINX_SITE" > "$rendered" || {
        rm -f "$rendered"
        rollback
        fail "could not find a root location in $NGINX_SITE"
    }
    install_managed_file "$rendered" "$NGINX_SITE"
    rm -f "$rendered"
}

if [ ! -e "$NGINX_SITE" ]; then
    rendered_site="$(mktemp)"
    sed \
        -e "s/server_name localhost;/server_name $DOMAIN;/g" \
        "$SCRIPT_DIR/mediacms.io" > "$rendered_site"
    install_managed_file "$rendered_site" "$NGINX_SITE"
    rm -f "$rendered_site"
elif ! grep -qE 'location = /metrics|cinematacms-metrics\.conf' "$NGINX_SITE"; then
    include_before_root_locations "/etc/nginx/snippets/cinematacms-metrics.conf"
fi
if ! grep -q 'cinematacms-rate-limits\.conf' "$NGINX_SITE"; then
    include_before_root_locations "/etc/nginx/snippets/cinematacms-rate-limits.conf"
fi
if ! grep -q 'cinematacms-websocket\.conf' "$NGINX_SITE"; then
    include_before_root_locations "/etc/nginx/snippets/cinematacms-websocket.conf"
fi

# cinematacms-proxy.conf sets the request body limit for every location that
# passes to the application server. A limit set by hand inside such a location
# would duplicate it and fail nginx -t, so it goes. Limits elsewhere stay.
rendered_site="$(mktemp)"
awk '
    function flush(i) {
        for (i = 1; i <= held; i++) {
            if (!(passes && held_line[i] ~ /^[[:space:]]*client_max_body_size[[:space:]][^;]*;[[:space:]]*(#.*)?$/)) {
                print held_line[i]
            }
        }
        held = 0
        passes = 0
    }
    !depth && /^[[:space:]]*location[[:space:]][^{]*\{[[:space:]]*$/ {
        depth = 0
        in_location = 1
    }
    in_location {
        held_line[++held] = $0
        copy = $0
        depth += gsub(/\{/, "", copy)
        copy = $0
        depth -= gsub(/\}/, "", copy)
        if ($0 ~ /^[[:space:]]*(uwsgi_pass[[:space:]]+127\.0\.0\.1:9000|proxy_pass[[:space:]]+http:\/\/cinematacms_app);[[:space:]]*$/) {
            passes = 1
        }
        if (depth <= 0) {
            flush()
            depth = 0
            in_location = 0
        }
        next
    }
    { print }
    END { passes = 0; flush() }
' "$NGINX_SITE" > "$rendered_site"
if ! cmp -s "$NGINX_SITE" "$rendered_site"; then
    install_managed_file "$rendered_site" "$NGINX_SITE"
fi
rm -f "$rendered_site"

# Each location that passes to the application server ends in the same five
# lines. The policy lines held before a pass are replaced by them, and the
# comments and blank lines held among them are printed above them. The policy
# lines that follow a pass in its block are dropped. Held lines before anything
# else are printed unchanged. Earlier releases passed with uwsgi_pass, so that
# pass becomes a proxy_pass to the upstream that gunicorn listens on, and every
# uWSGI directive goes.
rendered_site="$(mktemp)"
awk '
    function is_policy(line) {
        return line ~ /^[[:space:]]*(include[[:space:]]+\/etc\/nginx\/snippets\/cinematacms-proxy\.conf|proxy_(read_timeout|send_timeout|request_buffering)[[:space:]][^;]*);[[:space:]]*$/
    }
    function print_held(i) {
        for (i = 1; i <= held; i++) {
            print held_line[i]
        }
        held = 0
    }
    /^[[:space:]]*uwsgi_(param|read_timeout|send_timeout|request_buffering)[[:space:]]/ ||
    /^[[:space:]]*include[[:space:]]+[^;]*uwsgi_params;/ {
        next
    }
    is_policy($0) {
        if (!after_pass) {
            held_line[++held] = $0
        }
        next
    }
    held && /^[[:space:]]*(#.*)?$/ {
        held_line[++held] = $0
        next
    }
    /^[[:space:]]*(uwsgi_pass[[:space:]]+127\.0\.0\.1:9000|proxy_pass[[:space:]]+http:\/\/cinematacms_app);[[:space:]]*$/ {
        for (i = 1; i <= held; i++) {
            if (!is_policy(held_line[i])) {
                print held_line[i]
            }
        }
        held = 0
        match($0, /^[[:space:]]*/)
        indent = substr($0, RSTART, RLENGTH)
        print indent "include /etc/nginx/snippets/cinematacms-proxy.conf;"
        print indent "proxy_read_timeout 900s;"
        print indent "proxy_send_timeout 300s;"
        print indent "proxy_request_buffering on;"
        print indent "proxy_pass http://cinematacms_app;"
        after_pass = 1
        next
    }
    {
        if ($0 ~ /[{}]/) {
            after_pass = 0
        }
        print_held()
        if ($0 ~ /^[[:space:]]*(access|error)_log[[:space:]]+\/var\/log\/nginx\/mediacms\.io\./) {
            sub(/\/var\/log\/nginx\/mediacms\.io\./, "/var/log/cinematacms/nginx/mediacms.io.")
        }
        if ($0 ~ /^[[:space:]]*access_log[[:space:]]+\/var\/log\/cinematacms\/nginx\/mediacms\.io\.access\.log/) {
            sub(/mediacms\.io\.access\.log[[:space:]]+[^[:space:];]+/, "mediacms.io.access.log cinematacms")
            sub(/mediacms\.io\.access\.log;[[:space:]]*$/, "mediacms.io.access.log cinematacms;")
        }
        print
    }
    END { print_held() }
' "$NGINX_SITE" > "$rendered_site"
if grep -qE '^[[:space:]]*uwsgi_pass[[:space:]]' "$rendered_site"; then
    rm -f "$rendered_site"
    rollback
    fail "$NGINX_SITE passes requests to a uWSGI server other than 127.0.0.1:9000; move that location to proxy_pass by hand"
fi
if ! cmp -s "$NGINX_SITE" "$rendered_site"; then
    install_managed_file "$rendered_site" "$NGINX_SITE"
fi
rm -f "$rendered_site"

rendered_site="$(mktemp)"
awk '
    function brace_delta(line, copy, opens, closes) {
        copy = line
        opens = gsub(/\{/, "", copy)
        closes = gsub(/\}/, "", copy)
        return opens - closes
    }
    function reset_block() {
        block_lines = 0
        block_depth = 0
        block_tls = 0
        block_curve = 0
        tls_listen_line = 0
    }
    function replace_curve(line, indent) {
        match(line, /^[[:space:]]*/)
        indent = substr(line, RSTART, RLENGTH)
        return indent "ssl_ecdh_curve X25519:P-256:P-384;"
    }
    function emit_block(i) {
        if (block_tls) {
            for (i = 1; i <= block_lines; i++) {
                if (block[i] ~ /^[[:space:]]*ssl_ecdh_curve[[:space:]]+/) {
                    block[i] = replace_curve(block[i])
                    block_curve = 1
                }
            }
        }
        for (i = 1; i <= block_lines; i++) {
            print block[i]
            if (block_tls && !block_curve && i == tls_listen_line) {
                print "    ssl_ecdh_curve X25519:P-256:P-384;"
            }
        }
        reset_block()
    }
    BEGIN { reset_block() }
    !in_server {
        if (/^[[:space:]]*server[[:space:]]*\{/) {
            in_server = 1
            block[++block_lines] = $0
            block_depth = brace_delta($0)
            next
        }
        print
        next
    }
    {
        block[++block_lines] = $0
        if ($0 ~ /^[[:space:]]*listen[[:space:]]+(\[::\]:)?443([[:space:]]|;).*ssl/) {
            block_tls = 1
            if (!tls_listen_line) {
                tls_listen_line = block_lines
            }
        }
        block_depth += brace_delta($0)
        if (block_depth <= 0) {
            emit_block()
            in_server = 0
        }
    }
    END {
        if (in_server) {
            exit 42
        }
    }
' "$NGINX_SITE" > "$rendered_site" || {
    rm -f "$rendered_site"
    rollback
    fail "could not add the TLS curve configuration to $NGINX_SITE"
}
if ! cmp -s "$NGINX_SITE" "$rendered_site"; then
    install_managed_file "$rendered_site" "$NGINX_SITE"
fi
rm -f "$rendered_site"

# Django sets Cache-Control for each media file. An expires line replaces it.
rendered_site="$(mktemp)"
python3 "$SCRIPT_DIR/nginx-media-policy.py" strip-expires "$NGINX_SITE" > "$rendered_site" || {
    rm -f "$rendered_site"
    rollback
    fail "could not read the media locations in $NGINX_SITE"
}
if ! cmp -s "$NGINX_SITE" "$rendered_site"; then
    install_managed_file "$rendered_site" "$NGINX_SITE"
fi
rm -f "$rendered_site"

# deploy/observability/install.sh renders these two files only when an operator
# runs it. Both depend on how nginx and logrotate reach the application server,
# so each release renders them again from the values that installer saved.
OBSERVABILITY_STACK_ENV="$(root_path /etc/cinematacms-observability/stack.env)"
render_full_stack_file() {
    local render_function="$1"
    local target="$2"
    local rendered
    rendered="$(mktemp)"
    (
        set -a
        # shellcheck source=/dev/null
        source "$OBSERVABILITY_STACK_ENV"
        set +a
        # shellcheck source=deploy/observability/install.sh
        source "$SCRIPT_DIR/observability/install.sh"
        "$render_function"
    ) > "$rendered"
    if ! cmp -s "$target" "$rendered"; then
        install_managed_file "$rendered" "$target"
    fi
    rm -f "$rendered"
}
if [ -f "$OBSERVABILITY_STACK_ENV" ]; then
    render_full_stack_file render_nginx_app_metrics "$(root_path /etc/nginx/conf.d/cinematacms-app-metrics.conf)"
    render_full_stack_file render_app_log_rotation "$(root_path /etc/cinematacms-observability/app-logs.logrotate)"
fi

if [ ! -e "$NGINX_ENABLED" ] && [ ! -L "$NGINX_ENABLED" ]; then
    backup_file "$NGINX_ENABLED"
    mkdir -p "$(dirname "$NGINX_ENABLED")"
    ln -s ../sites-available/mediacms.io "$NGINX_ENABLED"
fi

for unit in mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat; do
    install_managed_file "$SCRIPT_DIR/$unit.service" "$(root_path /etc/systemd/system/$unit.service)"
done

PROMETHEUS_UNIT="$(root_path /etc/systemd/system/cinematacms-prometheus.service)"
OTELCOL_UNIT="$(root_path /etc/systemd/system/cinematacms-otelcol.service)"
# deploy/observability/install.sh installs its own Collector under the same unit name.
FULL_STACK_COLLECTOR_CONFIG=/etc/cinematacms-observability/otelcol.yml
full_stack_owns_collector=false
if [ "$OBSERVABILITY_MODE" != "local" ] && grep -qF "$FULL_STACK_COLLECTOR_CONFIG" "$OTELCOL_UNIT" 2>/dev/null; then
    full_stack_owns_collector=true
fi
install_managed_file "$SCRIPT_DIR/cinematacms-prometheus.service" "$PROMETHEUS_UNIT"
if [ "$full_stack_owns_collector" = false ]; then
    install_managed_file "$SCRIPT_DIR/cinematacms-otelcol.service" "$OTELCOL_UNIT"
fi
if [ "$OBSERVABILITY_MODE" = "local" ]; then
    install_managed_file "$SCRIPT_DIR/prometheus-cinematacms.yml" "$CONFIG_DIR/prometheus.yml"
    install_managed_file "$SCRIPT_DIR/otelcol-contrib-cinematacms.yml" "$CONFIG_DIR/otelcol-contrib.yml"
fi

if ! nginx -t; then
    rollback
    echo "Error: nginx validation failed; restored the previous configuration" >&2
    exit 1
fi
MEDIA_DIR="$(dirname "$SCRIPT_DIR")/media_files"
if ! nginx -T 2>/dev/null | python3 "$SCRIPT_DIR/nginx-media-policy.py" check "$MEDIA_DIR"; then
    rollback
    fail "the nginx configuration bypasses the application for media files; restored the previous configuration"
fi

APPLY_VALIDATED=true
trap - ERR

systemctl daemon-reload
if [ "$NO_RESTART" = false ]; then
    systemctl enable mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat
    systemctl restart mediacms celery_long celery_short celery_whisper celery_email celery_beat
    if [ "$OBSERVABILITY_MODE" = "local" ]; then
        systemctl enable --now cinematacms-prometheus cinematacms-otelcol
    elif [ "$full_stack_owns_collector" = true ]; then
        systemctl disable --now cinematacms-prometheus >/dev/null 2>&1 || true
    else
        systemctl disable --now cinematacms-prometheus cinematacms-otelcol >/dev/null 2>&1 || true
    fi
    systemctl enable nginx
    systemctl reload-or-restart nginx
fi

echo "Applied CinemataCMS release configuration."
echo "  domain=$DOMAIN"
echo "  proxy=$PROXY_MODE"
echo "  observability=$OBSERVABILITY_MODE"
echo "  backup=$BACKUP_DIR"
