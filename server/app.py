"""Stemroom web server: REST API, WebSocket room sync, and the static web app.

Run with ./run.sh (binds every interface so guests' phones on the LAN can join).
"""
import asyncio
import hashlib
import json
import re
import shutil
import socket
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import auth, config, store, catalog, video
from . import library as lib
from .jobs import Jobs
from .pipeline import lyrics as lyr
from .pipeline import ytdl

room = store.Room()
clients: set[WebSocket] = set()
# The one socket that plays audio (a host's Stage), and per-socket role / clientId.
# clientId is only kept so Studio can recognise its own preview; it grants nothing.
player_ws: WebSocket | None = None
ws_role: dict[WebSocket, str] = {}
ws_client: dict[WebSocket, str] = {}


async def broadcast(msg: dict):
    data = json.dumps(msg)
    dead = []
    for ws in list(clients):
        try:
            await ws.send_text(data)
        except Exception:  # noqa: BLE001
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)


def state_msg():
    snap = room.snapshot()
    snap["jobs"] = jobs.snapshot()
    snap["playerActive"] = player_ws is not None
    # How old the last playback report is, so clients can extrapolate on their own clock.
    snap["stage"] = {**room.stage, "age": max(0.0, time.time() - room.stage.get("at", time.time()))}
    for sid in jobs.status:  # songs being processed but not in the queue (e.g. library refresh)
        if sid not in snap["songs"]:
            snap["songs"][sid] = store.song_summary(store.read_song(sid))
    return {"type": "state", "state": snap}


_push_lock = asyncio.Lock()


async def push_state(*_):
    async with _push_lock:
        await broadcast(state_msg())


jobs = Jobs(push_state)


@asynccontextmanager
async def lifespan(_app):
    config.SONGS.mkdir(parents=True, exist_ok=True)
    config.EXPORTS.mkdir(parents=True, exist_ok=True)
    jobs.start()
    index_task = lib.index_task = asyncio.create_task(lib.index_existing())
    # Resume anything that was mid-processing when the server stopped.
    for s in store.list_songs():
        if s.get("status") in ("processing", "queued"):
            submit_process(s["id"])
    for sid, args in catalog.replacement(None).items():
        if store.read_song(sid) and sid not in jobs.status:
            fut=jobs.submit('process',sid,args)
            fut.add_done_callback(lambda f:f.exception() if not f.cancelled() else None)
    video.fetcher.start()
    video.fetcher.backfill()  # songs added before Stage videos existed, or whose download failed last run
    links = urls()
    host = f"http://localhost:{config.PORT}/#/queue"
    if config.PUBLIC_URL:
        host += f"\n                 {config.PUBLIC_URL}/#/queue"
    print(f"\n  Host (queue):  {host}\n  Guests:        {links['joinUrl']}\n"
          f"  TV display:    {links['displayUrl']}\n", flush=True)
    yield
    video.fetcher.stop()
    index_task.cancel()
    await jobs.stop()


app = FastAPI(title="Stemroom", lifespan=lifespan)


# Open to anyone: who am I, host login/setup, and joining with the room code.
OPEN_ROUTES = [
    ("GET", "/api/me"),
    ("POST", "/api/setup"),                    # the handler only allows it from this computer
    ("POST", "/api/login"),
    ("POST", "/api/logout"),
    ("POST", "/api/join"),
]
# Requests a guest who joined with the room code may make. Everything else under PROTECTED_PREFIXES
# is host-only, including any route added later, unless it is deliberately listed here.
GUEST_ROUTES = [
    ("GET", "/api/state"),
    ("GET", "/api/info"),
    ("POST", "/api/search"),
    ("POST", "/api/youtube/info"),             # title of a pasted link (karaoke switch)
    ("POST", "/api/queue"),                    # add from a YouTube link or search result
    ("POST", "/api/imports/{token}/resolve"),  # the handler refuses "replace" for guests
    ("GET", "/api/songs/{song_id}"),           # lyrics/sections for the display (read-only)
    ("GET", "/artwork/{song_id}"),             # thumbnails in the join view
    ("GET", "/media/{song_id}/video.mp4"),     # display background video
]
PROTECTED_PREFIXES = ("/api/", "/media/", "/artwork/", "/exports/")
CODE_REQUIRED = "Room code required"


