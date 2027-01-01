"""Bind an Accounting acknowledgement to one POS count. Delivery never confers approval."""
import json
import os
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from app.models.entities import Register, RegisterSession, User
from app.models.staff_identity import PosUserStaffLink, StaffIdentity
from app.services.staff_identity_service import _source_timestamp

SOURCE = 'Register close evidence is incomplete or changed. Review the original POS shift.'
CONFLICT = 'Accounting close receipt does not match. Review the original count before retrying.'


def _id(value):
    return type(value) is int and value > 0


STRICT_EVENT = 'session.closed.v2'
CLOSE_EVENTS = ('session.closed', STRICT_EVENT)
REVIEW_PATH = '/integrations/pos-review/reconciliation'


def enabled():
    return os.getenv('POS_REGISTER_CLOSE_V2_ENABLED') == 'true'


def capture(db, user_id, event_uuid):
    # A missing close-time link is permanent for this event. Never fill it on retry.
    if not _id(user_id):
        return None
    rows = db.query(PosUserStaffLink, StaffIdentity).join(
        StaffIdentity, PosUserStaffLink.staff_identity_id == StaffIdentity.id
    ).join(User, PosUserStaffLink.user_id == User.id).filter(
        User.id == user_id, User.is_active.is_(True), User.must_change_password.is_(False),
        StaffIdentity.is_active.is_(True)).populate_existing().limit(2).all()
    if len(rows) != 1:
        return None
    link, staff = rows[0]
    if (not _id(staff.source_staff_id) or not staff.employee_code.strip()
            or not (staff.last_external_id or '').strip() or not _source_timestamp(staff.last_synced_at_text)):
        return None
    return dict(version=2, event_uuid=event_uuid, closer_staff_id=staff.source_staff_id,
                link_id=link.id, identity_id=staff.id, employee_code=staff.employee_code)


def _verify_identity(db, event, payload):
    if event.event_type != STRICT_EVENT:
        if 'close_identity' in payload:
            raise ValueError(SOURCE)
        return
    snapshot = payload.get('close_identity')
    if not enabled() or not isinstance(snapshot, dict) or not isinstance(event.event_uuid, str):
        raise ValueError(SOURCE)
    try:
        original = UUID(event.event_uuid)
    except ValueError:
        raise ValueError(SOURCE) from None
    current = capture(db, payload.get('closed_by_user_id'), event.event_uuid)
    if (original.version != 4 or str(original) != event.event_uuid
            or json.dumps(current, sort_keys=True) != json.dumps(snapshot, sort_keys=True)):
        raise ValueError(SOURCE)


def _amount(value, *, signed=False):
    try:
        amount = Decimal(str(value))
        if (not amount.is_finite() or amount != amount.quantize(Decimal('0.01'))
                or (not signed and amount < 0)):
            raise ValueError
        return amount
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(SOURCE) from None


def _lines(rows):
    if not isinstance(rows, list):
        raise ValueError(SOURCE)
    result = []
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get('line_label'), str)
                or not row['line_label'].strip() or type(row.get('sort_order')) is not int):
            raise ValueError(SOURCE)
        result.append((row['sort_order'], row['line_label'].strip(), _amount(row.get('amount')), row.get('notes')))
    return sorted(result, key=lambda line: line[0])


def validate_count(payload):
    day = payload.get('business_date')
    code = payload.get('session_code')
    if (not _id(payload.get('register_accounting_financial_account_id'))
            or payload.get('close_mode') not in ('verified', 'blind')
            or not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
            or not isinstance(code, str) or not code or code != code.strip()
            or payload.get('currency', 'PHP') != 'PHP'):
        raise ValueError(SOURCE)
    counted = _amount(payload.get('closing_actual_cash'))
    expected = _amount(payload.get('closing_expected_cash'), signed=True)
    variance = _amount(payload.get('variance_amount'), signed=True)
    lines = _lines(payload.get('denomination_lines'))
    if counted - expected != variance or (lines and sum(line[2] for line in lines) != counted):
        raise ValueError(SOURCE)


def verify_source(db, event, payload, *, acknowledge=False):
    """Use persisted close values, never today's register balance or the server date."""
    _verify_identity(db, event, payload)
    if (event.aggregate_type != 'register_session' or not _id(payload.get('session_id'))
            or payload['session_id'] != event.aggregate_id or not _id(payload.get('register_id'))
            or event.idempotency_key != f'session.closed:{event.aggregate_id}'):
        raise ValueError(SOURCE)
    query = db.query(RegisterSession, Register.accounting_financial_account_id).join(Register).filter(
        RegisterSession.id == event.aggregate_id)
    # Recheck after the HTTP call and serialize the local acknowledgement with
    # reopen/close. Never hold the session lock during Accounting transport.
    if acknowledge:
        query = query.with_for_update(of=RegisterSession)
    row = query.populate_existing().one_or_none()
    if not row:
        raise ValueError(SOURCE)
    shift, account = row
    if (shift.status != 'closed' or not shift.closed_at_text or not shift.closed_by_user_id
            or ('closed_by_user_id' in payload) != ('closed_at' in payload)
            or ('closed_by_user_id' in payload and not _id(payload['closed_by_user_id']))
            or payload.get('closed_by_user_id', shift.closed_by_user_id) != shift.closed_by_user_id
            or payload.get('closed_at', shift.closed_at_text) != shift.closed_at_text
            or shift.variance_note != payload.get('variance_note') or shift.close_sign_off_name != payload.get('sign_off_name')
            or shift.close_sign_off_role != payload.get('sign_off_role')
            or shift.register_id != payload['register_id'] or shift.session_code != payload.get('session_code')
            or shift.business_date != payload.get('business_date') or account != payload.get('register_accounting_financial_account_id')
            or shift.close_mode != payload.get('close_mode') or shift.blind_close is not payload.get('blind_close')
            or shift.closing_actual_cash != _amount(payload.get('closing_actual_cash'))
            or shift.closing_expected_cash != _amount(payload.get('closing_expected_cash'), signed=True)
            or shift.variance_amount != _amount(payload.get('variance_amount'), signed=True)
            or _lines(json.loads(shift.denomination_json or 'null')) != _lines(payload.get('denomination_lines'))):
        raise ValueError(SOURCE)


