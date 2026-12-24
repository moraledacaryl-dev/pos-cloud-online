// Presentation-only: preserve original order total and all financial evidence.
// A void can also follow payment or a pending folio posting. In those cases
// do not infer a reversal from status alone.
export function isUnpaidVoid(order) {
  if (order?.status !== 'voided' || order.paid_amount == null || Number(order.paid_amount) !== 0) return false;
  const nonzero = (value) => value != null && Number(value) !== 0;
  return !nonzero(order.refunded_total) && !nonzero(order.settled_amount) && !nonzero(order.folio_pending_amount)
    && !(order.payment_breakdown || []).some((payment) => nonzero(payment.amount_applied));
}
export function reviewNet(order) {
  return isUnpaidVoid(order) ? 0 : Math.max(Number(order?.total_amount || 0) - Number(order?.refunded_total || 0), 0);
}
export function reviewRefundableBalance(order) {
  return isUnpaidVoid(order) ? 0 : order?.refundable_balance;
}
