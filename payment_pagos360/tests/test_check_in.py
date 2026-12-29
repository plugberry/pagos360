from unittest.mock import patch

from dateutil.relativedelta import relativedelta
from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger

from .common import TEST_CREDENTIALS

# The reference comes from the sale order name, which may carry a trailing space.
REFERENCE = "Flia. TEST , TEST , Nombre "
REQUEST_ID = 109019359


@tagged("post_install", "-at_install")
class TestCheckIn(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env.ref("payment_pagos360.payment_provider_pagos360")
        cls.provider.write({"active": True, "is_live": False, **TEST_CREDENTIALS})
        cls.payment_method = cls.env.ref("payment_pagos360.payment_method_pagos360")
        cls.partner = cls.env["res.partner"].create({"name": "Test Buyer"})

    def _make_tx(self, provider_reference=False, reference=REFERENCE):
        return self.env["payment.transaction"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.payment_method.id,
                "operation": "online_redirect",
                "reference": reference,
                "amount": 100.0,
                "currency_id": self.env.company.currency_id.id,
                "partner_id": self.partner.id,
                "provider_reference": provider_reference,
            }
        )

    def _payment_request(self, reference, request_id=REQUEST_ID):
        return {
            "id": request_id,
            "state": "paid",
            "external_reference": reference,
            "request_result": [
                {"type": "collected_payment_request_result", "paid_at": "2026-02-23T16:18:44-03:00", "amount": 100.0}
            ],
        }

    def _check_in(self, tx, api_data):
        """Run the check in against a fake API; return the endpoints called and the result text."""
        calls = []

        def fake_request(provider, endpoint, data=None, method="POST"):
            calls.append(endpoint)
            return api_data

        with (
            patch.object(type(self.provider), "_pagos360_make_request", autospec=True, side_effect=fake_request),
            # The check in commits after each transaction, which the test cursor forbids.
            patch.object(self.env.cr, "commit", lambda: None),
        ):
            # The check in always reports its result through a UserError. Odoo's assertRaises
            # would roll back the transaction updates, so catch it by hand.
            try:
                tx.get_pagos360_info()
            except UserError as error:
                result = str(error)
            else:
                self.fail("get_pagos360_info() did not report its result")
            # In 20 the check in only queues the payment data; the cron is what applies it.
            self._run_processing()
        return calls, result

    def _run_processing(self):
        """Apply the payment data queued by `_record`, as the processing cron does."""
        for payment_data in self.env["payment.data"].sudo().search([("errored", "=", False)]):
            payment_data.transaction_id.with_context(payment_safe_write=True)._process(payment_data.payload)
            payment_data.unlink()

    def test_reference_lookup_is_stripped_and_dated(self):
        tx = self._make_tx()
        calls, _result = self._check_in(tx, {"data": [self._payment_request(REFERENCE.strip())]})
        self.assertEqual(len(calls), 1)
        self.assertIn("external_reference=%s&" % REFERENCE.strip(), calls[0])
        self.assertIn("created_at_gte=", calls[0])
        self.assertIn("created_at_lte=", calls[0])
        self.assertEqual(tx.state, "done")

    def test_trailing_space_matches_stored_reference(self):
        tx = self._make_tx()
        api_data = {
            "data": [
                self._payment_request(REFERENCE.strip() + " -1", request_id=1),
                self._payment_request(REFERENCE.strip()),
            ]
        }
        self._check_in(tx, api_data)
        self.assertEqual(tx.state, "done")
        self.assertEqual(tx.provider_reference, str(REQUEST_ID))
        self.assertEqual(str(tx.pagos360_effective_payment_date), "2026-02-23")

    # simulate_webhook logs a warning on empty data, which runbot would count as a failure.
    @mute_logger("odoo.addons.payment_pagos360.models.payment_transaction")
    def test_missing_request_is_reported(self):
        tx = self._make_tx()
        _calls, result = self._check_in(tx, {"data": []})
        self.assertEqual(tx.state, "draft")
        self.assertIn("No payment request found", result)

    def test_lookup_by_provider_reference(self):
        tx = self._make_tx(provider_reference=str(REQUEST_ID))
        calls, _result = self._check_in(tx, {"data": [self._payment_request(REFERENCE.strip())]})
        self.assertIn("id=%s&" % REQUEST_ID, calls[0])
        self.assertIn("created_at_gte=", calls[0])
        self.assertEqual(tx.state, "done")

    def test_adhesion_lookup_only_processes_exact_reference(self):
        tx = self._make_tx()
        tx.with_context(payment_safe_write=True).write({"operation": "validation", "reference": "SO100"})
        rows = [
            {"id": 1, "state": "signed", "external_reference": "SO100-1"},
            {"id": 2, "state": "signed", "external_reference": "SO1000"},
            {"id": 3, "state": "signed", "external_reference": "SO100"},
        ]
        with (
            patch.object(type(self.provider), "_pagos360_make_request", return_value={"data": rows}),
            patch.object(type(tx), "_record") as mock_record,
        ):
            payloads = tx._pagos360_fetch_and_process_transaction()
        # One call per endpoint (card_adhesion and adhesion), each returning the same rows.
        self.assertEqual([p["entity_id"] for p in payloads], [3, 3])
        self.assertEqual(mock_record.call_count, 2)

    def _make_debit_tx(self, provider_reference, adhesion_type="card_adhesion"):
        token = self.env["payment.token"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.payment_method.id,
                "partner_id": self.partner.id,
                "provider_ref": "70100",
                "pagos360_adhesion_type": adhesion_type,
            }
        )
        # The reference is unique: one per adhesion type, so a test can make both.
        tx = self._make_tx(provider_reference=provider_reference, reference="DEBIT %s" % adhesion_type)
        tx.with_context(payment_safe_write=True).write({"operation": "online_token", "token_id": token.id})
        return tx

    def _fetch_debit(self, tx, debit_ids):
        """Read the debit of `tx` when Pagos360 returns `debit_ids`; return the API mock and the ids processed."""
        rows = [{"id": debit_id, "state": "paid"} for debit_id in debit_ids]
        with (
            patch.object(type(self.provider), "_pagos360_make_request", return_value={"data": rows}) as mock_request,
            patch.object(type(tx), "_record") as mock_record,
        ):
            tx._pagos360_fetch_and_process_transaction()
        return mock_request, [call.args[0]["entity_id"] for call in mock_record.call_args_list]

    def test_debit_lookup_only_processes_exact_id(self):
        for adhesion_type in ("card_adhesion", "adhesion"):
            with self.subTest(adhesion_type=adhesion_type):
                tx = self._make_debit_tx("1234", adhesion_type=adhesion_type)
                _mock_request, processed = self._fetch_debit(tx, [912345, 1234])
                self.assertEqual(processed, [1234])

    # A debit that is not found or has no id logs a warning, which runbot would count as a failure.
    @mute_logger("odoo.addons.payment_pagos360.models.payment_transaction")
    def test_debit_of_another_transaction_is_not_processed(self):
        _mock_request, processed = self._fetch_debit(self._make_debit_tx("1234"), [912345])
        self.assertFalse(processed)

    @mute_logger("odoo.addons.payment_pagos360.models.payment_transaction")
    def test_missing_debit_is_reported(self):
        _calls, result = self._check_in(self._make_debit_tx("1234"), {"data": [{"id": 912345, "state": "paid"}]})
        self.assertIn("No debit 1234 found", result)

    @mute_logger("odoo.addons.payment_pagos360.models.payment_transaction")
    def test_debit_without_id_is_not_looked_up(self):
        mock_request, processed = self._fetch_debit(self._make_debit_tx(False), [912345])
        mock_request.assert_not_called()
        self.assertFalse(processed)

    @mute_logger("odoo.addons.payment_pagos360.models.payment_transaction")
    def test_debit_without_id_is_reported_as_not_checked(self):
        calls, result = self._check_in(self._make_debit_tx(False), {"data": []})
        self.assertFalse(calls)
        self.assertIn("has no debit id", result)

    def test_paid_at_comes_from_the_exact_debit(self):
        tx = self._make_tx()
        other = {"id": 912345, "request_result": [{"paid_at": "2026-01-10T10:00:00-03:00"}]}
        own = {"id": 1234, "request_result": [{"paid_at": "2026-02-20T10:00:00-03:00"}]}
        for entity_name in ("card_debit_request", "debit_request"):
            for rows, expected in (([other, own], "2026-02-20T10:00:00-03:00"), ([other], False)):
                with (
                    self.subTest(entity_name=entity_name, rows=len(rows)),
                    patch.object(type(self.provider), "_pagos360_make_request", return_value={"data": rows}),
                ):
                    self.assertEqual(tx._pagos360_get_paid_at_from_request(entity_name, 1234), expected)

    @mute_logger("odoo.addons.payment_pagos360.models.payment_transaction")
    def test_paid_at_tolerates_an_unexpected_answer(self):
        with patch.object(type(self.provider), "_pagos360_make_request", return_value=[]):
            self.assertFalse(self._make_tx()._pagos360_get_paid_at_from_request("debit_request", 1234))

    def test_explicit_date_range(self):
        from_date = fields.Date.today() - relativedelta(months=6)
        to_date = fields.Date.today()
        expected = "created_at_gte=%s&created_at_lte=%s" % (
            from_date.strftime("%d-%m-%Y"),
            to_date.strftime("%d-%m-%Y"),
        )
        calls = []

        def fake_request(provider, endpoint, data=None, method="POST"):
            calls.append(endpoint)
            return {"data": [self._payment_request(REFERENCE.strip())]}

        with patch.object(type(self.provider), "_pagos360_make_request", autospec=True, side_effect=fake_request):
            tx = self._make_tx()
            for provider_reference in (False, str(REQUEST_ID)):
                tx.with_context(payment_safe_write=True).write({"provider_reference": provider_reference})
                result = tx._pagos360_get_payment_request(from_date=from_date, to_date=to_date)
                self.assertEqual(result["id"], REQUEST_ID)
                self.assertTrue(calls[-1].endswith(expected))
