// REST helpers plus the live room connection (WebSocket) shared by every view.
import { useEffect, useState } from './lib.js';
import { appUrl } from './urls.mjs';
import { nowSec } from './clock.mjs';

const CODE_REQUIRED = 'Room code required';
const WS_CODE_REQUIRED = 4401;   // the server closes the room socket with this until the guest joins

async function request(method, path, body, isForm) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    if (isForm) opts.body = body;
    else { opts.body = JSON.stringify(body); opts.headers['content-type'] = 'application/json'; }
  }
  const r = await fetch(appUrl(path), opts);
  let data = null;
  try { data = await r.json(); } catch { /* empty body */ }
  // A host-only call without a valid session (e.g. it expired), or a guest whose room code changed: re-check who we are.
  if (r.status === 401 && (data?.detail === 'Host login required' || data?.detail === CODE_REQUIRED)) bus.dispatchEvent(new CustomEvent('auth-required'));
  if (!r.ok) throw new Error(data?.detail || `${r.status} ${r.statusText}`);
  return data;
}

export const api = {
  get: (p) => request('GET', p),
  post: (p, b = {}) => request('POST', p, b),
  put: (p, b) => request('PUT', p, b),
  patch: (p, b) => request('PATCH', p, b),
  del: (p) => request('DELETE', p),
  upload: (p, form) => request('POST', p, form, true),
};

// ---------------------------------------------------------------- live room

export const bus = new EventTarget();
export const clientId = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
let room = null;
let connected = false;
let socket = null;
let isPlayer = false;   // this tab's socket plays the audio (server says so in 'player' messages)
let locked = false;     // the server wants the room code before it sends room state
let authGen = 0;        // bumped when the cookies change (join, login, logout), so stale refusals are ignored
let claimWaiter = null;
const subs = new Set();
const notify = () => subs.forEach((f) => f());

// Note when a playback report arrived on *this* device's clock (minus its age when the server sent it),
// so extrapolation never compares the server's clock with ours.
function stamp(stage) {
  return stage && { ...stage, receivedAt: nowSec() - (stage.age || 0) };
}

function connect() {
  const gen = authGen;   // which cookies this socket was opened with
  const url = new URL(appUrl('/ws'));
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  url.searchParams.set('clientId', clientId);
  socket = new WebSocket(url);
  socket.onopen = () => { connected = true; notify(); };
  socket.onclose = (ev) => {
    connected = false;
    isPlayer = false;
    if (claimWaiter) { claimWaiter.reject(new Error('Connection lost. Try again.')); claimWaiter = null; }
    bus.dispatchEvent(new CustomEvent("player-disconnected"));
    if (ev.code === WS_CODE_REQUIRED && gen === authGen) {
      // Not joined, or the host made a new room code: wait for the code (joinRoom reconnects).
      locked = true;
      room = null;
      if (me) me = { ...me, joined: false };  // shows the code page even if the /api/me below fails
      loadMe();
      return;
    }
    notify();
    // A socket opened before joining or logging in: reconnect right away with the new cookie.
    setTimeout(connect, gen === authGen ? 1500 : 0);
  };
  socket.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === 'state') {
      room = { ...msg.state, stage: stamp(msg.state.stage) };
      notify();
    } else if (msg.type === 'position') {
      if (room) { room = { ...room, stage: stamp(msg) }; notify(); }
    } else if (msg.type === 'player') {
      isPlayer = !!msg.you;
      if (claimWaiter) {
        if (msg.you) claimWaiter.resolve(); else claimWaiter.reject(new Error(msg.error || 'Another screen took over playback'));
        claimWaiter = null;
      }
      notify();
    } else if (msg.type === 'toast') {
      toast(msg.text, msg.error);
    }
    bus.dispatchEvent(new CustomEvent(msg.type, { detail: msg }));
  };
}
connect();

export function send(msg) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(msg));
}

/** Ask the server to make this tab the player. Resolves when it is; rejects with the server's reason. */
export function claimPlayer(takeover = false) {
  if (socket?.readyState !== WebSocket.OPEN) return Promise.reject(new Error('Not connected yet. Try again in a moment.'));
  claimWaiter?.reject(new Error('Superseded'));
  return new Promise((resolve, reject) => {
    claimWaiter = { resolve, reject };
    socket.send(JSON.stringify({ type: 'claim', takeover }));
  });
}

// ---------------------------------------------------------------- who am I (host or guest)

let me = null;  // {role: 'host'|'guest', joined (has the room code, or is the host), setupNeeded, setupAllowed}

export async function loadMe() {
  try { me = await request('GET', '/api/me'); }
  catch { me = me || { role: 'guest', joined: false, setupNeeded: false, setupAllowed: false }; }
  notify();
  return me;
}

/** Open the room socket again so the server sees the new cookie (a closed socket reconnects by itself). */
function reconnect() {
  authGen++;
  if (locked) { locked = false; connect(); }
  else socket?.close();   // its onclose reconnects at once, since it was opened before this change
}

/** After login/logout: refresh the role and reconnect so the server sees the new cookie on the socket. */
export async function roleChanged() {
  await loadMe();
  reconnect();
}

/** Join with the room code (typed, or from the QR code's link). Throws the server's message if it's wrong. */
export async function joinRoom(code) {
  await request('POST', '/api/join', { code });
  await loadMe();
  reconnect();
}

export function useMe() {
  const [, force] = useState(0);
  useEffect(() => {
    const f = () => force((x) => x + 1);
    subs.add(f);
    return () => subs.delete(f);
  }, []);
  return me;
}

export function useRoom() {
  const [, force] = useState(0);
  useEffect(() => {
    const f = () => force((x) => x + 1);
    subs.add(f);
    f(); // the socket may have delivered state between first render and subscribing
    return () => subs.delete(f);
  }, []);
  return { room, connected, isPlayer };
}

export function useBus(type, fn, deps = []) {
  useEffect(() => {
    const h = (e) => fn(e.detail);
    bus.addEventListener(type, h);
    return () => bus.removeEventListener(type, h);
  }, deps);
}

export { livePosition, reportAge } from './clock.mjs';

// ---------------------------------------------------------------- toasts

export function toast(text, error = false) {
  bus.dispatchEvent(new CustomEvent('local-toast', { detail: { text, error, id: Math.random() } }));
}

export function guestName() {
  try { return localStorage.getItem('stemroom.name') || ''; } catch { return ''; }
}
export function setGuestName(n) {
  try { localStorage.setItem('stemroom.name', n); } catch { /* private mode */ }
}
