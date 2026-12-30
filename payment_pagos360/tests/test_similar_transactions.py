from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestSimilarTransactions(TransactionCase):
    def test_debits_are_matched_by_adhesion_id(self):
        """The external reference of an adhesion is ours: the listing identifies the adhesion by its id."""
        provider = self.env.ref("payment_pagos360.payment_provider_pagos360")
        partner = self.env["res.partner"].create({"name": "Test Buyer"})
        for adhesion_type, endpoint, amount_key in (
            ("card_adhesion", "/card-debit-request", "amount"),
            ("adhesion", "/debit-request", "first_total"),
        ):
            token = self.env["payment.token"].create(
                {
                    "provider_id": provider.id,
                    "payment_method_id": self.env.ref("payment_pagos360.payment_method_pagos360").id,
                    "partner_id": partner.id,
                    "provider_ref": "63897",
                    "payment_details": "Test token",
                    "pagos360_adhesion_type": adhesion_type,
                    "pagos360_external_reference": "SO001",
                }
            )
            # Another adhesion, a canceled debit, and the similar one in the last page.
            answers = [
                {
                    "current_page": page,
                    "items_per_page": 1,
                    "total_count": 3,
                    "data": [
                        {
                            "id": debit_id,
                            "state": state,
                            amount_key: 75.5,
                            adhesion_type: {"id": adhesion_id, "adhesion_holder_name": "Buyer"},
                        }
                    ],
                }
                for page, debit_id, adhesion_id, state in (
                    (1, 1001, 11, "pending"),
                    (2, 1002, 63897, "canceled"),
                    (3, 1003, 63897, "pending"),
                )
            ]
            with (
                self.subTest(adhesion_type=adhesion_type),
                patch.object(type(provider), "_pagos360_make_request", side_effect=answers) as request,
            ):
                message = token.pagos360_check_for_similar_transactions()
                self.assertEqual(request.call_count, 3)
                self.assertTrue(all(call.args[0].startswith(endpoint + "?") for call in request.call_args_list))
                self.assertIn("1003", message)
                self.assertIn("75.5", message)
                self.assertNotIn("1001", message)
                self.assertNotIn("1002", message)
