import { expect, test } from '@playwright/test';
import { todayISO } from '../lib/posWorkspace.mjs';

for (const [width, height] of [[1180, 820], [820, 1180]]) {
  test(`temporary password blocks direct POS entry and unlocks after change on ${width}x${height}`, async ({ page }) => {
    let pending = true;
    const submissions = [];
    const user = () => ({ id: 17, username: 'tablet-staff', role: 'cashier',
      must_change_password: pending, permissions: pending ? [] : ['pos.use', 'registers.view'] });
    await page.setViewportSize({ width, height });
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/auth/me') return route.fulfill({ json: user() });
      if (path === '/api/auth/change-password') {
        submissions.push(Object.keys(route.request().postDataJSON() || {}).sort());
        pending = false;
        return route.fulfill({ json: { ok: true, user: user() } });
      }
      return route.fulfill({ json: [] });
    });
    await page.goto('/pos');
    await expect(page).toHaveURL(/\/change-password\?next=%2Fpos$/);
    await expect(page.getByRole('heading', { name: 'Change your temporary password' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Point of Sale' })).toHaveCount(0);
    await expect(page.locator('body')).toHaveJSProperty('scrollWidth', width);
    const action = page.getByRole('button', { name: 'Save password & open POS' });
    expect((await action.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    await page.getByLabel('Temporary password', { exact: true }).fill('Synthetic-Temp-123');
    await page.getByLabel('New password', { exact: true }).fill('Synthetic-Private-456');
    await page.getByLabel('Confirm new password', { exact: true }).fill('Synthetic-Private-457');
    await action.click();
    await expect(page.getByText('The new passwords do not match.', { exact: true })).toBeVisible();
    expect(submissions).toEqual([]);
    await page.getByLabel('Confirm new password', { exact: true }).fill('Synthetic-Private-456');
    await action.click();
    await expect(page).toHaveURL(/\/pos$/);
    expect(submissions).toEqual([['current_password', 'new_password']]);
  });
}

test('expired terminal preserves the same employee’s unsent cart and never posts it', async ({ page }) => {
  await page.setViewportSize({ width: 1180, height: 820 });
  let authenticated = true;
  const writes = [];
  const account = { id: 17, username: 'tablet-staff', role: 'cashier', permissions: ['pos.use', 'registers.view'] };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();
    if (path === '/api/auth/me') return route.fulfill(authenticated ? { json: account } : { status: 401, json: {} });
    if (path === '/api/auth/login') {
      authenticated = true;
      return route.fulfill({ json: { ok: true, user: account } });
    }
    if (path === '/api/auth/refresh') return route.fulfill({ status: 401, json: {} });
    if (path === '/api/customer-display/main') return route.fulfill({ json: {} });
    if (method !== 'GET') {
      writes.push(path);
      return route.fulfill({ status: 401, json: {} });
    }
    const data = {
      '/api/catalog/items': [{ id: 21, menu_item_name: 'Recovery meal', display_name: 'Recovery meal', sku_code: 'TEST-MEAL', category_name: 'Food', price: 100, is_active: true, is_available: true }],
      '/api/registers': [{ id: 1, code: 'TEST', name: 'Test register', default_order_type: 'takeout' }],
      '/api/register-sessions': [{ id: 1, register_id: 1, register_name: 'Test register', session_code: 'TEST-SHIFT', business_date: todayISO(), status: 'open' }],
      '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
    };
    return route.fulfill({ json: data[path] ?? [] });
  });
  await page.goto('/pos');
  await page.getByRole('button', { name: 'Start Order First' }).click();
  await page.getByRole('button', { name: /Recovery meal/ }).click();
  await page.getByRole('dialog', { name: 'Configure menu item' }).getByRole('button', { name: 'Add to Order' }).click();
  await expect(page.locator('#order-cart-panel')).toContainText('Recovery meal');
  authenticated = false;
  // The actual API client emits this event only on a rejected refresh or gate.
  await page.evaluate(() => window.dispatchEvent(new Event('pos:auth-recovery-required')));
  await expect(page.getByRole('heading', { name: 'Sign in again to continue' })).toBeVisible();
  await page.getByRole('button', { name: 'Save local draft & sign in' }).click();
  await expect(page).toHaveURL(/\/login\?/);
  const drafts = await page.evaluate(() => JSON.parse(localStorage.getItem('pos_offline_order_drafts_v2') || '[]'));
  expect(drafts).toHaveLength(1);
  expect(drafts[0].owner_id).toBe(account.id);
  expect(drafts[0].cart).toHaveLength(1);
  expect(writes).toEqual([]);
  await page.getByLabel('Username', { exact: true }).fill(account.username);
  await page.getByLabel('Password', { exact: true }).fill('Synthetic-Private-456');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await expect(page).toHaveURL(/\/pos$/);
  await expect(page.getByText('1 local drafts')).toBeVisible();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('pos_offline_order_drafts_v2') || '[]')[0].owner_id)).toBe(account.id);
  expect(writes).toEqual([]);
});
