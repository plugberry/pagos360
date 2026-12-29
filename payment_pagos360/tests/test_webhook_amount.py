from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged

from .common import TEST_CREDENTIALS

# Pagos360 notifications carry ids and the external reference only, never an amount.
PAID_REFERENCE = "TEST/2026/00001"
PAID_AMOUNT = 1234.56


@tagged("post_install", "-at_install")
class TestWebhookAmount(TransactionCase):
    """Covers ticket 124521: webhook notifications carry no amount, so reporting 0 made
    core flag the payment data as invalid and return before `_apply_updates`, leaving
    paid invoices unpaid and rejections stuck in error."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env.ref("payment_pagos360.payment_provider_pagos360")
        cls.provider.write({"active": True, "is_live": False, **TEST_CREDENTIALS})
        cls.payment_method = cls.env.ref("payment_pagos360.payment_method_pagos360")
        cls.currency = cls.env.company.currency_id
        cls.partner = cls.env["res.partner"].create({"name": "Test Buyer"})

    def _make_tx(self, reference=PAID_REFERENCE, amount=PAID_AMOUNT, token=None):
        return self.env["payment.transaction"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.payment_method.id,
                "operation": "online_token" if token else "online_redirect",
                "reference": reference,
                "amount": amount,
                "currency_id": self.currency.id,
                "partner_id": self.partner.id,
                "token_id": token.id if token else False,
            }
        )

    def _make_token(self, adhesion_type):
        return self.env["payment.token"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.payment_method.id,
                "partner_id": self.partner.id,
                "provider_ref": "63897",
                "pagos360_adhesion_type": adhesion_type,
                "payment_details": "VISA **** - 5976",
            }
        )

    def _webhook_data(self, notification_type, reference=PAID_REFERENCE, entity_name="payment_request", payload=None):
        """Build a notification as Pagos360 posts it to /payment/pagos360/webhook."""
        data = {"id": 999001, "request_result_id": 999002, "external_reference": reference}
        data.update(payload or {})
        return {
            "entity_name": entity_name,
            "entity_id": 999001,
            "type": notification_type,
            "payload": data,
            "from_webhook": True,
        }

    def _process(self, data):
        # _apply_updates falls back to the API for the effective payment date; keep the
        # test offline. The module already tolerates a failing call.
        with patch.object(type(self.provider), "_pagos360_make_request", return_value={}):
            Transaction = self.env["payment.transaction"].sudo()
            tx = Transaction._search_by_reference("pagos360", data)
            tx.with_context(payment_safe_write=True)._process(data)
            return tx

    # --- webhook payloads without an amount -------------------------------------------

    def test_paid_webhook_sets_transaction_done(self):
        tx = self._make_tx()
        self._process(self._webhook_data("paid"))
        self.assertEqual(tx.state, "done")
        self.assertFalse(tx.state_message)

    def test_rejected_webhook_sets_transaction_canceled(self):
        tx = self._make_tx()
        self._process(self._webhook_data("rejected"))
        self.assertEqual(tx.state, "cancel")

    def test_expired_webhook_sets_transaction_canceled(self):
        tx = self._make_tx()
        self._process(self._webhook_data("expired"))
        self.assertEqual(tx.state, "cancel")

    def test_paid_webhook_on_card_adhesion_sets_transaction_done(self):
        tx = self._make_tx(token=self._make_token("card_adhesion"))
        self._process(self._webhook_data("paid", entity_name="card_adhesion"))
        self.assertEqual(tx.state, "done")

    def test_amount_data_opts_out_when_payload_has_no_amount(self):
        tx = self._make_tx()
        self.assertIsNone(tx._extract_amount_data(self._webhook_data("paid")))

    def test_amount_data_opts_out_when_request_result_is_empty(self):
        """The API returns an empty request_result until the payment request is paid."""
        tx = self._make_tx()
        data = self._webhook_data("pending", payload={"request_result": []})
        self.assertIsNone(tx._extract_amount_data(data))

    # --- the payment request keys are read per flow (ticket 125617) --------------------

    def test_amount_data_opts_out_on_pending_payment_request_with_first_total(self):
        """A pending payment request always carries first_total, and no request_result until
        it is paid. Reading the amount from first_total instead would report an amount for a
        request nobody paid yet, and deciding the opt out with it left the amount at 0."""
        tx = self._make_tx()
        data = self._webhook_data("pending", payload={"first_total": PAID_AMOUNT})
        self.assertIsNone(tx._extract_amount_data(data))

    def test_pending_payment_request_with_first_total_is_set_pending(self):
        tx = self._make_tx()
        self._process(self._webhook_data("pending", payload={"first_total": PAID_AMOUNT}))
        self.assertEqual(tx.state, "pending")
        self.assertFalse(tx.state_message)

    def test_paid_payment_request_is_validated_against_request_result(self):
        """The coupon can be paid on the second due date, for an amount that no longer
        matches first_total: the payment is what request_result reports."""
        tx = self._make_tx()
        data = self._webhook_data(
            "paid",
            payload={
                "first_total": PAID_AMOUNT - 1000,
                "request_result": [{"type": "collected_payment_request_result", "amount": PAID_AMOUNT}],
            },
        )
        self.assertEqual(tx._extract_amount_data(data)["amount"], PAID_AMOUNT)
        self._process(data)
        self.assertEqual(tx.state, "done")

    def test_rejected_attempts_do_not_add_to_the_paid_amount(self):
        """request_result also lists the rejected attempts, with their amount, as the sandbox does."""
        rejected = {"type": "rejected_payment_request_result", "amount": PAID_AMOUNT}
        with self.subTest("only rejected attempts: the amount is not checked yet"):
            tx = self._make_tx(reference="TEST/2026/00002")
            data = self._webhook_data("pending", payload={"request_result": [rejected, rejected]})
            self.assertIsNone(tx._extract_amount_data(data))
        with self.subTest("paid after two rejected attempts: the transaction is done"):
            tx = self._make_tx()
            collected = {"type": "collected_payment_request_result", "amount": PAID_AMOUNT}
            self._process(self._webhook_data("paid", payload={"request_result": [rejected, rejected, collected]}))
            self.assertEqual(tx.state, "done")

    def test_amount_data_of_adhesion_is_read_from_first_total(self):
        tx = self._make_tx(token=self._make_token("adhesion"))
        data = self._webhook_data("paid", entity_name="debit_request", payload={"first_total": PAID_AMOUNT})
        self.assertEqual(tx._extract_amount_data(data)["amount"], PAID_AMOUNT)

    def test_amount_data_of_adhesion_opts_out_without_first_total(self):
        tx = self._make_tx(token=self._make_token("adhesion"))
        data = self._webhook_data("pending", entity_name="debit_request")
        self.assertIsNone(tx._extract_amount_data(data))

    def test_amount_data_of_card_adhesion_is_read_from_amount(self):
        tx = self._make_tx(token=self._make_token("card_adhesion"))
        data = self._webhook_data("paid", entity_name="card_debit_request", payload={"amount": PAID_AMOUNT})
        self.assertEqual(tx._extract_amount_data(data)["amount"], PAID_AMOUNT)

    def test_amount_data_of_card_adhesion_opts_out_without_amount(self):
        tx = self._make_tx(token=self._make_token("card_adhesion"))
        data = self._webhook_data("pending", entity_name="card_debit_request", payload={"first_total": PAID_AMOUNT})
        self.assertIsNone(tx._extract_amount_data(data))

    # --- payloads that do carry an amount: the check still runs ------------------------

    def test_matching_amount_is_still_validated(self):
        tx = self._make_tx()
        data = self._webhook_data(
            "paid", payload={"request_result": [{"type": "collected_payment_request_result", "amount": PAID_AMOUNT}]}
        )
        self.assertEqual(tx._extract_amount_data(data)["amount"], PAID_AMOUNT)
        self._process(data)
        self.assertEqual(tx.state, "done")

    def test_mismatching_amount_still_sets_error(self):
        tx = self._make_tx()
        data = self._webhook_data(
            "paid",
            payload={"request_result": [{"type": "collected_payment_request_result", "amount": PAID_AMOUNT - 1000}]},
        )
        self._process(data)
        self.assertEqual(tx.state, "error")
