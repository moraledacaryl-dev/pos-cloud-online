import { expect, test } from '@playwright/test';
import { todayISO } from '../lib/posWorkspace.mjs';

async function openCheckout(page, viewport = { width: 768, height: 1024 }, { cashier = false, failBookingLookup = false, drawerOnly = false, rejectFirstPayment = false, losePaymentResponse = false } = {}) {
  await page.setViewportSize(viewport);
  const writes = [];
  const businessDate = todayISO();
  let rejectPayment = rejectFirstPayment;
  let lookupAvailable = !failBookingLookup;
  const order = { id: 991, order_no: 'DEMO-991', total_amount: 595, lines: [], payments: [] };
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url());
    const method = route.request().method();
    if (method === 'PUT' && pathname === '/api/customer-display/main') return route.fulfill({ json: {} });
    if (method !== 'GET') {
      const body = route.request().postDataJSON();
      writes.push({ pathname, method, body });
      if (method === 'POST' && pathname === '/api/orders') return route.fulfill({ json: { ...order, status: 'open' } });
      if (method === 'PUT' && pathname === '/api/orders/991') return route.fulfill({ json: { ...order, status: 'open' } });
      if (method === 'POST' && pathname === '/api/orders/991/pay') {
        if (losePaymentResponse) return route.abort('connectionreset');
        if (rejectPayment) {
          rejectPayment = false;
          return route.fulfill({ status: 400, json: { detail: 'Fixture: payment rejected; no payment recorded.' } });
        }
        // Mirror the server's electronic reference guard. This fixture must not
        // accept a missing reference that production would reject.
        const incoherent = body.payments.some((row) => ['gcash', 'card', 'bank_transfer'].includes(row.tender_type) &&
          (!String(row.reference_no ?? '').trim() || Number(row.amount_received) !== Number(row.amount_applied)));
        if (incoherent) return route.fulfill({ status: 400, json: { detail: 'Electronic payments require a transaction reference and matching received and applied amounts.' } });
        const invalidFolioReceipt = body.payments.some((row) => row.tender_type === 'room_charge' &&
          row.amount_received != null && Number(row.amount_received) !== Number(row.amount_applied));
        if (invalidFolioReceipt) return route.fulfill({ status: 400, json: { detail: 'Non-cash amount received must equal the applied amount.' } });
        return route.fulfill({ json: { ...order, status: body.payments.some((row) => row.tender_type === 'room_charge') ? 'folio_pending' : 'paid' } });
      }
      return route.fulfill({ status: 405, json: {} });
    }
    if (pathname === '/api/room-charges/in-house-bookings' && !lookupAvailable) {
      return route.fulfill({ status: 503, json: { detail: 'Fixture: unavailable' } });
    }
    const replies = {
      '/api/auth/me': { id: 1, username: 'checkout-review', role: cashier ? 'cashier' : 'owner', permissions: cashier ? ['pos.use'] : ['pos.use','settings.manage'], full_name: 'Checkout review' },
      '/api/catalog/items': [{ id: 71, external_sku_id: 'DEMO-1', menu_item_name: 'Reunion Platter', display_name: 'Reunion Platter', sku_code: 'DEMO-1', category_name: 'Mains', price: 595, is_active: true, is_available: true }],
      '/api/registers': [{ id: 1, name: 'Demo register', code: 'DEMO', default_order_type: 'dine_in', accounting_financial_account_id: 123 }],
      '/api/register-sessions': [{ id: 1, register_id: 1, register_name: 'Demo register', session_code: 'DEMO-SHIFT', business_date: businessDate, status: 'open' }],
      '/api/room-charges/in-house-bookings': [
        { id: 41, room_number: '302', guest_label: 'Demo Guest', stay_date: businessDate, beds24_booking_id: 'SAMPLE-302', is_active: true },
        { id: 42, room_number: '303', guest_label: 'Demo Guest', stay_date: businessDate, is_active: true },
        { id: 43, room_number: '302', guest_label: 'Inactive Guest', stay_date: businessDate, is_active: false },
      ],
      '/api/system-settings/table-layout': {},
      '/api/system-settings/receipt-profile': {},
      '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
    };
    return route.fulfill({ json: replies[pathname] ?? [] });
  });
  await page.goto('/pos');
  if (drawerOnly) return { writes };
  await page.getByRole('button', { name: 'Start Order First' }).click();
  await page.getByRole('button', { name: /Reunion Platter/ }).click();
  await page.getByRole('dialog', { name: 'Configure menu item' }).getByRole('button', { name: 'Add to Order' }).click();
  const review = page.getByRole('button', { name: /^Review order/ });
  if (await review.isVisible()) await review.click();
  await page.locator('#order-cart-panel').getByRole('button', { name: /^Pay / }).click();
  const dialog = page.getByRole('dialog', { name: 'Payment', exact: true });
  await expect(dialog).toBeVisible();
  return { dialog, writes, recoverBookings: () => { lookupAvailable = true; } };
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
  await dialog.getByRole('button', { name: /^GCash ₱295/ }).click();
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

