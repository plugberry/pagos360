import logging
from datetime import datetime, timedelta
from math import ceil

from odoo import _, api, fields, models
from odoo.tools import config
from requests.exceptions import RequestException

_logger = logging.getLogger(__name__)


class PaymentToken(models.Model):
    _inherit = "payment.token"

    pagos360_adhesion_type = fields.Selection([("adhesion", "CBU Adhesion"), ("card_adhesion", "Card Adhesion")])
    pagos360_external_reference = fields.Char()
    pagos360_bank = fields.Char()
    pagos360_cbu_number = fields.Char()
    pagos360_card = fields.Char()
    pagos360_card_number = fields.Char()

    @api.depends(
        "payment_details",
        "create_date",
        "pagos360_adhesion_type",
        "pagos360_card",
        "pagos360_card_number",
        "pagos360_bank",
        "pagos360_cbu_number",
    )
    def _compute_display_name(self):
        pagos360_tokens = self.filtered(lambda t: t.provider_code == "pagos360" and t.pagos360_adhesion_type)
        for token in pagos360_tokens:
            if token.pagos360_adhesion_type == "card_adhesion":
                token.display_name = f"Debito automático en Tarjeta: {token.pagos360_card or ''} **** - {token.pagos360_card_number or ''}"
            else:
                token.display_name = f"Debito automático en CBU: {token.pagos360_bank or ''} ****{(token.pagos360_cbu_number or '')[-5:]}"

        super(PaymentToken, self - pagos360_tokens)._compute_display_name()

    def _handle_archiving(self):
        """Handle the archiving of tokens for Pagos360."""
        super()._handle_archiving()

        # Skip API calls in the following scenarios:
        # 1. During unit tests (test_enable config is True)
        # 2. When loading XML data with noupdate flag (demo data or data files)
        if config["test_enable"] or self.env.context.get("noupdate"):
            return

        if not self.env.context.get("is_notification"):
            for rec in self.filtered(lambda x: x.provider_code == "pagos360"):
                endpoint = "adhesion" if rec.pagos360_adhesion_type == "adhesion" else "card-adhesion"
                id = rec.provider_ref
                try:
                    rec.provider_id._pagos360_make_request(f"/{endpoint}/{id}/cancel", method="PUT")
                except RequestException:
                    _logger.exception("Unable to delete token in PAGOS360")

    def pagos360_check_for_similar_transactions(self, days_frame=1):
        """Return a message with the debits that Pagos360 has for these adhesions since `days_frame` days ago."""
        from_date = datetime.strftime(fields.Date.today() - timedelta(days=days_frame), "%d-%m-%Y")
        to_date = datetime.strftime(fields.Date.today(), "%d-%m-%Y")
        message = ""
        for adhesion_type, endpoint, amount_key in (
            ("card_adhesion", "/card-debit-request", "amount"),
            ("adhesion", "/debit-request", "first_total"),
        ):
            tokens = self.filtered(
                lambda t, adhesion_type=adhesion_type: t.provider_code == "pagos360"
                and t.pagos360_adhesion_type == adhesion_type
            )
            for provider, provider_tokens in tokens.grouped("provider_id").items():
                adhesion_ids = set(provider_tokens.mapped("provider_ref"))
                current_page = total_pages = 1
                while current_page <= total_pages:
                    data = provider._pagos360_make_request(
                        f"{endpoint}?created_at_gte={from_date}&created_at_lte={to_date}&page={current_page}",
                        method="GET",
                    )
                    current_page = data.get("current_page", 1) + 1
                    total_pages = ceil(data.get("total_count", 0) / data.get("items_per_page", 20))
                    for debit in data.get("data", []):
                        adhesion = debit.get(adhesion_type) or {}
                        if str(adhesion.get("id", "")) not in adhesion_ids:
                            continue
                        if debit.get("state") in ("expired", "canceled", "rejected"):
                            continue
                        message += _(
                            "Pagos360: Similar payment found %(debit)s for %(holder)s, %(state)s %(amount)s\n",
                            debit=debit.get("id"),
                            holder=adhesion.get("adhesion_holder_name"),
                            state=debit.get("state"),
                            amount=debit.get(amount_key, ""),
                        )
        return message
