"""Feedlync API and Azure AD B2C settings.

The client id, scope, and B2C policy are the public FeedLync SPA registration
(abagrilink / b2c_1_feedlyncsignupsignin). Login values come from the environment
and are never written into this module.
"""

from __future__ import annotations

import os

FEEDLYNC_API_BASE = os.getenv(
    "FEEDLYNC_API_BASE", "https://api-eu.feedlync.com/api/v1"
).strip().rstrip("/")
FEEDLYNC_TOKEN_URL = os.getenv(
    "FEEDLYNC_TOKEN_URL",
    "https://abagrilink.b2clogin.com/abagrilink.onmicrosoft.com/"
    "b2c_1_feedlyncsignupsignin/oauth2/v2.0/token",
).strip()
FEEDLYNC_AUTHORIZE_URL = os.getenv(
    "FEEDLYNC_AUTHORIZE_URL",
    "https://abagrilink.b2clogin.com/abagrilink.onmicrosoft.com/"
    "b2c_1_feedlyncsignupsignin/oauth2/v2.0/authorize",
).strip()
FEEDLYNC_CLIENT_ID = os.getenv(
    "FEEDLYNC_CLIENT_ID", "6874a800-aff4-4f4d-99d1-1ff47241fe7f"
).strip()
FEEDLYNC_TOKEN_SCOPE = os.getenv(
    "FEEDLYNC_TOKEN_SCOPE",
    "https://ABAgriLink.onmicrosoft.com/dairyapidev/admin "
    "https://ABAgriLink.onmicrosoft.com/dairyapidev/write "
    "openid profile offline_access",
).strip()
FEEDLYNC_SPA_REDIRECT_URI = os.getenv(
    "FEEDLYNC_SPA_REDIRECT_URI",
    "https://app.feedlync.com/redirect.html",
).strip()
FEEDLYNC_USERNAME = os.getenv("FEEDLYNC_USERNAME", "").strip()
FEEDLYNC_PASSWORD = os.getenv("FEEDLYNC_PASSWORD", "")
# Optional fallback when /farms/summary has several farms and none is named Thomasson.
FEEDLYNC_FARM_ID = os.getenv("FEEDLYNC_FARM_ID", "").strip()
FEEDLYNC_REFRESH_TOKEN = os.getenv("FEEDLYNC_REFRESH_TOKEN", "").strip()
