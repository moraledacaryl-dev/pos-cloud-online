export const ROLE_PERMISSION_FALLBACKS = {
  staff: [],
  owner: ['*'],
  admin: ['*'],
  manager: [
    'dashboard.view', 'pos.use', 'orders.manage', 'orders.void', 'catalog.view', 'catalog.manage',
    'recipes.view', 'recipes.manage',
    'registers.view', 'registers.manage', 'sessions.manage', 'cash.manage', 'kitchen.view',
    'room_charges.view', 'room_charges.manage', 'room_charges.verify_booking', 'room_charges.post_settlement', 'sync.view', 'sync.manage', 'settings.manage',
    'reports.view', 'audit.view', 'approvals.view', 'approvals.manage',
  ],
  cashier: [
    'dashboard.view', 'pos.use', 'orders.manage', 'catalog.view', 'registers.view', 
    'sessions.manage', 'cash.manage', 'room_charges.view', 'room_charges.manage', 'recipes.view',
  ],
  kitchen: ['kitchen.view', 'recipes.view'],
  cafe: [
    'dashboard.view', 'pos.use', 'orders.manage', 'catalog.view', 'registers.view',
    'sessions.manage', 'cash.manage', 'room_charges.view', 'room_charges.manage',
    'recipes.view', 'kitchen.view',
  ],
};
ROLE_PERMISSION_FALLBACKS.barista = [...ROLE_PERMISSION_FALLBACKS.cafe];
// Combined role has no fallback: live server-calculated permissions are mandatory.
ROLE_PERMISSION_FALLBACKS.kitchen_barista = [];

export function effectivePermissions(user) {
  if (user?.must_change_password) return new Set();
  const explicit = Array.isArray(user?.permissions) ? user.permissions.filter(Boolean) : [];
  const role = String(user?.role || '').trim().toLowerCase();
  const fallback = ROLE_PERMISSION_FALLBACKS[role] || [];
  if (!Array.isArray(user?.permissions)) return new Set(fallback);
  return new Set(explicit);
}

export function canAccess(user, key) {
  if (!key) return true;
  const perms = effectivePermissions(user);
  if (perms.has('*')) return true;
  return perms.has(key);
}