test('cashier explicitly picks the correct verified folio after no match, with drawer tools hidden', async ({ page }) => {
  const { dialog, writes } = await openCheckout(page, { width: 768, height: 1024 }, { cashier: true });
  await dialog.getByRole('combobox', { name: /^Tender/ }).selectOption('room_charge');
  await dialog.getByRole('button', { name: 'Apply order total', exact: true }).click();
  await expect(dialog.getByLabel('Received', { exact: true })).toHaveCount(0);
  await expect(dialog.getByText('Supervisor folio details', { exact: true })).toHaveCount(0);
  const finalize = 'Finalize / Send to Folio';
  const pay = dialog.getByRole('button', { name: finalize, exact: true });
  await expect(pay).toBeDisabled();
  await page.keyboard.press('Control+Enter');
  await expect(dialog.getByRole('alert')).toContainText('Choose a verified in-house booking');
  expect(writes).toEqual([]);
  const lookup = dialog.getByRole('searchbox', { name: 'Find an in-house room or guest' });
  await lookup.fill('not a booking');
  await expect(dialog.getByText(/No matching in-house booking/)).toBeVisible();
  await lookup.fill('demo guest');
  await expect(dialog.getByRole('list', { name: 'Matching in-house bookings' }).getByRole('button')).toHaveCount(2);
  await expect(pay).toBeDisabled();
  await lookup.fill('302');
  await expect(dialog.getByRole('button', { name: /Inactive Guest/ })).toHaveCount(0);
  await dialog.getByRole('button', { name: /^Room 302 · Demo Guest/ }).click();
  await expect(dialog.getByText('Booking confirmed for this charge')).toBeVisible();
  await expect(dialog.getByRole('alert')).toHaveCount(0);
  await expect(pay).toBeEnabled();
  await dialog.getByRole('button', { name: 'Change booking', exact: true }).click();
  await expect(pay).toBeDisabled();
  await lookup.fill('302');
  await dialog.getByRole('button', { name: /^Room 302 · Demo Guest/ }).click();
  await verifyMockPayment(dialog, writes, [{ tender_type: 'room_charge', amount_applied: 595, amount_received: null, accounting_financial_account_id: null, room_charge_booking_snapshot_id: 41, room_charge_room_number: '302', room_charge_beds24_booking_id: 'SAMPLE-302' }], finalize);
});

test('unavailable booking lookup recovers without writing payment or booking data', async ({ page }) => {
  const { dialog, writes, recoverBookings } = await openCheckout(page, { width: 1024, height: 768 }, { cashier: true, failBookingLookup: true });
  await dialog.getByRole('combobox', { name: /^Tender/ }).selectOption('room_charge');
  await expect(dialog.getByText(/Bookings are temporarily unavailable/)).toBeVisible();
  recoverBookings();
  await dialog.getByRole('button', { name: 'Refresh bookings' }).click();
  await dialog.getByRole('searchbox', { name: 'Find an in-house room or guest' }).fill('302');
  await expect(dialog.getByRole('button', { name: /^Room 302 · Demo Guest/ })).toBeVisible();
  expect(writes).toEqual([]);
});

