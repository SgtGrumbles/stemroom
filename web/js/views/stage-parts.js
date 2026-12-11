// Pieces shared by the Stage (host, plays audio) and the TV display (silent, read-only).
import { html, useState, useEffect, useRef, SINGER_COLORS } from '../lib.js';
import { appUrl } from '../urls.mjs';
import { QR, RoomCode } from '../ui.js';

/** "The stage is free": the join QR code with the room code beside it, for people who'd rather type. */
export function JoinSplash({ info, address = true }) {
  return html`<div class="stage-splash">
    <span class="eyebrow amber">The stage is free</span>
    <span class="big">Who's next?</span>
    <span class="song">Scan to add a song from your phone</span>
    ${info && html`<div class="row wrap" style="gap: 32px; justify-content: center; align-items: center">
      <${QR} text=${info.joinUrl} size=${220} label="QR code to add songs" />
      <${RoomCode} code=${info.code} />
    </div>`}
    ${info && address && html`<span class="mono muted">${info.url}/</span>`}
  </div>`;
}

// Many music videos have black bars baked into the picture. Like KTVibes: sample a few frames on a
// tiny canvas, find the near-black rows/columns at each edge, then zoom just past them so the picture
// fills the stage. The smallest bars seen win, so a dark scene can't over-crop; mostly black frames
// (fades, title cards) are ignored. Returns a cleanup function.
export function cropBars(v) {
  const probe = document.createElement('canvas');
  probe.width = 160; probe.height = 90;
  const ctx = probe.getContext('2d', { willReadFrequently: true });
  let bars = null, samples = 0, lastSample = 0;
  const apply = () => {
    if (!bars || !v.videoWidth) return;
    const W = v.clientWidth, H = v.clientHeight, w = v.videoWidth, h = v.videoHeight;
    const cw = w * (1 - bars.left - bars.right), ch = h * (1 - bars.top - bars.bottom);
    const full = Math.max(W / w, H / h), crop = Math.max(W / cw, H / ch) * 1.01, scale = crop / full;
    const dx = (bars.right - bars.left) / 2 * w * crop, dy = (bars.bottom - bars.top) / 2 * h * crop;
    v.style.transform = scale > 1.01 ? `translate(${dx}px, ${dy}px) scale(${scale})` : '';
  };
  const sample = () => {
    try { ctx.drawImage(v, 0, 0, 160, 90); } catch { return; }
    let data;
    try { data = ctx.getImageData(0, 0, 160, 90).data; } catch { return; }  // cross-origin video
    const dark = (x0, y0, x1, y1) => {
      for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
        const i = (y * 160 + x) * 4;
        if (data[i] + data[i + 1] + data[i + 2] > 72) return false;
      }
      return true;
    };
    let top = 0, bottom = 0, left = 0, right = 0;
    while (top < 45 && dark(0, top, 160, top + 1)) top++;
    while (bottom < 45 && dark(0, 89 - bottom, 160, 90 - bottom)) bottom++;
    while (left < 80 && dark(left, 0, left + 1, 90)) left++;
    while (right < 80 && dark(159 - right, 0, 160 - right, 90)) right++;
    if (top + bottom > 60 || left + right > 110) return;
    const found = { top: top / 90, bottom: bottom / 90, left: left / 160, right: right / 160 };
    bars = bars ? Object.fromEntries(Object.keys(found).map((k) => [k, Math.min(bars[k], found[k])])) : found;
    samples++;
    apply();
  };
  const onTime = () => {
    if ((samples < 8 && v.currentTime - lastSample > 1.5) || v.currentTime < lastSample) { lastSample = v.currentTime; sample(); }
  };
  const reset = () => { bars = null; samples = 0; lastSample = 0; v.style.transform = ''; };
  v.addEventListener('timeupdate', onTime);
  v.addEventListener('loadstart', reset);
  const ro = new ResizeObserver(apply);
  ro.observe(v);
  return () => { v.removeEventListener('timeupdate', onTime); v.removeEventListener('loadstart', reset); ro.disconnect(); };
}

// The song's muted music video behind the lyrics (downloaded by the server; 404 = plain background).
// The caller supplies the clock (Stage: the audio engine; display: the host's reported position):
// the video follows its speed and is pulled back when it drifts.
// mode 'karaoke': the video *is* the lyrics, so it is shown whole (no crop, no shade, letterboxed).
export function StageVideo({ songId, mode, getTime, getRate, isPlaying }) {
  const crop = mode !== 'karaoke';
  // The sync loop below is set up once, so it reads the clock through a ref: the display's
  // isPlaying/getRate close over the room state of each render, and a stale one never sees a pause.
  const clock = useRef(null);
  clock.current = { getTime, getRate, isPlaying };
  const ref = useRef(null);
  const [ok, setOk] = useState(true);
  useEffect(() => {
    const t = setInterval(() => {
      const v = ref.current;
      if (!v || v.readyState < 2 || v.seeking) return;
      const { getTime, getRate, isPlaying } = clock.current;
      const target = getTime(), rate = getRate(), playing = isPlaying();
      if (v.duration && target >= v.duration - 0.1) { if (!v.paused) v.pause(); return; }
      if (v.playbackRate !== rate) v.playbackRate = rate;
      if (Math.abs(v.currentTime - target) > 0.15) v.currentTime = target;
      if (playing && v.paused) v.play().catch(() => {});
      else if (!playing && !v.paused) v.pause();
    }, 250);
    return () => clearInterval(t);
  }, []);
  useEffect(() => (crop && ref.current ? cropBars(ref.current) : undefined), [ok, crop]);
  if (!ok) return null;
  return html`<div class=${'stage-video ' + mode} aria-hidden="true">
    <video ref=${ref} muted playsinline preload="auto" src=${appUrl(`/media/${songId}/video.mp4`)} onError=${() => setOk(false)}></video>
    ${crop && html`<div class="stage-video-shade"></div>`}
  </div>`;
}

export function Names({ singers }) {
  return html`${singers.map((n, i) => html`${i > 0 && html`<span style="color: var(--text-2)">${i === singers.length - 1 ? ' & ' : ', '}</span>`}<span style=${{ color: singers.length > 1 ? SINGER_COLORS[i] : 'var(--cream)' }}>${n}</span>`)}`;
}

/** The song's lyrics with each line's duet part from the queued mix snapshot. */
export function stageLyrics(data, entry) {
  return data && { ...data.lyrics, lines: (data.lyrics?.lines || []).map((l, i) => ({ ...l, singer: entry?.mixSnapshot?.duet?.[i] ?? null })) };
}
