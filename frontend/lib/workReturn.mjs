// Direct links carry a destination only. Neither identity nor grants come from URLs.
export const duties = Object.freeze({
  breakfast: '/reception-breakfast',
  sales: '/after-hours',
});

export function returnTo(value, routes) {
  if (typeof value !== 'string' || value.length > 512 || /[\\#\s\u0000-\u001f\u007f]/.test(value)) return '';
  const path = value.split('?')[0];
  if (Object.values(duties).includes(path)) return value === path ? path : '';
  if (!routes.some(route => route.href === path)) return '';
  return value;
}

export function nextValue(search, routes) {
  const values = new URLSearchParams(search).getAll('next');
  return values.length === 1 ? returnTo(values[0], routes) : '';
}

export function authUrl(path, location, routes) {
  const next = ['/login', '/change-password'].includes(location.pathname)
    ? nextValue(location.search, routes)
    : returnTo(location.pathname + location.search, routes);
  return next ? path + '?next=' + encodeURIComponent(next) : path;
}

export function workDestination(user, search, routes, canOpen, fallback) {
  const next = nextValue(search, routes);
  const path = next.split('?')[0];
  if (user?.must_change_password) return authUrl('/change-password', { pathname: '/login', search }, routes);
  if (user?.role === 'staff') return Object.values(duties).includes(next) ? next : '/account';
  return next && !Object.values(duties).includes(path) && canOpen(user, path) ? next : fallback(user);
}

export function operatorKey(user) {
  return String(user.id) + '.' + String(user.session_version || 1);
}
