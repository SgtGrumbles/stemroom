"""Host account and sessions. One host (username + password); everyone else is an anonymous guest.

Reset the host account from the server computer:  python -m server.auth reset
"""
import asyncio
import hashlib
import hmac
import os
import secrets
import sys
import time

from fastapi import APIRouter, HTTPException, Request, Response

from . import catalog

COOKIE = "stemroom_host"
SESSION_DAYS = 30
SESSION_SECONDS = SESSION_DAYS * 24 * 3600

router = APIRouter()


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def host_exists() -> bool:
    with catalog.db() as c:
        return c.execute("SELECT 1 FROM host WHERE id=1").fetchone() is not None


def is_local(request) -> bool:
    return bool(request.client) and request.client.host in {"127.0.0.1", "::1"}


def _session_valid(token: str | None) -> bool:
    if not token:
        return False
    now = time.time()
    with catalog.db() as c:
        c.execute("DELETE FROM sessions WHERE expires < ?", (now,))
        return c.execute("SELECT 1 FROM sessions WHERE token_hash=? AND expires >= ?",
                         (_token_hash(token), now)).fetchone() is not None


def is_host(request_or_ws) -> bool:
    """True when the request or WebSocket carries a live host session cookie."""
    return _session_valid(request_or_ws.cookies.get(COOKIE))


def _new_session(request: Request, response: Response) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with catalog.db() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?)", (_token_hash(token), now, now + SESSION_SECONDS))
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, path="/", httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")  # plain-HTTP LAN: a Secure cookie would never come back
    return token


def _check_password(username: str, password: str) -> bool:
    with catalog.db() as c:
        row = c.execute("SELECT username, salt, hash FROM host WHERE id=1").fetchone()
    if not row:
        return False
    ok_user = hmac.compare_digest(row["username"].encode(), (username or "").encode())
    ok_pw = hmac.compare_digest(bytes(row["hash"]), _hash(password or "", bytes(row["salt"])))
    return ok_user and ok_pw


def _valid_credentials(body: dict) -> tuple[str, str]:
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if not 1 <= len(username) <= 40:
        raise HTTPException(400, "Username must be 1 to 40 characters")
    if len(password) < 8:
        raise HTTPException(400, "Password must be at least 8 characters")
    return username, password


@router.get("/api/me")
async def me(request: Request):
    return {"role": "host" if is_host(request) else "guest",
            "setupNeeded": not host_exists(), "setupAllowed": is_local(request)}


@router.post("/api/setup")
async def setup(request: Request, response: Response, body: dict):
    if host_exists():
        raise HTTPException(409, "The host account already exists")
    if not is_local(request):
        raise HTTPException(403, "Create the host account on the server computer (http://localhost:8765)")
    username, password = _valid_credentials(body)
    salt = os.urandom(16)
    with catalog.db() as c:
        c.execute("INSERT INTO host VALUES(1,?,?,?,?)", (username, salt, _hash(password, salt), time.time()))
    _new_session(request, response)
    return {"role": "host"}


@router.post("/api/login")
async def login(request: Request, response: Response, body: dict):
    if not _check_password(body.get("username") or "", body.get("password") or ""):
        await asyncio.sleep(1)
        raise HTTPException(401, "Wrong username or password")
    _new_session(request, response)
    return {"role": "host"}


@router.post("/api/logout")
async def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        with catalog.db() as c:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))
    response.delete_cookie(COOKIE, path="/")
    return {"role": "guest"}


@router.post("/api/host/password")
async def change_password(request: Request, body: dict):
    if not is_host(request):
        raise HTTPException(401, "Host login required")
    with catalog.db() as c:
        username = c.execute("SELECT username FROM host WHERE id=1").fetchone()["username"]
    if not _check_password(username, body.get("current") or ""):
        await asyncio.sleep(1)
        raise HTTPException(401, "Wrong password")
    _, new = _valid_credentials({"username": username, "password": body.get("new")})
    salt = os.urandom(16)
    keep = _token_hash(request.cookies.get(COOKIE))
    with catalog.db() as c:
        c.execute("UPDATE host SET salt=?, hash=? WHERE id=1", (salt, _hash(new, salt)))
        c.execute("DELETE FROM sessions WHERE token_hash != ?", (keep,))
    return {"ok": True}


def reset():
    catalog.initialize()
    with catalog.db() as c:
        c.execute("DELETE FROM host")
        c.execute("DELETE FROM sessions")
    print("Host account cleared. Open http://localhost:8765 on this computer to set it up again.")


if __name__ == "__main__":
    if sys.argv[1:] == ["reset"]:
        reset()
    else:
        print("Usage: python -m server.auth reset")
        sys.exit(2)
