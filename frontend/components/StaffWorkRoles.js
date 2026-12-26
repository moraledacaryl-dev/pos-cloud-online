'use client';

import { useEffect, useState } from 'react';
import { fetchUsers, request } from '../lib/api';
import { useCurrentUser } from '../lib/useCurrentUser';

const roles = { staff: 'Staff (login only)', kitchen: 'Kitchen', barista: 'Barista', kitchen_barista: 'Kitchen + Barista', cafe: 'Café' };

export default function StaffWorkRoles() {
  const { user } = useCurrentUser();
  const owner = user?.role === 'owner';
  const [rows, setRows] = useState([]);
  const [employee, setEmployee] = useState('');
  const [choice, setChoice] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    const [users, links] = await Promise.all([fetchUsers(), request('/integrations/staff/user-links')]);
    const linked = new Map(links.filter(x => x.staff_identity?.active === true).map(x => [x.user_id, x.staff_identity]));
    setRows(users.filter(u => u.is_active && linked.has(u.id) && Object.hasOwn(roles, u.role))
      .map(u => ({ ...u, name: linked.get(u.id).display_name })));
  }

  useEffect(() => {
    if (owner) load().catch(() => setError('Could not load staff roles.'));
  }, [owner]);

  if (!owner) return null;
  const selected = rows.find(r => String(r.id) === employee);
  return <section className="section stack">
    <h2>Staff work roles</h2>
    <p className="muted">Choose what each employee does. Kitchen + Barista uses both sets of access above, including POS when Barista POS terminal is on.</p>
    <form className="form-grid" onSubmit={async e => {
      e.preventDefault();
      if (!selected || !choice || choice === selected.role || busy) return;
      setBusy(true); setNotice(''); setError('');
      try {
        const result = await request('/auth/users/' + selected.id + '/work-role', { method: 'PUT', body: JSON.stringify({ role: choice }) });
        if (result.id !== selected.id || result.role !== choice) throw new Error('Role not confirmed.');
        await load();
        setNotice('Work role saved. Staff may need to sign in again.');
      } catch (e) { setError(e.message || 'Could not save work role.'); }
      finally { setBusy(false); }
    }}>
      <label className="field">Employee<select disabled={busy} value={employee} onChange={e => {
        setEmployee(e.target.value); setChoice(rows.find(r => String(r.id) === e.target.value)?.role || ''); setNotice(''); setError('');
      }}><option value="">Choose employee</option>{rows.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</select></label>
      <label className="field">Work role<select disabled={!selected || busy} value={choice} onChange={e => setChoice(e.target.value)}><option value="">Choose role</option>{Object.entries(roles).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <button type="submit" className="primary" disabled={!selected || !choice || choice === selected.role || busy}>{busy ? 'Saving…' : 'Save staff work role'}</button>
    </form>
    {notice && <p className="notice-text" role="status">{notice}</p>}
    {error && <p className="error-text" role="alert">{error}</p>}
  </section>;
}
