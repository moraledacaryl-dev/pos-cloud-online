'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { me } from '../lib/api';
import { operatorKey, authUrl } from '../lib/workReturn.mjs';
import { ROUTE_ITEMS, defaultRouteForUser } from '../lib/routes';

export default function TaskBoundary({ user, children }) {
  const [state, setState] = useState('current');
  const generation = useRef(0);
  const check = useCallback(async () => {
    const attempt = ++generation.current;
    setState('checking');
    if (document.hidden) return;
    try {
      const next = await me();
      if (attempt !== generation.current) return;
      if (!next?.id) throw new Error('Cannot verify this session');
      if (operatorKey(next) !== operatorKey(user) || next.role !== user.role || next.must_change_password) {
        window.location.replace(defaultRouteForUser(next));
        return;
      }
      setState('current');
      window.dispatchEvent(new Event('pos:tasks-recheck'));
    } catch (error) {
      if (attempt !== generation.current) return;
      if (error.status === 401) window.location.replace(authUrl('/login', window.location, ROUTE_ITEMS));
      else setState('offline');
    }
  }, [user]);
  useEffect(() => {
    const restore = event => { if (event.persisted) void check(); };
    document.addEventListener('visibilitychange', check);
    window.addEventListener('focus', check);
    window.addEventListener('pageshow', restore);
    window.addEventListener('pos:operator-changed', check);
    return () => {
      ++generation.current;
      document.removeEventListener('visibilitychange', check);
      window.removeEventListener('focus', check);
      window.removeEventListener('pageshow', restore);
      window.removeEventListener('pos:operator-changed', check);
    };
  }, [check]);
  return <>
    {state !== 'current' && <section className="section" role="status">
      {state === 'checking' ? 'Checking account…' : <><p>Could not verify this account.</p>
        <button className="secondary" onClick={check}>Check again</button></>}
    </section>}
    <div hidden={state !== 'current'}>{children}</div>
  </>;
}