test('balanced split never adds the full bill and manual empty rows cannot settle', async ({ page }) => {
  const { dialog, writes } = await openCheckout(page, { width: 768, height: 1024 });
  const pay = dialog.getByRole('button', { name: 'Pay Now', exact: true });
  await dialog.getByRole('button', { name: 'Exact cash', exact: true }).click();
  await dialog.getByText('Split payment', { exact: true }).click();
  await expect(dialog.getByText(/The total is covered/)).toBeVisible();
  await expect(dialog.getByRole('button', { name: /^GCash ₱/ })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Enter another payment manually', exact: true }).click();
  await expect(pay).toBeDisabled();
  await page.keyboard.press('Control+Enter');
  await expect(dialog.getByRole('alert')).toContainText('Each payment needs an amount');
  expect(writes).toEqual([]);
});

test('drawer close is reachable and never writes until the cashier confirms valid details', async ({ page }) => {
  const { writes } = await openCheckout(page, { width: 1024, height: 768 }, { drawerOnly: true });
  await expect(page.locator('.pos-spaces-screen')).toBeVisible();
  await page.locator('.pos-tools-menu summary').click();
  await page.getByRole('button', { name: 'Close Session', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Close register session' });
  await expect(drawer).toBeVisible();
  await expect(drawer.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible();
  await drawer.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(drawer).toBeHidden();
  expect(writes).toEqual([]);
});

for (const [orientation, viewport] of [
  ['portrait', { width: 768, height: 1024 }],
  ['landscape', { width: 1024, height: 768 }],
]) {
  test(`a split correction fits the order without rewriting cash received in tablet ${orientation}`, async ({ page }) => {
    const { dialog, writes } = await openCheckout(page, viewport);
    const cash = dialog.getByRole('region', { name: 'Payment 1', exact: true });
    await cash.getByLabel('Received', { exact: true }).fill('300');
    await dialog.getByText('Split payment', { exact: true }).click();
    await dialog.getByRole('button', { name: /^GCash ₱295/ }).click();
    const gcash = dialog.getByRole('region', { name: 'Payment 2', exact: true });
    await gcash.getByLabel('Transaction reference (required)', { exact: true }).fill('DEMO-CORRECT');
    await gcash.getByLabel('Received', { exact: true }).fill('260');
    await gcash.getByLabel('Applied', { exact: true }).fill('260');
    await expect(cash.getByRole('button', { name: /Apply ₱335/ })).toHaveCount(0);
    await cash.getByLabel('Received', { exact: true }).fill('350');
    await expect(dialog.getByRole('button', { name: 'Pay Now', exact: true })).toBeDisabled();
    await cash.getByRole('button', { name: 'Apply ₱335.00 to this payment', exact: true }).click();
    await expect(cash.getByLabel('Applied', { exact: true })).toHaveValue('335.00');
    await expect(cash.getByLabel('Received', { exact: true })).toHaveValue('350');
    await expect(gcash.getByLabel('Applied', { exact: true })).toHaveValue('260');
    await expect(gcash.getByLabel('Transaction reference (required)', { exact: true })).toHaveValue('DEMO-CORRECT');
    await expect(dialog.getByRole('button', { name: 'Pay Now', exact: true })).toBeEnabled();
    expect(writes).toEqual([]);
  });
}

for (const [name, viewport] of [['portrait', { width: 768, height: 1024 }], ['landscape', { width: 1024, height: 768 }]]) {
  test(`checkout keeps totals and tender entries after confirmed rejection in ${name}`, async ({ page }) => {
    const { dialog, writes } = await openCheckout(page, viewport, { rejectFirstPayment: true });
    await dialog.getByLabel('Tender').selectOption('gcash');
    const reference = dialog.getByLabel('Transaction reference (required)', { exact: true });
    await expect(reference).toHaveAccessibleDescription('Enter the GCash reference for this payment.');
    await reference.fill('DEMO-RETRY');
    await dialog.getByLabel('Received', { exact: true }).fill('595');
    await dialog.getByRole('button', { name: 'Apply order total', exact: true }).click();
    await reference.focus();
    await page.setViewportSize({ ...viewport, height: 490 });
    await expect(dialog.locator('.checkout-live-totals')).toBeInViewport();
    const pay = dialog.getByRole('button', { name: 'Pay Now', exact: true });
    await expect(pay).toBeInViewport();
    await pay.click();
    await expect(dialog.getByRole('alert')).toContainText('payment rejected');
    await expect(reference).toHaveValue('DEMO-RETRY');
    await expect(dialog.getByLabel('Applied', { exact: true })).toHaveValue('595');
    await pay.click();
    await expect(page.getByRole('dialog', { name: 'Sales invoice preview' })).toBeVisible();
    expect(writes.filter(write => write.method === 'POST' && write.pathname === '/api/orders')).toHaveLength(1);
    const attempts = writes.filter(write => write.pathname === '/api/orders/991/pay');
    expect(attempts).toHaveLength(2);
    expect(attempts[1].body.payments).toEqual(attempts[0].body.payments);
  });
}

test('an unconfirmed payment blocks another submission and preserves the checkout', async ({ page }) => {
  const { dialog, writes } = await openCheckout(page, { width: 768, height: 1024 }, { losePaymentResponse: true });
  await dialog.getByRole('button', { name: 'Exact cash', exact: true }).click();
  const pay = dialog.getByRole('button', { name: 'Pay Now', exact: true });
  await pay.click();
  await expect(dialog.getByRole('alert')).toContainText(/verify Orders/i);
  await expect(pay).toBeDisabled();
  await expect(dialog.getByLabel('Received', { exact: true })).toHaveValue('595');
  await page.keyboard.press('Control+Enter');
  expect(writes.map(write => write.pathname)).toEqual(['/api/orders', '/api/orders/991/pay']);
});
