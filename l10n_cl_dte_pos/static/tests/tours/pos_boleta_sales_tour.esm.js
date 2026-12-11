/** @odoo-module **/
/* global document */

import * as Chrome from "@point_of_sale/../tests/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/tours/utils/dialog_util";
import * as PartnerList from "@point_of_sale/../tests/tours/utils/partner_list_util";
import * as PaymentScreen from "@point_of_sale/../tests/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/tours/utils/product_screen_util";
import * as ReceiptScreen from "@point_of_sale/../tests/tours/utils/receipt_screen_util";
import {registry} from "@web/core/registry";

function sale(split, receiptSteps = []) {
    return [
        ProductScreen.clickDisplayedProduct("DTE Browser Product"),
        ProductScreen.clickPartnerButton(),
        PartnerList.clickPartner("Synthetic POS Receiver"),
        ProductScreen.clickPayButton(),
        PaymentScreen.isShown(),
        {
            trigger: ".payment-screen",
            run() {
                if (document.querySelector(".js_invoice")) {
                    throw new Error("The cashier can still change the company policy.");
                }
            },
        },
        PaymentScreen.clickPaymentMethod("Cash"),
        ...(split
            ? [
                  PaymentScreen.clickNumpad("5 0"),
                  PaymentScreen.clickPaymentMethod("Bank"),
              ]
            : []),
        PaymentScreen.clickValidate(),
        ReceiptScreen.isShown(),
        ...receiptSteps,
        ReceiptScreen.clickNextOrder(),
    ].flat();
}

registry.category("web_tour.tours").add("l10n_cl_dte_pos_sales", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ...sale(false),
            ...sale(true),
        ].flat(),
});

registry.category("web_tour.tours").add("l10n_cl_dte_pos_receipt_stamp", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ...sale(false, [
                {
                    content: "receipt names the boleta and its folio",
                    trigger:
                        ".pos-receipt .o_dte_pos_stamp:contains('BOLETA ELECTRÓNICA N° 940')",
                },
                {
                    content: "receipt prints the PDF417 stamp",
                    trigger:
                        ".pos-receipt .o_dte_pos_stamp img[src^='data:image/png;base64,']",
                },
                {
                    content: "receipt prints the SII resolution",
                    trigger:
                        ".pos-receipt .o_dte_pos_stamp:contains('Res. N° 80 de 2014')",
                },
            ]),
        ].flat(),
});

registry.category("web_tour.tours").add("l10n_cl_dte_pos_pending_boleta", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ...sale(false, [
                {
                    content: "receipt says the boleta is pending",
                    trigger:
                        ".pos-receipt .o_dte_pos_pending:contains('BOLETA PENDIENTE DE EMISIÓN')",
                },
                {
                    content: "receipt has no SII stamp",
                    trigger: ".pos-receipt:not(:has(.o_dte_pos_stamp))",
                },
            ]),
        ].flat(),
});

registry.category("web_tour.tours").add("l10n_cl_dte_pos_close", {
    steps: () =>
        [
            Chrome.startPoS(),
            Chrome.clickMenuOption("Close Register"),
            {trigger: ".close-pos-popup .fa-clone", run: "click"},
            {...Dialog.confirm("Close Register"), expectUnloadPage: true},
            {trigger: ".screen-login .open-register-btn"},
        ].flat(),
});
