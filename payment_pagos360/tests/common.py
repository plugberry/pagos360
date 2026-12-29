TEST_CREDENTIALS = {
    "pagos360_test_api_key": "test-key",
    "pagos360_form_url": "https://example.com/adhesion?pKey=test",
}


def create_test_token(provider, partner):
    """Return a signed CBU adhesion with fake data."""
    return provider.env["payment.token"].create(
        {
            "payment_details": "Test adhesion",
            "partner_id": partner.id,
            "provider_id": provider.id,
            "payment_method_id": provider.env.ref("payment_pagos360.payment_method_pagos360").id,
            "provider_ref": "1",
            "pagos360_adhesion_type": "adhesion",
            "pagos360_external_reference": "TEST-ADHESION",
            "pagos360_bank": "Test Bank",
            "pagos360_cbu_number": "0" * 22,
        }
    )
