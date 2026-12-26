'use client';

import { useEffect, useState } from 'react';
import { fetchOperationalRoleAccess, saveOperationalRoleAccess } from '../lib/api';

const ROLES = [['kitchen', 'Kitchen'], ['cafe', 'Café'], ['barista', 'Barista']];
const FEATURES = [
  ['tickets', 'Tickets', 'See and update prep tickets.'],
  ['terminal', 'POS terminal', 'Take orders and collect payments. Includes the standard cashier workflow.'],
  ['recipes', 'Recipes', 'Open the Recipe Library and recipe cards on tickets you can access.'],
];

export default function OperationalRoleAccess() {
  const [saved, setSaved] = useState(null);
  const [draft, setDraft] = useState(null);
  const [canEdit, setCanEdit] = useState(false);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    fetchOperationalRoleAccess().then((data) => {
      if (!active) return;
      setSaved(data.roles);
      setDraft(data.roles);
      setCanEdit(data.can_edit === true);
    }).catch((e) => { if (active) setError(e.message || 'Could not load role access.'); });
    return () => { active = false; };
  }, []);

  async function save(code, label) {
    setBusy(code); setNotice(''); setError('');
    try {
      const { access } = await saveOperationalRoleAccess(code, draft[code]);
      setSaved((previous) => ({ ...previous, [code]: access }));
      setDraft((previous) => ({ ...previous, [code]: access }));
      setNotice(`${label} access saved. Staff should refresh their screen to see menu changes.`);
    } catch (e) {
      setError(e.message || 'Could not save role access.');
    } finally {
      setBusy('');
    }
  }

  return <section className="section" aria-labelledby="operational-role-heading">
    <h2 id="operational-role-heading">Role access</h2>
    <p className="muted">Choose what each team can open. Changes apply to staff with that work role. Kitchen + Barista follows both Kitchen and Barista settings.</p>
    {!canEdit && saved && <p className="small muted">Only an owner or administrator can edit these settings.</p>}
    {notice && <p role="status" className="notice-text">{notice}</p>}
    {error && <p role="alert" className="error-text">{error}</p>}
    {!saved && !error && <p role="status" className="muted">Loading role access…</p>}
    {saved && <div className="card-grid">
      {ROLES.map(([code, label]) => {
        if (!draft?.[code]) return null;
        const dirty = FEATURES.some(([feature]) => saved[code][feature] !== draft[code][feature]);
        const noAccess = !FEATURES.some(([feature]) => draft[code][feature]);
        return <fieldset className="card" key={code}>
          <legend><strong>{label}</strong></legend>
          {FEATURES.map(([feature, name, description]) => <label className="check-row" key={feature}>
            <input type="checkbox" checked={draft[code][feature]} disabled={!canEdit || !!busy}
              onChange={(event) => {
                const checked = event.target.checked;
                setDraft((previous) => ({ ...previous, [code]: { ...previous[code], [feature]: checked } }));
              }} />
            <span>{name}<small className="muted" style={{display:'block'}}>{description}</small></span>
          </label>)}
          {noAccess && <p className="small warning-text">Select at least one workspace.</p>}
          {canEdit && <div className="row wrap">
            <button type="button" className="primary" disabled={!dirty || noAccess || !!busy}
              onClick={() => save(code, label)}>{busy === code ? 'Saving…' : `Save ${label} access`}</button>
            {dirty && <button type="button" className="secondary" disabled={!!busy}
              onClick={() => setDraft((previous) => ({ ...previous, [code]: saved[code] }))}>Undo changes</button>}
          </div>}
        </fieldset>;
      })}
    </div>}
  </section>;
}
