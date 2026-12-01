"""A small JSON API for reading-tracker clients (dotlabs fork, not upstream).

Clients authenticate with OAuth2 bearer tokens issued by django-oauth-toolkit
(already installed upstream, served under /o/). GET endpoints need the "read"
scope, everything else "write". A token only ever acts on its own user's data.

See docs/api.md for the contract.
"""

from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
from typing import Any, Callable, Optional

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils.cache import patch_vary_headers
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider.oauth2_backends import get_oauthlib_core

from bookwyrm import models
from bookwyrm.book_search import search as local_search
from bookwyrm.connectors import connector_manager
from bookwyrm.connectors.abstract_connector import ConnectorException
from bookwyrm.views.helpers import handle_reading_status, load_date_in_user_tz_as_utc
from bookwyrm.views.reading import update_readthrough_on_shelve
from bookwyrm.views.search import isbn_check_and_format
from bookwyrm.views.status import to_markdown

PRIVACY_LEVELS = ("public", "unlisted", "followers", "direct")
STATUS_IDENTIFIERS = models.Shelf.READ_STATUS_IDENTIFIERS
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100


class ApiError(Exception):
    """an error answered as JSON"""

    def __init__(self, status: int, error: str, detail: str = ""):
        super().__init__(detail or error)
        self.status = status
        self.error = error
        self.detail = detail


def _error(status: int, error: str, detail: str = "", **headers) -> JsonResponse:
    body: dict[str, str] = {"error": error}
    if detail:
        body["detail"] = detail
    response = JsonResponse(body, status=status)
    for key, value in headers.items():
        response[key.replace("_", "-")] = value
    return response


def api_view(methods: dict[str, tuple[str, Callable[..., Any]]]):
    """Route methods to handlers, each with the OAuth scope it needs.

    `methods` maps an HTTP method to (scope, handler). The handler gets the
    request (with request.user set to the token's user) and the URL kwargs,
    and returns something JSON-serialisable, or a (status, body) tuple.
    """

    @csrf_exempt
    def view(request: HttpRequest, **kwargs):
        response = dispatch(request, **kwargs)
        # per-user data: no shared cache (nginx, CDN) may keep or replay it
        response["Cache-Control"] = "no-store, private"
        patch_vary_headers(response, ["Authorization"])
        return response

    def dispatch(request: HttpRequest, **kwargs):
        route = methods.get(request.method or "")
        if not route:
            response = _error(405, "method_not_allowed")
            response["Allow"] = ", ".join(methods)
            return response
        scope, handler = route

        valid, oauth_request = get_oauthlib_core().verify_request(
            request, scopes=[scope]
        )
        if not valid:
            oauth_error = getattr(oauth_request, "oauth2_error", None) or {}
            if oauth_error.get("error") == "insufficient_scope":
                return _error(
                    403,
                    "insufficient_scope",
                    f"this endpoint needs the '{scope}' scope",
                    WWW_Authenticate=f'Bearer error="insufficient_scope", scope="{scope}"',
                )
            return _error(
                401,
                "invalid_token",
                "a valid OAuth2 bearer token is required",
                WWW_Authenticate='Bearer realm="bookwyrm"',
            )
        user = oauth_request.user
        if not user.is_active or not user.local:
            return _error(403, "inactive_user")
        request.user = user

        try:
            result = handler(request, **kwargs)
        except ApiError as err:
            return _error(err.status, err.error, err.detail)
        status = 200
        if isinstance(result, tuple):
            status, result = result
        if result is None:
            return HttpResponse(status=204)
        return JsonResponse(result, status=status, safe=False)

    return view


# ---------------------------------------------------------------- helpers


def _body(request: HttpRequest) -> dict[str, Any]:
    if not request.body:
        return {}
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError) as err:
        raise ApiError(400, "invalid_json", str(err)) from err
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "the body must be a JSON object")
    return data


def _privacy(user: models.User, value: Optional[str]) -> str:
    if value in (None, ""):
        return user.default_post_privacy
    if value not in PRIVACY_LEVELS:
        raise ApiError(400, "invalid_privacy", f"one of {', '.join(PRIVACY_LEVELS)}")
    return value


