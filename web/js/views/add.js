// "What are we singing?" — paste a link, search YouTube, or (host only) upload a file. Used by host and guests.
import { html, useState, useRef, useEffect, isUrl, fmtTime } from '../lib.js';
import { api, toast } from '../api.js';
import { Icon, Switch } from '../ui.js';
import { finishImport, currentCollection } from '../library.js';

export async function uploadFile(file, singers, addedBy) {
  const fd = new FormData();
  fd.append('file', file);
  fd.append('singers', singers || '');
  fd.append('addedBy', addedBy || '');
  toast(`Uploading ${file.name}…`);
  fd.append('collectionId', currentCollection());
  const result = await finishImport(await api.upload('/api/upload', fd));
  if (!result.cancelled) toast(result.replacement ? 'Preparing replacement. Your original is still available.' : 'Added to the queue');
}

// Karaoke videos already have the lyrics in the picture: no separation, the Stage plays the video.
const isKaraokeTitle = (t) => /karaoke/i.test(t || '');

export function AddSong({ addedBy = 'Host', compact = false, onAdded }) {
  const [text, setText] = useState('');
  const [singers, setSingers] = useState(compact ? addedBy : '');
  const [results, setResults] = useState(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef();
  const [karaoke, setKaraoke] = useState(false);
  const [picked, setPicked] = useState(null);    // the search result tapped, waiting for Add
  const [preview, setPreview] = useState(null);  // title of a pasted link

  // A pasted link: look up its title, show it, and set the karaoke switch from it.
  useEffect(() => {
    setPreview(null);
    const q = text.trim();
    if (!isUrl(q)) return;
    let live = true;
    const t = setTimeout(() => {
      api.post('/api/youtube/info', { url: q })
        .then((info) => { if (live) { setPreview(info); setKaraoke(isKaraokeTitle(info.title)); } })
        .catch(() => {});  // no preview; the switch stays as it is
    }, 350);
    return () => { live = false; clearTimeout(t); };
  }, [text]);

  const pick = (r) => { setPicked(r); setKaraoke(isKaraokeTitle(r.title)); };

  const add = async (body) => {
    setBusy(true);
    try {
      const result = await finishImport(await api.post('/api/queue', { ...body, karaoke, singers: singers || addedBy, addedBy, collectionId: currentCollection() }));
      if (result.cancelled) return;
      setKaraoke(false); setPicked(null); setPreview(null);
      toast(result.replacement ? 'Preparing replacement. Your original is still available.' : 'Added to the queue');
      setText('');
      setResults(null);
      if (!compact) setSingers('');
      onAdded?.();
    } catch (e) {
      toast(e.message, true);
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e) => {
    e.preventDefault();
    const q = text.trim();
    if (!q) return;
    if (isUrl(q)) return add({ url: q });
    setBusy(true);
    setPicked(null);
    try {
      setResults(await api.post('/api/search', { q }));
    } catch (err) {
      toast(err.message, true);
    } finally {
      setBusy(false);
    }
  };

  const onFile = async (e) => {
    const f = e.target.files?.[0];
    e.target.value = '';
    if (!f) return;
    try {
      await uploadFile(f, singers || addedBy, addedBy);
      onAdded?.();
    } catch (err) { toast(err.message, true); }
  };

  return html`<div class="stack" style="gap: 18px">
    <form class="add-form" onSubmit=${submit}>
      <label class="field accent main">
        <${Icon} name=${isUrl(text) || !text ? 'link' : 'search'} size=${22} />
        <input type="text" aria-label="YouTube link or song search" placeholder="Paste a YouTube link or search for a song"
          value=${text} onInput=${(e) => setText(e.target.value)} autocomplete="off" />
      </label>
      <label class="field who">
        <${Icon} name="users" size=${20} />
        <input type="text" aria-label="Who's singing" placeholder=${compact ? 'Your name (& a friend for a duet)' : 'Who\'s singing? (Sam & Lee for a duet)'}
          value=${singers} onInput=${(e) => setSingers(e.target.value)} />
      </label>
      <button class="btn primary lg" type="submit" disabled=${busy || !text.trim()}>
        <${Icon} name=${isUrl(text) ? 'plus' : 'search'} />${busy ? 'Checking song…' : isUrl(text) ? 'Add to queue' : 'Find it'}
      </button>
    </form>
    ${!compact && html`<div class="row wrap" style="gap: 8px 16px; font-size: 15px">
      <button class="btn dashed" type="button" onClick=${() => fileRef.current.click()}><${Icon} name="upload" size=${18} />Upload a file</button>
      <span class="muted">or drop a file anywhere · MP3, WAV, FLAC, M4A, video</span>
    </div>`}
    <input ref=${fileRef} type="file" accept="audio/*,video/*" hidden onChange=${onFile} />
    ${preview && html`<div class="link-preview">
      <img src=${preview.thumbnail} alt="" />
      <span class="stack" style="gap: 2px; min-width: 0">
        <span class="ellipsis" style="font-weight: 600">${preview.title}</span>
        <span class="muted" style="font-size: 13px">${preview.channel}${preview.duration ? ` · ${fmtTime(preview.duration)}` : ''}</span>
      </span>
    </div>`}
    <div class="karaoke-switch">
      <${Switch} id=${compact ? 'k-guest' : 'k-host'} checked=${karaoke} onChange=${setKaraoke} />
      <label for=${compact ? 'k-guest' : 'k-host'}><strong>Karaoke ready</strong>
        <span class="hint">The lyrics are in the video. No separation; the video plays on the Stage.</span></label>
    </div>
    ${results && html`<div class="stack" style="gap: 10px">
      <div class="row" style="justify-content: space-between">
        <span class="eyebrow">Pick the right one</span>
        <button class="btn ghost sm" type="button" onClick=${() => setResults(null)}><${Icon} name="x" size=${16} />Close</button>
      </div>
      ${results.length === 0 && html`<p class="muted" style="margin: 0">Nothing found. Try the artist and song name, or paste a link.</p>`}
      <div class="results">
        ${results.map((r) => html`<button class="result" type="button" disabled=${busy} aria-pressed=${picked?.id === r.id} onClick=${() => pick(r)}>
          <img src=${r.thumbnail} alt="" loading="lazy" />
          <span class="stack" style="gap: 4px; min-width: 0">
            <span class="t">${r.title}</span>
            ${isKaraokeTitle(r.title) && html`<span class="pill karaoke">Karaoke</span>`}
            <span class="muted" style="font-size: 13px">${r.channel}${r.duration ? ` · ${fmtTime(r.duration)}` : ''}</span>
          </span>
        </button>`)}
      </div>
      ${results.length > 0 && html`<button class="btn primary lg pick-add" type="button" disabled=${busy || !picked}
        onClick=${() => add({ videoId: picked.id, title: picked.title, channel: picked.channel })}>
        <${Icon} name="plus" />${busy ? 'Checking song…' : picked ? 'Add to queue' : 'Tap a song first'}</button>`}
    </div>`}
  </div>`;
}
