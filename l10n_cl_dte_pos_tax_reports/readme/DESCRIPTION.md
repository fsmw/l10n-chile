Adds to the F29 worksheet (`l10n_cl_dte_tax_reports`) the boletas of point of
sale sessions that use the *DTE per order, accounting at session close* mode
(`l10n_cl_dte_pos`).

In that mode the boletas have no invoice: the session close entry books the
sales of every order. The F29 boxes only read invoices, so the receipts (39),
exempt receipts (41) and the credit notes (61) of those sessions were missing
from the document counts, the VAT debit, the total debits and the PPM base.

This module adds them to every sale box whose document types include them:

- **Count**: one document per POS order with its DTE.
- **Tax and base amounts**: the tax report tags of the order's share of the
  close entry, split per order as the standard point of sale does when it
  reverses an order from the close entry.
- **Untaxed amount and PPM base**: the net amount of that same share.

Orders with an invoice (sessions with an invoice per order, or orders
invoiced later) are not added again: the F29 already counts their invoice.
