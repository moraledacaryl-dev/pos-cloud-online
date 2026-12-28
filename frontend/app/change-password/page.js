'use client';

import { workDestination } from '../../lib/workReturn.mjs';
import { ROUTE_ITEMS, defaultRouteForUser, routeCanAccess } from '../../lib/routes';
import { useState } from 'react';
import { changePassword, logoutSession } from '../../lib/api';


export default function ChangePasswordPage() {
  const [form, setForm] = useState({ current_password: '', new_password: '', confirm: '' });
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event) {
    event.preventDefault();
    setError('');
    if (form.new_password !== form.confirm) {
      setError('The new passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      const result = await changePassword({ current_password: form.current_password, new_password: form.new_password });
      window.location.replace(workDestination(result.user, window.location.search, ROUTE_ITEMS, routeCanAccess, defaultRouteForUser));
    } catch (e) {
      setError(e.message || 'Could not change the password. Please try again.');
      setBusy(false);
    }
  }

  async function signOut() {
    setBusy(true);
    try { await logoutSession(); }
    finally { window.location.replace('/login'); }
  }

  return <main className="pos-login pos-password-setup">
    <div className="login-identity" aria-hidden="true">
      <div className="login-wordmark">Hidden Oasis <span>POS</span></div>
      <div className="login-orbit"><span /><span /><span /><div className="login-symbol">HO<span>POINT OF SALE</span></div></div>
      <div className="login-identity-footer"><span>Secure access</span></div>
    </div>
    <section className="pos-login-card">
      <div className="login-small-mark">HO</div>
      <div><div className="eyebrow">Hidden Oasis POS · First sign-in</div><h1>Change your temporary password</h1></div>
      <p className="muted">Create a personal password only you know to open your workspace.</p>
      <form className="login-form" onSubmit={submit}>
        <label className="field">Temporary password<input autoComplete="current-password" required type={show ? 'text' : 'password'} maxLength={256} value={form.current_password} onChange={e => setForm(prev => ({ ...prev, current_password: e.target.value }))} /></label>
        <label className="field">New password<input autoComplete="new-password" required type={show ? 'text' : 'password'} minLength={12} maxLength={256} value={form.new_password} onChange={e => setForm(prev => ({ ...prev, new_password: e.target.value }))} aria-describedby="password-tip" /></label>
        <p id="password-tip" className="small muted">At least 12 characters. Include three of: uppercase, lowercase, numbers, symbols.</p>
        <label className="field">Confirm new password<input autoComplete="new-password" required type={show ? 'text' : 'password'} minLength={12} maxLength={256} value={form.confirm} onChange={e => setForm(prev => ({ ...prev, confirm: e.target.value }))} /></label>
        <label className="password-visibility"><input type="checkbox" checked={show} onChange={e => setShow(e.target.checked)} /> Show passwords</label>
        {error && <p className="error-text" role="alert">{error}</p>}
        <button className="primary" disabled={busy} type="submit">{busy ? 'Please wait…' : 'Save password & open POS'}</button>
        <button className="secondary" disabled={busy} type="button" onClick={signOut}>Sign out</button>
      </form>
      <small className="login-credit">Forgot the temporary password? Ask the owner for a reset.</small>
    </section>
  </main>;
}
