'use client';

import { taskRequest } from '../../lib/posTask';

import { useEffect, useRef, useState } from 'react';
import { logoutSession } from '../../lib/api';
import { clearLastReceipt } from '../../lib/receipt';
import { useCurrentUser } from '../../lib/useCurrentUser';

const drinks = { brewed_coffee: 'Brewed coffee', sikwate: 'Sikwate' };
const labels = { planned: 'Ready to send', reserved: 'Order pending', ticketed: 'Order sent' };

function Workspace({ user }) {
  const storageKey = 'reception.breakfast.pending.v1.' + user.id;
  const [data, setData] = useState(null);
  const [roomId, setRoomId] = useState('');
  const [selected, setSelected] = useState([]);
  const [pending, setPending] = useState(null);
  const [status, setStatus] = useState('Loading');
  const [error, setError] = useState('');
  const [sent, setSent] = useState('');
  const [busy, setBusy] = useState(false);
  const working = useRef(false);
  const [signOutState, setSignOutState] = useState('ready');

  async function load() {
    setData(null); setStatus('Loading'); setError(''); setSelected([]);
    try {
      const next = await taskRequest(user, '/reception-breakfast/plans');
      const saved = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
      setPending(saved);
      setRoomId(current => next.rooms.some(room => String(room.booking_id) === current) ? current : '');
      setData(next); setStatus('Ready');
    } catch (e) {
      setStatus(e.status === 403 ? 'Access restricted' : 'Unavailable');
      setError(e.message || 'Ask the owner to check breakfast access.');
    }
  }
  useEffect(() => { void load(); }, []);
  const room = data?.rooms.find(row => String(row.booking_id) === roomId);
  const pendingShiftChanged = !!(pending && data &&
    (pending.expected_session_id !== data.session_id || pending.service_date !== data.service_date));
  async function send() {
    if (working.current || !data || pendingShiftChanged) return;
    working.current = true; setBusy(true); setError(''); setSent('');
    try {
      const body = pending || {
        client_request_id: crypto.randomUUID(), booking_id: room.booking_id,
        service_date: data.service_date, expected_session_id: data.session_id,
        choices: room.plans.filter(p => selected.includes(p.guest_slot) && p.status === 'planned')
          .map(p => ({ guest_slot: p.guest_slot, revision: p.revision })),
      };
      if (!body.choices.length) return;
      sessionStorage.setItem(storageKey, JSON.stringify(body)); setPending(body);
      const result = await taskRequest(user, '/reception-breakfast/send', { method: 'POST', body: JSON.stringify(body) });
      sessionStorage.removeItem(storageKey); setPending(null);
      setSent('Order sent · ' + result.order_no);
      await load();
    } catch (e) {
      setError((e.message || 'Order could not be confirmed.') + ' Retry the original request, or ask the owner to reconcile it. Do not start another order.');
    } finally {
      setBusy(false); working.current = false;
    }
  }
  async function signOut() {
    if (working.current) return;
    working.current = true; setSignOutState('pending');
    try {
      await logoutSession();
      clearLastReceipt();
      window.location.replace('/login');
    } catch {
      working.current = false;
      setSignOutState('failed');
    }
  }
  if (signOutState !== 'ready') return <section className="section stack">
    <h1>Sign out of POS</h1>
    {signOutState === 'pending' ? <p role="status">Signing out…</p> : <><p role="alert">Sign out failed. Do not hand over this device. Try again.</p>
      <button className="primary" type="button" onClick={signOut}>Try signing out again</button></>}
  </section>;
  return <div className="stack">
    <section className="section stack">
      <h1>Reception breakfast</h1><strong>{user.full_name || user.username}</strong>
      <p className="muted">Send saved included breakfast choices to the kitchen and drink station. Additional meals and paid add-ons go through the cashier.</p>
      {data && <p>{data.service_date} · {data.shift}</p>}
      <p role="status">{status}</p>
      {sent && <p role="status">{sent}</p>}
      {error && <p role="alert" className="error-text">{error}</p>}
      <button className="secondary" disabled={busy} onClick={load}>Refresh plans</button>
    </section>
    {data && pending ? <section className="section stack">
      <h2>Saved send request</h2>
      {pendingShiftChanged ? <p role="alert" className="error-text">The original breakfast shift cannot be verified. Ask the authorized cashier or owner to reconcile the saved request. Do not start another order.</p> : <>
        <p>Recover the original order before starting another.</p>
        <button className="primary" disabled={busy} onClick={send}>Retry original order</button>
      </>}
    </section> : data && <section className="section stack">
      {!data.rooms.length ? <p>No saved included breakfasts for today.</p> : <>
        <label className="field">Room<select aria-label="Room" value={roomId} disabled={busy} onChange={e => { setRoomId(e.target.value); setSelected([]); }}>
          <option value="">Choose a room</option>
          {data.rooms.map(row => <option key={row.booking_id} value={row.booking_id}>{row.room_name || 'Room'} · Booking {row.booking_id}</option>)}
        </select></label>
        {room?.plans.map(plan => <div className="card stack" key={plan.guest_slot}>
          <strong>Guest {plan.guest_slot} · {labels[plan.status]}</strong>
          <p>{plan.meal_name} · {drinks[plan.drink_choice] || 'Included drink'}</p>
          {plan.status === 'planned' && <label className="row"><input type="checkbox" aria-label={'Select guest ' + plan.guest_slot} disabled={busy} checked={selected.includes(plan.guest_slot)}
            onChange={e => setSelected(current => e.target.checked ? [...current, plan.guest_slot] : current.filter(slot => slot !== plan.guest_slot))}/>Select for kitchen</label>}
        </div>)}
        <button className="primary" disabled={busy || !selected.length || !room} onClick={send}>{busy ? 'Sending…' : 'Send selected breakfasts'}</button>
      </>}
    </section>}
    <div className="row wrap"><a className="button-link secondary" href="/account">My POS tasks</a>
      <button className="secondary" disabled={busy} onClick={signOut}>Sign out of POS</button>
    </div>
  </div>;
}

export default function ReceptionBreakfastPage() {
  const { user } = useCurrentUser();
  return user?.id ? <Workspace key={user.id} user={user}/> : null;
}