def _rating(value: Any, required: bool) -> Optional[Decimal]:
    if value in (None, ""):
        if required:
            raise ApiError(400, "invalid_rating", "rating is required")
        return None
    try:
        rating = Decimal(str(value))
    except InvalidOperation as err:
        raise ApiError(400, "invalid_rating", "a number from 0.5 to 5") from err
    if rating < Decimal("0.5") or rating > 5 or (rating * 2) % 1 != 0:
        raise ApiError(400, "invalid_rating", "0.5 to 5 in steps of 0.5")
    return rating


def _date(user: models.User, value: Any, field: str) -> Optional[datetime]:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ApiError(400, "invalid_date", f"{field}: an ISO 8601 date string")
    try:
        return load_date_in_user_tz_as_utc(value, user)
    except (ValueError, OverflowError) as err:
        raise ApiError(400, "invalid_date", f"{field}: {err}") from err


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _absolute(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    return url if url.startswith("http") else f"{settings.BASE_URL}{url}"


def _int(value: Any, name: str, default: int) -> int:
    if value in (None, ""):
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as err:
        raise ApiError(400, "invalid_parameter", f"{name} must be an integer") from err


def _edition(user: models.User, book_id: int) -> models.Edition:
    """an edition the user may see, with their shelves and active readthroughs"""
    book = (
        models.Edition.viewer_aware_objects(user)
        .filter(id=book_id)
        .select_related("parent_work")
        .prefetch_related("authors")
        .first()
    )
    if not book:
        # a work id is fine too: answer with its default edition
        work = models.Work.objects.filter(id=book_id).first()
        edition = work.default_edition if work else None
        if not edition:
            raise ApiError(404, "not_found", "no such book")
        return _edition(user, edition.id)
    return book


def _own(model, user: models.User, object_id: int):
    obj = model.objects.filter(id=object_id, user=user).first()
    if obj is None or getattr(obj, "deleted", False):
        raise ApiError(404, "not_found")
    return obj


# ---------------------------------------------------------------- serialisers


def serialize_user(user: models.User) -> dict[str, Any]:
    """the token's user"""
    return {
        "id": user.id,
        "username": user.localname,
        "handle": user.username,
        "display_name": user.display_name,
        "avatar": _absolute(user.avatar.url) if user.avatar else None,
        "default_post_privacy": user.default_post_privacy,
        "remote_id": user.remote_id,
    }


def serialize_edition(book: models.Edition) -> dict[str, Any]:
    """catalogue data of an edition, the same for every user"""
    return {
        "id": book.id,
        "work_id": book.parent_work_id,
        "title": book.title,
        "subtitle": book.subtitle,
        "authors": [{"id": a.id, "name": a.name} for a in book.authors.all()],
        "description": book.description,
        "isbn_13": book.isbn_13,
        "isbn_10": book.isbn_10,
        "openlibrary_key": book.openlibrary_key,
        "pages": book.pages,
        "physical_format": book.physical_format,
        "publishers": book.publishers,
        "published_date": _iso(book.published_date),
        "languages": book.languages,
        "cover": _absolute(book.cover.url) if book.cover else None,
        "remote_id": book.remote_id,
        "url": _absolute(book.local_path),
    }


def serialize_readthrough(readthrough: models.ReadThrough) -> dict[str, Any]:
    """one reading of a book"""
    return {
        "id": readthrough.id,
        "start_date": _iso(readthrough.start_date),
        "finish_date": _iso(readthrough.finish_date),
        "stopped_date": _iso(readthrough.stopped_date),
        "progress": readthrough.progress,
        "progress_mode": readthrough.progress_mode,
        "is_active": readthrough.is_active,
        "updated": _iso(readthrough.updated_date),
    }


def serialize_review(review: models.Review) -> dict[str, Any]:
    """a review with text (not a bare rating)"""
    return {
        "id": review.id,
        "name": review.name,
        "content": review.raw_content or review.content,
        "content_html": review.content,
        "rating": float(review.rating) if review.rating else None,
        "content_warning": review.content_warning,
        "privacy": review.privacy,
        "published_date": _iso(review.published_date),
        "updated": _iso(review.updated_date),
        "url": _absolute(review.local_path),
    }


def _user_state(user: models.User, books: list[models.Edition]) -> dict[int, dict]:
    """shelf, rating, review and readthroughs per edition, in a few queries"""
    ids = [b.id for b in books]
    state: dict[int, dict] = {
        i: {
            "shelf": None,
            "shelved_date": None,
            "rating": None,
            "review": None,
            "readthroughs": [],
        }
        for i in ids
    }
    for shelf_book in models.ShelfBook.objects.filter(
        user=user, book_id__in=ids, shelf__identifier__in=STATUS_IDENTIFIERS
    ).select_related("shelf"):
        state[shelf_book.book_id]["shelf"] = shelf_book.shelf.identifier
        state[shelf_book.book_id]["shelved_date"] = _iso(shelf_book.shelved_date)
    for readthrough in models.ReadThrough.objects.filter(
        user=user, book_id__in=ids
    ).order_by("-created_date"):
        state[readthrough.book_id]["readthroughs"].append(
            serialize_readthrough(readthrough)
        )
    reviews = models.Review.objects.filter(
        user=user, book_id__in=ids, deleted=False
    ).order_by("-published_date")
    for review in reviews:
        entry = state[review.book_id]
        if entry["rating"] is None and review.rating:
            entry["rating"] = float(review.rating)
        is_bare_rating = hasattr(review, "reviewrating")
        if entry["review"] is None and not is_bare_rating:
            entry["review"] = serialize_review(review)
    return state


def serialize_books(user: models.User, books: list[models.Edition]) -> list[dict]:
    """catalogue data plus the user's own state, for a page of books"""
    state = _user_state(user, books)
    return [{**serialize_edition(b), **state[b.id]} for b in books]


# ---------------------------------------------------------------- handlers


def me(request):
    """GET /api/v1/me"""
    return serialize_user(request.user)


def list_books(request):
    """GET /api/v1/books?shelf=&updated_since=&page=&page_size="""
    user = request.user
    shelf = request.GET.get("shelf")
    if shelf and shelf not in STATUS_IDENTIFIERS:
        raise ApiError(400, "invalid_shelf", f"one of {', '.join(STATUS_IDENTIFIERS)}")
    shelves = [shelf] if shelf else list(STATUS_IDENTIFIERS)
    shelved_ids = set(
        models.ShelfBook.objects.filter(
            user=user, shelf__identifier__in=shelves
        ).values_list("book_id", flat=True)
    )

    since_raw = request.GET.get("updated_since")
    if since_raw:
        since = _date(user, since_raw, "updated_since")
        changed = set(
            models.ShelfBook.objects.filter(
                user=user, shelf__identifier__in=shelves, updated_date__gt=since
            ).values_list("book_id", flat=True)
        )
        if not shelf:
            # readings and reviews change without a shelf move
            changed |= set(
                models.ReadThrough.objects.filter(
                    user=user, updated_date__gt=since
                ).values_list("book_id", flat=True)
            )
            changed |= set(
                models.Review.objects.filter(
                    user=user, updated_date__gt=since
                ).values_list("book_id", flat=True)
            )
        ids = changed
    else:
        ids = shelved_ids

    page = max(_int(request.GET.get("page"), "page", 1), 1)
    page_size = min(
        max(_int(request.GET.get("page_size"), "page_size", DEFAULT_PAGE_SIZE), 1),
        MAX_PAGE_SIZE,
    )
    ordered = sorted(ids)
    chunk = ordered[(page - 1) * page_size : page * page_size]
    books = list(
        models.Edition.objects.filter(id__in=chunk)
        .select_related("parent_work")
        .prefetch_related("authors")
        .order_by("id")
    )
    return {
        "count": len(ordered),
        "page": page,
        "page_size": page_size,
        "next": page * page_size < len(ordered),
        "results": serialize_books(user, books),
    }


def shelved_ids(request):
    """GET /api/v1/books/ids: every shelved book id, for reconciling deletions"""
    rows = models.ShelfBook.objects.filter(
        user=request.user, shelf__identifier__in=STATUS_IDENTIFIERS
    ).values_list("book_id", "shelf__identifier")
    return {"results": [{"id": book_id, "shelf": shelf} for book_id, shelf in rows]}


def get_book(request, book_id):
    """GET /api/v1/books/<id>"""
    book = _edition(request.user, book_id)
    return serialize_books(request.user, [book])[0]


def search(request):
    """GET /api/v1/search?q=|isbn=&remote=1"""
    query = (request.GET.get("isbn") or request.GET.get("q") or "").strip()
    if not query:
        raise ApiError(400, "missing_query", "give q or isbn")
    query = isbn_check_and_format(query)
    blocked = set(request.user.blocked_books.values_list("id", flat=True))
    local = [
        b
        for b in local_search(query, min_confidence=0.1)[:20]
        if b.parent_work_id not in blocked
    ]
    result: dict[str, Any] = {"local": [serialize_edition(b) for b in local]}
    if request.GET.get("remote") in ("1", "true") or not local:
        remote = []
        for con in connector_manager.search(query, min_confidence=0.1):
            for item in con["results"][:10]:
                remote.append(
                    {
                        "title": item.title,
                        "author": item.author,
                        "year": item.year,
                        "cover": item.cover,
                        "remote_id": item.key,
                        "connector": getattr(con["connector"], "identifier", None),
                    }
                )
        result["remote"] = remote
    return result


def resolve(request):
    """POST /api/v1/books/resolve {remote_id}: bring a remote book into the catalogue"""
    remote_id = _body(request).get("remote_id")
    if not remote_id or not isinstance(remote_id, str):
        raise ApiError(400, "missing_remote_id")
    try:
        connector = connector_manager.get_or_create_connector(remote_id)
        book = connector.get_or_create_book(remote_id)
    except (ConnectorException, ValueError) as err:
        raise ApiError(502, "remote_failed", str(err)) from err
    if not book:
        raise ApiError(404, "not_found", "the remote did not return a book")
    edition = _edition(request.user, book.id)
    return 201, serialize_books(request.user, [edition])[0]


@transaction.atomic
def set_status(request, book_id):
    """PUT /api/v1/books/<id>/status

    {status, post_status=false, privacy, start_date, finish_date, stopped_date}
    """
    user = request.user
    data = _body(request)
    identifier = data.get("status")
    if identifier not in STATUS_IDENTIFIERS:
        raise ApiError(400, "invalid_status", f"one of {', '.join(STATUS_IDENTIFIERS)}")
    privacy = _privacy(user, data.get("privacy"))
    dates = {}
    for field in ("start_date", "finish_date", "stopped_date"):
        _date(user, data.get(field), field)  # validate before writing anything
        dates[field] = data.get(field) or None

    book = _edition(user, book_id)
    desired_shelf = user.shelf_set.get(identifier=identifier)
    cache.delete_many(
        [
            f"active_shelf-{user.id}-{ed}"
            for ed in book.parent_work.editions.values_list("id", flat=True)
        ]
    )
    current = next(
        (s for s in book.current_shelves if s.shelf.identifier in STATUS_IDENTIFIERS),
        None,
    )
    if current is not None and current.shelf.identifier == identifier:
        return get_book(request, book.id)
    if current is not None:
        current.delete()
    models.ShelfBook.objects.create(book=book, shelf=desired_shelf, user=user)
    update_readthrough_on_shelve(user, book, identifier, **dates)
    if data.get("post_status") is True:
        handle_reading_status(user, desired_shelf, book, privacy)
    return get_book(request, book.id)


def remove_status(request, book_id):
    """DELETE /api/v1/books/<id>/status"""
    book = _edition(request.user, book_id)
    deleted = 0
    for shelf_book in models.ShelfBook.objects.filter(
        user=request.user, book=book, shelf__identifier__in=STATUS_IDENTIFIERS
    ):
        shelf_book.delete()
        deleted += 1
    if not deleted:
        raise ApiError(404, "not_shelved")
    return None


def set_rating(request, book_id):
    """PUT /api/v1/books/<id>/rating {rating, privacy}

    In BookWyrm a rating is always a status; privacy decides who sees it.
    """
    user = request.user
    data = _body(request)
    rating = _rating(data.get("rating"), required=True)
    privacy = _privacy(user, data.get("privacy"))
    book = _edition(user, book_id)
    models.ReviewRating.objects.create(
        user=user, book=book, rating=rating, privacy=privacy
    )
    return get_book(request, book.id)


def _apply_review_fields(review: models.Review, user: models.User, data: dict):
    if "name" in data:
        review.name = (data.get("name") or "").strip()[:255]
    if "content" in data:
        content = data.get("content") or ""
        if not isinstance(content, str):
            raise ApiError(400, "invalid_content")
        review.raw_content = content
        review.content = to_markdown(content) if content else ""
    if "rating" in data:
        review.rating = _rating(data.get("rating"), required=False)
    if "content_warning" in data:
        review.content_warning = data.get("content_warning") or None
    review.sensitive = review.content_warning not in (None, "")
    if "privacy" in data:
        review.privacy = _privacy(user, data.get("privacy"))


def create_review(request, book_id):
    """POST /api/v1/books/<id>/reviews {name, content, rating, content_warning, privacy}"""
    user = request.user
    data = _body(request)
    if not data.get("content") and not data.get("name"):
        raise ApiError(400, "missing_content", "give content or name")
    book = _edition(user, book_id)
    review = models.Review(user=user, book=book, privacy=_privacy(user, None))
    _apply_review_fields(review, user, data)
    review.save()
    return 201, serialize_review(review)


def update_review(request, review_id):
    """PATCH /api/v1/reviews/<id>"""
    review = _own(models.Review, request.user, review_id)
    if hasattr(review, "reviewrating"):
        raise ApiError(404, "not_found")
    _apply_review_fields(review, request.user, _body(request))
    review.save()
    return serialize_review(review)


def delete_review(request, review_id):
    """DELETE /api/v1/reviews/<id>"""
    review = _own(models.Review, request.user, review_id)
    review.delete()
    return None


def _apply_readthrough_fields(readthrough, user, data):
    for field in ("start_date", "finish_date", "stopped_date"):
        if field in data:
            setattr(readthrough, field, _date(user, data.get(field), field))
    if "progress" in data:
        progress = data.get("progress")
        readthrough.progress = (
            None if progress in (None, "") else _int(progress, "progress", 0)
        )
    if "progress_mode" in data:
        if data.get("progress_mode") not in ("PG", "PCT"):
            raise ApiError(400, "invalid_progress_mode", "PG or PCT")
        readthrough.progress_mode = data.get("progress_mode")
    if "is_active" in data:
        readthrough.is_active = bool(data.get("is_active"))


def create_readthrough(request, book_id):
    """POST /api/v1/books/<id>/readthroughs"""
    user = request.user
    book = _edition(user, book_id)
    readthrough = models.ReadThrough(user=user, book=book)
    _apply_readthrough_fields(readthrough, user, _body(request))
    readthrough.save()
    return 201, serialize_readthrough(readthrough)


def update_readthrough(request, readthrough_id):
    """PATCH /api/v1/readthroughs/<id>"""
    readthrough = _own(models.ReadThrough, request.user, readthrough_id)
    _apply_readthrough_fields(readthrough, request.user, _body(request))
    readthrough.save()
    return serialize_readthrough(readthrough)


def delete_readthrough(request, readthrough_id):
    """DELETE /api/v1/readthroughs/<id>"""
    readthrough = _own(models.ReadThrough, request.user, readthrough_id)
    readthrough.delete()
    return None


# ---------------------------------------------------------------- views

me_view = api_view({"GET": ("read", me)})
books_view = api_view({"GET": ("read", list_books)})
book_ids_view = api_view({"GET": ("read", shelved_ids)})
book_view = api_view({"GET": ("read", get_book)})
search_view = api_view({"GET": ("read", search)})
resolve_view = api_view({"POST": ("write", resolve)})
status_view = api_view(
    {"PUT": ("write", set_status), "DELETE": ("write", remove_status)}
)
rating_view = api_view({"PUT": ("write", set_rating)})
book_reviews_view = api_view({"POST": ("write", create_review)})
review_view = api_view(
    {"PATCH": ("write", update_review), "DELETE": ("write", delete_review)}
)
book_readthroughs_view = api_view({"POST": ("write", create_readthrough)})
readthrough_view = api_view(
    {"PATCH": ("write", update_readthrough), "DELETE": ("write", delete_readthrough)}
)
