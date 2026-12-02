# Installing the client API on your BookWyrm

The client API (`/api/v1`, OAuth 2.0) lets reading-tracker apps such as
[Openreads](https://github.com/mateusz-bak/openreads) sync shelves, reading
dates, ratings and reviews with a BookWyrm account. The contract is in
[api.md](api.md).

It is not part of upstream BookWyrm (bookwyrm-social/bookwyrm#785). It is
maintained in the fork [hbasria/bookwyrm](https://github.com/hbasria/bookwyrm)
and released on top of each upstream release:

| Release | Based on | Git tag | Image |
|---|---|---|---|
| `v0.9.5-api.1` | BookWyrm `v0.9.5` | `v0.9.5-api.1` | `ghcr.io/hbasria/bookwyrm:v0.9.5-api.1` |

## What it changes

On top of the upstream release:

- `bookwyrm/views/client_api.py`, `bookwyrm/urls.py`: the API under `/api/v1`.
- `bookwyrm/settings.py`: an `OAUTH2_PROVIDER` block, `oauth2_provider`
  moved after `bookwyrm` in `INSTALLED_APPS`, and `EMAIL_TIMEOUT` (15 s by
  default) so a stalled mail server cannot hang a web request.
- `bookwyrm/templates/oauth2_provider/`: the consent page in BookWyrm's layout.
- tests and these docs.
- `deploy/flect/` and `.github/workflows/flect-images.yml`: how
  https://bookwyrm.tr runs on the Flect platform. Nothing in a standard
  Docker Compose install reads them; ignore them.

**No database migrations.** The OAuth tables come from django-oauth-toolkit,
which upstream already installs. You can switch to this release and back to
the matching upstream release at any time; your data is untouched.

## Install

Pick one. All assume the standard Docker Compose install from the upstream
repository, already on the matching upstream release (`v0.9.5`).

### A. Check out the release tag (recommended)

Upstream's `docker-compose.yml` builds the app from the source tree, so
switching the source is enough:

```bash
cd /path/to/bookwyrm
git remote add hbasria https://github.com/hbasria/bookwyrm.git
git fetch hbasria --tags
git checkout v0.9.5-api.1
docker compose build
docker compose run --rm web python manage.py migrate   # a no-op, for safety
docker compose up -d
```

Your `.env` stays as it is.

### B. Use the prebuilt image

Add a `docker-compose.override.yml` next to `docker-compose.yml`:

```yaml
services:
  web:
    image: ghcr.io/hbasria/bookwyrm:v0.9.5-api.1
    build: !reset null
  celery_worker:
    image: ghcr.io/hbasria/bookwyrm:v0.9.5-api.1
    build: !reset null
  celery_beat:
    image: ghcr.io/hbasria/bookwyrm:v0.9.5-api.1
    build: !reset null
  flower:
    image: ghcr.io/hbasria/bookwyrm:v0.9.5-api.1
    build: !reset null
```

then `docker compose pull && docker compose up -d`. The image is built from
upstream's own `Dockerfile` for `linux/amd64` and `linux/arm64`.
`!reset` needs Docker Compose 2.24 or later.

### C. Apply it as a patch

```bash
curl -L https://github.com/bookwyrm-social/bookwyrm/compare/v0.9.5...hbasria:bookwyrm:v0.9.5-api.1.patch \
  | git am
```

Then rebuild and restart as in A.

## Set it up

1. **Register each app once**, signed in as an admin, at
   `https://<your-instance>/o/applications/register/`:
   - Client type: **Public**. Grant type: **Authorization code**.
   - Redirect URIs: what the app asks for; Openreads uses `openreads://oauth`.
   - Give the app's client id to its users or build it into the app. Public
     clients have no secret.
2. **Redirect schemes:** `https` and `openreads` are allowed by default. For
   another app's custom scheme set `OAUTH2_REDIRECT_SCHEMES` in `.env`, e.g.
   `OAUTH2_REDIRECT_SCHEMES=https,openreads,myapp`.
3. **Token lifetimes** (optional): `OAUTH2_ACCESS_TOKEN_SECONDS` (default 10
   hours), `OAUTH2_REFRESH_TOKEN_SECONDS` (default 90 days).
4. **Check it:** `curl -i https://<your-instance>/api/v1/me` should answer
   `401` with `{"error": "invalid_token", …}` and a
   `WWW-Authenticate: Bearer` header.

## Caching proxies

API answers are per user. They are sent with
`Cache-Control: no-store, private` and `Vary: Authorization`, but a proxy that
ignores those headers can still replay one user's answer to another. Upstream's
nginx config caches responses for anonymous visitors (`proxy_cache`, keyed on
the URL, skipped only for a session cookie). Exclude the API and OAuth paths,
and any request with an `Authorization` header, in your nginx config:

```nginx
proxy_no_cache $cookie_sessionid $http_authorization;
proxy_cache_bypass $cookie_sessionid $http_authorization;

location /api/v1/ { proxy_cache off; proxy_pass http://web; }
location /o/      { proxy_cache off; proxy_pass http://web; }
```

Do the same for a CDN in front of the instance if it caches anything but
static files.

## Upgrading

When upstream releases a new version, a matching `<version>-api.<n>` release
follows here. Upgrade with the new tag (A), image (B) or patch (C) instead of
the upstream one, and follow upstream's release notes as usual.

For the fork's maintainers, a new upstream release `vX.Y.Z` goes into the single
`client-api` branch by merge, never by rebase:

```bash
git fetch upstream --tags
git switch client-api
git merge vX.Y.Z                 # resolve conflicts, if any, in the seven files
# run bookwyrm/tests/views/test_client_api.py
git tag -a vX.Y.Z-api.1 -m "BookWyrm vX.Y.Z + client API"
git push origin client-api vX.Y.Z-api.1
```

then build `ghcr.io/hbasria/bookwyrm:vX.Y.Z-api.1` from upstream's `Dockerfile`
and publish the release.

## Going back

Check out (or pull) the upstream release tag again and rebuild. Registered
apps and issued tokens stay in the OAuth tables, unused, and work again if you
reinstall the API. To remove them, delete the applications at
`/o/applications/`.

## Licence

BookWyrm is under the Anti-Capitalist Software License; so are these changes.
