import assert from 'node:assert/strict';
import test from 'node:test';
import { canAccess, ROLE_PERMISSION_FALLBACKS } from '../lib/permissions.js';

test('kitchen defaults to tickets and recipes; explicitly authorized checkout remains editable', () => {
  assert.ok(canAccess({ role: 'kitchen' }, 'kitchen.view'));
  assert.ok(canAccess({ role: 'kitchen' }, 'recipes.view'));
  assert.equal(canAccess({ role: 'kitchen' }, 'pos.use'), false);
  assert.equal(canAccess({ role: 'kitchen' }, 'dashboard.view'), false);
  assert.ok(canAccess({ role: 'kitchen', permissions: ['kitchen.view', 'pos.use'] }, 'pos.use'));
  assert.equal(canAccess({ role: 'kitchen', permissions: ['kitchen.view', 'pos.use'] }, 'recipes.view'), false);
});

test('cafe is a cashier with tickets, not a manager; an explicit empty list stays empty', () => {
  assert.deepEqual(new Set(ROLE_PERMISSION_FALLBACKS.cafe),
    new Set([...ROLE_PERMISSION_FALLBACKS.cashier, 'kitchen.view']));
  assert.deepEqual(ROLE_PERMISSION_FALLBACKS.barista, ROLE_PERMISSION_FALLBACKS.cafe);
  assert.ok(canAccess({ role: 'cafe' }, 'pos.use'));
  assert.ok(canAccess({ role: 'cafe' }, 'kitchen.view'));
  assert.equal(canAccess({ role: 'cafe' }, 'orders.void'), false);
  assert.equal(canAccess({ role: 'cafe', permissions: [] }, 'pos.use'), false);
  assert.equal(canAccess({ role: 'cashier' }, 'kitchen.view'), false);
});

test('server-authorized read-only and denied access never fall back to a sales role', () => {
  for (const role of ['kitchen', 'cafe', 'barista']) {
    for (const permissions of [[], ['kitchen.view'], ['recipes.view'], ['kitchen.view', 'recipes.view']]) {
      const user = { role, permissions };
      assert.equal(canAccess(user, 'pos.use'), false);
      assert.equal(canAccess(user, 'orders.manage'), false);
      assert.equal(canAccess(user, 'kitchen.view'), permissions.includes('kitchen.view'));
      assert.equal(canAccess(user, 'recipes.view'), permissions.includes('recipes.view'));
    }
    for (const capability of ['users.manage', 'settings.manage', 'orders.void', 'approvals.manage']) {
      assert.equal(canAccess({ role }, capability), false);
    }
  }
});
