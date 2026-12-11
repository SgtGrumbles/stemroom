"""Host account and sessions, and the room code for guests.

One host (username + password). Guests are anonymous, but must have joined with the room code (a
QR code at the party includes it); joining sets a guest cookie tied to the current code, so a new
code logs every guest and the TV display out.

Reset the host account from the server computer:  python -m server.auth reset
"""
import asyncio
import collections
import hashlib
import hmac
import os
import secrets
import sys
import time

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from . import catalog

COOKIE = "stemroom_host"
GUEST_COOKIE = "stemroom_guest"
BROWSER_COOKIE = "stemroom_browser"   # only to count wrong room codes per browser
SESSION_DAYS = 30
SESSION_SECONDS = SESSION_DAYS * 24 * 3600

# Room codes: 4 letters, easy to read off a screen and type. Enough to keep strangers out, with the throttle below.
CODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
CODE_LENGTH = 4
# Wrong codes allowed per minute. Everyone on the home Wi-Fi shares one public IP behind the proxy,
# so the IP limit is high; one browser gets far fewer tries.
JOIN_WINDOW = 60.0
JOIN_FAILS_PER_BROWSER = 5
JOIN_FAILS_PER_IP = 30
_join_fails: dict[str, collections.deque] = {}

router = APIRouter()


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def host_exists() -> bool:
    with catalog.db() as c:
        return c.execute("SELECT 1 FROM host WHERE id=1").fetchone() is not None


FORWARDING_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip")


def is_local(request) -> bool:
    """A direct request from this computer. Anything that came through a reverse proxy is refused, even when
    the proxy runs here or uvicorn's FORWARDED_ALLOW_IPS made the client address 127.0.0.1 from a header."""
    if any(h in request.headers for h in FORWARDING_HEADERS):
        return False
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


# ---------------------------------------------------------------- room code (guests)

def _new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def _room() -> dict:
    """{'code', 'secret'}, kept in the catalog beside the room document (not in the room settings, which
    every connected client receives). The secret signs guest cookies and never changes."""
    data = catalog.document("roomCode")
    if not data:
        data = catalog.document("roomCode", {"code": _new_code(), "secret": secrets.token_hex(32)})
    elif len(data["code"]) != CODE_LENGTH or set(data["code"]) - set(CODE_ALPHABET):
        data = catalog.document("roomCode", {**data, "code": _new_code()})  # a code in an older format
    return data


def room_code() -> str:
    return _room()["code"]


def new_room_code() -> str:
    data = _room()
    data["code"] = _new_code()
    catalog.document("roomCode", data)
    return data["code"]


def _guest_token(data: dict) -> str:
    return hmac.new(bytes.fromhex(data["secret"]), data["code"].encode(), hashlib.sha256).hexdigest()


def normalize_code(code) -> str:
    return "".join(ch for ch in str(code or "").upper() if ch.isalnum())


def is_guest(request_or_ws) -> bool:
    """True when the cookie was issued for the current room code."""
    token = request_or_ws.cookies.get(GUEST_COOKIE)
    return bool(token) and hmac.compare_digest(token.encode(), _guest_token(_room()).encode())


def has_access(request_or_ws) -> bool:
    return is_host(request_or_ws) or is_guest(request_or_ws)


def _recent(key: str, now: float) -> collections.deque:
    q = _join_fails.setdefault(key, collections.deque())
    while q and q[0] < now - JOIN_WINDOW:
        q.popleft()
    return q


def _forget_old(now: float):
    for key in [k for k, q in _join_fails.items() if not q or q[-1] < now - JOIN_WINDOW]:
        del _join_fails[key]


def _cookie(request, response, name, value):
    response.set_cookie(name, value, max_age=SESSION_SECONDS, path="/", httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")  # plain-HTTP LAN: a Secure cookie would never come back


@router.post("/api/join")
async def join(request: Request, body: dict):
    now = time.time()
    if len(_join_fails) > 10000:
        _forget_old(now)
    browser = request.cookies.get(BROWSER_COOKIE)
    if not browser or len(browser) > 64:
        browser = secrets.token_urlsafe(16)
    ip = request.client.host if request.client else "?"
    by_browser, by_ip = _recent("b:" + browser, now), _recent("ip:" + ip, now)
    data = _room()
    if len(by_browser) >= JOIN_FAILS_PER_BROWSER or len(by_ip) >= JOIN_FAILS_PER_IP:
        resp = JSONResponse({"detail": "Too many wrong codes. Wait a minute and try again."}, status_code=429,
                            headers={"Retry-After": str(int(JOIN_WINDOW))})
    elif not hmac.compare_digest(normalize_code(body.get("code")).encode(), data["code"].encode()):
        by_browser.append(now); by_ip.append(now)
        resp = JSONResponse({"detail": "That room code isn't right. Check the code on the party screen."}, status_code=403)
    else:
        resp = JSONResponse({"joined": True})
        _cookie(request, resp, GUEST_COOKIE, _guest_token(data))
    _cookie(request, resp, BROWSER_COOKIE, browser)  # also on errors, so the next try counts for this browser
    return resp


def _new_session(request: Request, response: Response) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with catalog.db() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?)", (_token_hash(token), now, now + SESSION_SECONDS))
    _cookie(request, response, COOKIE, token)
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
    host = is_host(request)
    return {"role": "host" if host else "guest", "joined": host or is_guest(request),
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
