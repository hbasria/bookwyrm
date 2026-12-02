#!/bin/bash
# Sourced by flect-entrypoint.sh and bw-manage: maps Flect's environment to
# BookWyrm's settings.
#
# Flect gives a service the address of each sibling it `calls` as
# <NAME>_SERVICE_URL=http://<host>:<port> (empty until the sibling is healthy;
# the task restarts when it appears). BookWyrm wants hosts and ports.

flect_env_die() {
    echo >&2 "[$(date --iso-8601=seconds)] $*"
    exit 1
}

# "http://10.0.0.1:25432" -> "10.0.0.1 25432"
flect_split_url() {
    local hostport="${1#*://}"
    hostport="${hostport%%/*}"
    echo "${hostport%:*} ${hostport##*:}"
}

[ -n "${DB_SERVICE_URL:-}" ] || flect_env_die "DB_SERVICE_URL is empty: the db service is not healthy yet"
[ -n "${REDIS_SERVICE_URL:-}" ] || flect_env_die "REDIS_SERVICE_URL is empty: the redis service is not healthy yet"
[ -n "${SECRET_KEY:-}" ] || flect_env_die "SECRET_KEY is not set (flect secret set web SECRET_KEY)"
[ -n "${POSTGRES_PASSWORD:-}" ] || flect_env_die "POSTGRES_PASSWORD is not set (flect secret set web POSTGRES_PASSWORD)"
[ -n "${REDIS_PASSWORD:-}" ] || flect_env_die "REDIS_PASSWORD is not set (flect secret set web REDIS_PASSWORD)"

read -r POSTGRES_HOST PGPORT <<<"$(flect_split_url "$DB_SERVICE_URL")"
read -r _redis_host _redis_port <<<"$(flect_split_url "$REDIS_SERVICE_URL")"
export POSTGRES_HOST PGPORT

# One Redis, two logical databases: 0 for activity streams, 1 for the celery broker.
export REDIS_ACTIVITY_HOST="$_redis_host" REDIS_ACTIVITY_PORT="$_redis_port"
export REDIS_BROKER_HOST="$_redis_host" REDIS_BROKER_PORT="$_redis_port"
export REDIS_ACTIVITY_PASSWORD="$REDIS_PASSWORD" REDIS_BROKER_PASSWORD="$REDIS_PASSWORD"
export REDIS_ACTIVITY_DB_INDEX="${REDIS_ACTIVITY_DB_INDEX:-0}"
export REDIS_BROKER_DB_INDEX="${REDIS_BROKER_DB_INDEX:-1}"
unset _redis_host _redis_port

# settings.py requires these even when mail goes to the console backend.
export EMAIL_HOST="${EMAIL_HOST:-localhost}"
export EMAIL_HOST_USER="${EMAIL_HOST_USER:-}"
export EMAIL_HOST_PASSWORD="${EMAIL_HOST_PASSWORD:-}"

export MAX_UPLOAD_MiB="${DATA_UPLOAD_MAX_MEMORY_MiB:-100}"
export CELERY_CONCURRENCY="${CELERY_CONCURRENCY:-8}"
