'use client';

import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { scopedKdsRequest } from '../lib/api';
import { useCurrentUser } from '../lib/useCurrentUser';
import { operatorKey } from '../lib/workReturn.mjs';

const destinations = { Register: '/registers', 'Manila shift': '/sessions', 'Kitchen menu': '/catalog', 'Named list': '/users' };

function Login({ person }) {
  return <li>
    <strong>{person.login}</strong> · {person.active_staff ? 'Active staff login' : 'Check active staff role'}
    <br />{person.staff_name ? `Staff link · ${person.staff_name}` : 'Check active Staff link'}
    {' · '}{person.password_pending ? 'First password change needed' : 'Password setup complete'}
  </li>;
}

function OwnerCheck({ user }) {
  const [snapshot, setSnapshot] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef(null);

  useEffect(() => {
    function clear() {
      pending.current?.abort();
      setSnapshot(null);
    }
    window.addEventListener('pagehide', clear);
    document.addEventListener('visibilitychange', clear);
    return () => {
      window.removeEventListener('pagehide', clear);
      document.removeEventListener('visibilitychange', clear);
      pending.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (!snapshot) return;
    const expiry = setTimeout(() => setSnapshot(null), 60000);
    return () => clearTimeout(expiry);
  }, [snapshot]);

  async function check() {
    if (busy) return;
    setBusy(true);
    setError('');
    setSnapshot(null);
    const controller = new AbortController();
    pending.current = controller;
    try {
      const data = await scopedKdsRequest('/system-settings?breakfast_check=true', { signal: controller.signal }, user);
      if (!data?.checks || !Array.isArray(data.people)) throw new Error();
      if (!controller.signal.aborted) setSnapshot(data);
    } catch (e) {
      if (!controller.signal.aborted) setError(e.status === 409 ? 'Account changed. Reopen Settings.' : 'Check unavailable. Try again.');
    } finally {
      setBusy(false);
    }
  }

  const listed = snapshot?.people.filter(person => person.listed) || [];
  const others = snapshot?.people.filter(person => !person.listed) || [];
  return <section className="section" aria-label="Reception breakfast" style={{ overflowWrap: 'anywhere' }}>
    <div className="toolbar">
      <div>
        <h2>Reception breakfast</h2>
        <p className="muted">Check saved breakfast plans and staff access. Read only.</p>
      </div>
      <button type="button" className="secondary" disabled={busy} onClick={check}>
        {busy ? 'Checking…' : snapshot ? 'Check again' : 'Check setup'}
      </button>
    </div>
    {error && <p role="alert" className="error-text">{error}</p>}
    {snapshot && <>
      <p role="status" className="muted">Service date · {snapshot.day} · Results clear after one minute.</p>
      <dl style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 13rem), 1fr))', gap: 16 }}>
        {Object.entries(snapshot.checks).map(([label, value]) => <div key={label}>
          <dt className="muted">{destinations[label]
            ? <Link prefetch={false} href={destinations[label]} style={{ textDecoration: 'underline' }}>{label}</Link>
            : label}</dt>
          <dd style={{ margin: 0 }}><strong>{value}</strong></dd>
        </div>)}
      </dl>
      <h3>Named reception logins</h3>
      {listed.length ? <ul className="stack">{listed.map(p => <Login key={p.login} person={p} />)}</ul>
        : <p>No matching named logins.</p>}
      {others.length > 0 && <details>
        <summary style={{ cursor: 'pointer', paddingBlock: 12 }}>Staff logins outside the list ({others.length})</summary>
        <ul className="stack">{others.map(p => <Login key={p.login} person={p} />)}</ul>
      </details>}
    </>}
  </section>;
}

export default function BreakfastReadiness() {
  const { user } = useCurrentUser();
  return user?.role === 'owner' ? <OwnerCheck key={operatorKey(user)} user={user} /> : null;
}
