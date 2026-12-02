# Redis for bookwyrm on Flect. Flect has no per-service command, so the
# password and persistence flags (as in ../../../docker-compose.yml) are baked
# into this image's command. REDIS_PASSWORD comes from a Flect secret.
#
#   docker build -t ghcr.io/hbasria/bookwyrm-redis:7.2.1-1 .
FROM redis:7.2.1

COPY redis.conf /usr/local/etc/redis/redis.conf

CMD ["sh", "-c", "[ -n \"$REDIS_PASSWORD\" ] || { echo 'REDIS_PASSWORD is not set' >&2; exit 1; }; exec gosu redis redis-server /usr/local/etc/redis/redis.conf --requirepass \"$REDIS_PASSWORD\""]
