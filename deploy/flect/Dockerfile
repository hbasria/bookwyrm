# BookWyrm for Flect: the upstream release image, this fork's application
# code on top, plus nginx and supervisord, so one container serves static and
# media files and runs gunicorn, the celery worker and celery beat. Flect has
# no per-service command and no volume shared between services, and all four
# need the same media directory.
#
# BOOKWYRM_VERSION must be the latest upstream tag merged into client-api
# (git merge-base --is-ancestor <tag> client-api), so the image's Python
# dependencies match the code copied in.
#
# Build from the repository root:
#   docker build -f deploy/flect/Dockerfile --build-arg BOOKWYRM_VERSION=v0.9.5 \
#     -t ghcr.io/hbasria/bookwyrm-flect:v0.9.5-8 .
ARG BOOKWYRM_VERSION=v0.9.5
FROM ghcr.io/bookwyrm-social/bookwyrm:${BOOKWYRM_VERSION}

RUN apt-get update \
    && apt-get install -y --no-install-recommends nginx supervisor gettext-base \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/nginx/sites-enabled/default \
    && mkdir -p /var/cache/nginx/bookwyrm_cache

# the fork's code (upstream tag + client-api changes) replaces the image's copy
RUN rm -rf /app/bookwyrm /app/celerywyrm
COPY bookwyrm /app/bookwyrm
COPY celerywyrm /app/celerywyrm
RUN python3 -mcompileall -q /app/bookwyrm /app/celerywyrm

COPY deploy/flect/nginx.conf.template /etc/nginx/nginx.conf.template
COPY deploy/flect/supervisord.conf /etc/supervisor/conf.d/bookwyrm.conf
COPY deploy/flect/flect-env.sh /usr/local/lib/flect-env.sh
COPY deploy/flect/bw-manage /usr/local/bin/bw-manage
COPY deploy/flect/flect-entrypoint.sh /flect-entrypoint.sh
RUN chmod 0755 /flect-entrypoint.sh /usr/local/bin/bw-manage

EXPOSE 8080
ENTRYPOINT ["/flect-entrypoint.sh"]
