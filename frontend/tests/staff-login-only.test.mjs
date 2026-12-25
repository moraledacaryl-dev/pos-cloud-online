import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
const permissions = fs.readFileSync(new URL('../lib/permissions.js', import.meta.url), 'utf8');
const routes = fs.readFileSync(new URL('../lib/routes.js', import.meta.url), 'utf8');
const urlFor = (source) => 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
const { routeCanAccess, getRouteMeta, defaultRouteForUser, visibleRouteGroups } = await import(urlFor(routes.replace("'./permissions'", JSON.stringify(urlFor(permissions)))));
test('login-only employee has account page and no POS routes', () => {
  const staff = { role: 'staff', permissions: [] };
  assert.equal(defaultRouteForUser(staff), '/account');
  assert.equal(defaultRouteForUser({ ...staff, must_change_password: true }), '/change-password');
  assert.equal(routeCanAccess(staff, '/account'), true);
  for (const route of ['/dashboard','/pos','/breakfast','/kitchen','/orders','/room-charges','/cash-movements','/users','/settings']) {
    assert.ok(getRouteMeta(route));
    assert.equal(routeCanAccess(staff, route), false, route);
  }
  assert.deepEqual(visibleRouteGroups(staff), []);
});
test('owner enrollment sends no initial credential and keeps temporary view ephemeral', () => {
  const page = fs.readFileSync(new URL('../app/users/page.js', import.meta.url), 'utf8');
  assert.match(page, /credential_delivery: 'owner_reset'/);
  assert.match(page, /isOwner && <section/);
  assert.match(page, /cache: 'no-store'/);
  assert.match(page, /!x.linked_user_id/);
  assert.doesNotMatch(page, /localStorage|sessionStorage|console\.log/);
});
