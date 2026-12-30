import { test, expect } from '@playwright/test';

test('owner checks Reception setup on demand and stale results clear', async ({ page }) => {
  let role = 'owner';
  const calls = [];
  await page.route('**/api/**', async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === '/api/auth/me') return route.fulfill({ json: {
      id: 91, session_version: 3, username: 'fixture-user', role, permissions: ['settings.manage'],
    } });
    if (url.pathname === '/api/system-settings') {
      if (!url.searchParams.has('breakfast_check')) return route.fulfill({ json: {} });
      calls.push([req.method(), req.headers()['x-pos-operator']]);
      if (calls.length > 1) return route.fulfill({ status: 409, json: {} });
      return route.fulfill({ json: {
        day: '2026-12-31',
        checks: { 'Reception sending': 'Off', 'Breakfast planning': 'Off',
          Register: 'Breakfast register missing or invalid', 'Manila shift': 'Check register first',
          'Drink station': 'Café', 'Kitchen menu': 'Kitchen routing matches',
          'Named list': 'Missing or invalid', Accounting: 'Unchecked while a switch is off' },
        people: [{ login: 'fictional-reception', staff_name: 'Fixture Employee', active_staff: true,
          listed: false, password_pending: true }],
      } });
    }
    return route.fulfill({ status: 403, json: {} });
  });
  await page.setViewportSize({ width: 820, height: 1024 });
  await page.goto('/settings');
  const panel = page.getByRole('region', { name: 'Reception breakfast' });
  await expect(panel).toBeVisible();
  expect(calls).toEqual([]);
  await panel.getByRole('button', { name: 'Check setup' }).click();
  await expect(panel.getByText('Breakfast register missing or invalid')).toBeVisible();
  await expect(panel.getByRole('link', { name: 'Manila shift' })).toHaveAttribute('href', '/sessions');
  await panel.locator('summary').click();
  await expect(panel.getByText(/First password change needed/)).toBeVisible();
  for (const width of [820, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().right <= innerWidth + 1)).toBe(true);
  }
  await panel.getByRole('button', { name: 'Check again' }).click();
  await expect(panel.getByText('Account changed. Reopen Settings.')).toBeVisible();
  await expect(panel.getByText('fictional-reception')).toHaveCount(0);
  expect(calls).toEqual([['GET', '91.3'], ['GET', '91.3']]);
  role = 'manager';
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Settings', exact: true })).toBeVisible();
  await expect(panel).toHaveCount(0);
});
