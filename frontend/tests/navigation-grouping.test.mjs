import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const permissionSource = fs.readFileSync(new URL('../lib/permissions.js', import.meta.url), 'utf8');
const routeSource = fs.readFileSync(new URL('../lib/routes.js', import.meta.url), 'utf8');
const urlFor = (source) => 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
const { ROUTE_ITEMS, routeGroups, visibleRouteGroups, routeCanAccess, defaultRouteForUser, activeNavigationHref, isKnownRoute } =
  await import(urlFor(routeSource.replace("'./permissions'", JSON.stringify(urlFor(permissionSource)))));
const { ROLE_PERMISSION_FALLBACKS } = await import(urlFor(permissionSource));

// Independent pre-grouping snapshot. Metadata and direct links remain exact;
// only display group names/order may change.
const legacyRoutes = [
  ['/account', 'Account', null, [], true],
  ['/dashboard', 'Dashboard', null, ['dashboard.view'], false],
  ['/pos', 'POS', null, ['pos.use'], false],
  ['/breakfast', 'Breakfast', null, ['orders.manage'], false],
  ['/kitchen', 'Kitchen', null, ['kitchen.view'], false],
  ['/kitchen-board', 'Kitchen Board', null, ['kitchen.view'], true],
  ['/bar', 'Bar', null, ['kitchen.view'], true],
  ['/expo', 'Expo / Pass', null, ['kitchen.view'], true],
  ['/customer-display', 'Customer Display Setup', '/customer-display?setup=1&channel=main', ['approvals.manage'], false],
  ['/orders', 'Orders', null, ['orders.manage', 'pos.use'], false],
  ['/registers', 'Registers', null, ['registers.view'], false],
  ['/sessions', 'Sessions', null, ['registers.view'], false],
  ['/cash-movements', 'Cash Movements', null, ['cash.manage'], false],
  ['/room-charges', 'Room Charges', null, ['room_charges.view', 'room_charges.manage', 'orders.manage'], false],
  ['/catalog', 'Catalog', null, ['catalog.view'], false],
  ['/recipes', 'Recipes', null, ['recipes.view'], false],
  ['/sync', 'Sync Queue', null, ['sync.view'], false],
  ['/settings', 'Settings', null, ['settings.manage'], false],
  ['/users', 'Users', null, ['users.manage'], false],
  ['/audit', 'Audit Log', null, ['audit.view', 'reports.view', 'settings.manage'], false],
];

test('grouped sidebar retains every prior route, direct link, label, order and permission', () => {
  assert.deepEqual(ROUTE_ITEMS.map(({ href, label, navigationHref, permissionsAny, hidden }) =>
    [href, label, navigationHref ?? null, permissionsAny, Boolean(hidden)]), legacyRoutes);
  const groups = routeGroups();
  assert.deepEqual(groups.map((group) => group.label), ['Service', 'Drawer', 'Menu', 'Review', 'Setup']);
  assert.deepEqual(groups.flatMap((group) => group.items.map((item) => item.href)).sort(), legacyRoutes.map((item) => item[0]).sort());
  assert.deepEqual(groups.map((group) => group.items.filter((item) => !item.hidden).map((item) => item.href)), [
    ['/dashboard', '/pos', '/breakfast', '/kitchen', '/orders', '/room-charges'],
    ['/registers', '/sessions', '/cash-movements'],
    ['/catalog', '/recipes'],
    ['/sync', '/audit'],
    ['/customer-display', '/settings', '/users'],
  ]);
});

test('display grouping never expands role access or changes role landing choices', () => {
  const dual = [...new Set([...ROLE_PERMISSION_FALLBACKS.kitchen, ...ROLE_PERMISSION_FALLBACKS.barista])];
  for (const [user, expected] of [
    [{ role: 'owner' }, '/pos'], [{ role: 'admin' }, '/pos'], [{ role: 'manager' }, '/pos'],
    [{ role: 'cashier' }, '/pos'], [{ role: 'kitchen' }, '/kitchen'], [{ role: 'cafe' }, '/pos'],
    [{ role: 'barista' }, '/pos'], [{ role: 'kitchen_barista', permissions: dual }, '/pos'],
    [{ role: 'kitchen_barista' }, '/login'], [{ role: 'staff', permissions: [] }, '/account'],
    [{ role: 'staff', permissions: [], must_change_password: true }, '/change-password'],
    [{ role: 'owner', must_change_password: true }, '/change-password'],
    [{ role: 'reviewer', permissions: ['settings.manage'] }, '/settings'],
    [{ role: 'receiver', permissions: ['room_charges.view'] }, '/room-charges'],
  ]) {
    const permissions = new Set(user.must_change_password ? [] : (user.permissions ?? ROLE_PERMISSION_FALLBACKS[user.role] ?? []));
    const has = (permission) => permissions.has('*') || permissions.has(permission);
    const expectedVisible = legacyRoutes.filter(([, , , required, hidden]) => !hidden && required.some(has)).map(([href]) => href).sort();
    const visible = visibleRouteGroups(user);
    assert.deepEqual(visible.flatMap((group) => group.items.map((item) => item.href)).sort(), expectedVisible, user.role);
    assert.equal(visible.every((group) => group.items.length > 0), true);
    for (const [href, , , required] of legacyRoutes) {
      // Customer display bootstraps a separate pairing screen; its setup link
      // is permission-filtered but the standalone route itself stays public.
      const directAllowed = href === '/customer-display' || required.length === 0 || required.some(has);
      assert.equal(routeCanAccess(user, href), directAllowed, `${user.role} ${href}`);
      assert.equal(isKnownRoute(href), true);
    }
    assert.equal(defaultRouteForUser(user), expected);
  }
});

test('all unified KDS aliases highlight the same existing Kitchen navigation link', () => {
  for (const path of ['/kitchen', '/kitchen?station=cafe', '/kitchen-board', '/bar', '/expo', '/expo/']) {
    assert.equal(activeNavigationHref(path), '/kitchen');
  }
  assert.equal(activeNavigationHref('/orders?status=paid'), '/orders');
  assert.equal(activeNavigationHref('/customer-display?setup=1&channel=main'), '/customer-display');
  assert.equal(activeNavigationHref('/not-a-real-route'), null);
});
