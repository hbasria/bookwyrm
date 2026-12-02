# BookWyrm on Flect: architecture and the road to "Deploy to Flect"

Status: analysis, 2026-12-01. Companion to [README.md](README.md), which
describes what runs today.

## Goal

1. bookwyrm.tr runs on Flect (org `dotlabs`, scope `oss/bookwyrm/production`).
2. Anyone can install their own BookWyrm on their own Flect account in one
   step: a **Deploy to Flect** link, or `flect install`.

## Where Flect is (read 2026-12-01)

| Piece | State |
|---|---|
| Catalog templates (RFC-0021): `flect.toml` without scope or ids; `[secrets.X] generate`; `[inputs.X]` | Accepted. Schema package (P1) and dashboard install (P2) done, not on prod. Catalog repo `getflect/flect-catalog` has `static`, `papyra`, `n8n`. |
| `flect install github:owner/repo@ref` (P3) | Designed, not built. Not in CLI 0.3.7. |
| `https://flect.cloud/deploy?source=github:owner/repo@ref` (P4, the link) | Designed, not built. |
| Volumes in templates (P6, RFC-0022) | Volumes work in `flect.toml`; in a template the checker warns (not backed up). |
| Database resources | sqld (libSQL/SQLite over HTTP) only. PostgreSQL is named in RFC-0011 and in the substrate enum, but has no provider. |
| KV resources | Valkey, one ACL user per resource, a key prefix, `SCAN`/`KEYS`/`FLUSHALL` refused, reached through the SDK. |
| Runtime injection (RFC-0016) | Only `FLECT_TOKEN` and `FLECT_BROKER_URL`; the app asks the broker for a leased manifest. No connection strings in env. |
| SDK | TypeScript only (`@dotlabshq/flect-sdk`). No Python client. |
| CLI `logs` / `exec` | None. |

## Option 1: BookWyrm on Flect's own SQL (libSQL) and KV, through the SDK

What BookWyrm would have to stop relying on (counted in `bookwyrm/`, tests
and migrations excluded unless said):

| Postgres feature | Use in BookWyrm | Port to libSQL |
|---|---|---|
| Full-text search | `search_vector` columns kept by triggers (`django-pgtrigger`, 5 migrations with PL/pgSQL / tsvector), `SearchVector` ×21, `SearchRank` ×14, `SearchQuery` ×7, `GinIndex` ×7 | Rewrite book/author/user search on SQLite FTS5 (virtual tables, own triggers); ranking changes. The core feature of the app. |
| Trigram similarity | `TrigramSimilarity` ×11 (fuzzy search, dedupe) | No equivalent; needs a different algorithm or an extension sqld does not load. |
| `ArrayField` | 8 model fields (book languages/subjects/places/publishers, author aliases, user feed types…), 41 references, an ActivityPub-aware subclass in `models/fields.py`, queried with `__contains`/`__overlap` | JSON columns or join tables; every lookup and the ActivityPub (de)serialisation changes. |
| `DISTINCT ON` | `activitystreams.py` audience query | Rewrite the query. |
| Migrations | 323 migrations, written for Postgres | A new migration line for SQLite, kept apart from upstream forever: every upstream release brings Postgres migrations to translate by hand. |

And what Flect would add on the Python side:

- A Django database backend for sqld over HTTP that sends the resource's
  `x-namespace` and a namespace-signed token, and re-resolves the manifest
  when its lease expires. No mature backend exists; it would be written
  and owned by us.
- A minimal Python Flect client (resolve a binding with `FLECT_TOKEN`), since
  the SDK is TypeScript.

Runtime fit: BookWyrm writes from gunicorn threads and a celery worker with
up to 20 threads (federation inbox, imports, streams). SQLite has one writer;
sqld adds an HTTP round trip per query, and BookWyrm's ORM-heavy feed and book
pages issue many queries per request.

KV alone is the easier half: BookWyrm's Redis use (`redis_store.py`,
`suggested_users.py`) is sorted sets and pipelines, with no `KEYS`/`SCAN`, so
a key prefix fits; Celery can take a prefix (`global_keyprefix` transport
option). It still needs the Python client and a reconnect when the lease
rotates credentials, and it gains little while the database stays Postgres.

Estimate: SQL port 6–10 weeks to a working instance, then a permanent fork
of the data layer from upstream (search quality and every upgrade at risk).
KV port 1–2 weeks. **Not recommended.**

## Option 2 (recommended): Flect learns what classic apps need

The same gaps block most self-hosted apps written in Django, Rails, Laravel or
Go (Mastodon, Plausible, Gitea, Outline…). Closing them in Flect makes
BookWyrm, and the catalog, work without forking anyone's data layer.

