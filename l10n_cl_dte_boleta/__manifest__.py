# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Chile - DTE Electronic Boletas",
    "summary": "Issue Chilean electronic sales receipts (types 39 and 41)",
    "version": "18.0.1.1.0",
    "category": "Accounting/Localizations",
    "author": "FSMW, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-chile",
    "license": "AGPL-3",
    "development_status": "Beta",
    "depends": ["l10n_cl_dte_account"],
    "data": ["views/account_move_views.xml", "views/certification_set.xml"],
    "images": ["static/description/icon.png"],
    "installable": True,
    "application": False,
    "maintainers": ["fsmw"],
}
