// Host login, and first-run host setup (only allowed on the server computer itself).
import { html, useState } from '../lib.js';
import { api, roleChanged } from '../api.js';
import { Logo } from '../ui.js';

function Shell({ title, children }) {
  return html`<main class="guest auth-page">
    <div class="row" style="gap: 10px"><${Logo} /><span class="display" style="font-size: 22px; font-weight: 700">Stemroom</span></div>
    <h1>${title}</h1>
    ${children}
  </main>`;
}

const GuestLink = () => html`<p class="hint" style="margin: 0">Here to sing? <a href="#/join"><strong>Join as a guest →</strong></a></p>`;

export function LoginView() {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError('');
    try { await api.post('/api/login', { username, password }); await roleChanged(); }
    catch (err) { setError(err.message); }
    finally { setBusy(false); }
  };
  return html`<${Shell} title="Host login">
    <form class="stack" style="gap: 12px" onSubmit=${submit}>
      <label class="field"><input aria-label="Username" placeholder="Username" autocomplete="username" value=${username} onInput=${(e) => setUsername(e.target.value)} autoFocus /></label>
      <label class="field"><input aria-label="Password" placeholder="Password" type="password" autocomplete="current-password" value=${password} onInput=${(e) => setPassword(e.target.value)} /></label>
      ${error && html`<p class="pill err" role="alert">${error}</p>`}
      <button class="btn primary lg" type="submit" disabled=${busy || !username || !password}>${busy ? 'Logging in…' : 'Log in'}</button>
    </form>
    <${GuestLink} />
  </${Shell}>`;
}

export function SetupView({ allowed }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  if (!allowed) {
    return html`<${Shell} title="Almost ready">
      <p>Host setup isn't finished yet. Open Stemroom on the server computer
        (<span class="mono">http://localhost:8765</span>) to create the host account.</p>
      <${GuestLink} />
    </${Shell}>`;
  }
  const mismatch = confirm && password !== confirm;
  const submit = async (e) => {
    e.preventDefault();
    if (password !== confirm) return;
    setBusy(true); setError('');
    try { await api.post('/api/setup', { username, password }); await roleChanged(); }
    catch (err) { setError(err.message); }
    finally { setBusy(false); }
  };
  return html`<${Shell} title="Create the host account">
    <p class="hint" style="margin: 0">The host runs the queue, Studio and Stage. Guests join without a password.</p>
    <form class="stack" style="gap: 12px" onSubmit=${submit}>
      <label class="field"><input aria-label="Username" placeholder="Username" autocomplete="username" maxlength="40" value=${username} onInput=${(e) => setUsername(e.target.value)} autoFocus /></label>
      <label class="field"><input aria-label="Password" placeholder="Password (8 or more characters)" type="password" autocomplete="new-password" value=${password} onInput=${(e) => setPassword(e.target.value)} /></label>
      <label class="field"><input aria-label="Confirm password" placeholder="Confirm password" type="password" autocomplete="new-password" value=${confirm} onInput=${(e) => setConfirm(e.target.value)} /></label>
      ${mismatch && html`<p class="hint" role="alert" style="margin: 0">The passwords don't match.</p>`}
      ${error && html`<p class="pill err" role="alert">${error}</p>`}
      <button class="btn primary lg" type="submit" disabled=${busy || !username.trim() || password.length < 8 || password !== confirm}>${busy ? 'Creating…' : 'Create host account'}</button>
    </form>
  </${Shell}>`;
}
