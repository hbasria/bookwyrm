# Client API (dotlabs fork)

A small JSON API for reading-tracker apps (first client: an Openreads fork).
It lives only in this fork (`bookwyrm/views/client_api.py`); upstream BookWyrm
has no client API yet (bookwyrm-social/bookwyrm#785). To add it to your own
instance, see [client-api-install.md](client-api-install.md).

Base URL: `https://<instance>/api/v1`. Every response is JSON; errors are
`{"error": "<code>", "detail": "<text>"}` with a 4xx/5xx status.

## Authentication

OAuth 2.0 with django-oauth-toolkit, served by upstream under `/o/`.

| | |
|---|---|
| Authorize | `GET /o/authorize/` (authorization code flow, PKCE `S256` required) |
| Token | `POST /o/token/` (`authorization_code`, `refresh_token`) |
| Revoke | `POST /o/revoke_token/` |
| Scopes | `read`: everything under `GET`; `write`: everything else |
| Access token | 10 hours (`OAUTH2_ACCESS_TOKEN_SECONDS`) |
| Refresh token | 90 days, rotated on use (`OAUTH2_REFRESH_TOKEN_SECONDS`) |
| Redirect schemes | `https`, `openreads` (`OAUTH2_REDIRECT_SCHEMES`, comma-separated) |

Register a client once, signed in as an admin, at `/o/applications/register/`:
client type **public**, grant type **authorization code**, redirect URI e.g.
`openreads://oauth`. Mobile apps ship only the client id.

Send the token as `Authorization: Bearer <token>`. A token acts only on its
own user's data; other users' shelves, readings and reviews are never returned
or changed (they answer 404). Requests with a bearer token need no CSRF token.

| Status | Meaning |
|---|---|
| 401 `invalid_token` | missing, unknown or expired token |
| 403 `insufficient_scope` | the token lacks the scope (`WWW-Authenticate` names it) |
| 403 `inactive_user` | the account is deactivated |

## Objects

**Book** (an edition, plus the token user's state):

```json
{
  "id": 11, "work_id": 10,
  "title": "Kürk Mantolu Madonna", "subtitle": null,
  "authors": [{"id": 5, "name": "Sabahattin Ali"}],
  "description": "<p>…</p>",
  "isbn_13": "9789750806645", "isbn_10": null, "openlibrary_key": "OL…M",
  "pages": 160, "physical_format": "Paperback", "publishers": ["YKY"],
  "published_date": "2019-01-01T00:00:00+00:00", "languages": ["Turkish"],
  "cover": "https://bookwyrm.tr/images/covers/….jpeg",
  "remote_id": "https://bookwyrm.tr/book/11", "url": "https://bookwyrm.tr/book/11",

  "shelf": "reading",
  "shelved_date": "2026-12-01T18:00:00+00:00",
  "rating": 4.5,
  "review": { …Review… } ,
  "readthroughs": [ …Readthrough… ]
}
```

`shelf` is one of `to-read`, `reading`, `read`, `stopped-reading`, or `null`.
`rating` is the user's latest rating (from a rating or a review), `review` the
latest review with text. `readthroughs` are newest first.

**Readthrough**: `id`, `start_date`, `finish_date`, `stopped_date`, `progress`,
`progress_mode` (`PG` pages or `PCT` percent), `is_active`, `updated`.

**Review**: `id`, `name`, `content` (as written, Markdown), `content_html`,
`rating`, `content_warning`, `privacy`, `published_date`, `updated`, `url`.

Dates are ISO 8601. Dates sent without a time zone are read in the user's
time zone (as the web UI does). `privacy` is one of `public`, `unlisted`,
`followers`, `direct`; when omitted, the user's default post privacy is used.

## Endpoints

### `GET /me` (read)
The token's user: `id`, `username`, `handle`, `display_name`, `avatar`,
`default_post_privacy`, `remote_id`.

### `GET /books` (read)
Books on the user's reading-status shelves.

| Query | |
|---|---|
| `shelf` | only this shelf |
| `updated_since` | only books whose shelf entry, readthroughs or reviews changed after this time |
| `page`, `page_size` | 1-based; `page_size` 1–100, default 50 |

Answer: `{"count", "page", "page_size", "next": bool, "results": [Book…]}`.
With `updated_since`, a book that changed but is no longer shelved comes back
with `"shelf": null`.

### `GET /books/ids` (read)
`{"results": [{"id", "shelf"}…]}`: every shelved book. Use it to find books
that were unshelved on the server (the row is gone, so `updated_since` cannot
report it).

### `GET /books/{id}` (read)
One Book. A work id answers with its default edition.

### `GET /search?q=…` or `?isbn=…` (read)
`{"local": [Book catalogue data…], "remote": [{"title", "author", "year",
"cover", "remote_id", "connector"}…]}`. `remote` is present when `remote=1`
is passed or nothing was found locally. Remote results are not in the
catalogue yet: resolve them first.

### `POST /books/resolve` (write)
`{"remote_id": "…"}` → 201 with the Book, now in the catalogue.

### `PUT /books/{id}/status` (write)

```json
{"status": "read", "finish_date": "2026-11-20", "post_status": false, "privacy": "public"}
```

Moves the book to that shelf, the same way the web UI does: reading starts a
new readthrough; read and stopped close the active one with the given date.
Setting the shelf it is already on changes nothing. `start_date`,
`finish_date`, `stopped_date` are optional.

`post_status` (default **false**): when true, also posts "wants to read /
started / finished / stopped reading" as a status with `privacy`. Shelving
itself is still federated to followers as BookWyrm always does.

Answer: the Book.

### `DELETE /books/{id}/status` (write)
Takes the book off its reading-status shelf. 204, or 404 `not_shelved`.

### `PUT /books/{id}/rating` (write)
`{"rating": 4.5, "privacy": "followers"}`, 0.5–5 in steps of 0.5. In
BookWyrm a rating is always a status; `privacy: "direct"` keeps it to
yourself. Answer: the Book.

### `POST /books/{id}/reviews` (write)
`{"name", "content", "rating", "content_warning", "privacy"}`; `content`
or `name` is required, `content` is Markdown. 201 with the Review.

### `PATCH /reviews/{id}`, `DELETE /reviews/{id}` (write)
Change any of the fields above, or delete (204). Own reviews only.

### `POST /books/{id}/readthroughs` (write)
`{"start_date", "finish_date", "stopped_date", "progress", "progress_mode",
"is_active"}` → 201 with the Readthrough.

### `PATCH /readthroughs/{id}`, `DELETE /readthroughs/{id}` (write)
Change fields or delete (204). Own readthroughs only.

## Openreads mapping

| Openreads | API |
|---|---|
| `BookStatus.finished` | `read` |
| `BookStatus.inProgress` | `reading` |
| `BookStatus.forLater` | `to-read` |
| `BookStatus.unfinished` | `stopped-reading` |
| `rating` (stored ×10, 0–50) | `rating` ÷ 10, rounded to 0.5 |
| `readings[]` (start, finish) | `readthroughs` |
| `myReview` | `review.content` |
| `isbn`, `olid` | `isbn_13`/`isbn_10`, `openlibrary_key`; find with `GET /search?isbn=` |

Suggested sync: first run `GET /books` (all pages); afterwards
`GET /books?updated_since=<last sync>` plus `GET /books/ids` to catch
removals; push local changes with the write endpoints.
