import { html, render, useEffect, useState } from './lib.js';
import { Toasts, TopBar, ConnectionNotice } from './ui.js';
import { QueueView } from './views/queue.js';
import { StageView } from './views/stage.js';
import { StudioView } from './views/studio.js';
import { JoinView } from './views/join.js';
import { LoginView, SetupView } from './views/login.js';
import { DisplayView } from './views/display.js';
import { bus, loadMe, useMe } from './api.js';
import { ImportDialog, LibraryView } from './library.js';

function parse() {
  const [path, query] = (location.hash.slice(1) || '/').split('?');
  const parts = path.split('/').filter(Boolean);
  return { parts, params: new URLSearchParams(query || '') };
}

loadMe();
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
  // The join page is open to everyone and has no TopBar.
  if (join) {
    document.title = 'Join the party · Stemroom';
    return html`<${ConnectionNotice}/><${JoinView} /><${ImportDialog}/><${Toasts} />`;
  }
  // The TV display is public, silent and read-only.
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
