'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { useCurrentUser } from '../lib/useCurrentUser';
import { defaultRouteForUser } from '../lib/routes';

export default function HomePage() {
  const { loaded, user, can } = useCurrentUser();
  const router = useRouter();
  useEffect(() => {
    if (!loaded || !user) return;
    router.replace(can('dashboard.view') ? '/dashboard' : defaultRouteForUser(user));
  }, [can, loaded, router, user]);
  return <p role="status" className="muted">Opening your workspace…</p>;
}
