# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
def migrate(cr, version):
    """Preserve prior opt-ins without authorizing any additional rule or quantity."""
    for environment, field in (
        ("certification", "caf_existing_certification_rules"),
        ("production", "caf_existing_production_rules"),
    ):
        from psycopg2 import sql

        cr.execute(
            sql.SQL("""
            UPDATE res_company c SET {} = TRUE
            WHERE EXISTS (SELECT 1 FROM l10n_cl_caf_replenishment_rule r
                WHERE r.company_id=c.id AND r.active AND r.approval_mode='automatic'
                  AND r.environment=%s)
        """).format(sql.Identifier(field)),
            [environment],
        )