def _patterns(routes):
    return [(m, re.compile("^" + re.sub(r"\\{[^/]+?\\}", "[^/]+", re.escape(p)) + "$")) for m, p in routes]


_OPEN_PATTERNS, _GUEST_PATTERNS = _patterns(OPEN_ROUTES), _patterns(GUEST_ROUTES)


def _matches(patterns, method, path):
    method = "GET" if method == "HEAD" else method
    return any(m == method and rx.match(path) for m, rx in patterns)


def open_route(method: str, path: str) -> bool:
    return _matches(_OPEN_PATTERNS, method, path)


def guest_allowed(method: str, path: str) -> bool:
    """Allowed without a host session (open routes, and guest routes once the guest has joined)."""
    return open_route(method, path) or _matches(_GUEST_PATTERNS, method, path)


@app.middleware("http")
async def require_host(request, call_next):
    """Deny by default: protected paths need a host session, except open routes, and guest routes for
    guests who joined with the room code."""
    path, method = request.url.path, request.method
    if path.startswith(PROTECTED_PREFIXES) and not open_route(method, path) and not auth.is_host(request):
        if not guest_allowed(method, path):
            return JSONResponse({"detail": "Host login required"}, status_code=401)
        if not auth.is_guest(request):
            return JSONResponse({"detail": CODE_REQUIRED}, status_code=401)
    return await call_next(request)


@app.middleware("http")
async def revalidate_static(request, call_next):
    """App files change while developing; make browsers revalidate them (ETag keeps it cheap)."""
    resp = await call_next(request)
    if not request.url.path.startswith(("/media/", "/exports/")):
        resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def submit_process(song_id):
    if song_id in jobs.status: return
    store.update_song(song_id, status="processing", error=None)
    fut = jobs.submit("process", song_id, {"quality": room.settings["quality"]})
    fut.add_done_callback(lambda f: f.exception())  # errors are reported via song status
    video.fetcher.want(store.read_song(song_id))


def submit_aux(task, song_id, args, done_msg):
    """Lyrics / refine jobs: tell everyone when finished so open views reload the song."""
    fut = jobs.submit(task, song_id, args)

    async def wait():
        try:
            await fut
            await broadcast({"type": "song", "songId": song_id})
            if done_msg:
                await broadcast({"type": "toast", "text": done_msg})
        except Exception as e:  # noqa: BLE001
            await broadcast({"type": "toast", "text": f"That didn't work: {e}", "error": True})
    asyncio.create_task(wait())


# ---------------------------------------------------------------- room / queue

@app.get("/api/state")
async def get_state():
    return state_msg()["state"]


def urls():
    """Addresses for guests and the TV: the public URL when set (HTTPS proxy), otherwise the LAN address.
    The join and display links carry the room code, so scanning or bookmarking them lets you in."""
    lan_url = f"http://{lan_ip()}:{config.PORT}"
    base = config.PUBLIC_URL or lan_url
    code = auth.room_code()
    return {"lanUrl": lan_url, "url": base, "code": code,
            "joinUrl": f"{base}/#/?code={code}", "displayUrl": f"{base}/#/display?code={code}"}


@app.get("/api/info")
async def info():
    # Guest route, so only the host and guests who already joined (the TV's QR code) get here.
    return urls()


@app.post("/api/room-code")
async def regenerate_room_code():
    """New room code (host only): every guest and the TV display has to join again."""
    auth.new_room_code()
    for sock, role in list(ws_role.items()):
        if role != "host":
            clients.discard(sock)  # no more room state, even before its handler notices the close
            try:
                await sock.close(code=WS_CODE_REQUIRED, reason=CODE_REQUIRED)
            except Exception:  # noqa: BLE001
                pass
    await broadcast({"type": "roomCode"})  # host screens refresh their QR codes
    return urls()


@app.post("/api/search")
async def search(body: dict):
    q = (body.get("q") or "").strip()
    if not q:
        return []
    try:
        return await run_in_threadpool(ytdl.search, q, 8)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"YouTube search failed: {e}")


