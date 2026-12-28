import assert from 'node:assert/strict';
import test from 'node:test';
import { buildReceiptHtml } from '../lib/receipt.js';

test('after-hours invoice keeps employee and shift attribution, escapes input and preserves ordinary invoice',()=>{
  const base={order_no:'FIXTURE-001',total_amount:50,lines:[],payment_breakdown:[]};
  const ordinary=buildReceiptHtml(base);
  assert.doesNotMatch(ordinary,/Employee:.*Shift:/);
  const restricted=buildReceiptHtml({...base,cashier_name:'Fixture <Security>',after_hours_shift:'Night & Early'});
  assert.match(restricted,/Employee: Fixture &lt;Security&gt; · Shift: Night &amp; Early/);
  assert.match(restricted,/FIXTURE-001/);
});
