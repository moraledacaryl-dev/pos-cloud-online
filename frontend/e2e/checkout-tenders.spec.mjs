import { expect, test } from '@playwright/test';
import { todayISO } from '../lib/posWorkspace.mjs';

async function openCheckout(page, viewport = { width: 768, height: 1024 }) {
  await page.setViewportSize(viewport);
  const writes = [];
  const businessDate = todayISO();
  const order = { id: 991, order_no: 'DEMO-991', total_amount: 595, lines: [], payments: [] };
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url());
    const method = route.request().method();
    if (method === 'PUT' && pathname === '/api/customer-display/main') return route.fulfill({ json: {} });
    if (method !== 'GET') {
      const body = route.request().postDataJSON();
      writes.push({ pathname, method, body });
      if (method === 'POST' && pathname === '/api/orders') return route.fulfill({ json: { ...order, status: 'open' } });
      if (method === 'POST' && pathname === '/api/orders/991/pay') {
        // Mirror the server's electronic reference guard. This fixture must not
        // accept a missing reference that production would reject.
        const incoherent = body.payments.some((row) => ['gcash', 'card', 'bank_transfer'].includes(row.tender_type) &&
          (!String(row.reference_no ?? '').trim() || Number(row.amount_received) !== Number(row.amount_applied)));
        if (incoherent) return route.fulfill({ status: 400, json: { detail: 'Electronic payments require a transaction reference and matching received and applied amounts.' } });
        return route.fulfill({ json: { ...order, status: body.payments.some((row) => row.tender_type === 'room_charge') ? 'folio_pending' : 'paid' } });
      }
      return route.fulfill({ status: 405, json: {} });
    }
    const replies = {
      '/api/auth/me': { id: 1, username: 'checkout-review', role: 'owner', full_name: 'Checkout review' },
      '/api/catalog/items': [{ id: 71, external_sku_id: 'DEMO-1', menu_item_name: 'Reunion Platter', display_name: 'Reunion Platter', sku_code: 'DEMO-1', category_name: 'Mains', price: 595, is_active: true, is_available: true }],
      '/api/registers': [{ id: 1, name: 'Demo register', code: 'DEMO', default_order_type: 'dine_in', accounting_financial_account_id: 123 }],
      '/api/register-sessions': [{ id: 1, register_id: 1, register_name: 'Demo register', session_code: 'DEMO-SHIFT', business_date: businessDate, status: 'open' }],
      '/api/room-charges/in-house-bookings': [{ id: 41, room_number: '302', guest_label: 'Demo Guest', stay_date: businessDate, beds24_booking_id: 'SAMPLE-302' }],
      '/api/system-settings/table-layout': {},
      '/api/system-settings/receipt-profile': {},
      '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
    };
    return route.fulfill({ json: replies[pathname] ?? [] });
  });
  await page.goto('/pos');
  await page.getByRole('button', { name: 'Start Order First' }).click();
  await page.getByRole('button', { name: /Reunion Platter/ }).click();
  await page.getByRole('dialog', { name: 'Configure menu item' }).getByRole('button', { name: 'Add to Order' }).click();
  const review = page.getByRole('button', { name: /^Review order/ });
  if (await review.isVisible()) await review.click();
  await page.locator('#order-cart-panel').getByRole('button', { name: /^Pay / }).click();
  const dialog = page.getByRole('dialog', { name: 'Payment', exact: true });
  await expect(dialog).toBeVisible();
  return { dialog, writes };
}

async function verifyMockPayment(dialog, writes, tenderRecords, button = 'Pay Now') {
  await dialog.getByRole('button', { name: button, exact: true }).click();
  await expect.poll(() => writes.length).toBe(2);
  expect(writes.map((row) => row.pathname)).toEqual(['/api/orders', '/api/orders/991/pay']);
  expect(writes[1].body.payments).toMatchObject(tenderRecords);
}

