"use client";

import { useEffect, useMemo, useState } from 'react';
import { useCurrentUser } from '../../lib/useCurrentUser';
import {
  createInHouseBooking,
  fetchInHouseBookings,
  fetchRoomCharges,
  updateInHouseBooking,
  updateRoomChargeStatus,
} from '../../lib/api';
import {
  filterRoomChargeQueue,
  roomChargeStatusMeta,
  summarizeRoomChargeQueue,
} from '../../lib/ui_contracts.mjs';

function todayISO() {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${month}-${day}`;
}
function money(value) { return `₱${Number(value || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`; }

const ALLOWED_STATUS_TRANSITIONS = {
  pending_selection: ['pending_frontdesk_post', 'posted_to_beds24', 'rejected', 'disputed', 'cancelled'],
  pending_frontdesk_post: ['posted_to_beds24', 'rejected', 'disputed', 'cancelled'],
  posted_to_beds24: ['settled_at_frontdesk', 'disputed', 'written_off'],
  disputed: ['settled_at_frontdesk', 'rejected', 'written_off'],
  settled_at_frontdesk: [],
  written_off: [],
  rejected: [],
  cancelled: [],
};
const STATUS_VIEWS = [
  { key: 'all', label: 'All' },
  { key: 'pending_frontdesk_post', label: 'Pending' },
  { key: 'posted_to_beds24', label: 'Manually posted' },
  { key: 'settled_at_frontdesk', label: 'Settled' },
  { key: 'attention', label: 'Needs review' },
];

const emptyBooking = { stay_date: todayISO(), room_number: '', guest_name: '', guest_label: '', arrival_date: '', departure_date: '', booking_status: 'in_house', beds24_booking_id: '', source: 'manual_snapshot', notes: '' };
const emptyStatus = { posting_status: 'posted_to_beds24', beds24_posting_reference: '', note: '', dispute_note: '', later_payment_status: '', payment_date: '', rejected_reason: '', bill_to: '' };
const STATUS_HELP = {
  pending_frontdesk_post: 'Use this when the folio still needs front-desk posting. No payment date is recorded.',
  posted_to_beds24: 'Use this after staff manually post the charge to Beds24. This does not mean it has been paid.',
  rejected: 'Use rejected only when front desk confirms the charge should not be posted.',
  disputed: 'Use disputed when the guest or front desk needs review before settlement.',
  settled_at_frontdesk: 'Use settled only when the front desk confirms payment or final settlement.',
  written_off: 'Use written off only after manager approval and a clear note.',
  cancelled: 'Use cancelled when the charge was created in error before posting.',
};

function statusTone(status) {
  return roomChargeStatusMeta(status).tone;
}

function syncStatusFormFromRow(row) {
  return {
    posting_status: row?.posting_status || 'posted_to_beds24',
    beds24_posting_reference: row?.beds24_posting_reference || '',
    note: row?.note || '',
    dispute_note: row?.dispute_note || '',
    later_payment_status: row?.later_payment_status || '',
    payment_date: row?.payment_date || '',
    rejected_reason: row?.rejected_reason || '',
    bill_to: row?.bill_to || '',
  };
}

export default function RoomChargesPage() {
  const { can } = useCurrentUser();
  const canVerifyBooking = can('room_charges.verify_booking');
  const canPostSettlement = can('room_charges.post_settlement');
  const [queue, setQueue] = useState([]);
  const [bookings, setBookings] = useState([]);
  const [selected, setSelected] = useState(null);
  const [filters, setFilters] = useState({ view: 'pending_frontdesk_post', stay_date: todayISO(), q: '' });
  const [bookingSearch, setBookingSearch] = useState('');
  const [bookingForm, setBookingForm] = useState(emptyBooking);
  const [statusForm, setStatusForm] = useState(emptyStatus);
  const [editingBookingId, setEditingBookingId] = useState(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  async function loadData({ silent = false } = {}) {
    if (!silent) setLoading(true);
    setError('');
    try {
      const [queueRows, bookingRows] = await Promise.all([
        fetchRoomCharges({ stay_date: filters.stay_date || todayISO(), limit: 300 }),
        fetchInHouseBookings({ stay_date: filters.stay_date || todayISO(), active_only: true, limit: 300 }),
      ]);
      setQueue(Array.isArray(queueRows) ? queueRows : []);
      setBookings(Array.isArray(bookingRows) ? bookingRows : []);
    } catch (e) {
      setError(e.message || 'Failed to load room charges.');
    } finally {
      if (!silent) setLoading(false);
    }
  }

  useEffect(() => { loadData().catch(console.error); }, [filters.stay_date]);

  const summary = useMemo(() => summarizeRoomChargeQueue(queue), [queue]);
  const queueRows = useMemo(() => {
    if (filters.view === 'attention') {
      return filterRoomChargeQueue(queue.filter((row) => ['rejected', 'disputed', 'written_off'].includes(String(row.posting_status || '').toLowerCase())), { q: filters.q, stay_date: filters.stay_date });
    }
    return filterRoomChargeQueue(queue, {
      posting_status: filters.view === 'all' ? '' : filters.view,
      stay_date: filters.stay_date,
      q: filters.q,
    });
  }, [queue, filters]);

  const filteredBookings = useMemo(() => {
    const q = String(bookingSearch || '').trim().toLowerCase();
    if (!q) return bookings;
    return bookings.filter((row) => [row.room_number, row.guest_name, row.guest_label, row.beds24_booking_id].some((value) => String(value || '').toLowerCase().includes(q)));
  }, [bookings, bookingSearch]);
  const selectedStatus = statusForm.posting_status || 'posted_to_beds24';
  const isSettlementStatus = selectedStatus === 'settled_at_frontdesk';
  const isPostedStatus = selectedStatus === 'posted_to_beds24';
  const isRejectedStatus = selectedStatus === 'rejected';
  const isDisputedStatus = selectedStatus === 'disputed';
  const isWrittenOffStatus = selectedStatus === 'written_off';
  const statusOptions = useMemo(() => {
    const current = String(selected?.posting_status || 'pending_frontdesk_post').toLowerCase();
    return Array.from(new Set([current, ...(ALLOWED_STATUS_TRANSITIONS[current] || [])])).filter(Boolean);
  }, [selected?.posting_status]);
  const isFinalSelectedStatus = !!selected && (ALLOWED_STATUS_TRANSITIONS[String(selected.posting_status || '').toLowerCase()] || []).length === 0;
  const canSaveBooking = !!String(bookingForm.stay_date || '').trim() && !!String(bookingForm.room_number || '').trim();

  useEffect(() => {
    if (!queueRows.length) {
      setSelected(null);
      return;
    }
    const found = selected ? queueRows.find((row) => row.id === selected.id) : null;
    const nextSelected = found || queueRows[0];
    setSelected(nextSelected);
    setStatusForm(syncStatusFormFromRow(nextSelected));
  }, [queueRows]);

  function selectQueueRow(row) {
    setSelected(row);
    setStatusForm(syncStatusFormFromRow(row));
  }

  async function handleStatusSubmit(event) {
    event.preventDefault();
    if (!selected?.id || !canPostSettlement) return;
    setError('');
    setNotice('');
    try {
      const payload = {
        posting_status: selectedStatus,
        note: statusForm.note,
        bill_to: statusForm.bill_to,
      };
      if (isPostedStatus || isSettlementStatus) {
        payload.beds24_posting_reference = statusForm.beds24_posting_reference;
      }
      if (isSettlementStatus) {
        payload.payment_date = statusForm.payment_date;
        payload.later_payment_status = statusForm.later_payment_status || 'settled';
      }
      if (isRejectedStatus) {
        payload.rejected_reason = statusForm.rejected_reason;
      }
      if (isDisputedStatus) {
        payload.dispute_note = statusForm.dispute_note;
      }
      const updated = await updateRoomChargeStatus(selected.id, payload);
      setSelected(updated);
      setStatusForm(syncStatusFormFromRow(updated));
      setNotice(`Room charge ${updated.posting_uuid} updated to ${updated.posting_status_label}.`);
      await loadData({ silent: true });
    } catch (e) {
      setError(e.message || 'Failed to update room charge status.');
    }
  }

  async function handleBookingSubmit(event) {
    event.preventDefault();
    setError('');
    setNotice('');
    try {
      const payload = {
        ...bookingForm,
        guest_name: bookingForm.guest_name || null,
        guest_label: bookingForm.guest_label || null,
        arrival_date: bookingForm.arrival_date || null,
        departure_date: bookingForm.departure_date || null,
        beds24_booking_id: bookingForm.beds24_booking_id || null,
        notes: bookingForm.notes || null,
      };
      if (editingBookingId) await updateInHouseBooking(editingBookingId, payload);
      else await createInHouseBooking(payload);
      setNotice(editingBookingId ? 'In-house booking updated.' : 'In-house booking added.');
      setBookingForm(emptyBooking);
      setEditingBookingId(null);
      await loadData({ silent: true });
    } catch (e) {
      setError(e.message || 'Failed to save in-house booking.');
    }
  }

  function prepareBookingEdit(row) {
    setEditingBookingId(row.id);
    setBookingForm({
      stay_date: row.stay_date || todayISO(),
      room_number: row.room_number || '',
      guest_name: row.guest_name || '',
      guest_label: row.guest_label || '',
      arrival_date: row.arrival_date || '',
      departure_date: row.departure_date || '',
      booking_status: row.booking_status || 'in_house',
      beds24_booking_id: row.beds24_booking_id || '',
      source: row.source || 'manual_snapshot',
      notes: row.notes || '',
    });
  }

  const selectedMeta = roomChargeStatusMeta(selected?.posting_status);

  return (
    <div className="stack">
      <section className="section">
        <div className="toolbar">
          <div>
            <h1>Room Charge Queue</h1>
            <p className="muted">Front desk can track each charge from pending, to manually posted, to settled. Marking a charge posted records staff confirmation only; it does not call Beds24.</p>
          </div>
          {loading && <span className="badge info">Loading…</span>}
        </div>
        {!!notice && <p className="notice-text" style={{ marginTop: 8 }}>{notice}</p>}
        {!!error && <p className="error-text" style={{ marginTop: 8 }}>{error}</p>}
      </section>

      <section className="section">
        <div className="segmented-summary" role="group" aria-label="Room charge status filters">
          {STATUS_VIEWS.map((view) => {
            const countMap = {
              all: summary.all,
              pending_frontdesk_post: summary.pending_frontdesk_post,
              posted_to_beds24: summary.posted_to_beds24,
              settled_at_frontdesk: summary.settled_at_frontdesk,
              attention: summary.attention,
            };
            const toneMap = { all: 'info', pending_frontdesk_post: 'warn', posted_to_beds24: 'info', settled_at_frontdesk: 'success', attention: 'danger' };
            return (
              <button
                key={view.key}
                type="button"
                className={`summary-segment ${filters.view === view.key ? 'active' : ''}`}
                aria-pressed={filters.view === view.key}
                onClick={() => setFilters((prev) => ({ ...prev, view: view.key }))}
              >
                <span>{view.label}</span>
                <strong className={`badge ${toneMap[view.key]}`}>{countMap[view.key] || 0}</strong>
              </button>
            );
          })}
        </div>

        <div className="form-grid room-charge-filter-grid">
          <label className="field">
            Stay Date
            <input type="date" value={filters.stay_date} onChange={(e) => setFilters((prev) => ({ ...prev, stay_date: e.target.value }))} />
          </label>
          <label className="field">
            Search
            <input value={filters.q} onChange={(e) => setFilters((prev) => ({ ...prev, q: e.target.value }))} placeholder="Room, guest, Beds24 ref, bill-to" />
          </label>
          <div className="row wrap align-end">
            <button type="button" className="secondary" onClick={() => loadData()}>Refresh</button>
            <span className="small muted">{queueRows.length} rows in view</span>
          </div>
        </div>

        <div className="two-column-layout" style={{ marginTop: 14 }}>
          <div className="card">
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <div>
                <strong>{filters.view === 'all' ? 'Posting Queue' : `${STATUS_VIEWS.find((view) => view.key === filters.view)?.label || 'Queue'} Screen`}</strong>
                <div className="small muted">Charges awaiting front-desk posting</div>
              </div>
              <span className="small muted">{queueRows.length} results</span>
            </div>
            <div className="stack-tight" style={{ marginTop: 10 }}>
              {queueRows.map((row) => {
                const meta = roomChargeStatusMeta(row.posting_status);
                return (
                  <button
                    key={row.id}
                    type="button"
                    className={`list-row-button queue-card-button ${selected?.id === row.id ? 'active' : ''}`}
                    onClick={() => selectQueueRow(row)}
                  >
                    <div>
                      <div className="row wrap" style={{ gap: 8 }}>
                        <strong>{row.room_number || '-'}</strong>
                        <span>{row.guest_label || 'Guest'}</span>
                        <span className={`badge ${meta.tone}`}>{meta.label}</span>
                      </div>
                      <div className="small muted">{row.order_no || '-'} · {row.service_type || '-'} · {row.booking_date || '-'}</div>
                      <div className="small muted">{row.beds24_posting_reference || row.bill_to || row.later_payment_status || 'Awaiting front-desk action'}</div>
                    </div>
                    <div className="text-right">
                      <strong>{money(row.charge_amount)}</strong>
                      <div className="small muted">{row.order_source || '-'}</div>
                    </div>
                  </button>
                );
              })}
              {!queueRows.length && <div className="empty-state"><strong>No room charges found</strong><span>Refresh the PMS feed, change the stay date, or ask Reception to verify.</span><button type="button" className="secondary" onClick={() => loadData()}>Refresh PMS data</button></div>}
            </div>
          </div>

          <div className="card">
            {!selected && <div className="muted">Select a room charge from the queue.</div>}
            {!!selected && (
              <div className="stack-tight">
                <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-start' }}>
                  <div>
                    <strong>{selected.room_number} · {selected.guest_label || 'Guest'}</strong>
                    <div className="small muted">Order {selected.order_no || '-'} · {selected.service_type || '-'} · {selected.order_source || '-'}</div>
                  </div>
                  <span className={`badge ${selectedMeta.tone}`}>{selectedMeta.label}</span>
                </div>

                <div className="status-rail">
                  <div className={`status-rail-step ${['pending_frontdesk_post', 'posted_to_beds24', 'settled_at_frontdesk'].includes(selected.posting_status) ? 'active' : ''}`}>Pending</div>
                  <div className={`status-rail-step ${['posted_to_beds24', 'settled_at_frontdesk'].includes(selected.posting_status) ? 'active' : ''}`}>Manually posted</div>
                  <div className={`status-rail-step ${selected.posting_status === 'settled_at_frontdesk' ? 'active' : ''}`}>Settled</div>
                  {['rejected', 'disputed', 'written_off', 'cancelled'].includes(String(selected.posting_status || '').toLowerCase()) && <div className="status-rail-step danger active">Exception</div>}
                </div>

                <div className="form-grid-3">
                  <div className="card"><div className="muted">Amount</div><strong>{money(selected.charge_amount)}</strong></div>
                  <div className="card"><div className="muted">Service</div><strong>{selected.service_date || '-'}</strong><div className="small muted">{selected.service_time || '-'}</div></div>
                  <div className="card"><div className="muted">Payment date</div><strong>{selected.payment_date || '-'}</strong></div>
                </div>
                <div className="form-grid-3">
                  <div className="card"><div className="muted">Beds24 booking</div><strong>{selected.beds24_booking_id || '-'}</strong></div>
                  <div className="card"><div className="muted">Posting ref</div><strong>{selected.beds24_posting_reference || '-'}</strong></div>
                  <div className="card"><div className="muted">Bill to</div><strong>{selected.bill_to || '-'}</strong></div>
                </div>

                <div className="card">
                  <strong>Order Context</strong>
                  <div className="small muted" style={{ marginTop: 8 }}>
                    <div>Order: {selected.order_no || '-'}</div>
                    <div>Guest: {selected.guest_name || '-'}</div>
                    <div>Table: {selected.table_label || '-'}</div>
                    <div>Note: {selected.order_note || '-'}</div>
                  </div>
                </div>

                {canPostSettlement ? <form className="form-stack" onSubmit={handleStatusSubmit}>
                  <div className={`card status-guidance ${statusTone(selectedStatus)}`}>
                    <strong>{roomChargeStatusMeta(selectedStatus).label}</strong>
                    <div className="small muted">{STATUS_HELP[selectedStatus] || 'Choose the next front-desk status for this room charge.'}</div>
                  </div>
                  <div className="form-grid">
                    <label className="field">
                      New Status
                      <select value={statusForm.posting_status} disabled={isFinalSelectedStatus} onChange={(e) => setStatusForm((prev) => ({ ...prev, posting_status: e.target.value, ...(e.target.value === 'settled_at_frontdesk' ? { payment_date: '', note: '', later_payment_status: 'settled' } : {}) }))}>
                        {statusOptions.map((status) => <option key={status} value={status}>{roomChargeStatusMeta(status).label}</option>)}
                      </select>
                    </label>
                    {(isPostedStatus || isSettlementStatus) && (
                      <label className="field">
                        Manual Posting Reference
                        <input value={statusForm.beds24_posting_reference} onChange={(e) => setStatusForm((prev) => ({ ...prev, beds24_posting_reference: e.target.value }))} placeholder="Beds24 folio note / invoice reference" />
                      </label>
                    )}
                    {isSettlementStatus && (
                      <>
                        <label className="field">
                          Later Payment Status
                          <input readOnly value="Settled" />
                        </label>
                        <label className="field">
                          Payment Date
                          <input required type="date" value={statusForm.payment_date} onChange={(e) => setStatusForm((prev) => ({ ...prev, payment_date: e.target.value }))} placeholder={todayISO()} />
                        </label>
                      </>
                    )}
                    <label className="field">
                      Bill To
                      <input value={statusForm.bill_to} onChange={(e) => setStatusForm((prev) => ({ ...prev, bill_to: e.target.value }))} placeholder="guest / company / event organizer" />
                    </label>
                    {isRejectedStatus && (
                      <label className="field">
                        Rejected Reason
                        <input value={statusForm.rejected_reason} onChange={(e) => setStatusForm((prev) => ({ ...prev, rejected_reason: e.target.value }))} placeholder="Wrong guest, checked out, duplicate, etc." />
                      </label>
                    )}
                  </div>
                  <label className="field">
                    {isSettlementStatus ? 'Payment reference / note (required)' : isWrittenOffStatus ? 'Write-off Note' : 'Posting Note'}
                    <textarea required={isSettlementStatus} value={statusForm.note} onChange={(e) => setStatusForm((prev) => ({ ...prev, note: e.target.value }))} placeholder={isWrittenOffStatus ? 'Manager approval reason and write-off detail' : 'Front-desk note, posting detail, or follow-up'} />
                  </label>
                  {isDisputedStatus && (
                    <label className="field">
                      Dispute Note
                      <textarea value={statusForm.dispute_note} onChange={(e) => setStatusForm((prev) => ({ ...prev, dispute_note: e.target.value }))} placeholder="Explain any guest dispute or mismatch" />
                    </label>
                  )}
                  <div className="row wrap">
                    <button type="submit" className="primary" disabled={isFinalSelectedStatus}>Update Status</button>
                    {statusOptions.includes('posted_to_beds24') && <button type="button" className="secondary" onClick={() => setStatusForm((prev) => ({ ...prev, posting_status: 'posted_to_beds24', later_payment_status: '', payment_date: '' }))}>Mark Posted Manually</button>}
                    {statusOptions.includes('settled_at_frontdesk') && <button type="button" className="secondary" onClick={() => setStatusForm((prev) => ({ ...prev, posting_status: 'settled_at_frontdesk', later_payment_status: 'settled', payment_date: '', note: '' }))}>Mark as Settled</button>}
                    {statusOptions.includes('disputed') && <button type="button" className="secondary" onClick={() => setStatusForm((prev) => ({ ...prev, posting_status: 'disputed', later_payment_status: '', payment_date: '' }))}>Flag as Disputed</button>}
                    {isFinalSelectedStatus && <span className="small muted">Final status. Manager reopen is not enabled for this queue.</span>}
                  </div>
                </form> : <p className="muted">Only Reception or an authorized supervisor can confirm posting and payment.</p>}
              </div>
            )}
          </div>
        </div>
      </section>

      <section className="section">
        <div className="toolbar">
          <div>
            <h2>In-House Booking Snapshot</h2>
            <p className="muted">Verified room and guest details for room charges.</p>
          </div>
          <div className="row wrap">
            <input value={bookingSearch} onChange={(e) => setBookingSearch(e.target.value)} placeholder="Search room / guest / Beds24 ID" />
            <span className="small muted">{filteredBookings.length} matches</span>
          </div>
        </div>

        <div className={canVerifyBooking ? "two-column-layout" : "stack"} style={{ marginTop: 14 }}>
          {canVerifyBooking ? <details className="card admin-create-disclosure" open={!!editingBookingId}>
            <summary><span><strong>{editingBookingId ? 'Edit manual booking' : 'Add manual booking'}</strong><small>Use only when the live reservation lookup is unavailable</small></span><span className="summary-action">{editingBookingId ? 'Editing' : 'Open form'}</span></summary>
            <form className="form-stack" onSubmit={handleBookingSubmit}>
            {editingBookingId && <div className="row" style={{ justifyContent: 'flex-end' }}><button type="button" className="secondary" onClick={() => { setBookingForm(emptyBooking); setEditingBookingId(null); }}>Cancel Edit</button></div>}
            <div className="form-grid">
              <label className="field">Stay Date<input required type="date" value={bookingForm.stay_date} onChange={(e) => setBookingForm((prev) => ({ ...prev, stay_date: e.target.value }))} /></label>
              <label className="field">Room Number<input required value={bookingForm.room_number} onChange={(e) => setBookingForm((prev) => ({ ...prev, room_number: e.target.value }))} placeholder="201" /></label>
              <label className="field">Guest Name<input value={bookingForm.guest_name} onChange={(e) => setBookingForm((prev) => ({ ...prev, guest_name: e.target.value }))} /></label>
              <label className="field">Guest Label<input value={bookingForm.guest_label} onChange={(e) => setBookingForm((prev) => ({ ...prev, guest_label: e.target.value }))} placeholder="Rm 201 · John Santos" /></label>
            </div>
            <details>
              <summary style={{ cursor: 'pointer', marginBottom: 10 }}>Optional Details</summary>
              <div className="form-grid">
                <label className="field">Arrival<input type="date" value={bookingForm.arrival_date} onChange={(e) => setBookingForm((prev) => ({ ...prev, arrival_date: e.target.value }))} /></label>
                <label className="field">Departure<input type="date" value={bookingForm.departure_date} onChange={(e) => setBookingForm((prev) => ({ ...prev, departure_date: e.target.value }))} /></label>
                <label className="field">Booking Status<select value={bookingForm.booking_status} onChange={(e) => setBookingForm((prev) => ({ ...prev, booking_status: e.target.value }))}><option value="in_house">In house</option><option value="confirmed">Confirmed</option><option value="checked_out">Checked out</option><option value="cancelled">Cancelled</option></select></label>
                <label className="field">Reservation Reference<input value={bookingForm.beds24_booking_id} onChange={(e) => setBookingForm((prev) => ({ ...prev, beds24_booking_id: e.target.value }))} placeholder="Optional PMS or front-desk reference" /></label>
                <label className="field">Source<input value="Manual front-desk entry" readOnly aria-readonly="true" /></label>
              </div>
              <label className="field">Notes<textarea value={bookingForm.notes} onChange={(e) => setBookingForm((prev) => ({ ...prev, notes: e.target.value }))} /></label>
            </details>
            <div className="row wrap"><button type="submit" className="primary" disabled={!canSaveBooking}>{editingBookingId ? 'Update Snapshot' : 'Add Snapshot'}</button></div>
            </form>
          </details> : <p className="muted">No matching guest? Ask Reception to confirm before charging.</p>}

          <div className="card">
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <strong>Snapshot Bookings for {filters.stay_date || todayISO()}</strong>
              <span className="small muted">Picker source</span>
            </div>
            <div className="stack-tight" style={{ marginTop: 10 }}>
              {filteredBookings.map((row) => (
                <div key={row.id} className="list-row booking-picker-row">
                  <div>
                    <div className="row wrap" style={{ gap: 8 }}>
                      <strong>{row.room_number}</strong>
                      <span>{row.guest_label || row.guest_name || 'Guest'}</span>
                      <span className={`badge ${String(row.booking_status || '').toLowerCase() === 'in_house' ? 'success' : 'info'}`}>{row.booking_status || 'snapshot'}</span>
                    </div>
                    <div className="small muted">{row.arrival_date || '-'} to {row.departure_date || '-'} · Beds24 ID: {row.beds24_booking_id || '-'}</div>
                  </div>
                  {canVerifyBooking && <button type="button" className="secondary" onClick={() => prepareBookingEdit(row)}>Edit</button>}
                </div>
              ))}
              {!filteredBookings.length && <div className="muted">No snapshot bookings saved for this date yet.</div>}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
