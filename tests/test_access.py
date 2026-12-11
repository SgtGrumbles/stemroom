"""Host / guest access: setup, login, the deny-by-default route sweep, guest limits and the player lock.

Shares test_library's temporary data directory (the app's room and catalog are module-level), so it
imports that fixture first. It leaves a host 'host' / 'test-password', which test_library logs in as.
"""
import re
import unittest
from unittest.mock import patch

import test_library as fx  # noqa: F401  (sets STEMROOM_DATA and the sample song before the app loads)
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from server import app as server, auth, catalog

USER, PASSWORD = 'host', 'test-password'
LOCAL = ('127.0.0.1', 50000)


def player_msg(ws):
    while True:
        m = ws.receive_json()
        if m['type'] == 'player':
            return m


class AccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patcher = patch.object(server.jobs, 'submit', side_effect=lambda *a, **k: _done())
        cls.patcher.start()
        with catalog.db() as c:  # start with no host, whatever ran before
            c.execute('DELETE FROM sessions'); c.execute('DELETE FROM host')
        # No `with`: the app's startup (job loop, video backfill) belongs to test_library's client; running
        # it again here would bind the job queue to another event loop.
        cls.host = TestClient(server.app, client=LOCAL)
        cls.guest = TestClient(server.app)   # client host "testclient": not local
        assert cls.guest.post('/api/join', json={'code': auth.room_code()}).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.host.close(); cls.guest.close(); cls.patcher.stop()

    # ------------------------------------------------------------------ setup and login
    def test_01_setup(self):
        me = self.guest.get('/api/me').json()
        self.assertEqual((me['role'], me['joined'], me['setupNeeded'], me['setupAllowed']), ('guest', True, True, False))
        self.assertEqual(self.guest.post('/api/setup', json={'username': USER, 'password': PASSWORD}).status_code, 403)
        r = self.host.post('/api/setup', json={'username': USER, 'password': PASSWORD})
        self.assertEqual(r.status_code, 200)
        self.assertIn(auth.COOKIE, r.cookies)
        self.assertEqual(self.host.get('/api/me').json()['role'], 'host')
        self.assertFalse(self.guest.get('/api/me').json()['setupNeeded'])
        self.assertEqual(self.host.post('/api/setup', json={'username': 'x', 'password': 'another-pass'}).status_code, 409)
        self.assertEqual(self.guest.post('/api/setup', json={'username': 'x', 'password': 'another-pass'}).status_code, 409)

    def test_02_login_logout_password(self):
        c = TestClient(server.app)
        self.assertEqual(c.post('/api/login', json={'username': USER, 'password': 'wrong-password'}).status_code, 401)
        r = c.post('/api/login', json={'username': USER, 'password': PASSWORD})
        self.assertEqual(r.status_code, 200)
        token = r.cookies[auth.COOKIE]
        self.assertEqual(c.get('/api/songs').status_code, 200)
        c.post('/api/logout')
        c.cookies.set(auth.COOKIE, token)  # the old cookie no longer works
        self.assertEqual(c.get('/api/songs').status_code, 401)
        other, changer = TestClient(server.app), TestClient(server.app)
        other.post('/api/login', json={'username': USER, 'password': PASSWORD})
        changer.post('/api/login', json={'username': USER, 'password': PASSWORD})
        self.assertEqual(changer.post('/api/host/password', json={'current': PASSWORD, 'new': 'changed-pass-1'}).status_code, 200)
        self.assertEqual(other.get('/api/songs').status_code, 401)    # other sessions end
        self.assertEqual(changer.get('/api/songs').status_code, 200)  # this one stays
        changer.post('/api/host/password', json={'current': 'changed-pass-1', 'new': PASSWORD})
        self.assertEqual(self.host.get('/api/songs').status_code, 401)     # ended by the change too
        self.host.post('/api/login', json={'username': USER, 'password': PASSWORD})
        self.assertEqual(self.host.get('/api/songs').status_code, 200)

    # ------------------------------------------------------------------ deny by default
    def test_03_route_sweep(self):
        checked = 0
        for route in server.app.routes:
            if not isinstance(route, APIRoute):
                continue
            path = re.sub(r'\{[^}]+\}', 'x', route.path)
            if route.path != '/':
                self.assertTrue(path.startswith(server.PROTECTED_PREFIXES), f'{route.path} is outside the protected prefixes')
            for method in route.methods:
                if route.path == '/' or server.guest_allowed(method, path):
                    continue
                r = self.guest.request(method, path)
                self.assertEqual(r.status_code, 401, f'{method} {route.path} -> {r.status_code}')
                checked += 1
        self.assertGreater(checked, 20)
        # Static mounts under protected prefixes too (exports, stems).
        self.assertEqual(self.guest.get(f'/media/{fx.sid}/lead.opus').status_code, 401)
        self.assertEqual(self.guest.get('/exports/anything.mp3').status_code, 401)
        self.assertEqual(self.guest.post('/api/upload', files={'file': ('a.wav', b'x', 'audio/wav')}).status_code, 401)

    def test_04_guest_media(self):
        self.assertNotEqual(self.guest.get(f'/media/{fx.sid}/video.mp4').status_code, 401)
        self.assertNotEqual(self.guest.get(f'/artwork/{fx.sid}').status_code, 401)
        self.assertEqual(self.guest.get(f'/api/songs/{fx.sid}').status_code, 200)

    # ------------------------------------------------------------------ what guests can do
    def test_05_guest_reads_and_search(self):
        state = self.guest.get('/api/state').json()
        self.assertNotIn('playerId', state)
        self.assertNotIn('clientIds', state)
        with patch.object(server.ytdl, 'search', return_value=[{'id': 'abcdefghijk', 'title': 'Song'}]) as s:
            self.assertEqual(self.guest.post('/api/search', json={'q': 'song'}).json()[0]['id'], 'abcdefghijk')
            s.assert_called_once()

    def test_06_guest_queue_is_appended_and_cleaned(self):
        col = self.host.post('/api/collections', json={'name': 'Guest test'}).json()
        self.host.post(f'/api/library/{fx.sid}/queue', json={'singers': 'First'})
        r = self.guest.post('/api/queue', json={'videoId': 'abcdefghijk', 'singers': 'Guest', 'playNext': True,
                                                'collectionId': col['id'], 'mixId': 'not-a-mix'}).json()
        self.assertTrue(r['duplicate'])  # the sample song has this YouTube ID
        self.assertEqual(self.guest.post(f"/api/imports/{r['token']}/resolve", json={'action': 'replace'}).status_code, 403)
        entry = self.guest.post(f"/api/imports/{r['token']}/resolve", json={'action': 'reuse', 'mixId': 'not-a-mix'}).json()['entry']
        queue = self.guest.get('/api/state').json()['queue']
        self.assertEqual(queue[-1]['id'], entry['id'])           # appended, not put first
        self.assertGreater(len(queue), 1)
        self.assertEqual(entry['singers'], ['Guest'])
        self.assertEqual(next(c for c in catalog.collections() if c['id'] == col['id'])['count'], 0)

    def test_07_guest_transport_and_settings_refused(self):
        self.assertEqual(self.guest.post('/api/transport', json={'action': 'next'}).status_code, 401)
        self.assertEqual(self.guest.put('/api/settings', json={'countdown': 5}).status_code, 401)

    def test_08_settings_validation(self):
        self.assertEqual(self.host.put('/api/settings', json={'displayOffsetMs': 9999}).status_code, 200)
        self.assertEqual(self.host.get('/api/state').json()['settings']['displayOffsetMs'], 2000)
        self.assertEqual(self.host.get('/api/state').json()['settings']['theme'], 'duet')
        self.assertEqual(self.host.put('/api/settings', json={'theme': 'olive'}).status_code, 200)
        self.assertEqual(self.guest.get('/api/state').json()['settings']['theme'], 'olive')
        self.host.put('/api/settings', json={'theme': 'duet'})
        self.assertEqual(self.host.get('/api/state').json()['settings']['output'], 'stereo')
        self.assertEqual(self.host.put('/api/settings', json={'output': 'split'}).status_code, 200)
        self.assertEqual(self.host.get('/api/state').json()['settings']['output'], 'split')
        self.assertEqual(self.guest.put('/api/settings', json={'output': 'stereo'}).status_code, 401)
        self.host.put('/api/settings', json={'output': 'stereo'})
        for bad in ({'countdown': 'ten'}, {'autoAdvance': 1}, {'quality': 'ultra'}, {'displayOffsetMs': True},
                    {'theme': 'x" onload'}, {'theme': 3}, {'output': 'surround'}):
            self.assertEqual(self.host.put('/api/settings', json=bad).status_code, 400, bad)
        self.host.put('/api/settings', json={'displayOffsetMs': 0})

    def test_09a_public_url(self):
        lan = self.host.get('/api/info').json()
        code = auth.room_code()
        self.assertEqual(lan['joinUrl'], f"{lan['lanUrl']}/#/?code={code}")
        self.assertIn(':8765', lan['joinUrl'])
        with patch.object(server.config, 'PUBLIC_URL', 'https://karaoke.example.com'):
            info = self.host.get('/api/info').json()
        self.assertEqual(info['joinUrl'], f'https://karaoke.example.com/#/?code={code}')
        self.assertEqual(info['displayUrl'], f'https://karaoke.example.com/#/display?code={code}')
        self.assertEqual(info['lanUrl'], lan['lanUrl'])

    def test_09_transport_whitelist(self):
        self.assertEqual(self.host.post('/api/transport', json={'action': 'format-disk'}).status_code, 400)

    # ------------------------------------------------------------------ the player lock
    def test_10_player_lock(self):
        with self.guest.websocket_connect('/ws') as g:
            state = g.receive_json()['state']
            self.assertNotIn('playerId', state)
            g.send_json({'type': 'claim', 'takeover': True})
            m = player_msg(g)
            self.assertFalse(m['you']); self.assertIn('error', m)
            self.assertFalse(self.host.get('/api/state').json()['playerActive'])
            with self.host.websocket_connect('/ws') as h:
                h.receive_json()
                h.send_json({'type': 'claim', 'takeover': False})
                self.assertTrue(player_msg(h)['you'])
                self.assertTrue(self.host.get('/api/state').json()['playerActive'])
                before = self.host.get('/api/state').json()
                cur = before['current']
                g.send_json({'type': 'position', 'entryId': cur and cur['id'], 't': 99, 'duration': 100, 'status': 'playing', 'rate': 1})
                g.send_json({'type': 'ended', 'entryId': cur and cur['id']})
                after = self.host.get('/api/state').json()
                self.assertEqual(after['current'], before['current'])
                self.assertNotEqual(after['stage'].get('position'), 99)
            self.assertFalse(self.host.get('/api/state').json()['playerActive'])