def verify_review(row, sent):
    """Accounting can return an earlier receipt for the same key, including on HTTP 200."""
    code = sent['shift_name']
    day = sent['reconciliation_date']
    event = 'pos:register_reconciliation:' + code
    try:
        key = event
        if 'close_identity' in sent:
            identity = sent['close_identity']
            key = 'pos:register_close_uuid:' + identity['event_uuid']
            expected = dict(version=2, source_event_id=event, currency_at_intake='PHP',
                            pos_event_uuid=identity['event_uuid'], closer_staff_id=identity['closer_staff_id'],
                            reviewer_staff_id=None, independent_review='unavailable', owner_review_recorded=None,
                            review_state='ready_for_review', cash_posting='unverified')
            proof = row['register_close_receipt']
            if row['status'] == 'accepted':
                reviewer = proof.get('reviewer_staff_id')
                if not _id(reviewer) or reviewer == identity['closer_staff_id']:
                    raise ValueError
                expected.update(reviewer_staff_id=reviewer, independent_review='verified',
                                owner_review_recorded=True, review_state='accepted')
            elif row['status'] != 'ready_for_review':
                raise ValueError
            if json.dumps(proof, sort_keys=True) != json.dumps(expected, sort_keys=True):
                raise ValueError
        links = row['proposed_links']
        validation = row['validation']
        if (not _id(row['id']) or row['source_app'] != 'pos' or row['source_entity_type'] != 'register_reconciliation'
                or row['source_event_id'] != event or row['idempotency_key'] != key
                or not _id(row['source_revision']) or row['source_revision'] != 1
                or row['financial_effect'] != 'reference_only' or row['currency'] != 'PHP'
                or not _id(row['proposed_account_id']) or row['proposed_account_id'] != sent['financial_account_id']
                or _amount(row['amount']) != _amount(sent['actual_counted'])
                or any(row[key] is not None for key in ('accepted_transaction_id', 'accepted_journal_entry_id',
                                                        'accepted_receivable_id', 'accepted_payable_id', 'rejection_reason'))
                or validation['valid'] is not True or validation['errors'] != []
                or links['target_type'] != 'pos_register_reconciliation' or links['target_id'] != f'{day}:{code}'
                or links['transaction_date'] != day or links['shift_name'] != code or links['status'] != 'counted'
                or _amount(links['actual_counted']) != _amount(sent['actual_counted'])
                or json.dumps(row['payload'], sort_keys=True) != json.dumps(sent, sort_keys=True)):
            raise ValueError
        if (row['status'] == 'ready_for_review' and row['reviewed_at'] is None and row['reviewed_by'] is None
                and not validation.get('result')):
            return
        if (row['status'] == 'accepted' and isinstance(row['reviewed_at'], str) and row['reviewed_at'].strip()
                and isinstance(row['reviewed_by'], str) and row['reviewed_by'].strip()
                and row['reviewed_by'].strip().casefold() != sent['counted_by'].casefold()
                and validation['result'] == 'reference_linked'
                and validation['target_type'] == links['target_type'] and validation['target_id'] == links['target_id']):
            return
    except (ValueError, TypeError, KeyError):
        pass
    raise ValueError(CONFLICT)


def verify_direct(row, sent):
    # Legacy /reconciliations exposes no currency or POS event ID. Do not treat
    # Accounting's independently calculated day balance as the POS shift total.
    try:
        if row['status'] in {'reviewed', 'closed'}:
            if (not isinstance(row['approved_by'], str) or not row['approved_by'].strip() or not row['posted_at']
                    or row['approved_by'].strip().casefold() == sent['counted_by'].casefold()):
                raise ValueError
        if (_id(row['id']) and _id(row['financial_account_id'])
                and all(row[key] == sent[key] for key in ('financial_account_id', 'shift_name', 'reconciliation_date', 'counted_by', 'notes'))
                and ('currency' not in row or row['currency'] == 'PHP')
                and row['status'] in {'counted', 'reviewed', 'closed', 'discrepancy_flagged'}
                and _amount(row['actual_counted']) == _amount(sent['actual_counted'])
                and _lines(row['lines']) == _lines(sent['lines'])):
            return
    except (KeyError, TypeError, ValueError):
        pass
    raise ValueError(CONFLICT)
