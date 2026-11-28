import assert from 'node:assert/strict';
import test from 'node:test';

import {
  calculateCartTotals,
  emptyPayment,
  groupPriceLabel,
  parseTableValue,
  serviceLabel,
  tableKey,
  todayISO,
} from '../lib/posWorkspace.mjs';

test('POS workspace helpers preserve cashier-facing labels and table identity', () => {
  assert.equal(serviceLabel('folio_pending'), 'Billing');
  assert.equal(serviceLabel('preparing'), 'Waiting');
  assert.equal(tableKey('Garden', 'G1'), 'Garden::G1');
  assert.deepEqual(parseTableValue('Above Kitchen::AK2'), { area: 'Above Kitchen', code: 'AK2' });
});

test('new payments default to cash without leaking a stale room-charge identity', () => {
  const payment = emptyPayment('425.50', 12);
  assert.equal(payment.tender_type, 'cash');
  assert.equal(payment.amount_applied, '425.50');
  assert.equal(payment.accounting_financial_account_id, '12');
  assert.equal(payment.room_charge_booking_snapshot_id, '');
});

test('product groups show a range only when variants differ', () => {
  assert.equal(groupPriceLabel({ items: [{ price: 100 }, { price: 100 }] }), '₱100.00');
  assert.equal(groupPriceLabel({ items: [{ price: 100 }, { price: 150 }] }), '₱100.00-₱150.00');
});

test('cart totals match backend tax and service-charge calculation', () => {
  assert.deepEqual(calculateCartTotals([{
    price: 130,
    quantity: 1,
    discount_amount: 0,
    tax_rate: 0.12,
    service_charge_rate: 0.05,
  }]), { subtotal: 130, discount: 0, tax: 15.6, serviceCharge: 6.5, total: 152.1 });
});

test('POS business date always follows Manila even when device/runner is on UTC', () => {
  // 23:30 in Manila, still October 20.
  assert.equal(todayISO(new Date('2026-10-20T15:30:00Z')), '2026-10-20');
  // 00:30 in Manila, already October 21 though UTC remains October 20.
  assert.equal(todayISO(new Date('2026-10-20T16:30:00Z')), '2026-10-21');
  // Device elsewhere in the world must not change the business day.
  assert.equal(todayISO(new Date('2026-12-31T17:00:00Z')), '2027-01-01');
});

test('checkout retains unrounded tax and service until the final total, matching server settlement', () => {
  assert.deepEqual(calculateCartTotals([{
    price: '100.04', quantity: 1, tax_rate: '0.12', service_charge_rate: '0.10',
  }]), { subtotal: 100.04, discount: 0, tax: 12, serviceCharge: 10, total: 122.05 });
  assert.deepEqual(calculateCartTotals([{
    price: '100.05', quantity: 1, tax_rate: '0.12', service_charge_rate: '0.10',
  }]), { subtotal: 100.05, discount: 0, tax: 12.01, serviceCharge: 10.01, total: 122.06 });
});

test('checkout uses server half-up rounding for tax and fractional line quantities', () => {
  assert.deepEqual(calculateCartTotals([{
    price: '8.25', quantity: 1, tax_rate: '0.10',
  }]), { subtotal: 8.25, discount: 0, tax: 0.83, serviceCharge: 0, total: 9.08 });
  assert.deepEqual(calculateCartTotals([{
    price: '1.01', quantity: '0.5', tax_rate: '0.10',
  }]), { subtotal: 0.51, discount: 0, tax: 0.05, serviceCharge: 0, total: 0.56 });
  assert.deepEqual(calculateCartTotals([
    { price: '1.01', quantity: '0.5' },
    { price: '1.01', quantity: '0.5' },
  ]), { subtotal: 1.02, discount: 0, tax: 0, serviceCharge: 0, total: 1.02 });
});