class RoomCodeTests(unittest.TestCase):
    """Guests need the room code; the host never does. Runs after AccessTests (a host exists)."""

    @classmethod
    def setUpClass(cls):
        cls.host = TestClient(server.app, client=LOCAL)
        assert cls.host.post('/api/login', json={'username': USER, 'password': PASSWORD}).status_code == 200

    def setUp(self):
        auth._join_fails.clear()

    def tearDown(self):
        auth._join_fails.clear()  # other test modules' guests share the IP "testclient"

    def join(self, client, code=None):
        return client.post('/api/join', json={'code': auth.room_code() if code is None else code})

    def test_stranger_gets_nothing(self):
        stranger = TestClient(server.app)
        me = stranger.get('/api/me').json()
        self.assertEqual((me['role'], me['joined']), ('guest', False))
        for method, path in server.GUEST_ROUTES:
            r = stranger.request(method, re.sub(r'\{[^}]+\}', 'x', path))
            self.assertEqual(r.status_code, 401, f'{method} {path}')
            self.assertEqual(r.json()['detail'], server.CODE_REQUIRED)
        info = stranger.get('/api/info')
        self.assertNotIn(auth.room_code(), info.text)
        with self.assertRaises(WebSocketDisconnect) as ws:
            with stranger.websocket_connect('/ws') as s:
                s.receive_json()
        self.assertEqual(ws.exception.code, server.WS_CODE_REQUIRED)
        # Open routes still answer: login (wrong password) and join (wrong code).
        self.assertEqual(stranger.post('/api/login', json={'username': USER, 'password': 'nope-nope'}).status_code, 401)
        self.assertEqual(self.join(stranger, 'ZZZZ' if auth.room_code() != 'ZZZZ' else 'YYYY').status_code, 403)

    def test_code_lets_you_in(self):
        guest = TestClient(server.app)
        r = self.join(guest, auth.room_code().lower()[:3] + '-' + auth.room_code().lower()[3:])  # typed loosely
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(auth.GUEST_COOKIE, r.cookies)
        self.assertIn('httponly', r.headers['set-cookie'].lower())
        self.assertNotIn('secure', r.headers['set-cookie'].lower())  # plain http
        self.assertTrue(guest.get('/api/me').json()['joined'])
        self.assertEqual(guest.get('/api/state').status_code, 200)
        info = guest.get('/api/info').json()  # the TV display shows the join QR code
        self.assertEqual(info['code'], auth.room_code())
        with guest.websocket_connect('/ws') as s:
            self.assertEqual(s.receive_json()['type'], 'state')
        self.assertEqual(guest.get('/api/songs').status_code, 401)  # still not the host

    def test_code_alphabet(self):
        for _ in range(50):
            code = auth._new_code()
            self.assertEqual(len(code), 4)
            self.assertTrue(code.isalpha() and code.isupper(), code)
        # A stored code in an older format (6 characters) is replaced by a new one.
        catalog.document('roomCode', {**catalog.document('roomCode'), 'code': 'ABC234'})
        self.assertRegex(auth.room_code(), r'^[A-Z]{4}$')

    def test_wrong_codes_throttled_per_browser(self):
        wrong = 'ZZZZ' if auth.room_code() != 'ZZZZ' else 'YYYY'
        mistyper = TestClient(server.app)
        for _ in range(auth.JOIN_FAILS_PER_BROWSER):
            self.assertEqual(self.join(mistyper, wrong).status_code, 403)
        self.assertEqual(self.join(mistyper, wrong).status_code, 429)
        self.assertEqual(self.join(mistyper).status_code, 429)  # even the right code, for a while
        # Someone else on the same Wi-Fi (same IP, "testclient") still gets in.
        self.assertEqual(self.join(TestClient(server.app)).status_code, 200)

    def test_wrong_codes_throttled_per_ip(self):
        wrong = 'ZZZZ' if auth.room_code() != 'ZZZZ' else 'YYYY'
        for _ in range(auth.JOIN_FAILS_PER_IP):
            self.assertEqual(self.join(TestClient(server.app), wrong).status_code, 403)  # new browser each time
        self.assertEqual(self.join(TestClient(server.app)).status_code, 429)
        # Another IP is unaffected.
        self.assertEqual(self.join(TestClient(server.app, client=('203.0.113.9', 4000))).status_code, 200)

    def test_new_code_logs_guests_out(self):
        guest = TestClient(server.app)
        self.assertEqual(self.join(guest).status_code, 200)
        old = auth.room_code()
        with guest.websocket_connect('/ws') as g, self.host.websocket_connect('/ws') as h:
            g.receive_json(); h.receive_json()
            r = self.host.post('/api/room-code')
            self.assertEqual(r.status_code, 200)
            self.assertNotEqual(r.json()['code'], old)
            with self.assertRaises(WebSocketDisconnect) as closed:
                while True:
                    g.receive_json()
            self.assertEqual(closed.exception.code, server.WS_CODE_REQUIRED)
            while h.receive_json()['type'] != 'roomCode':
                pass
        self.assertEqual(guest.get('/api/state').status_code, 401)
        self.assertFalse(guest.get('/api/me').json()['joined'])
        self.assertEqual(self.join(guest, old).status_code, 403)
        self.assertEqual(self.join(guest).status_code, 200)
        self.assertEqual(TestClient(server.app).post('/api/room-code').status_code, 401)
        self.assertEqual(guest.post('/api/room-code').status_code, 401)  # a joined guest can't change it

    def test_code_survives_restart(self):
        code = auth.room_code()
        self.assertEqual(catalog.document('roomCode')['code'], code)
        self.assertNotIn(code, str(self.host.get('/api/state').json()['settings']))  # not broadcast with settings

    def test_host_needs_no_code(self):
        host = TestClient(server.app)
        host.post('/api/login', json={'username': USER, 'password': PASSWORD})
        self.assertTrue(host.get('/api/me').json()['joined'])
        self.assertEqual(host.get('/api/state').status_code, 200)
        self.assertEqual(host.get('/api/info').json()['code'], auth.room_code())
        with host.websocket_connect('/ws') as s:
            self.assertEqual(s.receive_json()['type'], 'state')


