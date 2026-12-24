import assert from 'node:assert/strict';
import test from 'node:test';
import {bookableCheckoutFolios, canEditCheckoutRouting, canSendCheckoutFolio, findCheckoutFolios, selectedCheckoutFolio} from '../lib/checkoutFolio.mjs';

const date = '2026-12-21';
const active = {id: 12, room_number: '302', guest_label: 'Demo Guest', stay_date: date, is_active: true, booking_status: 'in_house'};
const valid = {tender_type:'room_charge', room_charge_booking_snapshot_id:'12', room_charge_room_number:'302', room_charge_guest_label:'Demo Guest', room_charge_booking_date:date};

test('search finds matching active in-house guests for this business date without selecting a match automatically', () => {
  const rows = bookableCheckoutFolios([
    active,
    {...active, id: 16, room_number: '303'},
    {...active, id: 18, stay_date: '2026-12-20'},
    {...active, id: 20, is_active: false},
    {...active, id: 22, booking_status: 'checked_out'},
    {...active, id: 24, guest_label: ''},
  ], date);
  assert.deepEqual(findCheckoutFolios(rows, 'Demo guest').map((r) => r.id), [12, 16]);
  assert.deepEqual(findCheckoutFolios(rows, '302 guest').map((r) => r.id), [12]);
  assert.deepEqual(findCheckoutFolios(rows, ''), []);
  assert.deepEqual(findCheckoutFolios(rows, 'cannot match'), []);
  assert.equal(canSendCheckoutFolio({tender_type:'room_charge'}, rows, false), false);
});

test('a room identity confirms only when the selected snapshot, room, guest, and stay are still current', () => {
  assert.deepEqual(selectedCheckoutFolio(valid, [active]), active);
  assert.equal(canSendCheckoutFolio(valid, [active], false), true);
  assert.equal(canSendCheckoutFolio({...valid, room_charge_guest_label:'Wrong Guest'}, [active], true), false);
  assert.equal(canSendCheckoutFolio({...valid, room_charge_booking_date:'2026-12-20'}, [active], false), false);
  assert.equal(canSendCheckoutFolio(valid, [], true), false);
});

test('drawer clerks do not get supervisor routing or manual folio; cash does not depend on booking lookup', () => {
  const cashier = {role:'cashier', permissions:['pos.use','room_charges.manage']};
  const manager = {role:'manager', permissions:['pos.use','settings.manage']};
  const manual = {tender_type:'room_charge', manual_folio:true, room_charge_room_number:'302', room_charge_guest_label:'Demo Guest', room_charge_booking_date:'2026-12-24', room_charge_note:'Reception confirmed booking R302'};
  assert.equal(canEditCheckoutRouting(cashier), false);
  assert.equal(canEditCheckoutRouting(manager), true);
  assert.equal(canSendCheckoutFolio(manual, [], canEditCheckoutRouting(cashier)), false);
  assert.equal(canSendCheckoutFolio(manual, [], canEditCheckoutRouting(manager)), true);
  assert.equal(canSendCheckoutFolio({...manual, room_charge_guest_label:' '}, [], true), false);
  assert.equal(canSendCheckoutFolio({...manual, room_charge_note:' '}, [], true), false);
  assert.equal(canSendCheckoutFolio({...manual, room_charge_booking_date:' '}, [], true), false);
  assert.equal(canSendCheckoutFolio({tender_type:'cash'}, [], false), true);
});