def _enqueue(song_id, body):
    singers = body.get("singers") or []
    if isinstance(singers, str):
        singers = re.split(r"\s*(?:,|&|\+|\band\b)\s*", singers)
    entry = room.new_entry(song_id, singers, body.get("addedBy"), body.get("mixId"))
    if body.get("playNext"):
        room.queue.insert(0, entry)
    else:
        room.queue.append(entry)
    if room.current is None:
        room.advance()
    room.save()
    return entry


GUEST_DROPPED_FIELDS = ("playNext", "collectionId", "mixId")


@app.post("/api/youtube/info")
async def youtube_info(body: dict):
    vid = ytdl.video_id(body.get("url") or "")
    if not vid:
        raise HTTPException(400, "That doesn't look like a YouTube link")
    try:
        return await run_in_threadpool(ytdl.info, vid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Couldn't look up this video: {e}")


KARAOKE_ONLY = "This is a karaoke video: it has no separate vocals or lyrics to work on"


@app.post("/api/queue")
async def add_youtube(request: Request, body: dict):
    if not auth.is_host(request):
        # Cleaned before it is stored with the pending import, so resolve and enqueue never see these.
        body = {k: v for k, v in body.items() if k not in GUEST_DROPPED_FIELDS}
    return await lib.youtube(body)


@app.post("/api/upload")
async def add_file(file: UploadFile = File(...), singers: str = Form(""), addedBy: str = Form(""),
                   title: str = Form(""), artist: str = Form(""), collectionId: str = Form("")):
    return await lib.upload(file, dict(singers=singers,addedBy=addedBy,title=title,artist=artist,collectionId=collectionId))


@app.post("/api/library/{song_id}/queue")
async def add_from_library(song_id: str, body: dict):
    if not store.read_song(song_id):
        raise HTTPException(404)
    entry = _enqueue(song_id, body)
    await push_state()
    return entry


@app.patch("/api/queue/{entry_id}")
async def edit_entry(entry_id: str, body: dict):
    e = room.find(entry_id)
    if not e:
        raise HTTPException(404)
    for k in ("singers", "key", "tempo", "guide", "backing"):
        if k in body:
            e[k] = body[k]
    if isinstance(e["singers"], str):
        e["singers"] = [s for s in re.split(r"\s*(?:,|&)\s*", e["singers"]) if s]
    e["key"] = max(-7, min(7, int(e["key"])))
    e["tempo"] = max(0.6, min(1.4, float(e["tempo"])))
    e["guide"] = max(0.0, min(1.0, float(e["guide"])))
    room.save()
    await push_state()
    return e


@app.delete("/api/queue/{entry_id}")
async def remove_entry(entry_id: str):
    if room.current and room.current["id"] == entry_id:
        room.current = None
        room.advance()
    room.queue = [e for e in room.queue if e["id"] != entry_id]
    room.save()
    await push_state()
    return {"ok": True}


@app.post("/api/queue/reorder")
async def reorder(body: dict):
    order = body.get("order") or []
    by_id = {e["id"]: e for e in room.queue}
    new = [by_id.pop(i) for i in order if i in by_id]
    room.queue = new + list(by_id.values())
    room.save()
    await push_state()
    return {"ok": True}


@app.post("/api/queue/{entry_id}/now")
async def play_now(entry_id: str):
    """Put an upcoming entry on stage right away (current one goes back to the front)."""
    e = next((x for x in room.queue if x["id"] == entry_id), None)
    if not e:
        raise HTTPException(404)
    room.queue.remove(e)
    if room.current:
        room.queue.insert(0, room.current)
    room.current = e
    room.stage.update(status="intermission", position=0.0, at=time.time())
    room.save()
    await push_state()
    return e


TRANSPORT_ACTIONS = {"next", "previous", "toggle", "play", "pause", "seek", "restart", "replayLine", "preview"}


@app.post("/api/transport")
async def transport(body: dict):
    action = body.get("action")
    if action not in TRANSPORT_ACTIONS:
        raise HTTPException(400, "Unknown action")
    if action == "next":
        room.advance()
        room.save()
        await push_state()
    elif action == "previous" and room.history:
        prev = room.history.pop()
        prev.pop("finishedAt", None)
        if room.current:
            room.queue.insert(0, room.current)
        room.current = prev
        room.stage.update(status="intermission", position=0.0)
        room.save()
        await push_state()
    # play / pause / seek / restart are executed by the stage page.
    await broadcast({"type": "transport", "action": action, "t": body.get("t"), "clientId": body.get("clientId")})
    return {"ok": True}


def _setting(key, value):
    """Validate one setting; raises 400 on a wrong type or value."""
    def num(lo, hi, integer=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HTTPException(400, f"{key} must be a number")
        v = max(lo, min(hi, value))
        return int(round(v)) if integer else float(v)
    if key in ("autoAdvance", "naturalVoice"):
        if not isinstance(value, bool):
            raise HTTPException(400, f"{key} must be true or false")
        return value
    if key == "countdown":
        return num(0, 120, integer=True)
    if key == "defaultGuide":
        return num(0.0, 1.0)
    if key == "displayOffsetMs":
        return num(-2000, 2000, integer=True)
    if key == "theme":
        if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9-]{1,32}", value):
            raise HTTPException(400, "theme must be a theme id")
        return value  # the browser falls back to Ocean Duet for an id it doesn't know
    choices = {"quality": ("best", "fast"), "video": ("dim", "blur", "off"), "output": ("stereo", "split")}[key]
    if value not in choices:
        raise HTTPException(400, f"{key} must be one of {', '.join(choices)}")
    return value


@app.put("/api/settings")
async def settings(body: dict):
    changes = {k: _setting(k, body[k]) for k in store.DEFAULT_SETTINGS if k in body}
    room.settings.update(changes)
    room.save()
    await push_state()
    return room.settings


# ---------------------------------------------------------------- songs

@app.get("/api/songs")
async def library():
    return [store.song_summary(s) for s in store.list_songs()]


@app.get("/api/songs/{song_id}")
async def song(song_id: str, version: str | None = None):
    s = store.read_song(song_id, version)
    if not s:
        raise HTTPException(404)
    return {
        "song": s,
        "analysis": store.read_part(song_id, "analysis", {}, version),
        "lyrics": store.read_part(song_id, "lyrics", {"lines": []}, version),
        "sections": store.read_part(song_id, "sections", [], version),
        "mix": (catalog.get_mix(song_id) or {}).get("settings", {}),
        "mixes": catalog.mixes(song_id),
        "defaultMixId": (catalog.get_mix(song_id) or {}).get("id"),
    }


@app.get("/api/songs/{song_id}/peaks")
async def peaks(song_id: str, version: str | None = None):
    return store.read_part(song_id, "peaks", {}, version)


@app.get("/api/songs/{song_id}/spectrogram")
async def spectrogram(song_id: str, version: str | None = None):
    data = store.read_part(song_id, "spectrogram", None, version)
    if not data:
        raise HTTPException(404, "No spectrogram yet")
    return data


@app.post("/api/songs/{song_id}/spectrogram")
async def draw_spectrogram(song_id: str):
    s = store.read_song(song_id)
    if not s or s.get("status") != "ready":
        raise HTTPException(409, "Prepare this song first")
    if song_id not in jobs.status:
        submit_aux("spectrogram", song_id, {}, None)
        await push_state()
    return {"ok": True}


@app.put("/api/songs/{song_id}/mix")
async def save_mix(song_id: str, body: dict):
    lib.require_song(song_id)
    lib.ensure_mix(song_id)
    mix = catalog.get_mix(song_id)
    catalog.save_mix(song_id, mix["name"], body, store.read_song(song_id).get("assetVersion","original"), mix["id"])
    await lib.changed()
    return {"ok": True}


@app.put("/api/songs/{song_id}/meta")
async def save_meta(song_id: str, body: dict):
    fields = {k: body[k] for k in ("title", "artist") if k in body}
    if "title" in fields:
        fields["titleOverride"] = fields["title"]
    if "artist" in fields:
        fields["artistOverride"] = fields["artist"]
    store.update_song(song_id, **fields)
    await push_state()
    await lib.changed()
    return {"ok": True}


@app.put("/api/songs/{song_id}/lyrics")
async def save_lyrics(song_id: str, body: dict):
    """Edits from the studio: duet parts, offset, text fixes."""
    cur = store.read_part(song_id, "lyrics", {"lines": []})
    for k in ("lines", "offset", "parts"):
        if k in body:
            cur[k] = body[k]
    store.write_part(song_id, "lyrics", cur)
    await broadcast({"type": "lyrics", "songId": song_id, "lyrics": cur})
    return {"ok": True}


@app.post("/api/songs/{song_id}/lyrics/search")
async def lyrics_search(song_id: str, body: dict):
    s = store.read_song(song_id) or {}
    try:
        return await run_in_threadpool(lyr.search, s.get("artist") or "", s.get("title") or "", body.get("q") or None)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Lyrics search failed: {e}")


@app.post("/api/songs/{song_id}/lyrics/use")
async def lyrics_use(song_id: str, body: dict):
    if (store.read_song(song_id) or {}).get("karaoke"):
        raise HTTPException(400, KARAOKE_ONLY)
    args = {k: body[k] for k in ("lrclibId", "lrc", "plain", "whisper") if body.get(k)}
    submit_aux("lyrics", song_id, args, "Lyrics updated")
    await push_state()
    return {"ok": True}


@app.post("/api/songs/{song_id}/refine")
async def refine(song_id: str, body: dict):
    if body.get("op") not in ("drumsep", "dereverb", "harmonies"):
        raise HTTPException(400)
    song = store.read_song(song_id)
    if not song:
        raise HTTPException(404, "Song not found")
    if song.get("karaoke"):
        raise HTTPException(400, KARAOKE_ONLY)
    if song_id in jobs.status or song.get("status") != "ready":
        raise HTTPException(409, "Wait for this song's current job to finish")
    ids = {s["id"] for s in song.get("stems", [])}
    if body.get("stem") not in ids:
        raise HTTPException(400, "Stem not found")
    if body.get("op") == "harmonies":
        if body.get("stem") != "backing" or not {"lead", "backing"} <= ids:
            raise HTTPException(400, "Harmony separation needs lead and backing stems. Use Best quality first.")
        if song.get("harmonyAnalysis", {}).get("version") == 1:
            return {"ok": True, "alreadySeparated": True}
    submit_aux("refine", song_id, {"stem": body["stem"], "op": body["op"]}, "New stems are ready")
    await push_state()
    return {"ok": True}


@app.post("/api/songs/{song_id}/retry")
async def retry(song_id: str):
    submit_process(song_id)
    await push_state()
    return {"ok": True}


@app.post("/api/songs/{song_id}/export")
async def export(song_id: str, body: dict):
    s = store.read_song(song_id)
    if not s:
        raise HTTPException(404)
    fmt = "wav" if body.get("format") == "wav" else "mp3"
    safe = re.sub(r"[^\w\- ]+", "", f"{s.get('artist', '')} - {s.get('title', 'mix')}").strip() or "mix"
    name = f"{safe} (Stemroom mix {time.strftime('%H%M%S')}).{fmt}"
    fut = jobs.submit("export", song_id, {"mix": body.get("mix", {}), "key": body.get("key", 0),
                                          "tempo": body.get("tempo", 1), "file": name})
    await push_state()
    try:
        await fut
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e))
    return {"url": f"/exports/{name}"}


