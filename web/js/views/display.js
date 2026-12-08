// The TV display (#/display): silent and read-only. Lyrics, singer names, up next and the background
// video follow the host's playback reports. It never touches the audio engine, never sends anything
// over the socket and calls no host API, so it needs no login. Click or press F for full screen.
import { html, useState, useEffect, useRef, singersLabel } from '../lib.js';
import { api, useRoom, useBus } from '../api.js';
import { createDisplayClock } from '../clock.mjs';
import { LyricsView } from '../lyrics.js';
import { Avatar, QR, Thumb } from '../ui.js';
import { StageVideo, Names, stageLyrics } from './stage-parts.js';

function extraOffsetMs() {
  // #/display?offset=120 adds to the room's display offset, for one specific screen.
  const q = new URLSearchParams(location.hash.split('?')[1] || '');
  const v = Number(q.get('offset'));
  return Number.isFinite(v) ? v : 0;
}

function Waiting({ room, entry, song }) {
  const [info, setInfo] = useState(null);
  useEffect(() => { if (!entry) api.get('/api/info').then(setInfo).catch(() => {}); }, [entry]);
  if (!entry) {
    return html`<div class="stage-splash">
      <span class="eyebrow amber">The stage is free</span>
      <span class="big">Who's next?</span>
      <span class="song">Scan to add a song from your phone</span>
      ${info && html`<${QR} text=${info.joinUrl} size=${220} label="QR code to add songs" />`}
      ${info && html`<span class="mono muted">${info.joinUrl}</span>`}
    </div>`;
  }
  const st = room.stage || {};
  const job = room.jobs?.[entry.songId];
  let status;
  if (song?.status === 'error' && !job) status = html`<span class="muted">This song couldn't be prepared.</span>`;
  else if (job || (song && song.status !== 'ready')) {
    const pct = Math.round((job?.progress || 0) * 100);
    status = html`<div class="stack" style="gap: 10px; width: min(520px, 80vw)">
      <div class="bar"><div style=${{ width: `${pct}%` }}></div></div>
      <span class="muted">${job?.label || 'Getting it ready'} · ${pct}%</span></div>`;
  } else if (st.entryId === entry.id && st.status === 'ready' && st.countdown != null) {
    status = html`<span class="count">Starting in ${st.countdown}…</span>`;
  } else status = html`<span class="muted">Get ready…</span>`;
  return html`<div class="stage-splash">
    <${Thumb} src=${song?.thumbnail}/><span class="eyebrow amber">Up next</span>
    <span class="big"><${Names} singers=${entry.singers} /></span>
    <span class="song">${song?.title || '…'}${song?.artist ? html` <span class="dim">· ${song.artist}</span>` : ''}</span>
    ${status}
  </div>`;
}

export function DisplayView() {
  const { room } = useRoom();
  const entry = room?.current || null;
  const song = room?.songs?.[entry?.songId];
  const stage = room?.stage;
  const [data, setData] = useState(null);
  const clock = useRef(createDisplayClock()).current;
  const offsetMs = (room?.settings?.displayOffsetMs || 0) + extraOffsetMs();
  const offsetRef = useRef(offsetMs);
  offsetRef.current = offsetMs;

  // Re-anchor the smoothed clock on every report (it ignores reports within 80 ms of its estimate).
  useEffect(() => { if (stage) clock.update(stage); }, [stage]);

  // Lyrics and sections for the current song, once it's ready.
  const version = entry?.assetVersion || 'original';
  useEffect(() => {
    setData(null);
    if (!entry || song?.status !== 'ready') return;
    let cancelled = false;
    api.get(`/api/songs/${entry.songId}?version=${version}`).then((d) => { if (!cancelled) setData(d); }).catch(() => {});
    return () => { cancelled = true; };
  }, [entry?.songId, version, song?.status]);
  useBus('lyrics', (m) => { if (data && m.songId === data.song.id) setData({ ...data, lyrics: m.lyrics }); }, [data]);
  useBus('song', (m) => {
    if (data && m.songId === data.song.id) api.get(`/api/songs/${m.songId}?version=${version}`).then((d) => setData({ ...d, song: data.song })).catch(() => {});
  }, [data]);

  // Follow the host's theme (Ocean Duet until the host picks one); this device's own choice comes back on leaving.
  const theme = room?.settings?.theme || 'duet';
  useEffect(() => {
    document.documentElement.dataset.follow = '1';
    window.StemroomTheme?.show(theme);
  }, [theme]);
  useEffect(() => () => { delete document.documentElement.dataset.follow; window.StemroomTheme?.show(window.StemroomTheme.saved()); }, []);

  // Full screen on click or F; keep the TV awake where the browser allows it.
  useEffect(() => {
    const full = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.())?.catch?.(() => {});
    const key = (e) => { if (e.key === 'f' || e.key === 'F') full(); };
    addEventListener('click', full);
    addEventListener('keydown', key);
    let lock = null;
    const wake = async () => { try { lock = await navigator.wakeLock?.request('screen'); } catch { /* not allowed */ } };
    const visible = () => { if (document.visibilityState === 'visible') wake(); };
    wake();
    document.addEventListener('visibilitychange', visible);
    return () => {
      removeEventListener('click', full); removeEventListener('keydown', key);
      document.removeEventListener('visibilitychange', visible);
      lock?.release?.().catch(() => {});
    };
  }, []);

  if (!room) return html`<div class="stage display"><p class="muted">Connecting…</p></div>`;

  const singing = !!(entry && data && stage?.entryId === entry.id && (stage.status === 'playing' || stage.status === 'paused'));
  const getTime = () => clock.time(offsetRef.current);
  const getRate = () => room.stage?.rate || 1;
  const isPlaying = () => room.stage?.status === 'playing';
  const next = room.queue[0];
  const nextSong = next && room.songs[next.songId];
  const karaoke = !!song?.karaoke;   // the video has the lyrics: show it whole, no lyrics or top bar over it
  const videoMode = karaoke ? 'karaoke' : room.settings.video || 'dim';
  const showVideo = singing && videoMode !== 'off' && song?.source?.type === 'youtube';

  return html`<div class="stage display">
    ${showVideo && html`<${StageVideo} key=${entry.id} songId=${entry.songId} mode=${videoMode} getTime=${getTime} getRate=${getRate} isPlaying=${isPlaying} />`}
    ${!(singing && karaoke) && html`<div class="stage-top">
      <span></span>
      ${singing && html`<div class="stage-title">
        <span class="who"><${Names} singers=${entry.singers} /> ${entry.singers.length > 1 ? 'are' : 'is'} singing</span>
        <span class="song">${song?.title} <span class="muted" style="font-weight: 500">· ${song?.artist}</span></span>
      </div>`}
      ${next ? html`<div class="next-card">
        <${Avatar} name=${next.singers[0]} lg />
        <div class="stack" style="gap: 2px; min-width: 0">
          <span class="eyebrow">Up next · ${singersLabel(next.singers)}</span>
          <span class="ellipsis" style="font-weight: 600; font-size: 16px">${nextSong?.title || '…'}</span>
        </div>
      </div>` : html`<span></span>`}
    </div>`}
    ${singing && karaoke ? html`<div class="karaoke-space"></div>`
      : singing ? html`<${LyricsView} lyrics=${stageLyrics(data, entry)} sections=${data.sections || []} singers=${entry.singers}
        getTime=${getTime} getRate=${getRate} playing=${stage.status === 'playing'} />`
      : html`<${Waiting} room=${room} entry=${entry} song=${song} />`}
  </div>`;
}
