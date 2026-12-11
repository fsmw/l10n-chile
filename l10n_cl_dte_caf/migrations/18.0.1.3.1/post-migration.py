# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Give the CAFs validated before the SII validity rule their expiry."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["l10n_cl.caf.authorization"]._apply_sii_expiry_dates()
