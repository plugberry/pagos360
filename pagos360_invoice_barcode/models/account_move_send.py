from odoo import _, api, models
from odoo.exceptions import UserError


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _generate_and_send_invoices(
        self, moves, from_cron=False, allow_raising=True, allow_fallback_pdf=False, **custom_settings
    ):
        """Override to send an invoice only with its Pagos360 barcode.

        Only sending one invoice by hand requests a missing barcode now, because a user waits for it.
        If Pagos360 still does not return it, that send stops with a message, unless the user chose
        to send it without the barcode. Any other send (queue, mass or automatic, such as the
        subscriptions) makes no request: it leaves the invoice out of the sending queue until the
        barcode cron gets it and puts it back.
        """
        by_hand = len(moves) == 1 and not from_cron and allow_raising
        waiting = moves._pagos360_request_barcodes_now(request=by_hand)
        if waiting and self.env.context.get("pagos360_send_without_barcode") and not from_cron:
            # The report must not request it again nor stop the send.
            self = self.with_context(pagos360_skip_barcode=True)  # noqa: PLW0642
        elif waiting:
            if by_hand:
                raise UserError(
                    _(
                        "Pagos360 has not returned the barcode of %(invoices)s yet, so it cannot be"
                        " sent without it. The request is retried automatically; try again in a few"
                        " minutes, or check Send without barcode.",
                        invoices=", ".join(waiting.mapped("name")),
                    )
                )
            moves -= waiting._pagos360_wait_barcode_to_send()
        return super()._generate_and_send_invoices(
            moves,
            from_cron=from_cron,
            allow_raising=allow_raising,
            allow_fallback_pdf=allow_fallback_pdf,
            **custom_settings,
        )
