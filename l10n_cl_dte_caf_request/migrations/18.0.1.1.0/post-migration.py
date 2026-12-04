# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
def migrate(cr, version):
    """Recognize existing CAFs whose exact bytes came from the SII assistant."""
    cr.execute("""
        UPDATE l10n_cl_caf_authorization a
           SET sii_signature_status = 'sii_download'
          FROM l10n_cl_caf_request_evidence e
          JOIN l10n_cl_caf_request r ON r.id = e.request_id
         WHERE e.authorization_id = a.id AND r.authorization_id = a.id
           AND e.http_status = 200 AND e.company_id = a.company_id
           AND e.environment = a.sii_environment AND r.environment = e.environment
           AND r.company_id = a.company_id AND r.document_code = a.document_code
           AND e.caf_digest = a.caf_digest AND e.response_digest = a.caf_digest
           AND NOT a.is_synthetic AND a.state != 'draft'
           AND a.sii_signature_status = 'key_unavailable'
    """)
