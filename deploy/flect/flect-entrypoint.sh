#!/bin/bash
# Entrypoint of the bookwyrm-flect image: map Flect's environment
# (flect-env.sh), prepare the database and static files the way the upstream
# entrypoint does for gunicorn, then start supervisord.
set -euo pipefail

info() { echo >&2 "[$(date --iso-8601=seconds)] $*"; }
die() {
    echo >&2 "[$(date --iso-8601=seconds)] $*"
    exit 1
}

# shellcheck source=flect-env.sh
. /usr/local/lib/flect-env.sh

cd /app

# The Flect volume at /app/images is created root-only (0700). Django and
# celery write there as root, but nginx reads as www-data and would answer
# 404 for every uploaded cover. Directories must be traversable, files are
# created 0644 by the default umask.
find /app/images -type d -exec chmod 0755 {} + 2>/dev/null || true

info "**** Waiting for the database at ${POSTGRES_HOST}:${PGPORT}"
for i in $(seq 1 30); do
    if out=$(python manage.py showmigrations bookwyrm 2>&1); then
        break
    fi
    [ "$i" = 30 ] && die "database not reachable after 30 tries; last error:
$(echo "$out" | tail -5)"
    sleep 2
done

info "**** Migrations"
python manage.py migrate --no-input || die "failed to migrate"
info "**** Database initialisation (no-op when done)"
python manage.py initdb || die "failed to initialize database"
info "**** Themes and static files"
python manage.py compile_themes || die "failed to compile themes"
python manage.py collectstatic --no-input || die "failed to collect static"

# shellcheck disable=SC2016
envsubst '${DOMAIN} ${MAX_UPLOAD_MiB}' </etc/nginx/nginx.conf.template >/etc/nginx/nginx.conf

info "**** Starting nginx, gunicorn, celery worker and beat"
exec /usr/bin/supervisord -n -c /etc/supervisor/supervisord.conf
