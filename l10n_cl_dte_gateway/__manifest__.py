{
    "name": "Chile - DTE SII Gateway",
    "summary": "Durable submission, polling and evidence for SII DTE exchange",
    "version": "18.0.1.20.0",
    "category": "Accounting/Localizations",
    "author": "Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-chile",
    "license": "AGPL-3",
    "development_status": "Beta",
    "depends": [
        "l10n_cl_dte_core",
        "l10n_cl_dte_xml",
        "l10n_cl_dte_signing",
        "l10n_cl_dte_caf",
        "queue_job",
    ],
    "external_dependencies": {
        "python": ["cryptography", "pycurl>=7.45.3", "python-stdnum", "requests"]
    },
    "data": [
        "security/gateway_security.xml",
        "security/ir.model.access.csv",
        "data/queue_job_functions.xml",
        "data/ir_cron.xml",
        "views/electronic_submission_views.xml",
        "views/envelope_submission_views.xml",
        "views/production_readiness_views.xml",
        "views/menus.xml",
    ],
    "installable": True,
    "application": False,
    "maintainers": ["fsmw"],
}
