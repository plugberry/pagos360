from odoo import api, fields, models


class AccountMoveSendWizard(models.TransientModel):
    _inherit = "account.move.send.wizard"

    pagos360_display_send_without_barcode = fields.Boolean(compute="_compute_pagos360_display_send_without_barcode")
    pagos360_send_without_barcode = fields.Boolean(
        string="Send without barcode",
        help="If Pagos360 does not return the barcode now, send the invoice without it. The customer"
        " will not be able to pay it in cash at PagoFácil or RapiPago.",
    )

    @api.depends("move_id.pagos360_barcode_pending_since")
    def _compute_pagos360_display_send_without_barcode(self):
        for wizard in self:
            wizard.pagos360_display_send_without_barcode = bool(wizard.move_id.pagos360_barcode_pending_since)

    def action_send_and_print(self, allow_fallback_pdf=False):
        if self.pagos360_send_without_barcode:
            self = self.with_context(pagos360_send_without_barcode=True)  # noqa: PLW0642
        return super().action_send_and_print(allow_fallback_pdf=allow_fallback_pdf)
