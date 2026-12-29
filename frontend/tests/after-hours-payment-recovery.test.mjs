import assert from 'node:assert/strict';
import test from 'node:test';
import {afterHoursPaymentFingerprint,matchesAfterHoursPayment,recordedAfterHoursPayment} from '../lib/afterHoursPaymentRecovery.mjs';

const attempt={tender:'gcash',amount_received:'50.00',reference:'FIXTURE-REF'};
const context={userId:12,sessionId:21,orderId:31};
const receipt={id:31,status:'paid',payment_breakdown:[{tender_type:'gcash',amount_received:50,reference_no:'FIXTURE-REF'}]};

test('recovery requires exact one paid receipt, order, tender, decimal amount and reference',()=>{
  assert.equal(matchesAfterHoursPayment(receipt,31,attempt),true);
  assert.equal(matchesAfterHoursPayment(receipt,32,attempt),false);
  assert.equal(matchesAfterHoursPayment({...receipt,status:'draft'},31,attempt),false);
  assert.equal(matchesAfterHoursPayment({...receipt,payment_breakdown:[...receipt.payment_breakdown,...receipt.payment_breakdown]},31,attempt),false);
  for(const difference of [{tender:'cash'},{amount_received:'50.01'},{reference:'FIXTURE-OTHER'}])assert.equal(matchesAfterHoursPayment(receipt,31,{...attempt,...difference}),false);
  assert.deepEqual(recordedAfterHoursPayment(receipt,31),attempt);
  assert.equal(recordedAfterHoursPayment({...receipt,payment_breakdown:[{tender_type:'gcash',amount_received:'50.001'}]},31),null);
});

test('payment fingerprint is stable across decimal string forms but scoped to actor, session, order and exact tender',async()=>{
  const original=await afterHoursPaymentFingerprint(attempt,context);
  assert.match(original,/^[a-f0-9]{64}$/);
  assert.equal(await afterHoursPaymentFingerprint({...attempt,amount_received:50,reference:' FIXTURE-REF '},context),original);
  for(const change of [{userId:13},{sessionId:22},{orderId:32}])assert.notEqual(await afterHoursPaymentFingerprint(attempt,{...context,...change}),original);
  for(const change of [{tender:'cash'},{amount_received:'50.01'},{reference:'FIXTURE-OTHER'}])assert.notEqual(await afterHoursPaymentFingerprint({...attempt,...change},context),original);
  assert.equal(await afterHoursPaymentFingerprint({...attempt,amount_received:'50.001'},context),null);
  assert.equal(await afterHoursPaymentFingerprint({...attempt,reference:null},context),null);
});
