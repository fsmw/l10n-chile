from odoo import models


class FiscalInvoiceReport(models.AbstractModel):
    _name = "report.l10n_cl_dte_report.fiscal_invoice_pdf"
    _description = "Accepted Chilean DTE PDF"

    def _get_report_values(self, docids, data=None):
        docs = self.env["account.move"].browse(docids)
        docs._check_fiscal_print()
        return {"doc_ids": docs.ids, "doc_model": docs._name, "docs": docs}
