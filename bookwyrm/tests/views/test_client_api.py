"""tests for the client API (dotlabs fork)"""

from datetime import timedelta
import json
from unittest.mock import MagicMock, patch

from django.template.loader import get_template
from django.test import TestCase
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application

from bookwyrm import models
from bookwyrm.book_search import SearchResult


@patch("bookwyrm.models.activitypub_mixin.broadcast_task.apply_async")
@patch("bookwyrm.activitystreams.add_status_task.delay")
@patch("bookwyrm.activitystreams.remove_status_task.delay")
@patch("bookwyrm.activitystreams.add_book_statuses_task.delay")
@patch("bookwyrm.activitystreams.remove_book_statuses_task.delay")
@patch("bookwyrm.activitystreams.populate_stream_task.delay")
@patch("bookwyrm.suggested_users.rerank_suggestions_task.delay")
@patch("bookwyrm.suggested_users.remove_user_task.delay")
@patch("bookwyrm.lists_stream.populate_lists_task.delay")
class ClientApi(TestCase):
    """the /api/v1 endpoints"""

    @classmethod
    def setUpTestData(cls):
        with (
            patch("bookwyrm.suggested_users.rerank_suggestions_task.delay"),
            patch("bookwyrm.activitystreams.populate_stream_task.delay"),
            patch("bookwyrm.lists_stream.populate_lists_task.delay"),
        ):
            cls.user = models.User.objects.create_user(
                "mouse@local.com",
                "mouse@mouse.com",
                "mouseword",
                local=True,
                localname="mouse",
                remote_id="https://example.com/users/mouse",
            )
            cls.other = models.User.objects.create_user(
                "rat@local.com",
                "rat@rat.com",
                "ratword",
                local=True,
                localname="rat",
                remote_id="https://example.com/users/rat",
            )
        cls.work = models.Work.objects.create(title="Test Work")
        cls.book = models.Edition.objects.create(
            title="Kürk Mantolu Madonna",
            remote_id="https://example.com/book/1",
            parent_work=cls.work,
            isbn_13="9789750806645",
        )
        cls.app = Application.objects.create(
            name="Openreads",
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="openreads://oauth",
        )

    def token(self, user=None, scope="read write"):
        """a bearer token for a user"""
        return AccessToken.objects.create(
            user=user or self.user,
            application=self.app,
            token=f"tok-{scope.replace(' ', '-')}-{(user or self.user).id}-{timezone.now().timestamp()}",
            scope=scope,
            expires=timezone.now() + timedelta(hours=1),
        ).token

    def call(self, method, path, body=None, token=None, scope="read write"):
        """make an API request"""
        token = token if token is not None else self.token(scope=scope)
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
        kwargs = {}
        if body is not None:
            kwargs = {"data": json.dumps(body), "content_type": "application/json"}
        return getattr(self.client, method)(path, **kwargs, **headers)

    # ------------------------------------------------------------ auth

    def test_no_token(self, *_):
        """no token, no data"""
        result = self.call("get", "/api/v1/me", token="")
        self.assertEqual(result.status_code, 401)
        self.assertIn("Bearer", result["WWW-Authenticate"])

    def test_bad_token(self, *_):
        """an unknown token is refused"""
        result = self.call("get", "/api/v1/me", token="nope")
        self.assertEqual(result.status_code, 401)

    def test_expired_token(self, *_):
        """an expired token is refused"""
        token = AccessToken.objects.create(
            user=self.user,
            application=self.app,
            token="expired",
            scope="read write",
            expires=timezone.now() - timedelta(minutes=1),
        )
        result = self.call("get", "/api/v1/me", token=token.token)
        self.assertEqual(result.status_code, 401)

    def test_read_scope_cannot_write(self, *_):
        """a read token cannot change anything"""
        result = self.call(
            "put",
            f"/api/v1/books/{self.book.id}/status",
            {"status": "to-read"},
            scope="read",
        )
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.json()["error"], "insufficient_scope")
        self.assertFalse(models.ShelfBook.objects.filter(user=self.user).exists())

    def test_responses_are_never_cached(self, *_):
        """per-user answers, and errors, carry no-store and vary on Authorization"""
        for token in (None, ""):
            result = self.call("get", "/api/v1/me", token=token)
            self.assertIn("no-store", result["Cache-Control"])
            self.assertIn("private", result["Cache-Control"])
            self.assertIn("Authorization", result["Vary"])

    def test_method_not_allowed(self, *_):
        """only the listed methods"""
        result = self.call("post", "/api/v1/me", {})
        self.assertEqual(result.status_code, 405)

    def test_no_csrf_needed(self, *_):
        """bearer requests are not CSRF-checked"""
        self.client = self.client_class(enforce_csrf_checks=True)
        result = self.call(
            "put", f"/api/v1/books/{self.book.id}/status", {"status": "to-read"}
        )
        self.assertEqual(result.status_code, 200)

    # ------------------------------------------------------------ me, books

    def test_me(self, *_):
        """the token's user"""
        data = self.call("get", "/api/v1/me").json()
        self.assertEqual(data["username"], "mouse")
        self.assertEqual(data["id"], self.user.id)

    def test_get_book(self, *_):
        """catalogue data plus own state"""
        data = self.call("get", f"/api/v1/books/{self.book.id}").json()
        self.assertEqual(data["title"], "Kürk Mantolu Madonna")
        self.assertEqual(data["isbn_13"], "9789750806645")
        self.assertIsNone(data["shelf"])
        self.assertEqual(data["readthroughs"], [])

    def test_get_book_by_work_id(self, *_):
        """a work id answers with its default edition"""
        data = self.call("get", f"/api/v1/books/{self.work.id}").json()
        self.assertEqual(data["id"], self.book.id)

    def test_get_missing_book(self, *_):
        """404 as JSON"""
        result = self.call("get", "/api/v1/books/999999")
        self.assertEqual(result.status_code, 404)
        self.assertEqual(result.json()["error"], "not_found")

    # ------------------------------------------------------------ status

    def test_set_status_reading(self, *_):
        """shelving creates a readthrough and, by default, no status"""
        result = self.call(
            "put",
            f"/api/v1/books/{self.book.id}/status",
            {"status": "reading", "start_date": "2026-11-01"},
        )
        self.assertEqual(result.status_code, 200)
        data = result.json()
        self.assertEqual(data["shelf"], "reading")
        self.assertEqual(len(data["readthroughs"]), 1)
        self.assertTrue(data["readthroughs"][0]["start_date"].startswith("2026-11-01"))
        self.assertFalse(models.GeneratedNote.objects.exists())

    def test_set_status_moves_shelf(self, *_):
        """a book is on one reading-status shelf at a time"""
        self.call("put", f"/api/v1/books/{self.book.id}/status", {"status": "reading"})
        self.call(
            "put",
            f"/api/v1/books/{self.book.id}/status",
            {"status": "read", "finish_date": "2026-11-20"},
        )
        shelves = models.ShelfBook.objects.filter(user=self.user, book=self.book)
        self.assertEqual([s.shelf.identifier for s in shelves], ["read"])

    def test_set_status_post_status(self, *_):
        """post_status=true posts a generated note with the given privacy"""
        self.call(
            "put",
            f"/api/v1/books/{self.book.id}/status",
            {"status": "to-read", "post_status": True, "privacy": "followers"},
        )
        note = models.GeneratedNote.objects.get()
        self.assertEqual(note.privacy, "followers")
        self.assertEqual(note.mention_books.get(), self.book)

    def test_set_status_invalid(self, *_):
        """unknown status and bad dates are 400, nothing written"""
        result = self.call(
            "put", f"/api/v1/books/{self.book.id}/status", {"status": "maybe"}
        )
        self.assertEqual(result.status_code, 400)
        result = self.call(
            "put",
            f"/api/v1/books/{self.book.id}/status",
            {"status": "read", "finish_date": "not a date"},
        )
        self.assertEqual(result.status_code, 400)
        self.assertFalse(models.ShelfBook.objects.filter(user=self.user).exists())

    def test_set_status_invalid_json(self, *_):
        """a broken body is 400"""
        result = self.client.put(
            f"/api/v1/books/{self.book.id}/status",
            data="{nope",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token()}",
        )
        self.assertEqual(result.status_code, 400)
        self.assertEqual(result.json()["error"], "invalid_json")

    def test_remove_status(self, *_):
        """unshelve, then 404 when not shelved"""
        self.call("put", f"/api/v1/books/{self.book.id}/status", {"status": "to-read"})
        result = self.call("delete", f"/api/v1/books/{self.book.id}/status")
        self.assertEqual(result.status_code, 204)
        self.assertFalse(models.ShelfBook.objects.filter(user=self.user).exists())
        result = self.call("delete", f"/api/v1/books/{self.book.id}/status")
        self.assertEqual(result.status_code, 404)

    # ------------------------------------------------------------ list, ids

    def test_list_books(self, *_):
        """shelved books, filterable by shelf"""
        self.call("put", f"/api/v1/books/{self.book.id}/status", {"status": "to-read"})
        data = self.call("get", "/api/v1/books").json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["shelf"], "to-read")
        data = self.call("get", "/api/v1/books?shelf=read").json()
        self.assertEqual(data["count"], 0)
        result = self.call("get", "/api/v1/books?shelf=nope")
        self.assertEqual(result.status_code, 400)

    def test_list_books_updated_since(self, *_):
        """only what changed after the given time"""
        self.call("put", f"/api/v1/books/{self.book.id}/status", {"status": "to-read"})
        future = (timezone.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
        past = (timezone.now() - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
        self.assertEqual(
            self.call("get", f"/api/v1/books?updated_since={future}").json()["count"], 0
        )
        self.assertEqual(
            self.call("get", f"/api/v1/books?updated_since={past}").json()["count"], 1
        )

    def test_book_ids(self, *_):
        """all shelved ids, for reconciling deletions"""
        self.call("put", f"/api/v1/books/{self.book.id}/status", {"status": "read"})
        data = self.call("get", "/api/v1/books/ids").json()
        self.assertEqual(data["results"], [{"id": self.book.id, "shelf": "read"}])

    def test_other_users_books_are_invisible(self, *_):
        """another user's shelves never show"""
        self.call("put", f"/api/v1/books/{self.book.id}/status", {"status": "read"})
        other_token = self.token(user=self.other)
        data = self.call("get", "/api/v1/books", token=other_token).json()
        self.assertEqual(data["count"], 0)
        data = self.call(
            "get", f"/api/v1/books/{self.book.id}", token=other_token
        ).json()
        self.assertIsNone(data["shelf"])

    # ------------------------------------------------------------ rating, reviews

    def test_rating(self, *_):
        """a rating is a ReviewRating with the given privacy"""
        result = self.call(
            "put",
            f"/api/v1/books/{self.book.id}/rating",
            {"rating": 4.5, "privacy": "direct"},
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["rating"], 4.5)
        rating = models.ReviewRating.objects.get()
        self.assertEqual(rating.privacy, "direct")
        self.assertIsNone(result.json()["review"])

    def test_rating_invalid(self, *_):
        """0.5 to 5 in halves"""
        for bad in (0, 5.5, 3.3, "x", None):
            result = self.call(
                "put", f"/api/v1/books/{self.book.id}/rating", {"rating": bad}
            )
            self.assertEqual(result.status_code, 400, bad)
        self.assertFalse(models.ReviewRating.objects.exists())

    def test_review_lifecycle(self, *_):
        """create, edit, delete a review"""
        result = self.call(
            "post",
            f"/api/v1/books/{self.book.id}/reviews",
            {"name": "Güzel", "content": "Çok *iyi* bir kitap", "rating": 5},
        )
        self.assertEqual(result.status_code, 201)
        review_id = result.json()["id"]
        review = models.Review.objects.get(id=review_id)
        self.assertEqual(review.raw_content, "Çok *iyi* bir kitap")
        self.assertIn("<em>iyi</em>", review.content)
        self.assertEqual(review.privacy, self.user.default_post_privacy)

        book = self.call("get", f"/api/v1/books/{self.book.id}").json()
        self.assertEqual(book["review"]["id"], review_id)
        self.assertEqual(book["rating"], 5.0)

        result = self.call(
            "patch", f"/api/v1/reviews/{review_id}", {"content": "Değişti"}
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["content"], "Değişti")

        result = self.call("delete", f"/api/v1/reviews/{review_id}")
        self.assertEqual(result.status_code, 204)
        self.assertTrue(models.Review.objects.get(id=review_id).deleted)

    def test_review_needs_content(self, *_):
        """empty review is 400"""
        result = self.call("post", f"/api/v1/books/{self.book.id}/reviews", {})
        self.assertEqual(result.status_code, 400)

    def test_cannot_touch_others_review(self, *_):
        """another user's review is 404"""
        review = models.Review.objects.create(
            user=self.other, book=self.book, name="theirs", content="x"
        )
        for method in ("patch", "delete"):
            result = self.call(method, f"/api/v1/reviews/{review.id}", {"content": "y"})
            self.assertEqual(result.status_code, 404)
        review.refresh_from_db()
        self.assertEqual(review.content, "x")
        self.assertFalse(review.deleted)

    # ------------------------------------------------------------ readthroughs

    def test_readthrough_lifecycle(self, *_):
        """create, edit, delete reading dates"""
        result = self.call(
            "post",
            f"/api/v1/books/{self.book.id}/readthroughs",
            {
                "start_date": "2026-01-01",
                "finish_date": "2026-01-10",
                "is_active": False,
            },
        )
        self.assertEqual(result.status_code, 201)
        readthrough_id = result.json()["id"]
        result = self.call(
            "patch",
            f"/api/v1/readthroughs/{readthrough_id}",
            {"progress": 120, "progress_mode": "PG"},
        )
        self.assertEqual(result.json()["progress"], 120)
        result = self.call(
            "patch", f"/api/v1/readthroughs/{readthrough_id}", {"progress_mode": "X"}
        )
        self.assertEqual(result.status_code, 400)
        result = self.call("delete", f"/api/v1/readthroughs/{readthrough_id}")
        self.assertEqual(result.status_code, 204)
        self.assertFalse(models.ReadThrough.objects.filter(id=readthrough_id).exists())

    def test_cannot_touch_others_readthrough(self, *_):
        """another user's readthrough is 404"""
        readthrough = models.ReadThrough.objects.create(user=self.other, book=self.book)
        result = self.call("delete", f"/api/v1/readthroughs/{readthrough.id}")
        self.assertEqual(result.status_code, 404)
        self.assertTrue(models.ReadThrough.objects.filter(id=readthrough.id).exists())

    # ------------------------------------------------------------ search, resolve

    def test_search_local(self, *_):
        """local results; remote only when asked or nothing found"""
        with (
            patch("bookwyrm.views.client_api.local_search", return_value=[self.book]),
            patch("bookwyrm.views.client_api.connector_manager.search") as remote,
        ):
            data = self.call("get", "/api/v1/search?q=madonna").json()
        self.assertEqual(data["local"][0]["id"], self.book.id)
        self.assertNotIn("remote", data)
        remote.assert_not_called()

    def test_search_remote(self, *_):
        """remote results carry a remote_id to resolve"""
        connector = MagicMock(identifier="openlibrary.org")
        found = SearchResult(
            title="Kuyucaklı Yusuf",
            key="https://openlibrary.org/works/OL1W",
            connector=connector,
            author="Sabahattin Ali",
        )
        with (
            patch("bookwyrm.views.client_api.local_search", return_value=[]),
            patch(
                "bookwyrm.views.client_api.connector_manager.search",
                return_value=[{"connector": connector, "results": [found]}],
            ),
        ):
            data = self.call("get", "/api/v1/search?q=kuyucakli").json()
        self.assertEqual(data["remote"][0]["remote_id"], found.key)
        self.assertEqual(data["remote"][0]["connector"], "openlibrary.org")

    def test_search_needs_query(self, *_):
        """q or isbn"""
        self.assertEqual(self.call("get", "/api/v1/search").status_code, 400)

    def test_resolve(self, *_):
        """a remote book lands in the catalogue"""
        connector = MagicMock()
        connector.get_or_create_book.return_value = self.book
        with patch(
            "bookwyrm.views.client_api.connector_manager.get_or_create_connector",
            return_value=connector,
        ):
            result = self.call(
                "post",
                "/api/v1/books/resolve",
                {"remote_id": "https://openlibrary.org/works/OL1W"},
            )
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.json()["id"], self.book.id)

    def test_resolve_needs_remote_id(self, *_):
        """400 without remote_id"""
        result = self.call("post", "/api/v1/books/resolve", {})
        self.assertEqual(result.status_code, 400)

    # ------------------------------------------------------------ consent page

    def test_oauth_templates_come_from_bookwyrm(self, *_):
        """bookwyrm's templates override django-oauth-toolkit's CDN-styled ones"""
        for name in ("oauth2_provider/base.html", "oauth2_provider/authorize.html"):
            origin = get_template(name).origin.name
            self.assertIn("bookwyrm/templates/oauth2_provider", origin, name)
        base = get_template("oauth2_provider/base.html").template.source
        self.assertIn("{% extends 'layout.html' %}", base)
        self.assertNotIn("bootstrapcdn", base)
