from datetime import timedelta
from unittest.mock import Mock, patch

import requests
from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged
from odoo.tools import mute_logger

AMOUNT = 1000.0
MODELS = "odoo.addons.payment_pagos360.models"


@tagged("post_install", "-at_install")
class TestDoubleCharge(AccountTestInvoicingCommon):
    """A debit is not sent when it would charge the customer again."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(su=True)
        # Posted before Pagos360 is active: `pagos360_invoice_barcode` calls its API when an invoice is posted.
        cls.invoice = cls.init_invoice("out_invoice", partner=cls.partner_a, amounts=[AMOUNT], taxes=[], post=True)
        cls.provider = cls.env.ref("payment_pagos360.payment_provider_pagos360").copy(
            {"company_id": cls.company_data["company"].id}
        )
        cls.provider.write({"state": "test", "journal_id": cls.company_data["default_journal_bank"].id})
        cls.payment_method = cls.env.ref("payment_pagos360.payment_method_pagos360")
        cls.token = cls.env["payment.token"].create(
            {
                "provider_id": cls.provider.id,
                "payment_method_id": cls.payment_method.id,
                "partner_id": cls.partner_a.id,
                "provider_ref": "63897",
                "payment_details": "Test token",
                "pagos360_adhesion_type": "card_adhesion",
            }
        )

    def setUp(self):
        super().setUp()
        # The code commits on purpose, which a test cursor refuses.
        self.startPatcher(patch.object(self.env.cr, "commit"))
        self.sent = []
        self.api_answer = None

        def fake_request(method, url, json=None, **kwargs):
            if method != "POST":
                return Mock(status_code=200, json=lambda: {})
            self.sent.append(json)
            if isinstance(self.api_answer, Exception):
                raise self.api_answer
            if self.api_answer:
                return self.api_answer
            return Mock(status_code=200, json=lambda: {"id": 9000 + len(self.sent), "state": "pending"})

        self.startPatcher(patch(f"{MODELS}.payment_provider.requests.request", fake_request))

    def _make_tx(self, **values):
        return self.env["payment.transaction"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.payment_method.id,
                "operation": "online_token",
                "amount": AMOUNT,
                "currency_id": self.invoice.currency_id.id,
                "partner_id": self.partner_a.id,
                "token_id": self.token.id,
                "invoice_ids": [Command.set(self.invoice.ids)],
                **values,
            }
        )

    def _charge(self, **values):
        """Charge a new transaction; return it with the number of debits sent to Pagos360."""
        before = len(self.sent)
        tx = self._make_tx(**values)
        tx._charge_with_token()
        return tx, len(self.sent) - before

    def test_second_debit_waits_for_the_first_one(self):
        first, sent = self._charge()
        self.assertEqual((first.state, sent), ("pending", 1))
        with self.subTest("a second online payment is not sent"):
            second, sent = self._charge()
            self.assertEqual((second.state, sent), ("error", 0))
        with self.subTest("a subscription debit is not checked"):
            self.assertEqual(self._charge(operation="offline")[1], 1)
        with self.subTest("once the pending debits are canceled, it can be paid again"):
            self.invoice.transaction_ids.filtered(lambda tx: tx.state == "pending")._set_canceled()
            self.assertEqual(self._charge()[1], 1)

    def test_refused_payment_is_not_handled_as_failed(self):
        self._charge()
        refused, _sent = self._charge()
        # Post-processing it would make a subscription charge again.
        self.assertTrue(refused.is_post_processed)

    def test_simultaneous_payment_is_not_sent(self):
        with patch.object(type(self.token), "try_lock_for_update", lambda self, **kwargs: self.browse()):
            tx, sent = self._charge()
        self.assertEqual((tx.state, sent), ("error", 0))

    def _register_payment(self, amount):
        self.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=self.invoice.ids
        ).create({"amount": amount})._create_payments()

    def test_adhesion_signed_after_the_invoice_was_paid(self):
        for paid, state in ((AMOUNT / 2, "pending"), (AMOUNT / 2, "error")):
            adhesion = self._make_tx(operation="validation", amount=0.0, pagos360_child_amount=AMOUNT / 2)
            self._register_payment(paid)
            adhesion._pagos360_spawn_child_charge()
            with self.subTest(balance=self.invoice.amount_residual):
                self.assertEqual(adhesion.child_transaction_ids.state, state)
            if state == "pending":
                adhesion.child_transaction_ids._set_canceled()

    def _create_order(self, amount):
        if "sale.order" not in self.env:
            self.skipTest("sale is not installed")
        order = self.env["sale.order"].create(
            {
                "partner_id": self.partner_a.id,
                "order_line": [
                    Command.create({"product_id": self.product_a.id, "price_unit": amount, "tax_ids": False})
                ],
            }
        )
        return order, {"invoice_ids": False, "sale_order_ids": [Command.set(order.ids)]}

    def _age(self, tx, minutes):
        self.env.cr.execute(
            "UPDATE payment_transaction SET create_date = create_date - %s * interval '1 minute' WHERE id = %s",
            [minutes, tx.id],
        )
        tx.invalidate_recordset(["create_date"])

    def test_order_installments(self):
        _order, links = self._create_order(2 * AMOUNT)
        first, sent = self._charge(**links)
        self.assertEqual(sent, 1)
        self._age(first, 9)
        with self.subTest("the same installment is not charged twice"):
            repeated, sent = self._charge(**links)
            self.assertEqual(sent, 0)
            self.assertIn("10 minutes", repeated.state_message)
        self._age(first, 2)
        with self.subTest("the next installment is charged while the first one is pending"):
            self.assertEqual(self._charge(**links)[1], 1)
        with self.subTest("nothing is charged over the total of the order, no matter how long it waits"):
            exceeding, sent = self._charge(**links)
            self.assertEqual(sent, 0)
            self.assertIn("no need to pay again", exceeding.state_message)

    def test_refused_payment_does_not_hide_the_pending_debit(self):
        order, links = self._create_order(AMOUNT)
        pending, _sent = self._charge(**links)
        refused, _sent = self._charge(**links)
        self.assertEqual(refused.state, "error")
        # A subscription saves the token of the last transaction of its order.
        self.assertEqual(order.get_portal_last_transaction(), pending)
        self.assertIn(refused.state_message, order.message_ids.mapped("body")[0])

    def test_order_adhesion_signed_after_it_was_paid(self):
        _order, links = self._create_order(3 * AMOUNT)
        adhesion = self._make_tx(operation="validation", amount=0.0, pagos360_child_amount=AMOUNT, **links)
        paid = self._make_tx(operation="online_redirect", token_id=False, **links)
        paid.write({"state": "done", "last_state_change": fields.Datetime.now() + timedelta(days=1)})
        adhesion._pagos360_spawn_child_charge()
        self.assertEqual(adhesion.child_transaction_ids.state, "error")
        self.assertFalse(self.sent)

    def test_order_adhesion_signed_after_its_invoice_was_paid(self):
        order, links = self._create_order(2 * AMOUNT)
        order.action_confirm()
        order.order_line.qty_delivered = 1
        adhesions = [
            self._make_tx(operation="validation", amount=0.0, pagos360_child_amount=amount, **links)
            for amount in (2 * AMOUNT, AMOUNT)
        ]
        self.invoice = order._create_invoices()
        self.invoice.action_post()
        self._register_payment(AMOUNT)
        for adhesion, state in zip(adhesions, ("error", "pending")):
            adhesion._pagos360_spawn_child_charge()
            with self.subTest(amount=adhesion.pagos360_child_amount):
                self.assertEqual(adhesion.child_transaction_ids.state, state)

    def test_adhesion_signed_after_the_order_was_canceled(self):
        order, links = self._create_order(AMOUNT)
        adhesion = self._make_tx(operation="validation", amount=0.0, pagos360_child_amount=AMOUNT, **links)
        order.state = "cancel"
        adhesion._pagos360_spawn_child_charge()
        self.assertEqual(adhesion.child_transaction_ids.state, "error")
        self.assertFalse(self.sent)

    def test_adhesion_of_the_next_installment(self):
        _order, links = self._create_order(3 * AMOUNT)
        first, _sent = self._charge(**links)
        self._age(first, 30)
        token = self.token.copy({"provider_ref": "63898"})
        adhesion = self._make_tx(
            operation="validation", amount=0.0, pagos360_child_amount=AMOUNT, token_id=token.id, **links
        )
        # The debit of the first installment is confirmed while the customer signs.
        first.write({"state": "done", "last_state_change": fields.Datetime.now() + timedelta(days=1)})
        adhesion._pagos360_spawn_child_charge()
        self.assertEqual(adhesion.child_transaction_ids.state, "pending")

    def test_debit_of_another_invoice_of_the_order(self):
        order, links = self._create_order(AMOUNT)
        self._charge(**links)
        self.assertEqual(self._charge(sale_order_ids=[Command.set(order.ids)])[1], 1)

    @mute_logger(f"{MODELS}.payment_provider")
    def test_rejected_debit_can_be_paid_again(self):
        self.api_answer = Mock(status_code=400, text="invalid")
        self.api_answer.raise_for_status.side_effect = requests.exceptions.HTTPError()
        self.assertEqual(self._charge()[0].state, "error")
        self.api_answer = None
        self.assertEqual(self._charge()[1], 1)
