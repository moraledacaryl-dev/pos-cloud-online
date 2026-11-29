'use client';
import { useEffect, useRef, useState } from 'react';
import { usePathname } from 'next/navigation';
import { ENABLED, attemptId, trainingApi } from './api';
let flushCurrent = async () => {};
export const flushPracticeWorkspace = () => flushCurrent();
export default function usePracticeWorkspace(state, setters) {
  const route = usePathname();
  const latest = useRef(state);
  const actions = useRef(setters);
  const [ready, setReady] = useState(false);
  useEffect(() => { latest.current = state; actions.current = setters; });
  const encoded = JSON.stringify(state);
  useEffect(() => {
    if (!ENABLED) return undefined;
    let active = true;
    async function save(keepalive = false) {
      const body = { route, state: latest.current };
      if (keepalive) {
        fetch('/api/training/workspace', { method: 'POST', credentials: 'same-origin', keepalive: true,
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'HiddenOasisPOSTraining', 'X-POS-Training-Attempt': attemptId() }, body: JSON.stringify(body) }).catch(() => {});
      } else await trainingApi('/workspace', body);
    }
    trainingApi('/workspace?route=' + encodeURIComponent(route)).then(data => {
      if (!active) return;
      for (const [key, value] of Object.entries(data.state || {})) {
        const current = latest.current[key];
        const compatible = current === null ? value === null || ['number', 'string'].includes(typeof value)
          : Array.isArray(current) ? Array.isArray(value) : typeof current === typeof value && value !== null;
        if (compatible) actions.current[key]?.(value);
      }
      setReady(true);
    }).catch(() => { if (active) setReady(true); });
    const pagehide = () => save(true);
    window.addEventListener('pagehide', pagehide);
    return () => { active = false; pagehide(); window.removeEventListener('pagehide', pagehide); };
  }, [route]);
  useEffect(() => {
    if (!ENABLED || !ready) return undefined;
    const save = () => trainingApi('/workspace', { route, state: latest.current });
    flushCurrent = save;
    const timer = setTimeout(() => save().catch(() => {}), 400);
    return () => { clearTimeout(timer); flushCurrent = async () => {}; };
  }, [encoded, route, ready]);
}