@app.delete("/api/songs/{song_id}")
async def delete_song(song_id: str):
    in_use = any(e["songId"] == song_id for e in room.queue) or (room.current and room.current["songId"] == song_id)
    if in_use:
        raise HTTPException(409, "That song is in the queue")
    if song_id in jobs.status:
        raise HTTPException(409, "That song is still processing")
    catalog.song_delete(song_id)
    shutil.rmtree(store.song_dir(song_id), ignore_errors=True)
    await lib.changed()
    return {"ok": True}


@app.get("/media/{song_id}/video.mp4")
async def stage_video(song_id: str):
    """The song's muted music video for the Stage background (404 when there is none)."""
    try:
        p = video.video_path(store.read_song(song_id))
    except ValueError:
        raise HTTPException(404)
    if not p or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-cache"})


@app.get("/media/{song_id}/{name}")
async def media(song_id: str, name: str, v: str = "original"):
    if not re.fullmatch(r"[\w\-]+\.(opus|flac)", name):
        raise HTTPException(404)
    p = store.asset_dir(song_id, v) / "stems" / name
    if not p.exists():
        raise HTTPException(404)
    media_type = "audio/ogg" if name.endswith(".opus") else "audio/flac"
    headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    if name.endswith(".flac"):
        s = store.read_song(song_id) or {}
        headers["Content-Disposition"] = f'attachment; filename="{s.get("title", song_id)} - {name}"'
    return FileResponse(p, media_type=media_type, headers=headers)


