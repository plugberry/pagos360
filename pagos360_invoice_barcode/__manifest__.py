{
    "name": "Pagos360 Invoice Barcode",
    "version": "20.0.1.0.0",
    "summary": "Agrega códigos de barras de Pagos360 en las facturas",
    "category": "Accounting/Payment Providers",
    "author": "Plugberry",
    "maintainer": "Plugberry",
    "website": "https://www.plugberry.com",
    "license": "LGPL-3",
    "contributors": [],
    "depends": [
        "payment_pagos360",
    ],
    "data": [
        "data/ir_actions_server_data.xml",
        "data/ir_cron_data.xml",
        "views/report_invoice.xml",
        "wizards/account_move_send_wizard_views.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
