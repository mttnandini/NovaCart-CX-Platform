"""Server-side access checks for the local and public demo configurations."""

import os
from secrets import compare_digest

from fastapi import HTTPException, Request

from .db import PUBLIC_DEMO

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def admin_token():
    return os.getenv("NOVACART_ADMIN_TOKEN", "")


def local_request(request):
    return (not os.getenv("RENDER") and request.client and request.client.host in LOOPBACK
            and request.url.hostname in LOOPBACK)


def valid_token(request):
    secret = admin_token()
    value = request.headers.get("authorization", "")
    return bool(secret and value.startswith("Bearer ") and
                compare_digest(value[7:].encode(), secret.encode()))


def require_admin(request: Request):
    if PUBLIC_DEMO:
        raise HTTPException(403, "The public demo is read-only.")
    if valid_token(request):
        return
    if not admin_token() and local_request(request) and request.headers.get("x-workspace-role") == "admin":
        return
    if not admin_token() and local_request(request):
        raise HTTPException(403, "Switch to the admin workspace to perform this action.")
    raise HTTPException(403, "Import access requires an authorized administrator token.")


def require_assistant_access(request: Request):
    if not (PUBLIC_DEMO or local_request(request) or valid_token(request)):
        raise HTTPException(403, "This workspace requires an authorized token to inspect published records.")
