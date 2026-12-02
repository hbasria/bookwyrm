#!/usr/bin/env python3
"""Walk the client API's OAuth flow by hand (authorization code + PKCE).

Uses the "OAuth test (manual)" client on bookwyrm.tr, whose redirect URI is
https://bookwyrm.tr/oauth-test/callback: that page is a 404, but the browser's
address bar then holds the code. Standard library only.

    python3 deploy/flect/oauth-check.py
    python3 deploy/flect/oauth-check.py --scope read      # see writes refused
    python3 deploy/flect/oauth-check.py --base https://other.instance --client-id ...

The token is printed only as its first characters and is not stored.
"""

import argparse
import base64
import hashlib
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "https://bookwyrm.tr"
DEFAULT_CLIENT_ID = "Dc8orW6P2u1NO81eqXvgPtrESrrrMs0Pwm7bc6Cv"
DEFAULT_REDIRECT = "https://bookwyrm.tr/oauth-test/callback"


def call(method, url, token=None, data=None, form=None):
    """an HTTP call that returns (status, parsed body)"""
    headers = {"Accept": "application/json", "User-Agent": "oauth-check/1"}
    body = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as err:
        raw, status = err.read(), err.code
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw[:200].decode(errors="replace")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--client-id", default=DEFAULT_CLIENT_ID)
    parser.add_argument("--redirect", default=DEFAULT_REDIRECT)
    parser.add_argument("--scope", default="read write")
    args = parser.parse_args()

    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    state = secrets.token_urlsafe(16)
    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": args.client_id,
            "redirect_uri": args.redirect,
            "scope": args.scope,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    print("1. Open this in a browser where you are signed in to the instance,")
    print("   and click Authorize:\n")
    print(f"   {args.base}/o/authorize/?{query}\n")
    print("2. The browser lands on a 404 page. Copy the whole address and paste it here.")
    pasted = input("\n   address> ").strip()
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(pasted).query)
    if params.get("error"):
        sys.exit(f"refused: {params['error'][0]} {params.get('error_description', [''])[0]}")
    if params.get("state", [""])[0] != state:
        sys.exit("state does not match: start again")
    code = params.get("code", [""])[0]
    if not code:
        sys.exit("no code in that address")

    status, token = call(
        "POST",
        f"{args.base}/o/token/",
        form={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": args.redirect,
            "client_id": args.client_id,
            "code_verifier": verifier,
        },
    )
    if status != 200:
        sys.exit(f"token exchange failed: {status} {token}")
    access = token["access_token"]
    print(
        f"\n3. Token: {access[:6]}… scope '{token.get('scope')}', "
        f"expires in {token.get('expires_in')} s, refresh token: "
        f"{'yes' if token.get('refresh_token') else 'no'}"
    )

    print("\n4. API calls:")
    status, me = call("GET", f"{args.base}/api/v1/me", access)
    print(f"   GET /api/v1/me            {status}  {me.get('handle') if status == 200 else me}")
    status, books = call("GET", f"{args.base}/api/v1/books?page_size=3", access)
    if status == 200:
        titles = ", ".join(b["title"] for b in books["results"])
        print(f"   GET /api/v1/books         {status}  {books['count']} shelved; first: {titles}")
    else:
        print(f"   GET /api/v1/books         {status}  {books}")
    status, body = call("GET", f"{args.base}/api/v1/me", "not-a-token")
    print(f"   GET /api/v1/me (bad token) {status}  {body}")
    if "write" not in args.scope.split():
        status, body = call(
            "PUT", f"{args.base}/api/v1/books/1/status", access, data={"status": "to-read"}
        )
        print(f"   PUT .../status (read only) {status}  {body}")

    call(
        "POST",
        f"{args.base}/o/revoke_token/",
        form={"token": access, "client_id": args.client_id},
    )
    status, _ = call("GET", f"{args.base}/api/v1/me", access)
    print(f"\n5. Token revoked; GET /api/v1/me now {status}")


if __name__ == "__main__":
    main()
