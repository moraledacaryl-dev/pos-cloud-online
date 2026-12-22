import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const read = path => fs.readFileSync(new URL(path, import.meta.url), 'utf8');
test('temporary sessions redirect before any protected child can render', () => {
  const guard = read('../components/RouteGuard.js');
  assert.match(guard, /Boolean\(user\?\.must_change_password\)/);
  assert.match(guard, /window\.location\.replace\('\/change-password'\)/);
  assert.ok(guard.indexOf('if (needsChange && !isPasswordChange)') < guard.indexOf('if (!isKnownProtectedRoute ||'));
  assert.match(read('../app/login/page.js'), /result\?\.user\?\.must_change_password/);
  assert.match(read('../lib/permissions.js'), /if \(user\?\.must_change_password\) return new Set\(\)/);
});
test('the required form uses the authenticated server action and rotates navigation', () => {
  const page = read('../app/change-password/page.js');
  assert.match(page, /await changePassword\(/);
  assert.match(page, /form\.new_password !== form\.confirm/);
  assert.match(page, /window\.location\.replace\(defaultRouteForUser\(result\.user\)\)/);
});

test('an expired or reset POS terminal saves unsent work without automatic posting', () => {
  const api = read('../lib/api.js');
  const pos = read('../app/pos/page.js');
  assert.match(api, /window\.dispatchEvent\(new Event\('pos:auth-recovery-required'\)\)/);
  assert.match(pos, /if \(authRecoveryRequired\)/);
  assert.match(pos, /if \(cart.length && !saveCurrentOfflineDraft\(reason\)\) return/);
  assert.match(pos, /Save local draft & sign in/);
  assert.match(pos, /ownerId: user\?\.id/);
  assert.match(pos, /draft.reason === 'payment-connection-failed'/);
});