@app.get("/artwork/{song_id}")
async def artwork(song_id: str):
    p = store.song_dir(song_id) / 'artwork.jpg'
    if not p.is_file(): raise HTTPException(404)
    return FileResponse(p, media_type='image/jpeg')


@app.get("/exports/{name}")
async def exported(name: str):
    p = config.EXPORTS / name
    if "/" in name or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=name)


# ---------------------------------------------------------------- websocket

WS_CODE_REQUIRED = 4401  # close code the app shows as "enter the room code"


@app.websocket("/ws")
async def ws(socket_: WebSocket):
    global player_ws
    await socket_.accept()
    role = "host" if auth.is_host(socket_) else "guest" if auth.is_guest(socket_) else None
    if role is None:
        # Accept first, so the browser sees the code and reason (a refused handshake is an anonymous error).
        await socket_.close(code=WS_CODE_REQUIRED, reason=CODE_REQUIRED)
        return
    clients.add(socket_)
    ws_role[socket_] = role
    ws_client[socket_] = socket_.query_params.get("clientId") or ""
    await socket_.send_text(json.dumps(state_msg()))
    try:
        while True:
            msg = json.loads(await socket_.receive_text())
            kind = msg.get("type")
            if kind == "claim":
                if ws_role.get(socket_) != "host":
                    await socket_.send_json({"type": "player", "you": False, "error": "Only the host can play audio"})
                    continue
                if player_ws is not None and player_ws is not socket_ and not msg.get("takeover"):
                    await socket_.send_json({"type": "player", "you": False,
                                             "error": "Another screen is playing. Use its controls, or choose Play on this screen."})
                    continue
                previous, player_ws = player_ws, socket_
                if previous is not None and previous is not socket_:
                    try:
                        await previous.send_json({"type": "player", "you": False})
                    except Exception:  # noqa: BLE001
                        pass
                await socket_.send_json({"type": "player", "you": True})
                await push_state()
                continue
            if socket_ is not player_ws:
                continue  # only the player reports playback
            if kind == "position":
                if not room.current or msg.get("entryId") != room.current["id"]:
                    continue
                # The stage reports playback; remotes use it for progress bars.
                room.stage.update(status=msg.get("status", "playing"), position=msg.get("t", 0),
                                  duration=msg.get("duration", 0), rate=msg.get("rate", 1), at=time.time(),
                                  entryId=msg.get("entryId"), countdown=msg.get("countdown"))
                await broadcast({"type": "position", **room.stage})
            elif kind == "ended":
                if room.current and room.current["id"] == msg.get("entryId"):
                    room.advance()
                    room.save()
                    await push_state()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        clients.discard(socket_)
        ws_role.pop(socket_, None)
        ws_client.pop(socket_, None)
        if socket_ is player_ws:
            player_ws = None
            room.stage.update(status="stopped", at=time.time())
            await push_state()


@app.get("/")
async def index():
    return FileResponse(config.WEB / "index.html", headers={"Cache-Control": "no-cache"})


lib.configure(room,jobs,push_state,broadcast,_enqueue)
app.include_router(lib.router)
app.include_router(auth.router)

app.mount("/", StaticFiles(directory=config.WEB), name="web")


@app.exception_handler(ValueError)
async def bad_value(_req, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)
