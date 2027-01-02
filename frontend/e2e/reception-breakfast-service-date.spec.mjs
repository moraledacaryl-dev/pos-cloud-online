import { expect, test } from '@playwright/test';

test('Reception holds an unconfirmed breakfast across a service date change in the same register session', async ({ page }) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  const sent = [];
  let serviceDate = '2030-01-02';
  await page.route('**/api/**', route => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (pathname === '/api/auth/me') {
      return route.fulfill({ json: { id: 91, username: 'fixture-reception', role: 'staff', permissions: [] } });
    }
    if (pathname === '/api/reception-breakfast/plans') {
      return route.fulfill({ json: {
        service_date: serviceDate, session_id: 22, shift: 'Fixture morning',
        rooms: [{
          booking_id: 44, room_name: 'Fixture room',
          plans: [
            { guest_slot: 1, revision: 2, meal_name: 'Pancake', drink_choice: 'sikwate', status: 'planned' },
            { guest_slot: 2, revision: 1, meal_name: 'Toast', drink_choice: 'brewed_coffee', status: 'ticketed' },
          ],
        }],
      } });
    }
    if (pathname === '/api/reception-breakfast/send' && request.method() === 'POST') {
      sent.push(request.postDataJSON());
      return route.abort('failed');
    }
    return route.fulfill({ status: 404, json: { detail: 'Unexpected fixture route' } });
  });

  await page.goto('/reception-breakfast');
  const room = page.getByLabel('Room', { exact: true });
  await room.selectOption('44');
  await expect(page.getByText('Guest 2 · Order sent', { exact: true })).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Select guest 2' })).toHaveCount(0);
  await page.getByRole('checkbox', { name: 'Select guest 1' }).check();
  const send = page.getByRole('button', { name: 'Send selected breakfasts' });
  await send.click();
  await expect(page.locator('.error-text[role="alert"]')).toContainText('Retry the original request');
  expect(sent).toEqual([{
    booking_id: 44, expected_session_id: 22, service_date: '2030-01-02',
    client_request_id: expect.any(String), choices: [{ guest_slot: 1, revision: 2 }],
  }]);

  // Keep the same operator, session, booking and plan revisions. Only the service day changes.
  serviceDate = '2030-01-03';
  await page.getByRole('button', { name: 'Refresh plans' }).click();
  await expect(page.getByText('2030-01-03 · Fixture morning')).toBeVisible();
  const hold = page.getByText(/The original breakfast shift cannot be verified/);
  await expect(hold).toBeVisible();
  await page.reload();
  await expect(hold).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retry original order' })).toHaveCount(0);
  await expect(room).toHaveCount(0);
  await expect(send).toHaveCount(0);
  expect(sent).toHaveLength(1);
});
