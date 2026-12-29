from odoo import fields
from odoo.tests.common import TransactionCase, tagged

# Every attempt is listed in request_result, and rejected ones also carry dates
REJECTED = {
    "type": "rejected_debit_request_result",
    "available_at": "2026-07-24T10:15:43-03:00",
    "paid_at": "2026-07-15T00:00:00-03:00",
}
COLLECTED = {
    "type": "collected_debit_request_result",
    "available_at": "2026-07-24T00:00:00-03:00",
    "paid_at": "2026-07-22T00:00:00-03:00",
}


@tagged("post_install", "-at_install")
class TestPagos360Dates(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env.ref("payment_pagos360.payment_provider_pagos360")
        cls.provider.write({"active": True, "is_live": False})
        cls.payment_method = cls.env.ref("payment_pagos360.payment_method_pagos360")
        cls.partner = cls.env["res.partner"].create({"name": "Test Buyer"})

    def _make_tx(self, adhesion_type, **values):
        token = self.env["payment.token"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.payment_method.id,
                "partner_id": self.partner.id,
                "provider_ref": "63897",
                "payment_details": "Test token",
                "pagos360_adhesion_type": adhesion_type,
            }
        )
        tx = self.env["payment.transaction"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.payment_method.id,
                "operation": "online_token",
                "amount": 500.0,
                "currency_id": self.env.company.currency_id.id,
                "partner_id": self.partner.id,
                "token_id": token.id,
            }
        )
        if values:
            tx.with_context(payment_safe_write=True).write(values)
        return tx

    def test_paid_at_prefers_collected_result(self):
        Transaction = self.env["payment.transaction"]
        for data in ([REJECTED, COLLECTED], {"request_result": [REJECTED, COLLECTED]}):
            self.assertEqual(Transaction._pagos360_extract_paid_at(data), COLLECTED["paid_at"])

    def test_settlement_date_comes_from_the_collected_attempt(self):
        # (case, payload, expected settlement)
        cases = [
            ("Collected: its available_at", {"request_result": [REJECTED, COLLECTED]}, "2026-07-24"),
            ("Only rejected attempts: ignored", {"request_result": [REJECTED]}, False),
            ("No dates at all", {"month": 7, "year": 2026}, False),
            ("A payload that is not a dict", ["nothing"], False),
        ]
        for case, payload, settlement in cases:
            with self.subTest(case):
                tx = self.env["payment.transaction"].new({})
                tx._pagos360_set_estimated_settlement_date(payload)
                self.assertEqual(tx.pagos360_estimated_settlement_date, fields.Date.to_date(settlement) or False)

    def test_charge_date_follows_the_state(self):
        expected = fields.Date.to_date("2026-07-20")
        effective = fields.Date.to_date("2026-07-22")

        collected = self._make_tx(
            "adhesion",
            state="done",
            pagos360_debit_execution_date=expected,
            pagos360_effective_payment_date=effective,
        )
        self.assertEqual(collected.pagos360_estimated_charge_date, effective, "Collected: the effective date")

        pending_debit = self._make_tx("adhesion", state="pending", pagos360_debit_execution_date=expected)
        self.assertEqual(pending_debit.pagos360_estimated_charge_date, expected, "CBU pending: the expected date")

        rejected = self._make_tx("adhesion", state="cancel", pagos360_debit_execution_date=expected)
        self.assertFalse(rejected.pagos360_estimated_charge_date, "A rejected debit shows no charge date")

        pending_card = self._make_tx("card_adhesion", state="pending", pagos360_debit_execution_date=expected)
        self.assertFalse(pending_card.pagos360_estimated_charge_date, "Pagos360 does not inform the card day")

    def test_charge_date_follows_what_the_transaction_stores(self):
        """The stored value is kept up to date, so it can be filtered on."""
        tx = self._make_tx("adhesion", state="pending", pagos360_debit_execution_date=fields.Date.to_date("2026-07-20"))
        self.assertEqual(tx.pagos360_estimated_charge_date, fields.Date.to_date("2026-07-20"))

        effective = fields.Date.to_date("2026-07-22")
        tx.with_context(payment_safe_write=True).write({"state": "done", "pagos360_effective_payment_date": effective})
        self.assertEqual(tx.pagos360_estimated_charge_date, effective)
