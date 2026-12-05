"""Supabase account verification and workspace access checks."""

import os
from dataclasses import dataclass
from uuid import UUID

import httpx
from fastapi import HTTPException, Request

from .db import PUBLIC_DEMO, engine

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
AUTH_ENV = ("NOVACART_SUPABASE_URL", "NOVACART_SUPABASE_PUBLISHABLE_KEY", "NOVACART_PUBLISHER_IDS")


@dataclass(frozen=True)
class AuthConfig:
    url: str
    publishable_key: str
    publishers: frozenset[UUID]


def auth_required():
    return bool(os.getenv("RENDER") or engine.dialect.name == "postgresql" or any(os.getenv(key) for key in AUTH_ENV))


def auth_config():
    url, key, ids = (os.getenv(name, "").strip() for name in AUTH_ENV)
    try:
        parsed = httpx.URL(url)
        if (parsed.scheme != "https" or not parsed.host or parsed.username or parsed.password
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
                or not key.startswith("sb_publishable_") or key == "sb_publishable_"):
            raise ValueError
        return AuthConfig(url.rstrip("/"), key, frozenset(UUID(value.strip()) for value in ids.split(",")))
    except (ValueError, httpx.InvalidURL) as exc:
        raise HTTPException(503, "Private workspace authentication is not configured.") from exc


def local_request(request):
    return (not auth_required() and request.client and request.client.host in LOOPBACK
            and request.url.hostname in LOOPBACK)


async def verified_publisher(request):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 8192:
        raise HTTPException(401, "Sign in to the private workspace.")
    config = auth_config()
    try:
        response = await request.app.state.auth_client.get(
            config.url + "/auth/v1/user",
            headers={"apikey": config.publishable_key, "Authorization": f"Bearer {token}"},
        )
        if response.status_code in {400, 401, 403}:
            raise HTTPException(401, "Your session is invalid or expired. Sign in again.")
        response.raise_for_status()
        user = response.json()
        if not isinstance(user, dict):
            raise ValueError("Invalid Auth response")
        account_id = UUID(user["id"])
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(503, "Account verification is unavailable. Try again.") from exc
    email = user.get("email")
    if account_id not in config.publishers or user.get("is_anonymous") or not isinstance(email, str) or not email:
        raise HTTPException(403, "This account does not have access to the private workspace.")
    return {"id": str(account_id), "email": email}


def require_admin(request: Request):
    if PUBLIC_DEMO:
        raise HTTPException(403, "The public demo is read-only.")
    if getattr(request.state, "publisher", None):
        return
    if local_request(request) and request.headers.get("x-workspace-role") == "admin":
        return
    raise HTTPException(403, "Publishing requires an authorized publisher account.")
