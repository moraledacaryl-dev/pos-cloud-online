'use client';

import { useEffect, useMemo, useState } from 'react';
import { createUser, fetchRoles, fetchUsers, request, updateUser } from '../../lib/api';
import ActionModal from '../../components/ActionModal';
import { useCurrentUser } from '../../lib/useCurrentUser';

const blankForm = { id: null, username: '', password: '', full_name: '', role: 'staff', role_ids: [], is_active: true, staff_identity_id: '' };

export default function UsersPage() {
  const { user: currentUser } = useCurrentUser();
  const isOwner = String(currentUser?.role || '').trim().toLowerCase() === 'owner';
  const [enrollment, setEnrollment] = useState({ staff_identity_id: '', role: '', breakfast_drinks: false, credential_delivery: 'owner_reset' });
  const [enrolling, setEnrolling] = useState(false);
  const [createdCredential, setCreatedCredential] = useState(null);
  const [credentialVisible, setCredentialVisible] = useState(false);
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
  const workspaceRole = ['staff', 'kitchen', 'cafe', 'barista', 'kitchen_barista'].includes(form.role);
  const isKitchenCafeSecondary = (row) => form.role === 'kitchen' && ['cafe', 'barista'].includes(row.code);
  const canSaveUser = !!form.username.trim() && (!!form.id || !!form.password.trim()) && (form.role_ids || []).length > 0;

  useEffect(() => {
    if (!primaryRoleId || (form.role_ids || []).includes(primaryRoleId)) return;
    setForm((prev) => ({ ...prev, role_ids: [...(prev.role_ids || []), primaryRoleId] }));
  }, [primaryRoleId, form.role_ids]);

  const linkedIds = new Set(userLinks.map((x) => String(x.staff_identity_id)));
  const selectableStaff = staffIdentities.filter((x) => x.active === true && !x.linked_user_id && !linkedIds.has(String(x.id)));

  async function enrollLinkedAccount(event) {
    event.preventDefault();
    if (!isOwner || enrolling || createdCredential || !enrollment.staff_identity_id || !enrollment.role) return;
    setEnrolling(true); setError(''); setNotice(''); setCredentialVisible(false);
    try {
      const selected = selectableStaff.find((x) => String(x.id) === String(enrollment.staff_identity_id));
      if (!selected) throw new Error('Choose an active, unlinked Staff identity.');
      const result = await request('/auth/users/enroll-staff', { method: 'POST', cache: 'no-store', body: JSON.stringify({
        staff_identity_id: Number(selected.id), role: enrollment.role,
        breakfast_drinks: enrollment.role === 'kitchen' && enrollment.breakfast_drinks,
        credential_delivery: enrollment.credential_delivery,
      }) });
      if (!result?.linked || Number(result.staff_identity_id) !== Number(selected.id) || !result.must_change_password ||
          result.credential_delivery !== enrollment.credential_delivery) {
        setError('Could not confirm linked account creation. Check Users before retrying.');
        await loadAll(); return;
      }
      if (result.requires_owner_reset === true && !result.temporary_password) {
        setNotice('Linked login created. Set a temporary password in Edit when staff start.');
      } else if (enrollment.credential_delivery === 'show_once' && result.temporary_password) {
        setCreatedCredential({ identity: selected.display_name, username: result.username, temporary: result.temporary_password });
      } else {
        setError('Check the Users list before retrying. If created, reset its temporary password.');
      }
      setEnrollment({ staff_identity_id: '', role: '', breakfast_drinks: false, credential_delivery: 'owner_reset' });
      await loadAll();
    } catch (e) {
      setError('Could not confirm linked account creation. Check Users before retrying.');
      await loadAll();
    } finally {
      setEnrolling(false);
    }
  }

  function forgetCredential() {
    setCredentialVisible(false);
    setCreatedCredential(null);
  }

  async function copyCredential() {
    if (!createdCredential) return;
    try {
      await navigator.clipboard.writeText(createdCredential.temporary);
      forgetCredential();
      setNotice('Temporary password copied and removed from this page.');
    } catch (e) {
      setError('Could not copy. Reveal and copy manually.');
    }
  }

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

      {isOwner && <section className="section stack">
        <h2>Create linked staff login</h2>
        <p className="muted">Choose an active employee and their work role. New staff must change their temporary password on first sign-in.</p>
        <form className="form-grid" onSubmit={enrollLinkedAccount}>
          <label className="field">Staff<select aria-label="Staff" required value={enrollment.staff_identity_id} onChange={(e) => setEnrollment((v) => ({ ...v, staff_identity_id: e.target.value }))}>
            <option value="">Choose staff</option>
            {selectableStaff.map((x) => <option key={x.id} value={x.id}>{x.employee_code} · {x.display_name}</option>)}
          </select></label>
          <label className="field">Work role<select aria-label="Work role" required value={enrollment.role} onChange={(e) => setEnrollment((v) => ({ ...v, role: e.target.value, breakfast_drinks: false }))}>
            <option value="">Choose role</option><option value="staff">Staff (login only)</option><option value="kitchen">Kitchen</option><option value="barista">Barista</option><option value="kitchen_barista">Kitchen + Barista</option>
          </select></label>
          {enrollment.role === 'kitchen' && <label><input type="checkbox" checked={enrollment.breakfast_drinks} onChange={(e) => setEnrollment((v) => ({ ...v, breakfast_drinks: e.target.checked }))}/> Café breakfast drinks only</label>}
          <label className="field">Temporary password<select aria-label="Temporary password" value={enrollment.credential_delivery} onChange={(e) => setEnrollment((v) => ({ ...v, credential_delivery: e.target.value }))}>
            <option value="owner_reset">Set at onboarding</option><option value="show_once">Generate and reveal now</option>
          </select></label>
          <button className="primary" disabled={enrolling || !!createdCredential || !enrollment.staff_identity_id || !enrollment.role}>{enrolling ? 'Creating…' : 'Create linked login'}</button>
        </form>
        {createdCredential && <section className="section stack">
          <strong>Linked login created</strong><p>{createdCredential.identity} · {createdCredential.username}</p>
          <p>Give the temporary password to the employee privately. If lost, reset it in Users.</p>
          {credentialVisible && <input aria-label="Generated temporary password" readOnly value={createdCredential.temporary} autoComplete="off"/>}
          <div className="row wrap">
            <button type="button" className="secondary" disabled={credentialVisible} onClick={() => setCredentialVisible(true)}>Reveal once</button>
            <button type="button" className="secondary" onClick={copyCredential}>Copy password once</button>
            <button type="button" className="secondary" onClick={forgetCredential}>Done / hide permanently</button>
          </div>
        </section>}
      </section>}

      <details className="section admin-create-disclosure" open={!!form.id}>
        <summary><span><strong>{form.id ? 'Edit user' : 'Add a POS user'}</strong><small>Credentials, staff link, and permissions</small></span><span className="summary-action">{form.id ? 'Editing' : 'Open form'}</span></summary>
        <p className="muted">New and reset passwords are temporary. Staff choose a personal password on their next sign-in.</p>
        <form className="form-grid" style={{ marginTop: 12 }} onSubmit={handleSubmit}>
          <label className="field">Username<input required value={form.username} disabled={!!form.id} onChange={(e) => setForm((prev) => ({ ...prev, username: e.target.value }))} /></label>
          <label className="field">Temporary password<input required={!form.id} minLength={12} maxLength={256} autoComplete="new-password" type="password" placeholder={form.id ? 'Leave blank to keep current password' : 'At least 12 characters'} value={form.password} onChange={(e) => setForm((prev) => ({ ...prev, password: e.target.value }))} /></label>
          <label className="field">Full Name<input value={form.full_name} onChange={(e) => setForm((prev) => ({ ...prev, full_name: e.target.value }))} /></label>
          <label className="field">Primary Role<select value={form.role} onChange={(e) => { const next = e.target.value; setForm(prev => ({ ...prev, role: next, role_ids: ['staff','kitchen','cafe','barista','kitchen_barista'].includes(next) ? [] : prev.role_ids.filter(id => roles.find(r => r.id === id)?.code !== 'kitchen_barista') })); }}>{['staff', 'owner', 'manager', 'cashier', 'kitchen', 'cafe', 'barista', ...(isOwner ? ['kitchen_barista'] : [])].map((role) => <option key={role} value={role}>{role === 'staff' ? 'Staff (login only)' : role === 'cafe' ? 'Café' : role === 'barista' ? 'Barista' : role === 'kitchen_barista' ? 'Kitchen + Barista' : role}</option>)}</select></label>
          <label className="field">Staff Identity<select value={form.staff_identity_id} onChange={(e) => setForm((prev) => ({ ...prev, staff_identity_id: e.target.value }))}><option value="">Not linked</option>{staffIdentities.map((identity) => { const taken = identity.linked_user_id && identity.linked_user_id !== form.id; return <option key={identity.id} value={identity.id} disabled={taken}>{identity.employee_code} · {identity.display_name}{identity.department ? ` · ${identity.department}` : ''}{!identity.active ? ' · inactive' : ''}{taken ? ' · linked' : ''}</option>; })}</select></label>
          <label className="field">Active<select value={String(!!form.is_active)} onChange={(e) => setForm((prev) => ({ ...prev, is_active: e.target.value === 'true' }))}><option value="true">Active</option><option value="false">Inactive</option></select></label>
          <div style={{ gridColumn: '1 / -1' }}>
            <div className="small muted" style={{ marginBottom: 8 }}>Assigned roles</div>
            {workspaceRole && <p className="small muted">{form.role === 'staff' ? 'Staff can sign in but have no POS duties.' : 'This work role uses workspace permissions from Settings.'}{form.role === 'kitchen' ? ' Add Café or Barista for breakfast drink tickets only. This does not allow payments or checkout.' : ''}</p>}
            <div className="row wrap">{roles.map((row) => <button key={row.id} type="button" className={`stat-chip ${(form.role_ids || []).includes(row.id) ? 'active' : ''}`} aria-pressed={(form.role_ids || []).includes(row.id)} disabled={row.id === primaryRoleId || (workspaceRole && !isKitchenCafeSecondary(row))} title={row.id === primaryRoleId ? 'The primary role is always assigned.' : isKitchenCafeSecondary(row) ? 'Café breakfast drink tickets only' : undefined} onClick={() => toggleRole(row.id)}>{isKitchenCafeSecondary(row) ? `${row.name} · Breakfast drinks only` : row.name}</button>)}</div>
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
