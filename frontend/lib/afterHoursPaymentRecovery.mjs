// Financial recovery compares canonical decimal strings, never approximate floats.
function cents(value) {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(String(value ?? ''));
  if (!match) return null;
  return `${match[1].replace(/^0+(?=\d)/, '')}.${(match[2] || '').padEnd(2, '0')}`;
}

function reference(value) {
  return typeof value === 'string' ? value.trim() || null : null;
}

export function recordedAfterHoursPayment(order, orderId) {
  if (order?.id !== orderId || order.status !== 'paid' || order.payment_breakdown?.length !== 1) return null;
  const payment = order.payment_breakdown[0];
  const amount = cents(payment.amount_received);
  if (!amount) return null;
  return {tender:payment.tender_type,amount_received:amount,reference:reference(payment.reference_no)};
}

export function matchesAfterHoursPayment(order, orderId, attempt) {
  const recorded = recordedAfterHoursPayment(order, orderId);
  return !!recorded && !!attempt && recorded.amount_received === cents(attempt.amount_received) &&
    recorded.tender === attempt.tender && recorded.reference === reference(attempt.reference);
}

// Persist only a confirmation fingerprint, not the payment reference or amount.
// The server's actor-bound replay still decides whether the original payment and
// its receiving account are valid. A browser digest never grants authorization.
export async function afterHoursPaymentFingerprint(attempt, {userId, sessionId, orderId}) {
  const amount = cents(attempt?.amount_received);
  if (!amount || amount === '0.00' || !['cash','gcash','card','bank_transfer'].includes(attempt?.tender)) return null;
  const ref=reference(attempt.reference);
  if (attempt.tender !== 'cash' && !ref) return null;
  const bytes = new TextEncoder().encode(JSON.stringify([userId, sessionId, orderId, attempt.tender, amount, ref]));
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, '0')).join('');
}