PROXY = ('192.168.1.20', 40000)   # a reverse proxy elsewhere on the LAN


def behind_proxy(trusted='192.168.1.20'):
    """The app as uvicorn serves it with FORWARDED_ALLOW_IPS=<the proxy>: client and scheme come from the headers."""
    return TestClient(ProxyHeadersMiddleware(server.app, trusted_hosts=trusted), client=PROXY)


class ProxyTests(unittest.TestCase):
    """Behind an HTTPS reverse proxy: Secure cookies, and host setup only from this computer directly."""

    def setUp(self):
        auth._join_fails.clear()

    def tearDown(self):
        auth._join_fails.clear()

    def setup_status(self, client, headers=None):
        with patch.object(auth, 'host_exists', return_value=False):  # reach the is_local check
            return client.post('/api/setup', headers=headers or {}, json={'username': 'x', 'password': 'another-pass'}).status_code

    def test_setup_refused_through_proxy(self):
        direct = TestClient(server.app, client=LOCAL)
        self.assertTrue(direct.get('/api/me').json()['setupAllowed'])
        # Proxy not trusted: the client is the proxy's LAN address.
        self.assertEqual(self.setup_status(TestClient(server.app, client=PROXY)), 403)
        self.assertEqual(self.setup_status(TestClient(server.app, client=PROXY), {'X-Forwarded-For': '127.0.0.1'}), 403)
        # Proxy on this computer, headers not trusted: localhost, but forwarded.
        self.assertEqual(self.setup_status(direct, {'X-Forwarded-For': '203.0.113.5'}), 403)
        self.assertEqual(self.setup_status(direct, {'X-Real-IP': '203.0.113.5'}), 403)
        self.assertEqual(self.setup_status(direct, {'Forwarded': 'for=203.0.113.5'}), 403)
        # Proxy trusted: the client is the real remote address...
        self.assertEqual(self.setup_status(behind_proxy(), {'X-Forwarded-For': '203.0.113.5', 'X-Forwarded-Proto': 'https'}), 403)
        # ...or whatever the header says, even 127.0.0.1 (trusting every address, FORWARDED_ALLOW_IPS=*).
        spoof = {'X-Forwarded-For': '127.0.0.1', 'X-Forwarded-Proto': 'https'}
        self.assertEqual(self.setup_status(behind_proxy('*'), spoof), 403)
        self.assertFalse(behind_proxy('*').get('/api/me', headers=spoof).json()['setupAllowed'])

    def test_secure_cookies_over_https(self):
        https = {'X-Forwarded-For': '203.0.113.5', 'X-Forwarded-Proto': 'https'}
        r = behind_proxy().post('/api/login', headers=https, json={'username': USER, 'password': PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn('; secure', r.headers['set-cookie'].lower())
        r = behind_proxy().post('/api/join', headers=https, json={'code': auth.room_code()})
        cookies = r.headers.get_list('set-cookie')
        self.assertTrue(cookies and all('; secure' in c.lower() for c in cookies), cookies)
        # Plain http through the proxy (no X-Forwarded-Proto: https): not Secure, or it would never come back.
        r = behind_proxy().post('/api/login', headers={'X-Forwarded-For': '203.0.113.5'}, json={'username': USER, 'password': PASSWORD})
        self.assertNotIn('; secure', r.headers['set-cookie'].lower())

    def test_throttle_counts_the_real_ip(self):
        wrong = 'ZZZZ' if auth.room_code() != 'ZZZZ' else 'YYYY'
        for _ in range(auth.JOIN_FAILS_PER_IP):
            behind_proxy().post('/api/join', headers={'X-Forwarded-For': '203.0.113.5'}, json={'code': wrong})
        self.assertEqual(behind_proxy().post('/api/join', headers={'X-Forwarded-For': '203.0.113.5'},
                                             json={'code': auth.room_code()}).status_code, 429)
        # Another guest arriving through the same proxy from elsewhere is not affected.
        self.assertEqual(behind_proxy().post('/api/join', headers={'X-Forwarded-For': '198.51.100.7'},
                                             json={'code': auth.room_code()}).status_code, 200)


def _done():
    import asyncio
    fut = asyncio.get_running_loop().create_future(); fut.set_result({}); return fut


if __name__ == '__main__':
    unittest.main()