test('checkout cash is explicit, optional controls are disclosed, and Pay remains visible at 320px', async ({ page }) => {
  const { dialog, writes } = await openCheckout(page, { width: 320, height: 700 });
  const pay = dialog.getByRole('button', { name: 'Pay Now', exact: true });
  await expect(pay).toBeInViewport({ ratio: 0.99 });
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(dialog.getByText('Save or hold order', { exact: true })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeFocused();
  await expect(dialog.getByRole('button', { name: 'Exact cash', exact: true })).toBeVisible();
  await expect(dialog.getByLabel('Settlement Account')).toBeHidden();
  await expect(dialog.getByRole('button', { name: 'Hold Order', exact: true })).toBeHidden();
  await expect(pay).toBeDisabled();
  await page.keyboard.press('Control+Enter');
  await expect(dialog.getByRole('alert')).toContainText('Applied payment must equal cart total.');
  expect(writes).toEqual([]);
  await dialog.getByRole('button', { name: 'Exact cash', exact: true }).click();
  await expect(pay).toBeEnabled();
  await expect(dialog.getByLabel('Received', { exact: true })).toHaveValue('595');
  await expect(dialog.getByLabel('Applied', { exact: true })).toHaveValue('595');
  await dialog.getByText('Number pad', { exact: true }).click();
  await expect(dialog.locator('.paypad-grid')).toHaveCSS('grid-template-columns', /^\S+ \S+ \S+$/);
  await expect(pay).toBeInViewport({ ratio: 0.99 });
  await verifyMockPayment(dialog, writes, [{ tender_type: 'cash', amount_applied: 595, amount_received: 595, accounting_financial_account_id: 123 }]);
});

test('checkout split cash and GCash preserves entered references and routing', async ({ page }) => {
  const { dialog, writes } = await openCheckout(page);
  const first = dialog.getByRole('region', { name: 'Payment 1', exact: true });
  await first.getByLabel('Received', { exact: true }).fill('350');
  await expect(first.getByLabel('Applied', { exact: true })).toHaveValue('350');
  await first.getByLabel('Applied', { exact: true }).fill('300');
  await first.getByLabel('Received', { exact: true }).fill('340');
  await expect(first.getByLabel('Applied', { exact: true })).toHaveValue('300');
  await dialog.getByText('Split payment', { exact: true }).click();
  await dialog.getByRole('button', { name: 'GCash remaining', exact: true }).click();
  const second = dialog.getByRole('region', { name: 'Payment 2', exact: true });
  await expect(second.getByLabel('Applied', { exact: true })).toHaveValue('295');
  await first.getByLabel('Received', { exact: true }).fill('330');
  await expect(first.getByLabel('Applied', { exact: true })).toHaveValue('300');
  await expect(second.getByLabel('Applied', { exact: true })).toHaveValue('295');
  await expect(dialog.getByRole('button', { name: 'Pay Now', exact: true })).toBeDisabled();
  await second.getByLabel('Transaction reference (required)', { exact: true }).fill('DEMO-GCASH');
  await second.getByText('Settlement routing', { exact: true }).click();
  await second.getByLabel('Settlement Account').fill('456');
  await verifyMockPayment(dialog, writes, [
    { tender_type: 'cash', amount_applied: 300, amount_received: 330, accounting_financial_account_id: 123 },
    { tender_type: 'gcash', amount_applied: 295, amount_received: 295, accounting_financial_account_id: 456, reference_no: 'DEMO-GCASH' },
  ]);
});

test('typing single-tender cash applies the amount and shows only the real change', async ({ page }) => {
  const { dialog, writes } = await openCheckout(page);
  const pay = dialog.getByRole('button', { name: 'Pay Now', exact: true });
  const received = dialog.getByLabel('Received', { exact: true });
  const applied = dialog.getByLabel('Applied', { exact: true });
  await received.fill('200');
  await expect(applied).toHaveValue('200');
  await expect(dialog.getByText('₱395.00 left to apply', { exact: true })).toBeVisible();
  await expect(pay).toBeDisabled();
  await received.fill('');
  await expect(applied).toHaveValue('');
  await dialog.getByText('Number pad', { exact: true }).click();
  await dialog.getByRole('button', { name: '7', exact: true }).click();
  await dialog.getByRole('button', { name: '00', exact: true }).click();
  await expect(received).toHaveValue('700');
  await expect(applied).toHaveValue('595');
  await expect(dialog.getByText('Change due', { exact: true })).toBeVisible();
  await expect(dialog.getByText('₱105.00', { exact: true })).toBeVisible();
  await expect(pay).toBeEnabled();
  await verifyMockPayment(dialog, writes, [{ tender_type: 'cash', amount_applied: 595, amount_received: 700, accounting_financial_account_id: 123 }]);
});

for (const [method, label] of [['card', 'Card'], ['gcash', 'GCash'], ['bank_transfer', 'Bank transfer']]) {
  test(`checkout ${label} requires a visible transaction reference before any write`, async ({ page }) => {
    const { dialog, writes } = await openCheckout(page, { width: 1024, height: 768 });
    await dialog.getByRole('combobox', { name: /^Tender/ }).selectOption(method);
    const reference = dialog.getByLabel('Transaction reference (required)', { exact: true });
    const pay = dialog.getByRole('button', { name: 'Pay Now', exact: true });
    await expect(reference).toBeVisible();
    await expect(reference).toHaveAttribute('required', '');
    await dialog.getByRole('button', { name: 'Apply order total', exact: true }).click();
    await expect(pay).toBeDisabled();
    await reference.fill('    ');
    await page.keyboard.press('Control+Enter');
    await expect(dialog.getByRole('alert')).toContainText(`Enter the ${label} transaction reference`);
    expect(writes).toEqual([]);
    await reference.fill(`DEMO-${method}`);
    await expect(pay).toBeEnabled();
    await expect(dialog.getByRole('region', { name: /^Payment \d/ })).toHaveCount(1);
    await verifyMockPayment(dialog, writes, [{ tender_type: method, amount_applied: 595, amount_received: 595, accounting_financial_account_id: null, reference_no: `DEMO-${method}` }]);
  });
}

test('room charge requires guest context and passes the selected booking into folio payment', async ({ page }) => {
  const { dialog, writes } = await openCheckout(page);
  await dialog.getByRole('combobox', { name: /^Tender/ }).selectOption('room_charge');
  await dialog.getByRole('button', { name: 'Apply order total', exact: true }).click();
  await expect(dialog.getByLabel('Received', { exact: true })).toHaveCount(0);
  const finalize = 'Finalize / Send to Folio';
  await dialog.getByRole('button', { name: finalize, exact: true }).click();
  await expect(dialog.getByRole('alert')).toContainText('Select a room or guest');
  expect(writes).toEqual([]);
  await dialog.getByRole('combobox', { name: /^In-House Booking/ }).selectOption('41');
  await expect(dialog.getByLabel('Room Number', { exact: true })).toHaveValue('302');
  await verifyMockPayment(dialog, writes, [{ tender_type: 'room_charge', amount_applied: 595, amount_received: 0, accounting_financial_account_id: null, room_charge_booking_snapshot_id: 41, room_charge_room_number: '302', room_charge_beds24_booking_id: 'SAMPLE-302' }], finalize);
});