| # | Flect change | Why BookWyrm needs it | Without it |
|---|---|---|---|
| F1 | P3 `flect install` and P4 Deploy to Flect link | the one-click goal | dashboard install only |
| F2 | PostgreSQL resource kind (a provider over the platform Postgres, one database + role per resource, per-app dumps in platform backups) | BookWyrm is Postgres-only | Postgres as a service with a volume (today's setup): no backups, pinned to one node |
| F3 | Opt-in connection injection for apps without the SDK, e.g. `inject = "env"` per binding: `DATABASE_URL`/`PG*`, `REDIS_URL`, S3 keys, with a long-lived per-app credential the broker rotates by redeploy | Python apps cannot resolve leased manifests | `db`/`redis` as private services, wired by an entrypoint script |
| F4 | Per-service `command` / `args` | web, worker and beat are one image with three commands | supervisord in one container |
| F5 | Sibling host and port as vars (`<SVC>_SERVICE_HOST`/`_PORT`) or placeholders (`{services.db.host}`) | Postgres/Redis are not http URLs | `flect-env.sh` parses `*_SERVICE_URL` |
| F6 | A volume several services of one app can mount (same node), or sidecar tasks in one group | nginx, gunicorn and celery share the media directory | one container; or media on a Flect store (S3) |
| F7 | Template placeholder for the bare host (`{app.host}`) and an install-time domain input that becomes `[app].domain` | BookWyrm's `DOMAIN` is a host name, and it is its federation identity: it cannot change after the first user signs up | the installer must choose the final domain before the first boot |
| F8 | `flect logs` and `flect exec <service> -- <cmd>` | first admin code (`bw-manage admin_code`), maintenance commands | platform runs `nomad alloc exec` |

F3 is a deliberate step back from RFC-0016's "only a token" rule, so it
should be opt-in, per binding, and visible in the event log. F2 + F3 alone
already let BookWyrm drop its own Postgres and run the Redis it needs on
platform Valkey (with a key prefix patch, see Option 1's KV notes).

## Target shape once F1–F8 land

```toml
# template: flect-catalog/apps/bookwyrm/flect.toml (or github:hbasria/bookwyrm@vX#deploy/flect/template)
[app]
name = "bookwyrm"

[catalog]
title    = "BookWyrm"
tagline  = "Social reading and reviewing, federated over ActivityPub."
category = "app"
license  = "ACSL-1.4"   # Anti-Capitalist Software License, see "License" below
source   = "https://github.com/bookwyrm-social/bookwyrm"

[inputs.DOMAIN]
description = "The instance's domain. It is its federated identity and cannot change later."

[[databases]]
binding = "DB"          # kind = "postgres" (F2), inject = "env" (F3)

[[kv]]
binding = "REDIS"       # inject = "env" (F3)

[secrets.SECRET_KEY]
generate = "base64:45"

[services.web]
image   = "ghcr.io/bookwyrm-social/bookwyrm:v0.9.5"   # the upstream image, no wrapper
command = ["gunicorn", "bookwyrm.wsgi:application"]  # F4
port    = 8000
public  = true
uses    = ["DB", "REDIS"]
secrets = ["SECRET_KEY"]
volumes = [{ path = "/app/images", shared = true }]  # F6

[services.worker]
image   = "ghcr.io/bookwyrm-social/bookwyrm:v0.9.5"
command = ["celery", "-A", "celerywyrm", "worker", "--pool=threads", "--concurrency=8"]
health  = false
uses    = ["DB", "REDIS"]
secrets = ["SECRET_KEY"]
volumes = [{ path = "/app/images", shared = true }]

[services.beat]
image   = "ghcr.io/bookwyrm-social/bookwyrm:v0.9.5"
command = ["celery", "-A", "celerywyrm", "beat", "--scheduler", "django_celery_beat.schedulers:DatabaseScheduler"]
health  = false
uses    = ["DB", "REDIS"]
secrets = ["SECRET_KEY"]
```

Static files still need a server (nginx or a whitenoise patch); with F6
an nginx service mounts the same volume.

## License (decide before publishing a template)

BookWyrm is under the **Anti-Capitalist Software License v1.4**
(`LICENSE.md`), not an OSI licence. It allows use by individuals working for
themselves, non-profits, educational institutions and worker-owned
cooperatives, and refuses other organisations. Questions for compliance
before dotlabs (a company) runs bookwyrm.tr, or lists BookWyrm in a catalog of
a paid platform:

- Who is the operator of bookwyrm.tr: dotlabs, or Basri as an individual?
- Does offering a one-click install on Flect count as dotlabs using or
  distributing the software, and does the catalog need a licence notice that
  installers must meet the licence themselves?

## Plan

1. Now: bookwyrm.tr runs with today's wrapper (README.md), as soon as the
   broker is on the new cluster.
2. Now, in parallel: a catalog template of today's shape (wrapper image,
   Postgres and Redis services, volumes, shared generated secrets, DOMAIN
   input) works with what Flect already has plus F1 and F7. That is the
   earliest Deploy to Flect.
3. As F2–F6 land in Flect, the template moves to the shape above and the
   wrapper image goes away.
4. Option 1 stays off the table unless Flect drops Postgres plans for good.
