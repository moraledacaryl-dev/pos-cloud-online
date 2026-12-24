'use client';
import { useEffect } from 'react';
import { usePathname } from 'next/navigation';
import AppShell from '../AppShell';
import { CurrentUserProvider } from '../../lib/useCurrentUser';
import PracticeCoach from './PracticeCoach';
import { ENABLED, trainingApi, attemptId } from './api';
import './training.css';

export default function TrainingFrame({ children }) {
  const pathname = usePathname();
  const course = pathname.startsWith('/training');
  useEffect(() => {
    if (!ENABLED) return;
    if (pathname === '/login' || pathname === '/change-password') window.location.replace('/training');
    if (pathname === '/breakfast') trainingApi('/me').then(data => {
      if (data.attempt?.id !== attemptId() || data.attempt?.lesson !== 'BF-CASHIER-01') window.location.replace('/training');
    }).catch(() => window.location.replace('/training'));
    function keepPracticeLocal(event) {
      const link = event.target.closest?.('a');
      if (!link?.href) return;
      const destination = new URL(link.href, location.href);
      if (destination.origin !== location.origin && destination.protocol !== 'blob:') {
        event.preventDefault();
        window.location.assign('/training');
      }
    }
    document.addEventListener('click', keepPracticeLocal, true);
    return () => document.removeEventListener('click', keepPracticeLocal, true);
  }, [pathname]);
  if (!ENABLED) return <CurrentUserProvider><AppShell>{children}</AppShell></CurrentUserProvider>;
  if (ENABLED && pathname === '/change-password') return null;
  if (ENABLED && (course || pathname === '/login')) return <div className="training-root">{children}</div>;
  return <CurrentUserProvider><div className={ENABLED ? 'training-practice' : undefined}>
    <AppShell>{children}</AppShell>{ENABLED && <PracticeCoach />}
  </div></CurrentUserProvider>;
}
