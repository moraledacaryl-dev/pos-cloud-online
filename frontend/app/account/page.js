'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { logoutSession } from '../../lib/api';
import { clearLastReceipt } from '../../lib/receipt';
import { useCurrentUser } from '../../lib/useCurrentUser';
import { taskRequest } from '../../lib/posTask';
import { duties } from '../../lib/workReturn.mjs';
import styles from './tasks.module.css';

const descriptions = {
  breakfast: ['Reception breakfast', 'Send included meals and drinks', 'Ask the shift lead to verify the breakfast register.'],
  sales: ['After-hours sales', 'Sell approved items and print receipts', 'Ask the shift lead to check the register and drawer.'],
};

function TaskList({ user }) {
  const sequence = useRef(0);
  const [tasks, setTasks] = useState(null);
  const [error, setError] = useState('');
  const [leaving, setLeaving] = useState(false);
  const refresh = useCallback(async () => {
    const current = ++sequence.current;
    setTasks(null);
    setError('');
    try {
      const result = await taskRequest(user, '/my-work');
      if (!Array.isArray(result?.tasks) || result.tasks.some(task =>
        !Object.hasOwn(duties, task.key) || !['ready', 'check_shift', 'unavailable'].includes(task.status))) {
        throw new Error('Invalid POS task response');
      }
      if (current === sequence.current) setTasks(result.tasks);
    } catch {
      if (current === sequence.current) setError('Tasks could not be checked. Try again.');
    }
  }, [user]);
  useEffect(() => {
    void refresh();
    window.addEventListener('pos:tasks-recheck', refresh);
    return () => {
      ++sequence.current;
      window.removeEventListener('pos:tasks-recheck', refresh);
    };
  }, [refresh]);

  async function leave() {
    ++sequence.current;
    setLeaving(true);
    setTasks(null);
    try {
      await logoutSession();
      clearLastReceipt();
      window.location.replace('/login');
    } catch {
      setLeaving(false);
      setError('Sign out failed. Try again before handing over this device.');
    }
  }

  return <section className={styles.panel} aria-labelledby="tasks-title">
    <div className={styles.top}>
      <div><div className="eyebrow">Hidden Oasis · POS</div>
        <h1 id="tasks-title">My POS tasks</h1>
        <p className={styles.person}>{user.full_name || user.username}</p>
      </div>
      <button className="secondary" disabled={leaving} onClick={leave}>Sign out</button>
    </div>
    <div className={styles.list}>
      {error && <p role="alert" className="error-text">{error}</p>}
      {!tasks && !error && <p role="status">{leaving ? 'Signing out…' : 'Checking tasks…'}</p>}
      {tasks?.length === 0 && <div role="status"><h2>No tasks available</h2>
        <p>Check your shift time or ask your supervisor.</p></div>}
      {tasks?.map(({ key, status }) => {
        const [title, hint, hold] = descriptions[key];
        const ready = status === 'ready';
        const Row = ready ? 'a' : 'div';
        return <Row key={key} href={ready ? duties[key] : undefined} className={styles.task}>
          <div><h2>{title}</h2><p>{ready ? hint : status === 'check_shift' ? hold : 'Service unavailable. Refresh in a moment.'}</p></div>
          <span className={ready ? styles.open : styles.hold}>{ready ? 'Open →' : status === 'check_shift' ? 'Check shift' : 'Unavailable'}</span>
        </Row>;
      })}
    </div>
    <button className="secondary" onClick={refresh} disabled={leaving || (!tasks && !error)}>Refresh tasks</button>
  </section>;
}

export default function AccountPage() {
  const { user } = useCurrentUser();
  if (!user) return null;
  if (user.role === 'staff') return <TaskList key={user.id} user={user}/>;
  return <section className="section stack"><h1>My account</h1>
    <p>{user.full_name || user.username}</p><p>Your login is ready.</p></section>;
}
