/** @odoo-module **/

import {ReceiptScreen} from "@point_of_sale/app/screens/receipt_screen/receipt_screen";
import {_t} from "@web/core/l10n/translation";
import {patch} from "@web/core/utils/patch";

patch(ReceiptScreen.prototype, {
    setup() {
        super.setup(...arguments);
        const error = this.currentOrder?.dte_issuance_error;
        if (error) {
            this.notification.add(
                _t(
                    "The sale was saved, but its boleta could not be issued: %s The session cannot close until a DTE user fixes it.",
                    error
                ),
                {type: "warning", sticky: true}
            );
        }
    },
});
