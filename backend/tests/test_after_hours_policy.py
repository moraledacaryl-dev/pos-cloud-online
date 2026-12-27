import unittest
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import ValidationError

from app.services.after_hours_policy import AfterHoursPolicy, SalePayment, SaleRequest


class AfterHoursContractTests(unittest.TestCase):
    def setUp(self):
        self.policy=AfterHoursPolicy(enabled=True,user_ids=[101],item_ids=[201,202],
                                     register_id=301,shift_session_id=501,start='21:00',end='06:00',
                                     tender_accounts={'cash':401,'gcash':402})
        self.context=dict(user_id=101,active=True,must_change_password=False,
                          register_id=301,session_id=501,session_open=True,named_shift_verified=True,
                          now=datetime(2026,1,2,14,tzinfo=timezone.utc))
        self.sale=dict(client_request_id=str(uuid4()),lines=[dict(catalog_item_id=201,quantity=2)])

    def test_defaults_disabled(self):
        with self.assertRaises(PermissionError):
            AfterHoursPolicy().authorize(**self.context)
        with self.assertRaises(ValidationError):
            AfterHoursPolicy(enabled=True)

    def test_shift_and_account_scope(self):
        self.policy.authorize(**self.context)
        for patch in ({'user_id':102},{'active':False},{'must_change_password':True},
                      {'register_id':302},{'session_id':502},{'session_open':False},{'named_shift_verified':False},
                      {'now':datetime(2026,1,2,4,tzinfo=timezone.utc)}):
            with self.subTest(patch=patch),self.assertRaises(PermissionError):
                self.policy.authorize(**{**self.context,**patch})
        self.policy.authorize(**{**self.context,'now':datetime(2026,1,2,20,tzinfo=timezone.utc)})

    def test_item_allowlist_and_no_client_pricing(self):
        self.policy.validate_items(SaleRequest(**self.sale))
        with self.assertRaises(PermissionError):
            self.policy.validate_items(SaleRequest(**{**self.sale,'lines':[dict(catalog_item_id=999,quantity=1)]}))
        for field,value in [('discount_amount',10),('unit_price',1),('modifiers',[]),('kitchen_status','ready')]:
            with self.subTest(field=field),self.assertRaises(ValidationError):
                SaleRequest(**{**self.sale,'lines':[{**self.sale['lines'][0],field:value}]})
        with self.assertRaises(ValidationError):
            SaleRequest(**{**self.sale,'register_session_id':999})
        with self.assertRaises(ValidationError):
            SaleRequest(**{**self.sale,'lines':[dict(catalog_item_id=201,quantity=0)]})

    def test_payment_scope(self):
        self.assertEqual(self.policy.receiving_account('cash'),401)
        with self.assertRaises(PermissionError):
            self.policy.receiving_account('card')
        with self.assertRaises(ValidationError):
            SalePayment(tender='room_charge',amount_received='20.00')
        with self.assertRaises(ValidationError):
            SalePayment(tender='gcash',amount_received='20.00')
        with self.assertRaises(ValidationError):
            SalePayment(tender='cash',amount_received='20.00',accounting_financial_account_id=999)
        self.assertEqual(SalePayment(tender='gcash',amount_received='20.00',reference='FICTIONAL-001').tender,'gcash')

if __name__ == '__main__':
    unittest.main()
