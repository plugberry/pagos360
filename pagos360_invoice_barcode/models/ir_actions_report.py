from odoo import _, models
from odoo.exceptions import UserError


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _pre_render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        """Override to print an invoice only with its Pagos360 barcode: a missing one is requested
        now, and if Pagos360 still does not return it the print stops."""
        if self._is_invoice_report(report_ref) and res_ids and not self.env.context.get("pagos360_skip_barcode"):
            # The report already checked the read access: the internal writes and the request must
            # not fail for a user who may only read the invoices.
            invoices = self.env["account.move"].browse(res_ids).sudo()
            if waiting := invoices._pagos360_request_barcodes_now():
                raise UserError(
                    _(
                        "Pagos360 has not returned the barcode of %(invoices)s yet, so it cannot be"
                        " printed without it. Try again in a few minutes.",
                        invoices=", ".join(waiting.mapped("name")),
                    )
                )
        return super()._pre_render_qweb_pdf(report_ref, res_ids=res_ids, data=data)
