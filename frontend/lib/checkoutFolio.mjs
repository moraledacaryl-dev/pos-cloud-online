const normalize = (value) => String(value ?? '').trim().toLocaleLowerCase();
const guest = (booking) => String(booking?.guest_label || booking?.guest_name || '').trim();

export function canEditCheckoutRouting(user) {
  return Array.isArray(user?.permissions) && user.permissions.some((key) => key === 'settings.manage' || key === '*');
}

export function bookableCheckoutFolios(rows, date) {
  if (!Array.isArray(rows) || !date) return [];
  return rows.filter((row) => row.id && row.stay_date === date && row.is_active !== false &&
    !['checked_out', 'cancelled', 'canceled'].includes(normalize(row.booking_status)) &&
    normalize(row.room_number) && guest(row));
}

export function findCheckoutFolios(rows, query, limit = 6) {
  const terms = normalize(query).split(/\s+/).filter(Boolean);
  if (!terms.length) return [];
  return rows.filter((row) => {
    const label = normalize(`${row.room_number} ${row.guest_label || ''} ${row.guest_name || ''}`);
    return terms.every((term) => label.includes(term));
  }).slice(0, limit);
}

export function selectedCheckoutFolio(row, rows) {
  if (!row.room_charge_booking_snapshot_id) return null;
  return rows.find((booking) => String(booking.id) === String(row.room_charge_booking_snapshot_id) &&
    normalize(booking.room_number) === normalize(row.room_charge_room_number) &&
    normalize(guest(booking)) === normalize(row.room_charge_guest_label) &&
    booking.stay_date === row.room_charge_booking_date) || null;
}

export function canSendCheckoutFolio(row, rows, supervisor) {
  if (row.tender_type !== 'room_charge') return true;
  if (row.room_charge_booking_snapshot_id) return Boolean(selectedCheckoutFolio(row, rows));
  return Boolean(supervisor && row.manual_folio && normalize(row.room_charge_room_number) && normalize(row.room_charge_guest_label) && normalize(row.room_charge_booking_date) && normalize(row.room_charge_note));
}
