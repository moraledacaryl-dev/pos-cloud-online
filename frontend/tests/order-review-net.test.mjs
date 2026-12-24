import assert from 'node:assert/strict';
import test from 'node:test';
import { reviewNet, reviewRefundableBalance, isUnpaidVoid } from '../lib/orderReview.mjs';

test('voided unpaid order shows zero net without changing historical order values', () => {
  const row = { status:'voided', total_amount:'270.00', paid_amount:'0.00', refunded_total:0, settled_amount:0, folio_pending_amount:0, refundable_balance:270, payment_breakdown:[] };
  assert.equal(reviewNet(row),0);
  assert.equal(reviewRefundableBalance(row),0);
  assert.equal(row.total_amount,'270.00');
  assert.equal(row.refunded_total,0);
  assert.equal(row.refundable_balance,270);
});
test('normal paid, refunded, folio pending, held and draft rows retain existing display math', () => {
  for (const row of [
    { status:'paid', total_amount:270,paid_amount:270,refunded_total:0, refundable_balance:270,expected:270 },
    { status:'paid', total_amount:270,paid_amount:270,refunded_total:135, refundable_balance:135,expected:135 },
    { status:'paid', total_amount:270,paid_amount:270,refunded_total:270, refundable_balance:0,expected:0 },
    { status:'folio_pending', total_amount:135,paid_amount:0,folio_pending_amount:135,refunded_total:0, refundable_balance:135,expected:135 },
    { status:'held', total_amount:270,paid_amount:0,refunded_total:0, refundable_balance:270,expected:270 },
    { status:'draft', total_amount:135,paid_amount:0,refunded_total:0, refundable_balance:135,expected:135 },
  ]) {
    assert.equal(reviewNet(row),row.expected);
    assert.equal(reviewRefundableBalance(row),row.refundable_balance);
  }
});
test('do not infer zero for a void with paid, settled, pending folio or uncertain payment evidence', () => {
  const base = { status:'voided',total_amount:270,paid_amount:0,refunded_total:0,refundable_balance:270 };
  for (const evidence of [
    {paid_amount:270}, {paid_amount:null}, {paid_amount:undefined}, {paid_amount:'invalid'},
    {settled_amount:135}, {folio_pending_amount:270}, {payment_breakdown:[{amount_applied:270}]},
  ]) {
    const row = {...base,...evidence};
    assert.equal(isUnpaidVoid(row),false);
    assert.equal(reviewNet(row),270);
    assert.equal(reviewRefundableBalance(row),270);
  }
});

test('preserve recorded refund evidence on an otherwise inconsistent void', () => {
  const row = {status:'voided',paid_amount:0,total_amount:270,refunded_total:135,refundable_balance:135};
  assert.equal(isUnpaidVoid(row),false);
  assert.equal(reviewNet(row),135);
  assert.equal(reviewRefundableBalance(row),135);
});
