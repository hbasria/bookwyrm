# bookwyrm.tr on Flect

dotlabs runs this fork at <https://bookwyrm.tr> on Flect: org `dotlabs`,
workspace `oss`, project `bookwyrm`, environment `production`
(scope `oss/bookwyrm/production`). This directory is everything that run
needs; the rest of the repository is upstream BookWyrm, untouched.

## Layout

| Service | Image | What it runs | Volume |
|---|---|---|---|
| `web` (public, `bookwyrm.tr`) | `ghcr.io/hbasria/bookwyrm-flect` | nginx :8080, gunicorn, celery worker, celery beat (supervisord) | `/app/images` 20 GiB (exports stay in the container: temporary) |
| `db` (private) | `postgres:17` | PostgreSQL | `/var/lib/postgresql/data` 20 GiB |
| `redis` (private) | `ghcr.io/hbasria/bookwyrm-redis` | Redis 7.2, db 0 activity streams, db 1 celery broker | `/data` 2 GiB |

Why one `web` container: Flect has no per-service command, and no volume
shared between services. gunicorn, the celery worker and nginx all need the
same media directory, so they run together under supervisord.

Why `db` and `redis` are services, not Flect resources: Flect databases are
sqld (SQLite) and Flect KV hands out SDK-resolved, prefix-scoped access.
BookWyrm needs PostgreSQL and a plain Redis connection.

`flect-env.sh` turns Flect's `DB_SERVICE_URL` / `REDIS_SERVICE_URL`
(`http://host:port`) into BookWyrm's `POSTGRES_HOST`, `PGPORT` and `REDIS_*`
settings; `flect-entrypoint.sh` and `bw-manage` both source it. The
entrypoint then runs `migrate`, `initdb`, `compile_themes` and
`collectstatic` before supervisord starts.

Mail: Brevo's SMTP relay (`smtp-relay.brevo.com:587`, STARTTLS), sent as
`hello@bookwyrm.tr`. Host, port and login are vars in `flect.toml`; the SMTP
key is the `EMAIL_HOST_PASSWORD` secret of `web`
(`flect secret set web EMAIL_HOST_PASSWORD`, value from stdin). The sending
domain must be verified in Brevo (SPF/DKIM records on Cloudflare).

## Images

Both images are built by `.github/workflows/flect-images.yml` on a push to
the `client-api` branch (or by hand with the commands at the top of each
Dockerfile; the web image builds from the repository root, because it
copies this fork's code onto the upstream image). Tags:
`bookwyrm-flect:<upstream tag>-<n>` (e.g. `v0.9.5-5`) and
`bookwyrm-redis:7.2.1-<n>`. Flect pulls without credentials, so both GHCR
packages must be public.

## First deploy

Prerequisites: the Flect broker runs on the new cluster (infra says when),
and both images are pushed and public.

```bash
flect use dotlabs
cd deploy/flect

# secrets, once; the same value goes to every service that lists it
openssl rand -base64 45 | tr -d '\n' | flect secret set web SECRET_KEY
PG=$(openssl rand -hex 24)
printf %s "$PG" | flect secret set web POSTGRES_PASSWORD
printf %s "$PG" | flect secret set db POSTGRES_PASSWORD
RD=$(openssl rand -hex 24)
printf %s "$RD" | flect secret set web REDIS_PASSWORD
printf %s "$RD" | flect secret set redis REDIS_PASSWORD
unset PG RD
flect secret list

flect deploy
```

The first boot runs every migration before the health check can pass
(a minute or two). Then:

1. DNS (Cloudflare): `bookwyrm.tr` CNAME to the generated
   `bookwyrm-web-<id>.up.flect.run` host that `flect deploy` prints.
2. Admin code: the Flect CLI has no logs or exec yet, so platform runs it on
   the cluster. Flect names jobs `flect-<app>-<service>-<id>` (here
   `flect-bookwyrm-web-624826d0`; `nomad job status | grep bookwyrm` lists
   them): `nomad alloc exec -job flect-bookwyrm-web-<id> bw-manage admin_code`.
   Open `https://bookwyrm.tr` and register the first user with it.
   Inside the `web` container always use `bw-manage <command>` instead of
   `python manage.py`: it maps Flect's sibling addresses first
   (`flect-env.sh`), without which manage.py cannot reach the database.
3. In the admin settings: instance name, language, registration mode
   (invite-only until mail works).

## Upgrade

1. `git fetch upstream --tags`; merge the new release into `client-api`
   (`git merge vX.Y.Z`, see `docs/client-api-install.md`); read upstream's
   release notes for manual steps.
2. Bump `BOOKWYRM_VERSION` in `Dockerfile` and the `web` image tag in
   `flect.toml` (`vX.Y.Z-1`); push `client-api`; CI builds the image.
3. `flect deploy`. The entrypoint runs the migrations on start. With a
   volume the service is replaced in place (no canary), so expect a short
   gap.

Postgres major upgrades are not automatic: dump, deploy the new image with a
fresh volume, restore (see Backups).

## Backups

Not automated yet. Until infra backs up the volumes, take a dump by hand:

```bash
# in the db container
pg_dump -U bookwyrm -Fc bookwyrm > /var/lib/postgresql/data/bookwyrm-$(date +%F).dump
```

Media (`/app/images`) and the database volume are the state to keep; Redis
can be rebuilt (`bw-manage populate_streams`).

## Checked locally

`docker compose` with the three images and Flect-style `*_SERVICE_URL`
values (2026-12-01, v0.9.5): first boot migrates and starts all four
processes in about 25 s; `/healthz` 200; static files served by nginx;
celery connected to Redis db 1; a restart boots again with no migrations;
`bw-manage admin_code` works; other `Host` headers get 400 from Django.
Memory at idle: web ~480 MB, db ~40 MB, redis ~6 MB.

## Memory

Reservations (no overcommit on the cluster): web 1536 MB, db 512 MB,
redis 192 MB. Measure after a week and lower them to what is really used.
