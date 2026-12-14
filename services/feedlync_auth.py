"""Unattended Feedlync login via the Azure AD B2C sign-in policy.

FeedLync's B2C tenant exposes an interactive policy (ROPC is not enabled).
With no MFA, the same HTTP steps the browser uses return a refresh token:

  1. GET the authorize page for a CSRF token, transaction id, and cookies.
  2. POST the stored username and password to SelfAsserted.
  3. GET the confirmed endpoint and read the authorization code from the redirect.
  4. Exchange that code, with the PKCE verifier, for a refresh token.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
import re
import secrets
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy.orm import Session

from services.database import FeedlyncAuth
from services.feedlync_config import (
    FEEDLYNC_AUTHORIZE_URL,
    FEEDLYNC_CLIENT_ID,
    FEEDLYNC_PASSWORD,
    FEEDLYNC_REFRESH_TOKEN,
    FEEDLYNC_SPA_REDIRECT_URI,
    FEEDLYNC_TOKEN_SCOPE,
    FEEDLYNC_TOKEN_URL,
    FEEDLYNC_USERNAME,
)

_SETTINGS_START_RE = re.compile(r"var SETTINGS\s*=\s*\{")
_SINGLETON_ID = 1


class FeedlyncAuthError(Exception):
    """Feedlync rejected the login or the stored refresh token."""


def public_error(message: object) -> str:
    """Drop login values if a remote error echoes them."""
    text = str(message or "Feedlync request failed.").strip() or "Feedlync request failed."
    for secret in (
        os.environ.get("FEEDLYNC_PASSWORD") or "",
        os.environ.get("FEEDLYNC_USERNAME") or "",
        FEEDLYNC_PASSWORD,
        FEEDLYNC_USERNAME,
    ):
        if secret and len(secret) >= 4 and secret in text:
            text = text.replace(secret, "[redacted]")
    return text[:400]


def auto_login_enabled() -> bool:
    return bool(FEEDLYNC_USERNAME and FEEDLYNC_PASSWORD)


def generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _settings_field(html: str, field: str) -> str | None:
    match = re.search(rf'"{field}"\s*:\s*"((?:[^"\\]|\\.)*)"', html)
    return match.group(1) if match else None


def _policy_from_url(url: str) -> str:
    parts = urlparse(url).path.strip("/").split("/")
    for part in parts:
        if part.lower().startswith("b2c_1"):
            return part
    raise FeedlyncAuthError("Could not determine the Feedlync B2C policy name.")


def _base_from_url(url: str) -> str:
    parsed = urlparse(url)
    parts = parsed.path.strip("/").split("/")
    return f"{parsed.scheme}://{parsed.netloc}/{parts[0]}/{parts[1]}"


def _extract_code(location: str) -> str | None:
    if not location:
        return None
    parsed = urlparse(location)
    for source in (parsed.query, parsed.fragment):
        if not source:
            continue
        values = parse_qs(source).get("code")
        if values:
            return values[0]
    return None


def get_stored_refresh_token(db: Session) -> str | None:
    row = db.get(FeedlyncAuth, _SINGLETON_ID)
    if row is None or not (row.refresh_token or "").strip():
        return None
    return row.refresh_token.strip()


def resolve_refresh_token(db: Session) -> str:
    token = get_stored_refresh_token(db)
    if token:
        return token
    if FEEDLYNC_REFRESH_TOKEN:
        return FEEDLYNC_REFRESH_TOKEN
    raise FeedlyncAuthError(
        "Feedlync is not connected. Set the Feedlync login on the server and import again."
    )


def save_refresh_token(db: Session, refresh_token: str) -> None:
    token = (refresh_token or "").strip()
    if not token:
        raise FeedlyncAuthError("Feedlync did not return a refresh token.")
    now = dt.datetime.now(dt.timezone.utc)
    row = db.get(FeedlyncAuth, _SINGLETON_ID)
    if row is None:
        db.add(
            FeedlyncAuth(
                id=_SINGLETON_ID,
                refresh_token=token,
                connected_at=now,
                updated_at=now,
            )
        )
    else:
        row.refresh_token = token
        row.updated_at = now
    db.commit()


def fetch_refresh_token_via_login(client: httpx.Client | None = None) -> str:
    """Log in with the stored account and return a refresh token."""
    if not auto_login_enabled():
        raise FeedlyncAuthError(
            "Feedlync login is not configured. Set FEEDLYNC_USERNAME and FEEDLYNC_PASSWORD on the server."
        )

    verifier, challenge = generate_pkce_pair()
    policy = _policy_from_url(FEEDLYNC_AUTHORIZE_URL)
    base = _base_from_url(FEEDLYNC_AUTHORIZE_URL)
    authorize_params = {
        "client_id": FEEDLYNC_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": FEEDLYNC_SPA_REDIRECT_URI,
        "scope": FEEDLYNC_TOKEN_SCOPE,
        "response_mode": "query",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }

    owns_client = client is None
    http = client or httpx.Client(timeout=60.0, follow_redirects=False)
    try:
        page = http.get(FEEDLYNC_AUTHORIZE_URL, params=authorize_params)
        if page.status_code >= 400:
            raise FeedlyncAuthError(f"Feedlync authorize request failed ({page.status_code}).")
        if not _SETTINGS_START_RE.search(page.text):
            raise FeedlyncAuthError(
                "Feedlync sign-in page format changed. The import cannot log in until that flow is updated."
            )
        csrf = _settings_field(page.text, "csrf")
        trans_id = _settings_field(page.text, "transId")
        api = _settings_field(page.text, "api") or "CombinedSigninAndSignup"
        if not csrf or not trans_id:
            raise FeedlyncAuthError("Feedlync sign-in tokens were missing from the login page.")

        self_asserted = http.post(
            f"{base}/SelfAsserted",
            params={"tx": trans_id, "p": policy},
            data={
                "request_type": "RESPONSE",
                "email": FEEDLYNC_USERNAME,
                "password": FEEDLYNC_PASSWORD,
            },
            headers={
                "X-CSRF-TOKEN": csrf,
                "X-Requested-With": "XMLHttpRequest",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        if self_asserted.status_code >= 400:
            raise FeedlyncAuthError(
                f"Feedlync credential submission failed ({self_asserted.status_code})."
            )
        try:
            payload = self_asserted.json()
        except ValueError:
            payload = {}
        if str(payload.get("status")) not in ("200", "None", ""):
            message = payload.get("message") or "Feedlync rejected the login."
            raise FeedlyncAuthError(public_error(message))

        confirmed = http.get(
            f"{base}/api/{api}/confirmed",
            params={
                "rememberMe": "false",
                "csrf_token": csrf,
                "tx": trans_id,
                "p": policy,
            },
        )
        code = _extract_code(confirmed.headers.get("location", ""))
        if not code:
            raise FeedlyncAuthError(
                "Feedlync sign-in did not return an authorization code "
                f"(status {confirmed.status_code})."
            )

        token_resp = http.post(
            FEEDLYNC_TOKEN_URL,
            data={
                "client_id": FEEDLYNC_CLIENT_ID,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": FEEDLYNC_SPA_REDIRECT_URI,
                "code_verifier": verifier,
                "scope": FEEDLYNC_TOKEN_SCOPE,
                "client_info": "1",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if token_resp.status_code >= 400:
            raise FeedlyncAuthError(f"Feedlync token exchange failed ({token_resp.status_code}).")
        refresh_token = token_resp.json().get("refresh_token")
        if not refresh_token:
            raise FeedlyncAuthError("Feedlync login did not return a refresh token.")
        return str(refresh_token)
    finally:
        if owns_client:
            http.close()


def login_and_store(db: Session, client: httpx.Client | None = None) -> str:
    refresh_token = fetch_refresh_token_via_login(client)
    save_refresh_token(db, refresh_token)
    return refresh_token
