"""Karaoke-ready YouTube videos: flagged at import, no separation, one 'track' stem, video before ready.

Shares test_library's temporary data directory (see test_access.py for why).
"""
import json
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

import test_library as fx  # noqa: F401  (temp data dir before the app loads)
from fastapi.testclient import TestClient
from server import app as server, auth, catalog, library, store, worker
from server.pipeline import separate as sep, ytdl

VID = 'karaokeVid1'   # 11 characters, like a YouTube id
SID = f'yt-{VID}'


def _done():
    import asyncio
    fut = asyncio.get_running_loop().create_future(); fut.set_result({}); return fut


def fake_download(vid, out_dir, on_progress=None, on_meta=None, attempts=4):
    if on_meta:
        on_meta({'title': 'Song Name (Karaoke Version)', 'channel': 'Sing King', 'duration': 2})
    (out_dir / 'source.webm').write_bytes(b'audio')


def fake_wav(src, dst):
    sf.write(dst, np.zeros((44100 * 2, 2), dtype='float32') + 0.1, 44100)


def fake_encode(wav, stems_dir, stem_id):
    stems_dir.mkdir(parents=True, exist_ok=True)
    (stems_dir / f'{stem_id}.opus').write_bytes(b'opus')


class KaraokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.submitted = []
        def submit(task, song, args=None):
            cls.submitted.append((task, song, args)); return _done()
        cls.patcher = patch.object(server.jobs, 'submit', side_effect=submit); cls.patcher.start()
        cls.video = patch.object(library.video.fetcher, 'want'); cls.video.start()  # no network for fake ids
        cls.guest = TestClient(server.app)
        assert cls.guest.post('/api/join', json={'code': server.auth.room_code()}).status_code == 200
        cls.host = TestClient(server.app, client=('127.0.0.1', 50000))
        creds = {'username': 'host', 'password': 'test-password'}
        if cls.host.post('/api/setup', json=creds).status_code == 409:
            assert cls.host.post('/api/login', json=creds).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop(); cls.video.stop()

    def test_01_guest_adds_karaoke_video(self):
        with patch.object(library.ytdl, 'download', side_effect=fake_download), \
             patch.object(library, 'check_fingerprint', return_value=None):
            r = self.guest.post('/api/queue', json={'videoId': VID, 'singers': 'Kim', 'karaoke': True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['songId'], SID)
        song = store.read_song(SID)
        self.assertTrue(song['karaoke'])
        self.assertIn(('process', SID), [(t, s) for t, s, _ in self.submitted])

    def test_02_not_karaoke_unless_asked(self):
        with patch.object(library.ytdl, 'download', side_effect=fake_download), \
             patch.object(library, 'check_fingerprint', return_value=None):
            r = self.guest.post('/api/queue', json={'videoId': 'plainVideo1', 'singers': 'Kim', 'karaoke': 'yes'})
        self.assertNotIn('karaoke', store.read_song(r.json()['songId']))
        import shutil
        shutil.rmtree(store.song_dir(r.json()['songId']))  # or test_library's startup backfill tries YouTube

    def test_03_worker_skips_separation(self):
        with patch.object(ytdl, 'download_video', side_effect=lambda vid, dest, h: dest.write_bytes(b'mp4')) as dv, \
             patch.object(sep, 'to_wav', side_effect=fake_wav), patch.object(sep, 'encode', side_effect=fake_encode), \
             patch.object(sep, 'separate', side_effect=AssertionError('no separation for karaoke')), \
             patch.object(worker, 'emit'):
            worker.task_process(SID, {'quality': 'best'})
        dv.assert_called_once()
        song = store.read_song(SID)
        self.assertEqual(song['status'], 'ready')
        self.assertEqual(song['quality'], 'karaoke')
        self.assertEqual([s['id'] for s in song['stems']], ['track'])
        self.assertTrue((store.song_dir(SID) / f'video-{VID}.mp4').exists())
        lyrics = json.loads((store.song_dir(SID) / 'lyrics.json').read_text())
        self.assertEqual(lyrics['lines'], [])

    def test_04_video_failure_fails_the_job(self):
        (store.song_dir(SID) / f'video-{VID}.mp4').unlink()
        with patch.object(ytdl, 'download_video', side_effect=OSError('gone')), \
             patch.object(sep, 'to_wav', side_effect=fake_wav), patch.object(sep, 'encode', side_effect=fake_encode), \
             patch.object(worker, 'emit'):
            with self.assertRaisesRegex(RuntimeError, 'karaoke video'):
                worker.task_process(SID, {'quality': 'best'})
        store.update_song(SID, status='ready')
        (store.song_dir(SID) / f'video-{VID}.mp4').write_bytes(b'mp4')  # nothing for the startup backfill to fetch

    def test_05_karaoke_guards_and_info(self):
        self.assertEqual(self.host.post(f'/api/songs/{SID}/refine', json={'op': 'dereverb', 'stem': 'track'}).status_code, 400)
        self.assertEqual(self.host.post(f'/api/songs/{SID}/lyrics/use', json={'plain': 'la'}).status_code, 400)
        with patch.object(server.ytdl, 'info', return_value={'id': VID, 'title': 'X (Karaoke)'}) as info:
            r = self.guest.post('/api/youtube/info', json={'url': f'https://youtu.be/{VID}'})
        self.assertEqual(r.json()['title'], 'X (Karaoke)')
        info.assert_called_once_with(VID)
        self.assertEqual(self.guest.post('/api/youtube/info', json={'url': 'nope'}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
