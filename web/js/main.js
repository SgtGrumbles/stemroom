import { html, render, useEffect, useState } from './lib.js';
import { Toasts, TopBar, ConnectionNotice } from './ui.js';
import { QueueView } from './views/queue.js';
import { StageView } from './views/stage.js';
import { StudioView } from './views/studio.js';
import { JoinView, RoomCodeView } from './views/join.js';
import { LoginView, SetupView } from './views/login.js';
import { DisplayView } from './views/display.js';
import { bus, loadMe, useMe, joinRoom } from './api.js';
import { ImportDialog, LibraryView } from './library.js';

function parse() {
  const [path, query] = (location.hash.slice(1) || '/').split('?');
  const parts = path.split('/').filter(Boolean);
  return { parts, params: new URLSearchParams(query || '') };
}

// The QR code's link carries the room code (#/?code=… or #/display?code=…&offset=…). Swap it for the
// guest cookie and take it out of the address bar; other parameters stay.
let linkCodeError = '';
const linkCode = parse().params.get('code');
if (linkCode) {
  const { parts, params } = parse();
  params.delete('code');
  const rest = params.toString();
  history.replaceState(null, '', `${location.pathname}${location.search}#/${parts.join('/')}${rest ? `?${rest}` : ''}`);
  joinRoom(linkCode).catch((e) => { linkCodeError = e.message; loadMe(); });
} else loadMe();
bus.addEventListener('auth-required', () => loadMe());

function App() {
  const [route, setRoute] = useState(parse());
  const me = useMe();
  useEffect(() => {
    const h = () => { setRoute(parse()); window.scrollTo(0, 0); };
    addEventListener('hashchange', h);
    return () => removeEventListener('hashchange', h);
  }, []);
  const [name, arg] = route.parts;
  // "/" is the guest page, so the bare address works for phones. A logged-in host there goes to the Queue;
  // #/join always shows the guest page (old QR codes, or a host checking what guests see).
  const join = name === 'join' || (!name && me?.role !== 'host');
  useEffect(() => { if (!name && me?.role === 'host') location.replace('#/queue'); }, [name, me?.role]);
  // Pages without the TopBar drop the space reserved for it.
  document.body.classList.toggle('no-shell', join || name === 'display' || me?.role !== 'host');
  // Guests (phones and the TV) need the room code first; the host never does.
  if ((join || name === 'display') && !me) return html`<main class="guest"><p class="muted">Connecting…</p></main>`;
  if ((join || name === 'display') && !me.joined) {
    document.title = 'Room code · Stemroom';
    return html`<${RoomCodeView} error=${linkCodeError} /><${Toasts} />`;
  }
  // The join page is for guests who joined with the room code (and the host) and has no TopBar.
  if (join) {
    document.title = 'Join the party · Stemroom';
    return html`<${ConnectionNotice}/><${JoinView} /><${ImportDialog}/><${Toasts} />`;
  }
  // The TV display is silent and read-only (a guest with the room code: its bookmarked link has it).
  if (name === 'display') {
    document.title = 'Display · Stemroom';
    return html`<${DisplayView} />`;
  }
  if (!me) return html`<main class="guest"><p class="muted">Connecting…</p></main>`;
  // Everything else is the host's app. Guests get setup (first run) or the login page.
  if (me.role !== 'host') {
    document.title = 'Stemroom';
    return html`${me.setupNeeded ? html`<${SetupView} allowed=${me.setupAllowed} />` : html`<${LoginView} />`}<${Toasts} />`;
  }
  let view;
  if (name === 'stage') view = null;
  else if (name === 'studio' && arg) view = html`<${StudioView} key=${arg + (route.params.get('mix') || '')} songId=${arg} entryId=${route.params.get('entry')} initialMixId=${route.params.get('mix')} />`;
  else if (name === 'studio') view = html`<div class="page"><div class="page-inner"><p>Choose a song to open its Studio.</p><${LibraryView}/></div></div>`;
  else view = html`<${QueueView} />`;
  document.title = { stage: 'Stage · Stemroom', studio: 'Studio · Stemroom' }[name] || 'Stemroom';
  if (name === 'studio' && arg) { try { localStorage.setItem('stemroom.studio', location.hash); } catch {} }
  return html`<${TopBar} active=${name || 'queue'} studioSong=${arg}/><${ConnectionNotice}/><main>${view}</main><div style=${{display:name==='stage'?'contents':'none'}}><${StageView} active=${name==='stage'}/></div><${ImportDialog}/><${Toasts} />`;
}

render(html`<${App} />`, document.getElementById('app'));
