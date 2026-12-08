"""Stage background music videos.

Video-only downloads run in the web server process, one at a time, outside the GPU job queue
(server/jobs.py), so a video never delays a separation. A failed download only means the Stage
keeps its plain background. Files are named by YouTube id, so a song whose source is later
replaced never shows the old video, and song.json is never written here (the worker owns it).
"""
import asyncio
import logging
import shutil

from . import config, store
from .pipeline import ytdl

log = logging.getLogger("stemroom.video")


def video_path(song):
    """Where this song's video lives, or None if its source isn't a YouTube video."""
    src = (song or {}).get("source") or {}
    vid = src.get("videoId") if src.get("type") == "youtube" else None
    if not vid or not song.get("id"):
        return None
    return store.song_dir(song["id"]) / f"video-{vid}.mp4"


class Fetcher:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.pending = set()
        self.failed = set()     # this run only; a restart tries again
        self._task = None

    def start(self):
        self._task = asyncio.create_task(self._loop())

    def stop(self):
        if self._task:
            self._task.cancel()

    def want(self, song):
        p = video_path(song)
        if (song or {}).get("karaoke") and song.get("status") != "ready":
            return  # the worker downloads a karaoke song's video itself, before it counts as ready
        if not p or p.exists() or p in self.pending or p in self.failed:
            return
        self.pending.add(p)
        self.queue.put_nowait(p)

    def backfill(self):
        for s in store.list_songs():
            self.want(s)

    async def _loop(self):
        while True:
            p = await self.queue.get()
            try:
                if p.parent.is_dir() and not p.exists():
                    await asyncio.to_thread(ytdl.download_video, p.stem.removeprefix("video-"), p, config.VIDEO_HEIGHT)
                    log.warning("Stage video ready: %s", p)
                    if not (p.parent / "song.json").exists():  # song deleted while downloading
                        shutil.rmtree(p.parent, ignore_errors=True)
            except Exception:  # noqa: BLE001
                log.exception("Stage video unavailable for %s", p.parent.name)
                self.failed.add(p)
            finally:
                self.pending.discard(p)


fetcher = Fetcher()
