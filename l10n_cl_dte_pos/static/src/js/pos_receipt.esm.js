/** @odoo-module **/

import {PosOrder} from "@point_of_sale/app/models/pos_order";
import {patch} from "@web/core/utils/patch";

patch(PosOrder.prototype, {
    export_for_printing() {
        const result = super.export_for_printing(...arguments);
        if (this.dte_receipt_folio) {
            result.l10n_cl_dte_stamp = {
                document_code: this.dte_receipt_document_code,
                folio: this.dte_receipt_folio,
                barcode: this.dte_receipt_barcode,
                resolution_number: this.dte_receipt_resolution_number,
                resolution_year: this.dte_receipt_resolution_year,
                environment: this.dte_receipt_environment,
            };
        } else if (this.dte_issuance_error) {
            result.l10n_cl_dte_pending = true;
        }
        return result;
    },
});
