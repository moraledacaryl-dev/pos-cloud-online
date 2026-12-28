"""Pure server-side after-hours checkout contracts; no route or permission activation."""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

Tender = Literal['cash', 'gcash', 'card', 'bank_transfer']


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class AfterHoursPolicy(StrictModel):
    enabled: StrictBool = False
    user_ids: list[StrictInt] = Field(default_factory=list, max_length=100)
    item_ids: list[StrictInt] = Field(default_factory=list, max_length=500)
    register_id: StrictInt | None = None
    shift_name: str | None = Field(default=None, min_length=1, max_length=80)
    start: time | None = None
    end: time | None = None
    # Every tender has an exact, owner-reviewed receiving account.
    tender_accounts: dict[Tender, StrictInt] = Field(default_factory=dict)

    @model_validator(mode='after')
    def validate_policy(self):
        for ids in (self.user_ids, self.item_ids):
            if any(i <= 0 for i in ids) or len(ids) != len(set(ids)):
                raise ValueError('IDs must be unique and positive.')
        if self.register_id is not None and self.register_id <= 0:
            raise ValueError('Register ID must be positive.')
        if self.shift_name is not None and (self.shift_name != self.shift_name.strip() or not self.shift_name.strip()):
            raise ValueError('Enter the exact nonblank recurring shift name.')
        if any(i <= 0 for i in self.tender_accounts.values()):
            raise ValueError('Receiving-account IDs must be positive.')
        if any(t is not None and (t.tzinfo is not None or t.second or t.microsecond) for t in (self.start, self.end)):
            raise ValueError('Enter local Manila shift times to the minute.')
        if self.enabled and (not self.user_ids or not self.item_ids or not self.register_id or not self.shift_name or
                             not self.tender_accounts or self.start is None or self.end is None or self.start == self.end):
            raise ValueError('An enabled policy requires named employees, items, register, exact accounts and a bounded window.')
        return self

    def authorize(self, *, user_id: int, active: bool, must_change_password: bool,
                  register_id: int, shift_name: str | None, session_open: bool, now: datetime):
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError('An aware server timestamp is required.')
        local = now.astimezone(ZoneInfo('Asia/Manila')).time()
        if not self.enabled or self.start is None or self.end is None:
            raise PermissionError('After-hours sales are disabled.')
        within = self.start <= local < self.end if self.start < self.end else local >= self.start or local < self.end
        if (not active or must_change_password or user_id not in self.user_ids or register_id != self.register_id
                or shift_name != self.shift_name or not session_open or not within):
            raise PermissionError('After-hours access is not verified for this employee and shift.')

    def validate_items(self, sale: SaleRequest):
        if not self.enabled or any(line.catalog_item_id not in self.item_ids for line in sale.lines):
            raise PermissionError('An item is outside the approved after-hours menu.')

    def receiving_account(self, tender: Tender) -> int:
        if not self.enabled or tender not in self.tender_accounts:
            raise PermissionError('This tender has no verified receiving account.')
        return self.tender_accounts[tender]


class SaleLine(StrictModel):
    catalog_item_id: StrictInt = Field(gt=0)
    quantity: StrictInt = Field(ge=1, le=100)


class SaleRequest(StrictModel):
    client_request_id: UUID
    # An optimistic precondition only; the server selects the current session.
    expected_session_id: StrictInt = Field(gt=0)
    lines: list[SaleLine] = Field(min_length=1, max_length=100)

    @field_validator('client_request_id')
    @classmethod
    def stable_uuid4(cls, value):
        if value.version != 4:
            raise ValueError('Stable UUID4 required.')
        return value

    @model_validator(mode='after')
    def unique_items(self):
        if len({line.catalog_item_id for line in self.lines}) != len(self.lines):
            raise ValueError('Combine quantities for the same item.')
        return self


class SalePayment(StrictModel):
    tender: Tender
    amount_received: Decimal = Field(gt=0, max_digits=14, decimal_places=2, allow_inf_nan=False)
    reference: str | None = Field(default=None,max_length=120)

    @model_validator(mode='after')
    def reference_required(self):
        if self.tender != 'cash' and not (self.reference or '').strip():
            raise ValueError('A payment reference is required.')
        return self
