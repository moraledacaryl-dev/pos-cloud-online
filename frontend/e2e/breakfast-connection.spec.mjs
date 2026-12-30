import { expect, test } from '@playwright/test';

test.use({ viewport: { width: 820, height: 1024 }, video: 'off' });

for (const failure of ['choices', 'registers']) {
  test(`Room Breakfast recovers from unavailable ${failure} without reloading Sell`, async ({ page }) => {
    let offline = true;
    const writes = [];
    await page.route('**/api/**', route => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (req.method() !== 'GET') {
        writes.push(path);
        return route.abort();
      }
      if (path === '/api/auth/me') return route.fulfill({ json: {
        id: 901, username: 'practice', role: 'cashier', permissions: ['pos.use', 'orders.manage', 'dashboard.view'],
      } });
      if (offline && path === (failure === 'choices' ? '/api/breakfast/choices' : '/api/register-sessions')) {
        return route.fulfill({ status: 503, json: { detail: 'Practice outage' } });
      }
      if (path === '/api/breakfast/choices') return route.fulfill({ json: {
        service_date: '2026-10-10', catalog: [], allowances: [{ booking_id: 12, room_name: 'Test Room', included_remaining: 1, included_count: 1, available_included_slots: [1], used_slots: [], additional_price: 200 }],
      } });
      return route.fulfill({ json: path === '/api/register-sessions'
        ? [{ id: 5, register_name: 'Test till', business_date: '2026-10-10' }] : [] });
    });
    await page.goto('/breakfast');
    await expect(page.getByRole('alert').filter({ hasText: 'Practice outage' })).toContainText('Practice outage');
    const booking = page.getByRole('combobox', { name: 'Room / booking' });
    if (failure === 'registers') await booking.selectOption('12');
    offline = false;
    await page.getByRole('button', { name: 'Retry connection' }).click({ timeout: 4000 });
    await expect(page.getByRole('option', { name: 'Test till' })).toHaveCount(1);
    await expect(page.getByRole('alert').filter({ hasText: 'Practice outage' })).toHaveCount(0, { timeout: 3000 });
    await expect(page.getByRole('option', { name: /Test Room/ })).toHaveCount(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    if (failure === 'registers') await expect(booking).toHaveValue('12');
    expect(writes).toEqual([]);
    await page.getByRole('link', { name: 'Regular POS' }).click();
    await expect(page).toHaveURL(/\/pos$/);
  });
}
