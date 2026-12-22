'use client';

import { useEffect, useMemo, useState } from 'react';
import { createUser, fetchRoles, fetchUsers, request, updateUser } from '../../lib/api';
import ActionModal from '../../components/ActionModal';

const blankForm = { id: null, username: '', password: '', full_name: '', role: 'cashier', role_ids: [], is_active: true, staff_identity_id: '' };

export default function UsersPage() {
  const [users, setUsers] = useState([]);
  const [roles, setRoles] = useState([]);
  const [staffIdentities, setStaffIdentities] = useState([]);
  const [userLinks, setUserLinks] = useState([]);
  const [q, setQ] = useState('');
  const [form, setForm] = useState(blankForm);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [pendingArchive, setPendingArchive] = useState(null);

  async function loadAll() {
    try {
      const [userRows, roleRows, identityRows, linkRows] = await Promise.all([
        fetchUsers(), fetchRoles(), request('/integrations/staff/identities'), request('/integrations/staff/user-links'),
      ]);
      setUsers(Array.isArray(userRows) ? userRows : []);
      setRoles(Array.isArray(roleRows) ? roleRows : []);
      setStaffIdentities(Array.isArray(identityRows) ? identityRows : []);
      setUserLinks(Array.isArray(linkRows) ? linkRows : []);
    } catch (e) { setError(e.message || 'Failed to load users.'); }
  }

  useEffect(() => { loadAll().catch(console.error); }, []);

  const filteredUsers = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!needle) return users;
    return users.filter((row) => {
      const linked = userLinks.find((link) => link.user_id === row.id)?.staff_identity;
      return [row.username, row.full_name, row.role, linked?.employee_code, linked?.display_name, ...(row.roles || []).map((r) => r.name)].some((v) => String(v || '').toLowerCase().includes(needle));
    });
  }, [users, userLinks, q]);
  const primaryRoleId = useMemo(() => roles.find((row) => row.code === form.role)?.id || null, [roles, form.role]);
  const workspaceRole = ['kitchen', 'cafe', 'barista'].includes(form.role);
  const canSaveUser = !!form.username.trim() && (!!form.id || !!form.password.trim()) && (form.role_ids || []).length > 0;

  useEffect(() => {
    if (!primaryRoleId || (form.role_ids || []).includes(primaryRoleId)) return;
    setForm((prev) => ({ ...prev, role_ids: [...(prev.role_ids || []), primaryRoleId] }));
  }, [primaryRoleId, form.role_ids]);

  async function handleSubmit(event) {
    event.preventDefault();
    setError(''); setNotice('');
    try {
      if (!(form.role_ids || []).length) return setError('Assign at least one permission role before saving.');
      const payload = { ...form, role_ids: (form.role_ids || []).map(Number) };
      if (!payload.password) delete payload.password;
      delete payload.staff_identity_id;
      let saved;
      if (form.id) {
        saved = await updateUser(form.id, payload);
        setNotice(payload.password ? 'Temporary password set. They must change it when they sign in.' : 'User updated.');
      } else {
        saved = await createUser(payload);
        setNotice('User created. They must change their temporary password when they sign in.');
      }
      const userId = form.id || saved?.id;
      if (userId) await request(`/integrations/staff/user-links/${userId}`, { method: 'PUT', body: JSON.stringify({ staff_identity_id: form.staff_identity_id ? Number(form.staff_identity_id) : null }) });
      setForm(blankForm);
      await loadAll();
    } catch (e) { setError(e.message || 'Failed to save user.'); }
  }

  function toggleRole(roleId) {
    setForm((prev) => {
      const exists = (prev.role_ids || []).includes(roleId);
      if (exists && roleId === primaryRoleId) return prev;
      return { ...prev, role_ids: exists ? prev.role_ids.filter((id) => id !== roleId) : [...prev.role_ids, roleId] };
    });
  }

  function editUser(row) {
    const linked = userLinks.find((link) => link.user_id === row.id);
    setForm({ id: row.id, username: row.username, password: '', full_name: row.full_name || '', role: row.role || 'cashier', role_ids: row.role_ids || [], is_active: !!row.is_active, staff_identity_id: linked?.staff_identity_id || '' });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async function archiveUser(row) {
    setError(''); setNotice('');
    try {
      await updateUser(row.id, { is_active: !row.is_active });
      setNotice(`User ${row.is_active ? 'archived' : 'reactivated'}.`);
      await loadAll();
    } catch (e) { setError(e.message || 'Failed to update user status.'); }
  }

  function linkedIdentity(row) {
    return userLinks.find((link) => link.user_id === row.id)?.staff_identity || null;
  }

  return (
    <div className="stack users-page">
      <section className="section">
        <div className="toolbar">
          <div>
            <h1>Users</h1>
            <p className="muted">POS login credentials and permissions stay local. Link each staff account to the canonical Staff/Payroll identity for cross-app accountability.</p>
          </div>
          <input placeholder="Search users" value={q} onChange={(e) => setQ(e.target.value)} style={{ width: 220 }} />
        </div>
        {!!notice && <p className="notice-text" style={{ marginTop: 8 }}>{notice}</p>}
        {!!error && <p className="error-text" style={{ marginTop: 8 }}>{error}</p>}
      </section>

      <details className="section admin-create-disclosure" open={!!form.id}>
        <summary><span><strong>{form.id ? 'Edit user' : 'Add a POS user'}</strong><small>Credentials, staff link, and permissions</small></span><span className="summary-action">{form.id ? 'Editing' : 'Open form'}</span></summary>
        <p className="muted">New and reset passwords are temporary. Staff choose a personal password on their next sign-in.</p>
        <form className="form-grid" style={{ marginTop: 12 }} onSubmit={handleSubmit}>
          <label className="field">Username<input required value={form.username} disabled={!!form.id} onChange={(e) => setForm((prev) => ({ ...prev, username: e.target.value }))} /></label>
          <label className="field">Temporary password<input required={!form.id} minLength={12} maxLength={256} autoComplete="new-password" type="password" placeholder={form.id ? 'Leave blank to keep current password' : 'At least 12 characters'} value={form.password} onChange={(e) => setForm((prev) => ({ ...prev, password: e.target.value }))} /></label>
          <label className="field">Full Name<input value={form.full_name} onChange={(e) => setForm((prev) => ({ ...prev, full_name: e.target.value }))} /></label>
          <label className="field">Primary Role<select value={form.role} onChange={(e) => setForm((prev) => ({ ...prev, role: e.target.value }))}>{['owner', 'manager', 'cashier', 'kitchen', 'cafe', 'barista'].map((role) => <option key={role} value={role}>{role === 'cafe' ? 'Café' : role === 'barista' ? 'Barista' : role}</option>)}</select></label>
          <label className="field">Staff Identity<select value={form.staff_identity_id} onChange={(e) => setForm((prev) => ({ ...prev, staff_identity_id: e.target.value }))}><option value="">Not linked</option>{staffIdentities.map((identity) => { const taken = identity.linked_user_id && identity.linked_user_id !== form.id; return <option key={identity.id} value={identity.id} disabled={taken}>{identity.employee_code} · {identity.display_name}{identity.department ? ` · ${identity.department}` : ''}{!identity.active ? ' · inactive' : ''}{taken ? ' · linked' : ''}</option>; })}</select></label>
          <label className="field">Active<select value={String(!!form.is_active)} onChange={(e) => setForm((prev) => ({ ...prev, is_active: e.target.value === 'true' }))}><option value="true">Active</option><option value="false">Inactive</option></select></label>
          <div style={{ gridColumn: '1 / -1' }}>
            <div className="small muted" style={{ marginBottom: 8 }}>Assigned roles</div>
            {workspaceRole && <p className="small muted">This primary role uses workspace permissions from Settings.</p>}
            <div className="row wrap">{roles.map((row) => <button key={row.id} type="button" className={`stat-chip ${(form.role_ids || []).includes(row.id) ? 'active' : ''}`} aria-pressed={(form.role_ids || []).includes(row.id)} disabled={row.id === primaryRoleId || workspaceRole} title={row.id === primaryRoleId ? 'The primary role is always assigned.' : undefined} onClick={() => toggleRole(row.id)}>{row.name}</button>)}</div>
          </div>
          <div className="row wrap"><button className="primary" type="submit" disabled={!canSaveUser}>{form.id ? 'Update User' : 'Save User'}</button>{form.id && <button type="button" className="secondary" onClick={() => setForm(blankForm)}>Cancel Edit</button>}</div>
        </form>
      </details>

      <section className="section">
        <h2>Current Users</h2>
        <table className="table users-table" tabIndex={0} aria-label="Current users" style={{ marginTop: 10 }}>
          <thead><tr><th>Username</th><th>Name</th><th>Staff Identity</th><th>Primary Role</th><th>Assigned Roles</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody>
            {filteredUsers.map((row) => {
              const linked = linkedIdentity(row);
              return <tr key={row.id}><td>{row.username}</td><td>{row.full_name || '-'}</td><td>{linked ? <><strong>{linked.employee_code}</strong><div className="small muted">{linked.display_name}</div></> : <span className="muted">Not linked</span>}</td><td>{row.role}</td><td>{(row.roles || []).map((role) => role.name).join(', ') || '-'}</td><td><span className={`badge ${row.is_active ? 'success' : 'warn'}`}>{row.is_active ? 'active' : 'inactive'}</span>{row.must_change_password && <div className="small muted">Password change needed</div>}</td><td><div className="row wrap"><button type="button" className="secondary" onClick={() => editUser(row)}>Edit</button><button type="button" className="secondary" onClick={() => setPendingArchive(row)}>{row.is_active ? 'Archive' : 'Reactivate'}</button></div></td></tr>;
            })}
            {!filteredUsers.length && <tr><td colSpan="7" className="muted">No users found.</td></tr>}
          </tbody>
        </table>

        <div className="users-card-list" aria-label="Current users mobile list">
          {filteredUsers.map((row) => {
            const linked = linkedIdentity(row);
            return (
              <article className="user-mobile-card" key={row.id}>
                <div className="user-mobile-card-head"><div><strong>{row.full_name || row.username}</strong><div className="small muted">@{row.username}</div></div><span className={`badge ${row.is_active ? 'success' : 'warn'}`}>{row.is_active ? 'active' : 'inactive'}</span></div>
                <dl className="user-mobile-meta">
                  {row.must_change_password && <div><dt>Password</dt><dd>Change needed</dd></div>}
                  <div><dt>Staff Identity</dt><dd>{linked ? <><strong>{linked.employee_code}</strong><span>{linked.display_name}</span></> : 'Not linked'}</dd></div>
                  <div><dt>Primary Role</dt><dd>{row.role}</dd></div>
                  <div><dt>Assigned Roles</dt><dd>{(row.roles || []).map((role) => role.name).join(', ') || '-'}</dd></div>
                </dl>
                <div className="row wrap user-mobile-actions"><button type="button" className="secondary" onClick={() => editUser(row)}>Edit</button><button type="button" className="secondary" onClick={() => setPendingArchive(row)}>{row.is_active ? 'Archive' : 'Reactivate'}</button></div>
              </article>
            );
          })}
          {!filteredUsers.length && <p className="muted">No users found.</p>}
        </div>
      </section>

      <style jsx>{`
        .users-card-list { display: none; }
        @media (max-width: 760px) {
          .users-table { display: none; }
          .users-card-list { display: grid; gap: 10px; margin-top: 10px; }
          .user-mobile-card { min-width: 0; padding: 12px; border: 1px solid var(--line); border-radius: 12px; background: var(--surface); }
          .user-mobile-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
          .user-mobile-meta { display: grid; gap: 8px; margin: 12px 0 0; }
          .user-mobile-meta > div { display: grid; grid-template-columns: 100px minmax(0, 1fr); gap: 10px; align-items: start; }
          .user-mobile-meta dt { color: var(--muted); font-size: 11px; }
          .user-mobile-meta dd { min-width: 0; margin: 0; overflow-wrap: anywhere; font-size: 13px; }
          .user-mobile-meta dd span { display: block; color: var(--muted); font-size: 11px; }
          .user-mobile-actions { margin-top: 12px; }
          .user-mobile-actions button { flex: 1 1 120px; }
        }
      `}</style>
      <ActionModal
        open={!!pendingArchive}
        title={`${pendingArchive?.is_active ? 'Archive' : 'Reactivate'} ${pendingArchive?.full_name || pendingArchive?.username || 'this user'}?`}
        description={pendingArchive?.is_active ? 'This immediately prevents the user from signing in. Historical records remain intact.' : 'This restores sign-in access with the user’s existing roles.'}
        confirmLabel={pendingArchive?.is_active ? 'Archive user' : 'Reactivate user'}
        tone={pendingArchive?.is_active ? 'danger' : 'normal'}
        onClose={() => setPendingArchive(null)}
        onConfirm={async () => { await archiveUser(pendingArchive); setPendingArchive(null); }}
      />
    </div>
  );
}
