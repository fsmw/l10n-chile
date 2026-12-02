# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Chile - Certification Boleta Set Review",
    "summary": "Request SII review and reconcile signed SETMAIL results",
    "version": "18.0.1.0.0",
    "category": "Accounting/Localizations",
    "author": "FSMW, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-chile",
    "license": "AGPL-3",
    "development_status": "Alpha",
    "depends": ["l10n_cl_dte_boleta", "l10n_cl_dte_caf_request", "l10n_cl_dte_inbox"],
    "external_dependencies": {"python": ["dkimpy", "dnspython"]},
    "data": ["views/review.xml"],
    "installable": True,
    "maintainers": ["fsmw"],
}
