import { expect, test } from '@playwright/test';

test('Reception sends only saved included breakfast plans and recovers the same request', async ({ page }) => {
  const sent = [];
  let allowed = true;
  let ticketed = false;
  let sessionId = 12;
  await page.route('**/api/**', route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/api/auth/me') return route.fulfill({ json: { id: 201, username: 'fictional-reception', role: 'staff', permissions: [] } });
    if (pathname === '/api/reception-breakfast/plans') {
      return route.fulfill({ status: allowed ? 200 : 403, json: allowed ? {
        service_date: '2026-12-28', shift: 'Fixture morning', session_id: sessionId, rooms: [{ booking_id: 7, room_name: 'Fixture room',
          plans: [{ guest_slot: 1, revision: 2, meal_name: 'Fixture pancake', drink_choice: 'sikwate', status: ticketed ? 'ticketed' : 'planned' }] }],
      } : {} });
    }
    if (pathname === '/api/reception-breakfast/send' && route.request().method() === 'POST') {
      sent.push(route.request().postDataJSON());
      if (sent.length === 1) return route.fulfill({ status: 503, json: { detail: 'Fixture response unavailable' } });
      ticketed = true;
      return route.fulfill({ json: { order_no: 'FIXTURE-BF', status: 'sent' } });
    }
    return route.fulfill({ status: 404, json: { detail: 'Unexpected route' } });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/reception-breakfast');
  await expect(page.getByRole('heading', { name: 'Reception breakfast' })).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'POS sections' })).toHaveCount(0);
  await page.getByLabel('Room', { exact: true }).selectOption('7');
  await page.getByRole('checkbox', { name: 'Select guest 1' }).check();
  await page.getByRole('button', { name: 'Send selected breakfasts' }).click();
  await expect(page.locator('.error-text[role="alert"]')).toContainText('Retry the original request');
  // An ambiguous response stays held if the named register moves to another shift.
  sessionId = 13;
  await page.reload();
  await expect(page.getByText(/The original breakfast shift cannot be verified/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retry original order' })).toHaveCount(0);
  expect(sent).toHaveLength(1);
  sessionId = 12;
  await page.getByRole('button', { name: 'Refresh plans' }).click();
  await page.getByRole('button', { name: 'Retry original order' }).click();
  await expect(page.getByText('Order sent · FIXTURE-BF', { exact: true })).toBeVisible();
  expect(sent).toHaveLength(2);
  expect(sent[0]).toEqual(sent[1]);
  expect(Object.keys(sent[0]).sort()).toEqual(['booking_id', 'choices', 'client_request_id', 'expected_session_id', 'service_date']);
  expect(sent[0].expected_session_id).toBe(12);
  expect(sent[0].choices).toEqual([{ guest_slot: 1, revision: 2 }]);
  await page.getByLabel('Room', { exact: true }).selectOption('7');
  await expect(page.getByText('Guest 1 · Order sent', { exact: true })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Select guest 1' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2)).toBe(true);
  allowed = false;
  await page.getByRole('button', { name: 'Refresh plans' }).click();
  await expect(page.getByText('Access restricted', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Send selected breakfasts' })).toHaveCount(0);
});
