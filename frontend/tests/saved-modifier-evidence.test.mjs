import assert from 'node:assert/strict';
import test from 'node:test';
import { savedModifierCartFields, buildOrderWritePayload } from '../lib/posPayloads.mjs';

test('reopening a saved order preserves absent, explicit empty and selected modifier evidence', () => {
  const base = { catalog_item_id: 1, quantity: 1, price: 125 };
  const selection = [{ group_id: 7, options: [
    { option_id: 8, label: 'Jelly', price_delta: '15.00' },
    { option_id: null, label: 'Pearls', price_delta: '10.00' },
  ] }];
  const inputs = [{}, { modifier_evidence: [] }, { modifier_evidence: selection }];
  const payload = buildOrderWritePayload({
    sessionId: 1, cart: inputs.map(line => ({ ...base, ...savedModifierCartFields(line) })),
  });
  assert(!Object.hasOwn(payload.lines[0], 'modifiers'));
  assert.deepEqual(payload.lines[1].modifiers, []);
  assert.deepEqual(payload.lines[2].modifiers, [{ id: 7, labels: ['Jelly', 'Pearls'] }]);
  assert.equal(savedModifierCartFields(inputs[2]).metadata.groups[0].selections[0].price_delta, '15.00');
  assert.deepEqual(buildOrderWritePayload({ sessionId: 1, cart: [base] }).lines[0].modifiers, []);
});
